// node --test tests/stepdetector.test.mjs
import assert from "node:assert/strict";
import test from "node:test";
import { GRAVITY, magnitudeFromEvent } from "../app/static/js/stepdetector.js";

const HZ = 60; // DeviceMotion fires at roughly 60 Hz

test("magnitude uses acceleration without gravity when present", () => {
  assert.equal(magnitudeFromEvent({ acceleration: { x: 3, y: 4, z: 0 } }), 5);
  const m = magnitudeFromEvent({ acceleration: null, accelerationIncludingGravity: { x: 0, y: 0, z: GRAVITY + 2 } });
  assert.ok(Math.abs(m - 2) < 1e-9);
  assert.equal(magnitudeFromEvent({ acceleration: { x: null, y: null, z: null }, accelerationIncludingGravity: null }), null);
});

import { sampleFromEvent } from "../app/static/js/stepdetector.js";

function near(got, want, pct) {
  assert.ok(Math.abs(got - want) <= want * pct, `expected ${want} ± ${pct * 100}%, got ${got}`);
}

test("sampleFromEvent prefers acceleration with gravity", () => {
  assert.deepEqual(sampleFromEvent({ accelerationIncludingGravity: { x: 1, y: 2, z: 9 } }, 5), { t: 5, ax: 1, ay: 2, az: 9 });
  assert.deepEqual(sampleFromEvent({ accelerationIncludingGravity: null, acceleration: { x: 1, y: 0, z: 0 } }, 5),
    { t: 5, ax: 1, ay: 0, az: 0, linear: true });
  assert.equal(sampleFromEvent({}, 5), null);
});

// --- Real recordings (tests/opnames, from /opname): the counter must work on real phones -------------
import { existsSync } from "node:fs";
import { loadRecordings, replay } from "../tools/opnames.mjs";

const recordings = existsSync("tests/opnames") ? loadRecordings("tests/opnames") : [];
for (const rec of recordings) {
  const name = rec.file.split("/").at(-1);
  test(`real recording ${name}`, () => {
    const n = replay(rec);
    if (rec.label === "schudden" || rec.counted_steps === 0) {
      assert.ok(n <= 5, `shaking counted ${n} steps`);
    } else {
      near(n, rec.counted_steps, 0.1);
    }
  });
}

// --- CadenceCounter (v3, the counter of the game) ---------------------------------------------------
import { CadenceCounter } from "../app/static/js/stepdetector.js";

// Vertical movement as a sum of sines [amplitude m/s², frequency Hz, phase], held in direction gdir.
function gen(counter, { seconds, parts, noise = 0.15, gdir = [0, 0.7071, 0.7071], seed = 7, t0 = 0 }) {
  let s = seed;
  const rand = () => ((s = (s * 16807) % 2147483647) / 2147483647) * 2 - 1;
  const n = Math.hypot(...gdir);
  const u = gdir.map((x) => x / n);
  for (let i = 0; i < seconds * HZ; i++) {
    const t = t0 + (i * 1000) / HZ;
    const ts = t / 1000;
    const vert = parts.reduce((a, [amp, hz, ph = 0]) => a + amp * Math.sin(2 * Math.PI * hz * ts + ph), 0);
    const a = u.map((x) => x * (GRAVITY + vert));
    counter.push({ t, ax: a[0] + noise * rand(), ay: a[1] + noise * rand(), az: a[2] + noise * rand() });
  }
  return counter.steps;
}

test("v3 counts walking with the phone in the hand", () => {
  near(gen(new CadenceCounter(), { seconds: 60, parts: [[1.0, 1.8], [0.3, 3.6, 0.5]] }), 108, 0.06);
});

test("v3 counts steps, not strides, when one leg dominates (pocket)", () => {
  near(gen(new CadenceCounter(), { seconds: 60, parts: [[2.0, 0.9], [1.0, 1.8, 0.3]] }), 108, 0.06);
});

test("v3 counts a slow walk as steps", () => {
  near(gen(new CadenceCounter(), { seconds: 60, parts: [[0.9, 1.2]] }), 72, 0.06);
});

test("v3 does not care how the phone is held", () => {
  near(gen(new CadenceCounter(), { seconds: 60, parts: [[1.2, 1.8]], gdir: [1, 0.2, 0] }), 108, 0.06);
});

test("v3 counts nothing for a phone lying still, shaking or trembling", () => {
  assert.equal(gen(new CadenceCounter(), { seconds: 30, parts: [], noise: 0.2 }), 0);
  assert.equal(gen(new CadenceCounter(), { seconds: 20, parts: [[6, 7]] }), 0); // hard shaking
  assert.equal(gen(new CadenceCounter(), { seconds: 20, parts: [[1, 8]] }), 0); // trembling
  assert.equal(gen(new CadenceCounter(), { seconds: 20, parts: [[4, 4]] }), 0); // fast shaking
});

test("v3 known limit: shaking at a walking rhythm counts as walking", () => {
  // No step counter can tell this apart from the movement alone; written down so a change is noticed.
  assert.ok(gen(new CadenceCounter(), { seconds: 20, parts: [[2, 2]] }) > 20);
});

test("v3 zero() starts from 0 but keeps the rhythm: no steps lost at START!", () => {
  const c = new CadenceCounter();
  gen(c, { seconds: 10, parts: [[1.0, 1.8]] });
  c.zero();
  const steps = gen(c, { seconds: 5, parts: [[1.0, 1.8]], t0: 10000 });
  assert.ok(Math.abs(steps - 9) <= 1, `expected about 9, got ${steps}`);
});

test("v3 starts over after a gap in the samples (screen off)", () => {
  const c = new CadenceCounter();
  gen(c, { seconds: 10, parts: [[1.0, 1.8]] });
  const before = c.steps;
  gen(c, { seconds: 1, parts: [[1.0, 1.8]], t0: 40000 }); // 30 s later: the walk does not just continue
  assert.ok(c.steps - before <= 1, `counted ${c.steps - before} after the gap`);
});
