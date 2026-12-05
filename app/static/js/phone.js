// The phone page: join a round, count steps while it runs, send them to the app.
//
// Screen states (data-state on <body>): join | resume | none | open | countdown | running | finished.
// While running only three things show: the steps (big), the seconds left, and your place.
import { api, watchVersion, avatarColor, fillIcons, fmt, initial, playerRows, renderBars, renderBoard, ServerClock, setRing } from "./common.js";
import { CadenceCounter, magnitudeFromEvent, requestMotionPermission, sampleFromEvent } from "./stepdetector.js";

const $ = (id) => document.getElementById(id);
const params = new URLSearchParams(location.search);
const TEST_MODE = params.has("test");
const IOS_PERMISSION = typeof DeviceMotionEvent !== "undefined" && typeof DeviceMotionEvent.requestPermission === "function";
const POLL_MS = 1000;
const SEND_MS = 1000;
const GRACE_MS = 4000; // keep sending a little after the end (the server allows 5 s)
const BUCKET_MS = 5000;
const GO_MS = 800; // how long "START!" shows

// The step counter (v3: walking cadence x time; see stepdetector.js and tests/opnames). Its .steps is the count
// of the current round. It gets samples before the start too, and starts from 0 at START!.
const detector = new CadenceCounter();
const SHAKE_MS2 = 1.8; // the sensor check before the start: three shakes above this
const clock = new ServerClock();

// ?speler=2 gives a tab its own player, so one laptop can race with several tabs.
const SLOT = /^[1-9]$/.test(params.get("speler") || "") ? `.${params.get("speler")}` : "";
const PROFILE_KEY = `stappen.profile${SLOT}`; // localStorage: survives closing the tab
const ACTIVE_KEY = `stappen.active${SLOT}`; // sessionStorage: survives a reload, not a new tab

const state = {
  profile: loadProfile(), // { player_id, user_name, unit }
  active: false, // joined on this page load (iOS needs a tap for the sensor every load)
  round: null,
  joinedRound: null,
  lastSentSteps: 0,
  sending: false,
  finalSent: null,
  buckets: [],
  players: [],
  unitsFilled: false,
  sensorListening: false,
  sensorStartedAt: 0,
  sensorSamples: 0,
  shakes: 0,
  lastShakeAt: 0,
  vibratedFor: null,
  lastBig: "",
  errorText: "",
  autoWalk: null,
  wakeLock: null,
  hiddenWhileCounting: false,
  zeroedRound: null, // the round in which the counter was set to 0 at START! (once; a reload restores the count)
  mine: null, // { round, soort, kop, regel }: your own comparison after the official result
  mineAskedAt: 0,
  mineTries: 0, // per round: stop asking after a few failures (no endless queries)
  hiddenAt: 0,
  notice: "",
  noticeUntil: 0,
  screenOffRound: null, // the round in which the screen was off for a while (steps missing)
  result: null,
};

// --- storage ---------------------------------------------------------------------

function loadProfile() {
  try {
    const p = JSON.parse(localStorage.getItem(PROFILE_KEY) || "null");
    if (p && p.player_id) return p;
  } catch {
    /* private mode or blocked storage: start fresh */
  }
  return { player_id: newId(), user_name: "", unit: "" };
}

function saveProfile() {
  try {
    localStorage.setItem(PROFILE_KEY, JSON.stringify(state.profile));
  } catch {
    /* not essential */
  }
}

function setActiveFlag(on) {
  try {
    if (on) sessionStorage.setItem(ACTIVE_KEY, "1");
    else sessionStorage.removeItem(ACTIVE_KEY);
  } catch {
    /* not essential */
  }
}

function activeFlag() {
  try {
    return sessionStorage.getItem(ACTIVE_KEY) === "1";
  } catch {
    return false;
  }
}

function newId() {
  if (crypto.randomUUID) return crypto.randomUUID();
  return Array.from(crypto.getRandomValues(new Uint8Array(16)), (b) => b.toString(16).padStart(2, "0")).join("");
}

