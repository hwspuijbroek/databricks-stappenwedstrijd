// Recording page (/opname): a counted walk with the raw motion data, stored in the Unity Catalog volume.
import { api, watchVersion } from "./common.js";
import { CadenceCounter, requestMotionPermission, sampleFromEvent } from "./stepdetector.js";

const $ = (id) => document.getElementById(id);
const TEST_MODE = new URLSearchParams(location.search).has("test"); // a laptop without a sensor: events come from a script
const CODE_KEY = "stappen.organizer";
const MAX_SAMPLES = 40000; // the app takes at most this many (about 11 minutes at 60 Hz)

let rows = [];
let startedAt = 0;
let timer = null;
let counter = null;
let listening = false;
let recording = false;
let wakeLock = null;
let noDataShown = false;
let realSamples = 0; // samples with values (a browser without a sensor may send one empty event)
const NO_DATA_MS = 3000; // no motion samples after this long: the sensor is off or not allowed
const NO_DATA = "Geen bewegingsdata: staat 'Beweging en richting' aan?";

const r3 = (v) => (v == null || !Number.isFinite(v) ? null : Math.round(v * 1000) / 1000);

function storedCode() {
  try {
    return localStorage.getItem(CODE_KEY) || "";
  } catch {
    return "";
  }
}

function show(id, on) {
  $(id).classList.toggle("hidden", !on);
}

function message(text, isError = false) {
  $("msg").textContent = text || "";
  $("msg").classList.toggle("hidden", !text);
  $("msg").classList.toggle("ok", Boolean(text) && !isError);
}

function onMotion(event) {
  if (!recording) return;
  const t = event.timeStamp || performance.now();
  const g = event.accelerationIncludingGravity || {};
  const a = event.acceleration || {};
  const rr = event.rotationRate || {};
  if (g.x != null || a.x != null || rr.alpha != null) realSamples += 1;
  if (rows.length < MAX_SAMPLES) {
    rows.push([Math.round(t - startedAt), r3(g.x), r3(g.y), r3(g.z), r3(a.x), r3(a.y), r3(a.z), r3(rr.alpha), r3(rr.beta), r3(rr.gamma)]);
  }
  const s = sampleFromEvent(event, t);
  if (s) {
    counter.push(s);
  }
}

function tick() {
  $("secs").textContent = Math.floor((performance.now() - startedAt) / 1000);
  $("newCount").textContent = counter.steps;
  $("samples").textContent = `${rows.length} metingen${rows.length >= MAX_SAMPLES ? " (maximum bereikt)" : ""}`;
  const noData = recording && realSamples === 0 && performance.now() - startedAt > NO_DATA_MS;
  if (noData !== noDataShown) {
    noDataShown = noData;
    message(noData ? NO_DATA : "", noData);
  }
}

$("setup").addEventListener("submit", async (ev) => {
  ev.preventDefault();
  // First thing in the tap: iOS only asks for motion permission from a user gesture.
  const permission = TEST_MODE ? "granted" : await requestMotionPermission();
  if (permission === "unsupported") {
    message("Deze browser geeft geen bewegingsdata. Gebruik Safari op iPhone of Chrome op Android.", true);
    return;
  }
  if (permission !== "granted") {
    message("Zonder 'Beweging en richting' kan er niets opgenomen worden. Sta het toe en probeer opnieuw.", true);
    return;
  }
  const code = $("code").value.trim();
  if (code) {
    try {
      localStorage.setItem(CODE_KEY, code);
    } catch {
      /* not essential */
    }
  }
  rows = [];
  counter = new CadenceCounter(); // the counter of the game (v3)
  startedAt = performance.now();
  recording = true;
  if (!listening) {
    window.addEventListener("devicemotion", onMotion);
    listening = true;
  }
  try {
    if ("wakeLock" in navigator) wakeLock = await navigator.wakeLock.request("screen");
  } catch {
    /* the screen may dim */
  }
  message("");
  noDataShown = false;
  realSamples = 0;
  show("setup", false);
  show("live", true);
  timer = setInterval(tick, 250);
});

$("stopBtn").addEventListener("click", () => {
  recording = false;
  clearInterval(timer);
  tick();
  try {
    wakeLock?.release();
  } catch {
    /* fine */
  }
  $("truth").value = $("counted").value;
  show("live", false);
  show("save", true);
  if (realSamples === 0) message("Geen bewegingsdata ontvangen. Staat 'Beweging en richting' aan?", true);
});

$("againBtn").addEventListener("click", () => {
  rows = [];
  show("save", false);
  show("setup", true);
  message("");
});

$("saveForm").addEventListener("submit", async (ev) => {
  ev.preventDefault();
  $("saveBtn").disabled = true;
  const code2 = $("code2").value.trim();
  if (code2) {
    try {
      localStorage.setItem(CODE_KEY, code2);
    } catch {
      /* not essential */
    }
  }
  try {
    const body = {
      label: $("label").value,
      counted_steps: Number($("truth").value) || 0,
      new_count: counter.steps,
      device: navigator.userAgent.slice(0, 300),
      note: $("note").value.trim(),
      samples: rows,
    };
    const res = await api("/api/opnames", {
      method: "POST",
      body,
      timeoutMs: 30000,
      headers: { "X-Organizer-Code": storedCode() },
    });
    message(`Bewaard (${res.samples} metingen): teller ${body.new_count}, echt ${body.counted_steps}.`);
    show("save", false);
    show("setup", true);
  } catch (err) {
    if (err.status === 403) {
      show("code2Wrap", true); // the recording stays: fill in the code and press Bewaar again
      message("De organisatorcode ontbreekt of klopt niet. Vul hem in en druk nog een keer op Bewaar.", true);
    } else {
      message(err.message || "Bewaren mislukte.", true);
    }
  } finally {
    $("saveBtn").disabled = false;
  }
});

// The code field only when this phone has no code yet.
show("codeWrap", !storedCode());

// After a deploy: reload when nothing is being recorded or waiting to be saved.
setInterval(async () => {
  if (recording || rows.length) return;
  try {
    const h = await api("/api/health", { timeoutMs: 5000 });
    watchVersion(h.version, () => !recording && rows.length === 0);
  } catch {
    /* next time */
  }
}, 30000);
api("/api/health", { timeoutMs: 5000 }).then((h) => watchVersion(h.version, () => false)).catch(() => {});
