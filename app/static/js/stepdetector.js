// Step detection from the phone's motion sensor (DeviceMotion), written for this project.
//
// The browser gives only raw acceleration, not the phone's own step counter. The game uses CadenceCounter (below).

export const GRAVITY = 9.81;

// Size of the movement in m/s², without gravity. Uses event.acceleration when the
// phone provides it, otherwise the size of accelerationIncludingGravity minus gravity.
export function magnitudeFromEvent(event) {
  const a = event.acceleration;
  if (a && a.x != null && a.y != null && a.z != null) return Math.hypot(a.x, a.y, a.z);
  const g = event.accelerationIncludingGravity;
  if (g && g.x != null && g.y != null && g.z != null) return Math.abs(Math.hypot(g.x, g.y, g.z) - GRAVITY);
  return null;
}

// iOS Safari asks for permission, and only from a tap. Call this first thing in a
// click handler. Android Chrome usually needs no permission.
export async function requestMotionPermission() {
  if (typeof DeviceMotionEvent === "undefined") return "unsupported";
  if (typeof DeviceMotionEvent.requestPermission === "function") {
    try {
      return await DeviceMotionEvent.requestPermission(); // "granted" | "denied"
    } catch {
      return "denied";
    }
  }
  return "granted";
}

// The sample the counter wants, from a DeviceMotion event (null when the phone gives nothing usable).
export function sampleFromEvent(event, t) {
  const g = event.accelerationIncludingGravity;
  if (g && g.x != null && g.y != null && g.z != null) return { t, ax: g.x, ay: g.y, az: g.z };
  const a = event.acceleration;
  if (a && a.x != null && a.y != null && a.z != null) return { t, ax: a.x, ay: a.y, az: a.z, linear: true };
  return null;
}

// --- CadenceCounter (v3): steps = walking cadence x time ------------------------------------------
//
// Why cadence: counting single crossings misses the smaller of the left/right steps at a normal pace,
// and needed settings tuned on few recordings (in-sample 2.5%, unseen walks 36% and 15% off). The
// published alternative (Zee, Rai et al. 2012; normalised autocorrelation in Brajdic & Harle 2013)
// estimates the cadence per window and counts cadence x time, so a smaller step counts as well.
//  - Every 0.5 s: the last 3 s of the vertical movement (projected on gravity, low-pass 5 Hz).
//  - Walking when the movement is neither too small (still) nor too big (shaking), and repeats itself:
//    the autocorrelation has a peak of at least 0.25 between 0.3 and 1.5 s.
//  - That peak is a step or a stride (one leg, or an arm swing). A stride also repeats at half its
//    period (positive correlation there); a step is the opposite half a step later (negative). This is
//    a sign test, not a tuned threshold.
//  - Steps grow by (time since the last window) / (step period) while walking; one window that fails
//    inside a walk is bridged, two in a row end the walk; a walk counts from its second window.
// Measured on the recordings in tests/opnames (4 December 2026): 100.7, 101.6, 97.1 of 100/102/100,
// shaking 0; no setting tuned on them.

export const CADENCE_DEFAULTS = Object.freeze({
  windowMs: 3000,
  hopMs: 500,
  minLagMs: 300, // fastest step: 3.3 per second
  fastLagMs: 100, // rhythms between this and minLagMs: a clear one there (rFast) is trembling or shaking
  rFast: 0.5,
  stepMaxMs: 700, // a period up to this is a step (1.4+ steps per second)
  strideMinMs: 1050, // a period from this is a stride (a step would be under 0.95 per second)
  maxLagMs: 1500, // slowest stride
  minHalfMs: 250, // a step is at least this long
  rMin: 0.25, // the window must repeat itself at least this much
  stdMin: 0.3, // m/s²: less movement is standing still
  stdMax: 6, // m/s²: more movement is shaking (walking measured 0.9-2.5, shaking 14)
  lowpassHz: 5,
  gravityTauMs: 800,
  grace: 1, // windows that may fail inside a walk
  need: 2, // windows before a walk counts (then they count from the start)
  maxGapMs: 500, // a longer gap in the samples (screen off) starts over
});

export class CadenceCounter {
  constructor(options = {}) {
    this.o = { ...CADENCE_DEFAULTS, ...options };
    this.reset();
  }

  reset() {
    this.acc = 0; // fractional steps
    this.reported = 0; // whole steps handed out by push()
    this.buf = []; // [t, x]
    this.g = null;
    this.lp = 0;
    this.lastT = null;
    this.lastHop = null;
    this.walking = false;
    this.run = 0;
    this.miss = 0;
    this.lastPeriod = null;
    this.pending = 0;
    this.period = null; // step period of the last window (s), for display and tests
    this.r = 0;
  }

  get steps() {
    return Math.floor(this.acc + 1e-9);
  }

  // The app sets the count after a reload mid-round (the server already has more), and test mode adds one.
  set steps(value) {
    this.acc = value;
    this.reported = value;
  }

  // Start counting from 0 now, but keep what the counter already knows of the movement (the last seconds):
  // the game feeds samples before the start too, so the first steps after START! count at once.
  zero() {
    this.acc = 0;
    this.reported = 0;
    this.pending = 0;
  }