// --- small helpers -------------------------------------------------------------------

function show(id, visible) {
  $(id).classList.toggle("hidden", !visible);
}

function setJoinError(message) {
  $("joinError").textContent = message || "";
  show("joinError", Boolean(message));
}

function errorText(err) {
  if (err.kind === "offline") return "Even geen verbinding. Loop gewoon door, we proberen het opnieuw.";
  if (err.kind === "auth") return "Deze telefoon is uitgelogd. Roep de organisator.";
  return err.message;
}

function setScreen(name) {
  document.body.dataset.state = name;
  show("joinCard", name === "join");
  show("resumeCard", name === "resume");
  const inGame = !["join", "resume"].includes(name);
  show("ringCard", inGame);
  show("tiles", inGame && name !== "finished");
  show("barsCard", name === "finished");
  show("boardCard", ["none", "open", "finished"].includes(name));
  show("testCard", inGame && TEST_MODE);
}

// --- joining ----------------------------------------------------------------------

function renderMe() {
  const name = state.profile.user_name;
  $("meName").textContent = name || "Stappenwedstrijd";
  $("meAvatar").textContent = name ? initial(name) : "👟";
  $("meAvatar").style.background = name ? avatarColor(name) : "var(--card-strong)";
  const screen = document.body.dataset.state;
  const canSwitch = state.active && ["none", "open", "finished"].includes(screen);
  $("meBlock").disabled = !canSwitch;
  $("meBlock").classList.toggle("switchable", canSwitch);
  $("meUnit").replaceChildren(
    canSwitch
      ? Object.assign(document.createElement("span"), { className: "switch", textContent: `Niet ${name}? Wissel` })
      : state.profile.unit || ""
  );
}

function showJoin({ freshName = false } = {}) {
  $("userName").value = freshName ? "" : state.profile.user_name;
  $("unit").value = state.profile.unit;
  $("consent").checked = false;
  setScreen("join");
  renderMe();
}

function activate() {
  state.active = true;
  setActiveFlag(true);
  startSensor();
  requestWakeLock();
  setScreen("none");
  renderMe();
  poll();
}

$("joinForm").addEventListener("submit", async (ev) => {
  ev.preventDefault();
  // First thing in the tap: iOS only allows the permission prompt from a user gesture.
  const permission = await requestMotionPermission();
  if (!TEST_MODE && permission === "denied") {
    setJoinError("Zonder 'Beweging en richting' tellen we geen stappen. Sluit dit tabblad, scan de QR-code opnieuw en kies 'Sta toe'.");
    return;
  }
  if (!TEST_MODE && permission === "unsupported") {
    setJoinError("Deze browser geeft geen bewegingsgegevens. Gebruik Safari op iPhone of Chrome op Android.");
    return;
  }
  const name = $("userName").value.trim();
  if (name.toLowerCase() !== state.profile.user_name.toLowerCase()) {
    // Someone else on a shared phone: a new player, not the previous one renamed.
    state.profile.player_id = newId();
    state.joinedRound = null;
  }
  state.profile.user_name = name;
  state.profile.unit = $("unit").value.trim();
  saveProfile();
  setJoinError("");
  activate();
});

$("resumeBtn").addEventListener("click", async () => {
  await requestMotionPermission();
  activate();
});

$("meBlock").addEventListener("click", () => {
  if ($("meBlock").disabled) return;
  state.active = false;
  setActiveFlag(false);
  showJoin({ freshName: true });
});

async function joinRound(round) {
  try {
    await api("/api/join", {
      method: "POST",
      body: {
        round_id: round.round_id,
        player_id: state.profile.player_id,
        user_name: state.profile.user_name,
        unit: state.profile.unit,
        consent: true,
      },
    });
    state.joinedRound = round.round_id;
    // After a reload mid-round the server already has a higher count: continue from there.
    const mine = me();
    if (mine && mine.steps > detector.steps) {
      detector.steps = mine.steps;
      state.zeroedRound = round.round_id; // restored mid-round: do not set it back to 0
      state.lastSentSteps = mine.steps;
    }
  } catch (err) {
    if (err.status === 422 || err.status === 409) {
      // Name refused or round already over: back to the form, with the reason.
      state.active = false;
      setActiveFlag(false);
      showJoin();
      setJoinError(err.message);
    } else {
      state.errorText = errorText(err);
    }
  }
}

// --- sensor ----------------------------------------------------------------------

function startSensor() {
  state.sensorStartedAt = Date.now();
  if (state.sensorListening) return;
  state.sensorListening = true;
  window.addEventListener("devicemotion", (event) => {
    state.sensorSamples += 1;
    const t = event.timeStamp || performance.now();
    const counting = isCounting();
    if (counting && state.zeroedRound !== state.round.round_id) {
      detector.zero(); // START!: from 0, with the last seconds of movement known. Once per round, never again.
      state.zeroedRound = state.round.round_id;
    }
    const sample = state.active ? sampleFromEvent(event, t) : null;
    const added = sample ? detector.push(sample) : 0; // whole steps since the previous sample
    if (counting) {
      for (let i = 0; i < added; i++) onStep();
      return;
    }
    const m = magnitudeFromEvent(event);
    if (m != null && m > SHAKE_MS2 && t - state.lastShakeAt > 250) {
      state.shakes += 1; // the sensor check before the start
      state.lastShakeAt = t;
    }
  });
}

function isCounting() {
  const r = state.round;
  if (!state.active || !r || r.round_id !== state.joinedRound || !r.started_at_ms) return false;
  const now = clock.now();
  return now >= r.started_at_ms && now < r.ends_at_ms;
}

function onStep() {
  const r = state.round;
  const bucket = Math.floor((clock.now() - r.started_at_ms) / BUCKET_MS);
  while (state.buckets.length <= bucket) state.buckets.push(0);
  state.buckets[bucket] += 1;
}

async function requestWakeLock() {
  // Counting stops when the screen turns off; keep it on while the page is open.
  try {
    if ("wakeLock" in navigator) state.wakeLock = await navigator.wakeLock.request("screen");
  } catch {
    /* not supported or refused: the screen may dim */
  }
}

document.addEventListener("visibilitychange", () => {
  // iOS stops the motion sensor while the screen is off or the page is in the background: those steps are lost.
  if (document.visibilityState === "hidden") {
    state.hiddenWhileCounting = isCounting();
    state.hiddenAt = Date.now();
  } else if (state.hiddenWhileCounting && Date.now() - state.hiddenAt > 2000) {
    state.notice = "Het scherm was even uit: die stappen zijn niet geteld. Laat het scherm aan, ook in je zak.";
    state.noticeUntil = Date.now() + 10000;
    state.screenOffRound = state.round ? state.round.round_id : null;
    state.hiddenWhileCounting = false;
  }
  if (document.visibilityState === "visible" && state.active) requestWakeLock();
});

// --- talking to the app -------------------------------------------------------------

let polling = false;

async function poll() {
  if (polling) return; // an older answer must not overwrite a newer one
  polling = true;
  try {
    const data = await api("/api/standings");
    clock.sync(data.server_now_ms);
    // Reload after a deploy only when nothing is lost: no round going on, or after the final send.
    watchVersion(data.version, () => {
      const r = state.round;
      const phaseNow = phase();
      return !state.sending && (phaseNow === "none" || (phaseNow === "finished" && r && state.finalSent === r.round_id) || !state.active);
    });
    state.errorText = "";
    onRound(data.round);
    state.players = data.players;
    state.result = data.stand ? data.stand.result : null;
    askMine();
    if (!state.unitsFilled) {
      for (const u of data.units) if (u.unit) $("unitList").append(new Option(u.unit));
      state.unitsFilled = true;
    }
    renderPhoneBoard();
  } catch (err) {
    state.errorText = errorText(err);
  } finally {
    polling = false;
  }
}