  push({ t, ax, ay, az, linear = false }) {
    if (![t, ax, ay, az].every(Number.isFinite)) return 0;
    if (this.lastT != null && t - this.lastT > this.o.maxGapMs) {
      // A gap (the screen was off): what came before says nothing about now.
      this.buf = [];
      this.lastHop = null;
      this._end();
    }
    const dt = this.lastT == null ? 1000 / 60 : Math.max(1, t - this.lastT);
    this.lastT = t;

    let v;
    if (linear) {
      v = Math.hypot(ax, ay, az);
    } else {
      if (!this.g) this.g = [ax, ay, az];
      const k = Math.min(1, dt / this.o.gravityTauMs);
      this.g = [this.g[0] + k * (ax - this.g[0]), this.g[1] + k * (ay - this.g[1]), this.g[2] + k * (az - this.g[2])];
      const gn = Math.hypot(...this.g) || 1;
      v = ((ax - this.g[0]) * this.g[0] + (ay - this.g[1]) * this.g[1] + (az - this.g[2]) * this.g[2]) / gn;
    }
    const tau = 1000 / (2 * Math.PI * this.o.lowpassHz);
    this.lp += (dt / (tau + dt)) * (v - this.lp);
    this.buf.push([t, this.lp]);
    while (this.buf.length && t - this.buf[0][0] > this.o.windowMs) this.buf.shift();

    if (this.lastHop == null) this.lastHop = t;
    if (t - this.lastHop >= this.o.hopMs && t - this.buf[0][0] >= this.o.windowMs * 0.95) {
      const elapsedS = Math.min(1, (t - this.lastHop) / 1000);
      this.lastHop = t;
      this._window(elapsedS);
    }
    const whole = this.steps;
    const added = Math.max(0, whole - this.reported);
    this.reported = Math.max(this.reported, whole);
    return added;
  }

  // The step period (s) of the current window, or null when this is not walking.
  _periodOfWindow() {
    const xs = this.buf.map((p) => p[1]);
    const n = xs.length;
    const spanMs = this.buf.at(-1)[0] - this.buf[0][0];
    const msPerSample = spanMs / (n - 1);
    const mean = xs.reduce((a, b) => a + b, 0) / n;
    let varSum = 0;
    for (const x of xs) varSum += (x - mean) ** 2;
    const variance = varSum / n;
    const sd = Math.sqrt(variance);
    if (sd < this.o.stdMin || sd > this.o.stdMax || variance === 0) return null;
    const r = (k) => {
      let s = 0;
      for (let i = 0; i + k < n; i++) s += (xs[i] - mean) * (xs[i + k] - mean);
      return s / (n - k) / variance;
    };
    const lo = Math.round(this.o.minLagMs / msPerSample);
    const hi = Math.min(n - 2, Math.round(this.o.maxLagMs / msPerSample));
    const fast = Math.max(2, Math.round(this.o.fastLagMs / msPerSample));
    const rs = new Map();
    for (let k = fast - 1; k < hi; k++) rs.set(k, r(k));
    let best = null;
    for (let k = fast; k < hi - 1; k++) {
      const v = rs.get(k);
      if (v >= rs.get(k - 1) && v >= rs.get(k + 1) && (best == null || v > rs.get(best))) best = k;
    }
    // A clear rhythm faster than any step (trembling, shaking): not walking. Nobody steps 3+ times a second.
    for (let k = fast; k < lo; k++) {
      const v = rs.get(k);
      if (v >= rs.get(k - 1) && v >= rs.get(k + 1) && v >= this.o.rFast) {
        this.r = v;
        return null;
      }
    }
    let walkBest = null;
    for (let k = Math.max(fast, lo); k < hi - 1; k++) {
      const v = rs.get(k);
      if (v >= rs.get(k - 1) && v >= rs.get(k + 1) && (walkBest == null || v > rs.get(walkBest))) walkBest = k;
    }
    best = walkBest;
    this.r = best == null ? 0 : rs.get(best);
    if (best == null || this.r < this.o.rMin) return null;
    // Step or stride? Physics first: slower than strideMinMs is a stride (nobody races at under one step a
    // second), faster than stepMaxMs is a step. In between, the sign test at half the period decides.
    const lagMs = best * msPerSample;
    let isStride;
    if (lagMs >= this.o.strideMinMs) isStride = true;
    else if (lagMs <= this.o.stepMaxMs) isStride = false;
    else {
      const half = Math.floor(best / 2);
      let rHalf = -Infinity;
      for (let k = Math.max(1, half - 2); k <= half + 2; k++) rHalf = Math.max(rHalf, r(k));
      isStride = rHalf > 0 && half * msPerSample >= this.o.minHalfMs;
    }
    return ((isStride ? best / 2 : best) * msPerSample) / 1000;
  }

  _window(elapsedS) {
    const period = this._periodOfWindow();
    this.period = period;
    if (period) {
      this.lastPeriod = period;
      this.miss = 0;
      this.run += 1;
      const add = elapsedS / period;
      if (this.walking) {
        this.acc += add;
      } else {
        this.pending += add;
        if (this.run >= this.o.need) {
          this.walking = true;
          this.acc += this.pending;
          this.pending = 0;
        }
      }
      return;
    }
    this.miss += 1;
    if (this.walking && this.miss <= this.o.grace && this.lastPeriod) {
      this.acc += elapsedS / this.lastPeriod; // one failed window inside a walk: bridged
    } else if (this.miss > this.o.grace) {
      this._end();
    }
  }

  _end() {
    this.walking = false;
    this.run = 0;
    this.pending = 0;
    this.miss = 0;
  }
}