// After the official result, once per round: your own comparison (the app asks the lakehouse once for everyone).
async function askMine() {
  const r = state.round;
  if (!r || state.joinedRound !== r.round_id || state.result !== "officieel" || state.mine?.round === r.round_id) return;
  if (state.mineTries >= 5 || Date.now() - state.mineAskedAt < 3000) return; // "wacht": again in a few seconds
  state.mineAskedAt = Date.now();
  state.mineTries += 1;
  try {
    const m = await api(`/api/rounds/${r.round_id}/mijn?player_id=${encodeURIComponent(state.profile.player_id)}`, { timeoutMs: 35_000 });
    if (m.status === "klaar" && state.round?.round_id === r.round_id) state.mine = { round: r.round_id, ...m };
    else if (m.status === "wacht") state.mineTries -= 1; // not ready yet is not a failure
  } catch (err) {
    if (err.status === 404) state.mineTries = 5; // not for this round (a newer one exists, or you did not walk)
  }
}

function onRound(round) {
  const prev = state.round;
  state.round = round;
  if (!round || !state.active) return;
  if (!prev || prev.round_id !== round.round_id) {
    detector.reset();
    state.lastSentSteps = 0;
    state.finalSent = null;
    state.buckets = [];
    state.mine = null;
    state.mineTries = 0;
  }
  if (state.joinedRound !== round.round_id && ["open", "countdown", "running"].includes(round.state)) {
    joinRound(round);
  }
}

// The count to show. After the final update of a round: the count at the end signal, not what the sensor keeps
// adding while people walk on or put the phone away (4 December: the phone showed 136, the official count was 109).
function myCount() {
  return state.round && state.finalSent === state.round.round_id ? state.lastSentSteps : detector.steps;
}

async function sendSteps({ final = false } = {}) {
  const r = state.round;
  if (state.sending || !r || r.round_id !== state.joinedRound) return;
  const steps = detector.steps;
  if (steps === state.lastSentSteps && !final) return;
  state.sending = true;
  try {
    await api("/api/stream", {
      method: "POST",
      keepalive: final,
      body: {
        event_id: newId(),
        round_id: r.round_id,
        player_id: state.profile.player_id,
        user_name: state.profile.user_name,
        unit: state.profile.unit,
        steps,
        steps_delta: Math.min(500, Math.max(0, steps - state.lastSentSteps)),
        event_time_ms: Math.round(clock.now()), // server-synced, so phones line up in the history
      },
    });
    state.lastSentSteps = steps;
    if (final) state.finalSent = r.round_id;
  } catch (err) {
    // The next tick sends the latest total again; the server keeps the highest count.
    if (err.status === 409) {
      if (final) state.finalSent = r.round_id;
    } else {
      state.errorText = errorText(err);
    }
  } finally {
    state.sending = false;
  }
}

// --- screen --------------------------------------------------------------------

function phase() {
  const r = state.round;
  if (!r) return "none";
  if (r.round_id !== state.joinedRound || !r.started_at_ms) return "open";
  const now = clock.now();
  if (now < r.started_at_ms) return "countdown";
  if (now < r.ends_at_ms) return "running";
  return "finished";
}

function me() {
  return state.players.find((p) => p.player_id === state.profile.player_id) || null;
}

function renderPhoneBoard() {
  const rows = playerRows(state.players, { key: state.profile.player_id, steps: myCount() });
  const mine = rows.find((r) => r.key === state.profile.player_id);
  let shown = rows.slice(0, 8);
  if (mine && mine.rank > 6) {
    const i = rows.indexOf(mine);
    shown = [...rows.slice(0, 5), { gap: true }, ...rows.slice(i - 1, i + 2)];
  }
  renderBoard($("board"), shown, { meKey: state.profile.player_id, emptyText: "Nog niemand doet mee." });
}

// The round by the server's clock, joined or not (the pill at the top).
function roundPhase(r) {
  if (!r) return "none";
  if (!r.started_at_ms) return "open";
  const now = clock.now();
  if (now < r.started_at_ms) return "countdown";
  return now < r.ends_at_ms ? "running" : "finished";
}

function render() {
  const r = state.round;
  const dot = $("stateDot");
  dot.className = "dot";
  $("roundLabel").textContent = r ? `Ronde ${r.round_id}` : "Geen ronde";
  const rp = roundPhase(r);
  if (rp === "running") dot.classList.add("live");
  else if (rp === "open" || rp === "countdown") dot.classList.add("wait");

  const screen = state.active ? phase() : null;
  const sensorDead = state.active && !TEST_MODE && state.sensorSamples === 0 && Date.now() - state.sensorStartedAt > 3000;
  // The screen-off notice is a warning, and only while it still matters (during the round).
  const notice = screen === "running" && state.noticeUntil > Date.now() ? state.notice : "";
  const alertText = sensorDead ? "Deze telefoon voelt geen beweging. Roep de organisator." : state.errorText || notice;
  $("netError").textContent = alertText;
  $("netError").classList.toggle("warn", Boolean(alertText) && alertText === notice);
  show("netError", Boolean(alertText));
  if (!state.active) return;

  if (document.body.dataset.state !== screen) {
    setScreen(screen);
    renderMe();
    if (screen === "finished" || screen === "open") renderPhoneBoard();
  }

  const now = clock.now();
  const wrap = $("ringWrap");
  wrap.classList.remove("countdown", "go", "final", "sensor-ok");
  const steps = myCount();
  const sensorOk = TEST_MODE || state.shakes >= 3;
  let label = "Stappen", big = fmt(steps), sub = "", ringState = "", msg = "", fraction = 0;
  let seconds = r ? r.duration_s : null;

  if (screen === "none" || screen === "open") {
    big = "0";
    ringState = screen === "none" ? "Wacht op een ronde" : "Wacht op de start";
    if (sensorOk) {
      wrap.classList.add("sensor-ok");
      msg = screen === "none" ? "Hij werkt! De organisator start zo een ronde." : "Hij werkt! Wacht op het startsein.";
    } else {
      msg = "Schud je telefoon even: werkt hij?";
    }
  } else if (screen === "countdown") {
    wrap.classList.add("countdown");
    label = "Start over";
    big = String(Math.ceil((r.started_at_ms - now) / 1000));
    sub = "seconden";
    msg = "Klaar? Bij START ga je lopen!";
  } else if (screen === "running") {
    const left = Math.max(0, Math.ceil((r.ends_at_ms - now) / 1000));
    seconds = left;
    fraction = 1 - left / r.duration_s;
    if (state.vibratedFor !== r.round_id) {
      state.vibratedFor = r.round_id;
      navigator.vibrate?.(200); // Android; iOS ignores it
    }
    if (now - r.started_at_ms < GO_MS) {
      wrap.classList.add("go");
      label = "";
      big = "START!";
    } else {
      sub = `nog ${left} s`;
      if (left <= 10) wrap.classList.add("final");
    }
    msg = "Lopen! Til je knieën op.";
  } else if (screen === "finished") {
    const m = me();
    const final = Math.max(m ? m.steps : 0, steps);
    fraction = 1;
    label = { 1: "🏆", 2: "🥈", 3: "🥉" }[m?.rank] || "🏁";
    big = fmt(final);
    // Right after the end the last answer may still be from the running round (no result yet): still counting.
    const confirming = state.result !== "officieel" && state.result !== "voorlopig";
    const provisional = state.result === "voorlopig" ? " · voorlopig" : "";
    sub = "stappen";
    ringState = confirming ? "Uitslag wordt nageteld…" : m ? `Plek ${m.rank} van ${state.players.length}${provisional}` : "Klaar";
    msg = confirming ? "Nog even: de officiële uitslag komt eraan." : "Goed gedaan! Wacht op de volgende ronde.";
    renderBars($("bars"), state.buckets, Math.ceil((r.duration_s * 1000) / BUCKET_MS));
  }

  $("ringLabel").textContent = label;
  if (big !== state.lastBig) {
    $("ringBig").textContent = big;
    $("ringBig").classList.toggle("long", big.length >= 5 && big !== "START!"); // "1.234" no longer fits at full size
    if (screen === "countdown" || big === "START!") {
      $("ringBig").classList.remove("pop");
      void $("ringBig").offsetWidth; // restart the animation
      $("ringBig").classList.add("pop");
    }
    state.lastBig = big;
  }
  $("ringSub").textContent = sub;
  if ($("ringState").textContent !== ringState) $("ringState").textContent = ringState;
  if ($("msg").textContent !== msg) $("msg").textContent = msg;
  setRing($("ringFill"), fraction);

  const m = me();
  $("tTime").textContent = seconds == null ? "–" : String(seconds);
  // While running the ring shows the seconds; the tile shows the place ("5 van 5").
  if (screen === "running") $("tRank").textContent = m ? `${m.rank} van ${state.players.length}` : "–";
  else $("tRank").textContent = m && m.steps > 0 ? String(m.rank) : "–";
  $("tPlayers").textContent = String(state.players.length);
  show("screenNote", screen === "finished" && r && state.screenOffRound === r.round_id);
  const mine = screen === "finished" && r && state.mine?.round === r.round_id ? state.mine : null;
  show("mine", Boolean(mine));
  if (mine) {
    $("mine").classList.toggle("record", mine.soort === "record");
    if ($("mineKop").textContent !== mine.kop) $("mineKop").textContent = mine.kop;
    if ($("mineRegel").textContent !== mine.regel) $("mineRegel").textContent = mine.regel;
  }

  if (TEST_MODE) {
    $("sensorInfo").textContent = `Sensormetingen: ${state.sensorSamples}, schudden: ${state.shakes}.`;
  }
}

// --- loops ------------------------------------------------------------------------

setInterval(poll, POLL_MS);
setInterval(() => {
  const r = state.round;
  if (!state.active || !r || r.round_id !== state.joinedRound || !r.started_at_ms) return;
  const now = clock.now();
  if (now >= r.started_at_ms && now < r.ends_at_ms) sendSteps();
  else if (now >= r.ends_at_ms && now < r.ends_at_ms + GRACE_MS && state.finalSent !== r.round_id) sendSteps({ final: true });
}, SEND_MS);
setInterval(render, 250);

// --- test mode (desktop without a motion sensor) ----------------------------------

if (TEST_MODE) {
  const fakeStep = () => {
    if (isCounting()) {
      detector.steps += 1;
      onStep();
    }
  };
  $("testStep").addEventListener("click", fakeStep);
  $("testAuto").addEventListener("click", () => {
    if (state.autoWalk) {
      clearInterval(state.autoWalk);
      state.autoWalk = null;
    } else {
      state.autoWalk = setInterval(() => Math.random() < 0.85 && fakeStep(), 450);
    }
    $("testAuto").textContent = `Auto-lopen: ${state.autoWalk ? "aan" : "uit"}`;
  });
}

// --- start ------------------------------------------------------------------------

fillIcons();
show("permHint", IOS_PERMISSION && !TEST_MODE); // only Safari on iPhone asks
if (activeFlag() && state.profile.user_name) {
  if (!IOS_PERMISSION || TEST_MODE) {
    activate(); // Android: a reload needs no new tap
  } else {
    $("resumeName").textContent = state.profile.user_name;
    setScreen("resume");
    renderMe();
    poll();
  }
} else {
  showJoin();
  poll();
}
