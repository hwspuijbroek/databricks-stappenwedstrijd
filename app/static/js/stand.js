// The leaderboard screen (laptop or TV): rounds for the organizer, live standings for everyone.
//
// Screen states (data-state on <body>): none | open | countdown | running | finished.
// On a laptop or TV everything fits one screen: the left column (ring, controls, the platform card)
// has a fixed size, the leaderboard takes as many rows as fit and says how many more there are.
import { api, watchVersion, el, fillIcons, fmt, playerRows, renderBoard, ServerClock, setRing, unitRows } from "./common.js";

const $ = (id) => document.getElementById(id);
const clock = new ServerClock();
const GO_MS = 800;
const COUNTDOWN_S = 5;
const MAX_ROWS = 20;
const SETTLE_MS = 1500; // after the primary button changes, Enter/Space wait this long: no accidental start
const STOP_ASK_MS = 6000; // how long "Sessie stoppen?" waits for "Ja, stop"
const TICKER_ROWS = 5;
// Row heights of the leaderboard, as set in app.css (.stand #players li and .many li), and the "+ N anderen" line.
const ROW_BIG = 78;
const ROW_SMALL = 54;
const ROW_MORE = 44;

let data = { round: null, players: [], units: [] };
let busy = false;
let genieEnabled = false;
let lastOverlay = "";
let lastRoundId; // undefined until the first answer: a new round after that clears Genie
let actionKey = "";
let actionSince = 0;
let layoutKey = "";
let winnerKey = "";

function setError(message) {
  // Organizer messages: they stay until the organizer does something again.
  $("error").textContent = message || "";
  $("error").classList.toggle("hidden", !message);
}

function setPollError(message) {
  $("pollError").textContent = message || "";
  $("pollError").classList.toggle("hidden", !message);
}

function errorText(err) {
  if (err.kind === "offline") return "Geen verbinding met de app.";
  if (err.kind === "auth") return "Uitgelogd. Herlaad de pagina en log opnieuw in.";
  return err.message;
}

function phase() {
  const r = data.round;
  if (!r) return "none";
  if (!r.started_at_ms) return "open";
  const now = clock.now();
  if (now < r.started_at_ms) return "countdown";
  if (now < r.ends_at_ms) return "running";
  return "finished";
}

let polling = false;

async function poll() {
  if (polling) return; // an older answer must not overwrite a newer one
  polling = true;
  try {
    data = await api("/api/standings");
    clock.sync(data.server_now_ms);
    watchVersion(data.version, () => !busy && !genieBusy && !recapBusy && !["countdown", "running"].includes(phase()));
    setPollError("");
    if (genieEnabled && recapOn() && data.round && phase() === "finished" && data.stand?.result === "officieel") {
      askRecap(data.round.round_id);
    }
  } catch (err) {
    setPollError(errorText(err));
  } finally {
    polling = false;
  }
  const roundId = data.round ? data.round.round_id : null;
  if (lastRoundId !== undefined && roundId !== null && roundId !== lastRoundId) clearGenie();
  lastRoundId = roundId;
  render();
  renderBoards();
}

const nl1 = (x) => new Intl.NumberFormat("nl-NL", { maximumFractionDigits: 1 }).format(x);

async function platform() {
  // The platform under the game, for the demo: Lakebase (rounds, sign-ups), Zerobus (every update), the stand (gold).
  try {
    const h = await api("/api/health");
    const z = h.zerobus || {};
    const parts = [];
    const lake = h.lakebase.state === "ok";
    parts.push(`<span class="${lake ? "ok" : "down"}">● Lakebase</span> <span>rondes</span>`);
    if (z.state === "disabled") parts.push("<span>● Zerobus uit</span>");
    else parts.push(`<span class="${z.state === "ok" ? "ok" : "down"}">● Zerobus</span> <span>${z.state === "ok" ? "naar Delta" : z.state}</span>`);
    const st = h.stand?.state;
    if (st && st !== "disabled") parts.push(`<span class="${st === "ok" ? "ok" : "down"}">● Stand</span> <span>uit goud</span>`);
    for (const [label, url] of [["AI/BI-dashboard", h.links?.dashboard_url], ["Genie", h.links?.genie_url]]) {
      if (url && /^https:\/\//.test(url)) parts.push(`<a href="${encodeURI(url)}" target="_blank" rel="noopener">${label} ↗</a>`);
    }
    genieEnabled = h.genie?.state === "ok";
    renderSession(h.session || {});
    $("platform").innerHTML = parts.join("");
    $("platform").title = [h.lakebase.last_error, z.last_error].filter(Boolean).join("\n");
  } catch {
    $("platform").textContent = "";
  }
}

// --- the platform card and the ticker: rates, timings and the latest updates ------------

function ms(v) {
  if (v == null) return "–";
  return v >= 1000 ? `${nl1(v / 1000)} s` : `${new Intl.NumberFormat("nl-NL", { maximumFractionDigits: 0 }).format(v)} ms`;
}

async function live() {
  let d;
  try {
    d = await api("/api/live", { timeoutMs: 3000 });
  } catch {
    return;
  }
  $("lPhone").textContent = ms(d.phone_to_app_ms);
  $("lAcked").textContent = fmt(d.zerobus?.acked || 0);
  $("lLag").textContent = d.stand_lag_s == null ? "–" : `${nl1(d.stand_lag_s)} s`;
  $("lRate").textContent = nl1(d.updates_per_s);
  renderTicker(d.ticker.slice(0, TICKER_ROWS));
}

// Keyed rows: a row that stays is never re-inserted, so only the new rows animate (no flicker).
const tickerRows = new Map();

function tickerRow(t) {
  const bot = t.source === "simulator";
  const li = el(
    "li",
    { class: "new" },
    el("b", {}, t.name),
    bot ? el("span", { class: "tag" }, "bot") : null,
    el("span", { class: "d num" }, `+${t.delta} → ${fmt(t.steps)}`),
    !bot && t.ms != null ? el("span", { class: "ms num" }, `${t.ms} ms`) : null
  );
  li.addEventListener("animationend", () => li.classList.remove("new"), { once: true });
  return li;
}

function renderTicker(items) {
  const list = $("ticker");
  const keys = items.map((t) => `${t.at_ms}|${t.name}|${t.steps}|${t.delta}`);
  const nodes = items.map((t, i) => {
    let li = tickerRows.get(keys[i]);
    if (!li) {
      li = tickerRow(t);
      tickerRows.set(keys[i], li);
    }
    return li;
  });
  for (const key of [...tickerRows.keys()]) if (!keys.includes(key)) tickerRows.delete(key);
  for (const li of [...list.children]) if (!nodes.includes(li)) li.remove();
  nodes.forEach((li, i) => {
    if (list.children[i] !== li) list.insertBefore(li, list.children[i] || null);
  });
}

// --- session: the continuous pipeline runs only while people play -------------------

let session = {};
let stopAskUntil = 0;

function linkButton(text, onclick, cls = "") {
  return Object.assign(el("button", { type: "button", class: cls }, text), { onclick });
}

let sessionKey = "";

function renderSession(sess = session) {
  session = sess;
  const line = $("sessionLine");
  // Rebuild only when something changed: a button replaced under the pointer would miss the click.
  const key = JSON.stringify([sess.active, sess.idle_min, sess.last_stop_reason, Date.now() < stopAskUntil]);
  if (key === sessionKey) return;
  sessionKey = key;
  if (sess.active) {
    const parts = [el("span", { class: "on" }, "● Sessie loopt"), el("span", {}, `· stopt vanzelf na ${fmt(sess.idle_min)} min zonder ronde`)];
    if (Date.now() < stopAskUntil) {
      // Two steps: a click on "stoppen" only asks.
      parts.push(
        el("span", { class: "ask" }, "Sessie stoppen?"),
        linkButton("Ja, stop", stopSession, "yes"),
        linkButton("nee", () => {
          stopAskUntil = 0;
          renderSession();
        })
      );
    } else {
      parts.push(
        linkButton("stoppen", () => {
          stopAskUntil = Date.now() + STOP_ASK_MS;
          renderSession();
          setTimeout(() => renderSession(), STOP_ASK_MS + 50);
        })
      );
    }
    line.replaceChildren(...parts);
  } else {
    const why = sess.last_stop_reason ? ` (${sess.last_stop_reason})` : "";
    line.replaceChildren(el("span", {}, `Geen sessie${why}: "Nieuwe ronde" start de pipeline.`));
  }
}

// Starting or stopping a session talks to the Jobs API a few times: give it time.
const SESSION_TIMEOUT_MS = 20_000;

async function stopSession() {
  stopAskUntil = 0;
  setError("");
  try {
    renderSession(await organizerCall("/api/session/stop", undefined, SESSION_TIMEOUT_MS));
  } catch (err) {
    renderSession();
    setError(errorText(err));
  }
}

// --- organizer -------------------------------------------------------------------

// The organizer code (when the app has one) is asked once and kept in this browser.
const CODE_KEY = "stappen.organizer";
const WRONG_CODE = "Die code klopt niet. Probeer het opnieuw.";

function organizerCode() {
  try {
    return localStorage.getItem(CODE_KEY) || "";
  } catch {
    return "";
  }
}

// Only a wrong or missing code; not an app without a valid code of its own (that needs a deploy).
const isCodeError = (err) => err.status === 403 && err.message === "Organisatorcode nodig.";

async function organizerCall(path, body = undefined, timeoutMs = 4000) {
  const call = () => api(path, { method: "POST", body, timeoutMs, headers: { "X-Organizer-Code": organizerCode() } });
  try {
    return await call();
  } catch (err) {
    if (!isCodeError(err)) throw err;
  }
  // The field stays open until the code is right, or the organizer presses Escape.
  let label = organizerCode() ? WRONG_CODE : "Organisatorcode";
  try {
    for (;;) {
      const asked = await askCode(label);
      if (!asked) throw new Error("Zonder organisatorcode kun je geen ronde maken of starten.");
      rememberCode(asked);
      $("codeBtn").disabled = true;
      try {
        return await call();
      } catch (again) {
        if (!isCodeError(again)) throw again;
        rememberCode("");
        label = WRONG_CODE;
      } finally {
        $("codeBtn").disabled = false;
      }
    }
  } finally {
    $("codeForm").classList.add("hidden");
  }
}

// The code field on the page: resolves with the code, or "" when the organizer presses Escape.
function askCode(label) {
  const form = $("codeForm");
  const input = $("codeInput");
  $("codeLabel").textContent = label;
  $("codeLabel").classList.toggle("bad", label === WRONG_CODE);
  input.value = "";
  form.classList.remove("hidden");
  input.focus();
  return new Promise((resolve) => {
    const done = (value) => {
      form.removeEventListener("submit", onSubmit);
      input.removeEventListener("keydown", onKey);
      resolve(value);
    };
    const onSubmit = () => done(input.value.trim());
    const onKey = (ev) => {
      if (ev.key === "Escape") done("");
    };
    form.addEventListener("submit", onSubmit);
    input.addEventListener("keydown", onKey);
  });
}
$("codeForm").addEventListener("submit", (ev) => ev.preventDefault()); // also while the code is being checked
$("codeInput").addEventListener("keydown", (ev) => ev.stopPropagation()); // typing a space here is not "next step"

function rememberCode(code) {
  try {
    if (code) localStorage.setItem(CODE_KEY, code);
    else localStorage.removeItem(CODE_KEY);
  } catch {
    /* not essential */
  }
}

// What the primary button does now; when that changes, Enter and Space wait a moment.
function currentAction() {
  const screen = phase();
  if (screen === "none" || screen === "finished") return "new";
  if (screen === "open") return data.players.length > 0 ? "start" : "wait";
  return "busy";
}

function noteAction() {
  const action = currentAction();
  if (action !== actionKey) {
    actionKey = action;
    actionSince = Date.now();
  }
}

async function primary({ keyboard = false } = {}) {
  if (busy) return;
  noteAction();
  if (keyboard && Date.now() - actionSince < SETTLE_MS) return;
  const screen = phase();
  const r = data.round;
  busy = true;
  setError("");
  try {
    if (screen === "none" || screen === "finished") {
      // May start a session (the continuous pipeline) first.
      const round = await organizerCall("/api/rounds", { duration_s: Number($("duration").value) }, SESSION_TIMEOUT_MS);
      const bots = Number($("bots").value);
      if (bots > 0) await organizerCall(`/api/rounds/${round.round_id}/bots`, { count: bots });
    } else if (screen === "open" && data.players.length > 0) {
      // Start may turn the session on (a few Jobs API calls): give it time.
      await organizerCall(`/api/rounds/${r.round_id}/start`, { countdown_s: COUNTDOWN_S }, SESSION_TIMEOUT_MS);
    }
    await poll();
  } catch (err) {
    setError(errorText(err));
  } finally {
    busy = false;
  }
}

$("primary").addEventListener("click", (ev) => {
  $("primary").blur(); // a focused button would take the next Enter or Space as a second click
  primary({ keyboard: ev.detail === 0 });
});
try {
  $("bots").value = localStorage.getItem("stappen.bots") || "0";
} catch {
  /* not essential */
}
$("bots").addEventListener("change", async () => {
  // A round that is open (not started): the bots join it now. The dropdown is the total, bots never leave.
  if (phase() === "open" && data.round && !busy) {
    busy = true;
    setError("");
    try {
      await organizerCall(`/api/rounds/${data.round.round_id}/bots`, { count: Number($("bots").value) });
      await poll();
    } catch (err) {
      setError(errorText(err));
    } finally {
      busy = false;
    }
  }
  try {
    localStorage.setItem("stappen.bots", $("bots").value);
  } catch {
    /* not essential */
  }
});
document.addEventListener("keydown", (ev) => {
  if (ev.code === "Space" && !["SELECT", "INPUT", "BUTTON", "TEXTAREA", "SUMMARY"].includes(document.activeElement?.tagName)) {
    ev.preventDefault();
    primary({ keyboard: true });
  }
});

// --- screen ----------------------------------------------------------------------

const visible = (node) => !node.classList.contains("hidden") && getComputedStyle(node).display !== "none";

// Height left for the rows of the leaderboard (one-screen layout), or null in the page layout.
function boardSpace() {
  const col = $("mid");
  const card = $("boardCard");
  const list = $("players");
  if (getComputedStyle(col).display !== "flex" || !visible(card)) return null;
  const gap = parseFloat(getComputedStyle(col).rowGap) || 0;
  let others = 0;
  for (const node of col.children) {
    if (node === card || !visible(node)) continue;
    // Genie may be squeezed (it gives way): count its full height, and its answer's full height.
    let h = Math.max(node.offsetHeight, node.scrollHeight + 2);
    const answer = node === $("genieCard") ? $("genieAnswer") : null;
    if (answer && visible(answer)) h += answer.scrollHeight - answer.clientHeight;
    others += h + gap;
  }
  const chrome = card.offsetHeight - list.offsetHeight;
  // At least three rows: Genie gives way (its answer scrolls).
  return Math.max(col.clientHeight - others - chrome - 2, 3 * ROW_SMALL);
}

// Big rows when they fit, else small rows, else two columns (where there is room), else "+ N anderen".
function boardFit(n) {
  const space = boardSpace();
  if (space == null) return { many: n > 10, two: false, cap: Math.min(n, MAX_ROWS) };
  if (n * ROW_BIG <= space) return { many: false, two: false, cap: n };
  if (n * ROW_SMALL <= space) return { many: true, two: false, cap: Math.min(n, MAX_ROWS) };
  const cols = $("mid").clientWidth >= 560 ? 2 : 1;
  const perCol = Math.floor(space / ROW_SMALL);
  if (Math.min(n, MAX_ROWS) <= cols * perCol && n <= MAX_ROWS) return { many: true, two: cols === 2, cap: n };
  const fits = cols * Math.max(1, Math.floor((space - ROW_MORE) / ROW_SMALL));
  return { many: true, two: cols === 2, cap: Math.max(1, Math.min(MAX_ROWS, fits)) };
}

function renderBoards() {
  const rows = playerRows(data.players);
  const list = $("players");
  const fit = boardFit(rows.length);
  list.classList.toggle("many", fit.many);
  list.classList.toggle("two", fit.two);
  renderBoard(list, rows.slice(0, fit.cap), { more: Math.max(0, rows.length - fit.cap) });
  renderBoard($("units"), unitRows(data.units), { emptyText: "Nog geen units." });
  markWinnerRow();
}

function markWinnerRow() {
  const first = $("players").querySelector("li.r1");
  if (first) first.classList.toggle("done", !$("winner").classList.contains("hidden") && $("winner").dataset.kind === "done");
}

function setText(id, text) {
  if ($(id).textContent !== text) $(id).textContent = text;
}

function render() {
  const r = data.round;
  const screen = phase();
  const now = clock.now();
  if (document.body.dataset.state !== screen) document.body.dataset.state = screen;
  noteAction();

  const dot = $("stateDot");
  dot.className = "dot";
  if (screen === "running") dot.classList.add("live");
  if (screen === "open" || screen === "countdown") dot.classList.add("wait");
  setText("roundLabel", r ? `Ronde ${r.round_id}` : "Geen ronde");

  // What shows where. Before the start the QR code is the hero, with the leaderboard under it.
  const hasPlayers = data.players.length > 0;
  $("heroQr").classList.toggle("hidden", !(screen === "none" || screen === "open" || !hasPlayers));
  $("boardCard").classList.toggle("hidden", !hasPlayers);
  $("smallQr").classList.toggle("hidden", !(screen === "finished" && hasPlayers));
  // After a round Genie only appears with the result: while the last updates are counted, it could name another
  // winner than the badge a few seconds later.
  const settled = ["officieel", "voorlopig"].includes(data.stand?.result);
  $("genieCard").classList.toggle("hidden", !(genieEnabled && (screen === "none" || (screen === "finished" && settled))));

  const total = data.players.reduce((s, p) => s + p.steps, 0);
  const wrap = $("ringWrap");
  wrap.classList.remove("countdown", "final", "go");
  let label = "Samen", big = fmt(total), sub = "stappen", ringState = "", fraction = 0;

  if (screen === "open") {
    ringState = "wacht op start";
  } else if (screen === "countdown") {
    wrap.classList.add("countdown");
    label = "Start over";
    big = String(Math.ceil((r.started_at_ms - now) / 1000));
    sub = "seconden";
  } else if (screen === "running") {
    const left = Math.max(0, Math.ceil((r.ends_at_ms - now) / 1000));
    fraction = 1 - left / r.duration_s;
    label = "Nog";
    big = String(left);
    sub = "seconden";
    if (left <= 10) wrap.classList.add("final");
  } else if (screen === "finished") {
    fraction = 1;
    ringState = "ronde klaar";
  }
  setText("ringState", ringState);
  setText("ringLabel", label);
  setText("ringBig", big);
  $("ringBig").classList.toggle("long", big.length >= 5); // "1.234" no longer fits the ring at full size
  setText("ringSub", sub);
  const spoken = `${label} ${big} ${sub}`.trim();
  if (wrap.getAttribute("aria-label") !== spoken) wrap.setAttribute("aria-label", spoken);
  setRing($("ringFill"), fraction);
  setText("tTotal", fmt(total));
  setText("tPlayers", String(data.players.length));
  setText("tUnits", String(data.units.filter((u) => u.unit).length));

  // Full-screen countdown, then "START!".
  let overlay = "";
  if (screen === "countdown") overlay = String(Math.ceil((r.started_at_ms - now) / 1000));
  else if (screen === "running" && now - r.started_at_ms < GO_MS) overlay = "START!";
  const ov = $("overlay");
  ov.classList.toggle("hidden", !overlay);
  ov.classList.toggle("go", overlay === "START!");
  if (overlay && overlay !== lastOverlay) {
    ov.textContent = overlay;
    ov.classList.remove("pop");
    void ov.offsetWidth; // restart the animation
    ov.classList.add("pop");
  }
  lastOverlay = overlay;

  // One primary button that follows the round.
  const btn = $("primary");
  $("duration").disabled = !(screen === "none" || screen === "finished");
  $("bots").disabled = !(screen === "none" || screen === "finished" || screen === "open") || busy;
  if (screen === "none" || screen === "finished") {
    setText("primary", "Nieuwe ronde");
    btn.disabled = busy;
  } else if (screen === "open") {
    const n = data.players.length;
    setText("primary", n ? `Start (${n} ${n === 1 ? "loper" : "lopers"})` : "Start (wacht op lopers)");
    btn.disabled = busy || n === 0;
  } else {
    setText("primary", "Bezig…");
    btn.disabled = true;
  }

  // One delay label: how far the stand from the lakehouse trails the phones.
  const st = data.stand || {};
  let lagText = "", lagKind = "";
  if (st.error) {
    lagText = st.error;
    lagKind = "slow";
  } else if (screen === "running" && st.lag_s != null) {
    lagText = `Live uit het lakehouse · ${st.lag_s < 1 ? "minder dan 1" : Math.round(st.lag_s)} s vertraging`;
    lagKind = st.lag_s > 20 ? "slow" : "ok";
  } else if (screen === "running") {
    lagText = "Live uit het lakehouse · wacht op de eerste stand…";
    lagKind = "wait";
  }
  setText("lagText", lagText);
  $("lagLabel").classList.toggle("hidden", !lagText);
  $("lagLabel").dataset.kind = lagKind;

  renderWinner(screen, st.result);

  // When the layout changed between polls (a state, Genie, the winner), fit the leaderboard again now.
  const key = [screen, ...["heroQr", "boardCard", "genieCard", "genieAnswer", "winner"].map((id) => $(id).classList.contains("hidden"))].join();
  if (key !== layoutKey) {
    layoutKey = key;
    renderBoards();
  }
}

// The winner as the hero of the finish, with the status of the count as a badge.
function renderWinner(screen, result) {
  // Right after the end the last answer may still be from the running round (no result yet): that is "counting" too.
  const confirming = screen === "finished" && result !== "officieel" && result !== "voorlopig";
  const done = screen === "finished" && !confirming && data.players.length > 0 && data.players[0].steps > 0;
  $("winner").classList.toggle("hidden", !(done || confirming));
  $("boardTitle").classList.toggle("hidden", done || confirming);
  let kind = "", icon = "", line = [], detail = "", badge = "", badgeKind = "";
  if (confirming) {
    kind = "wait";
    icon = "🏁";
    line = ["De tijd is om!"];
    badge = "Uitslag wordt nageteld in het lakehouse…";
    badgeKind = "wait";
  } else if (done) {
    kind = "done";
    icon = "🏆";
    const best = data.players[0];
    const units = data.units.filter((u) => u.unit);
    const alone = data.players.length === 1;
    line = alone ? [best.user_name] : ["Winnaar: ", best.user_name];
    detail = `${alone ? "liep" : "met"} ${fmt(best.steps)} stappen`;
    if (units.length > 1) detail += ` · Beste unit: ${units[0].unit} (${fmt(units[0].steps)})`;
    badge = result === "voorlopig" ? "Voorlopige uitslag · het lakehouse telt nog na" : "✔ Officiële uitslag · nageteld in het lakehouse";
    badgeKind = result === "voorlopig" ? "warn" : "ok";
  }
  const key = [kind, icon, ...line, detail, badge].join("|");
  if (key === winnerKey) return;
  winnerKey = key;
  $("winner").dataset.kind = kind;
  $("winnerIcon").textContent = icon;
  const nameAt = line.length - 1; // the name is the big, golden part
  $("winnerLine").replaceChildren(...line.map((part, i) => (kind === "done" && i === nameAt ? el("b", {}, part) : part)));
  $("winnerDetail").textContent = detail;
  $("winnerDetail").classList.toggle("hidden", !detail);
  $("winnerBadge").textContent = badge;
  $("winnerBadge").className = `badge ${badgeKind}`;
  markWinnerRow();
}

// --- Genie: questions in plain language, answered from the Delta history ------------

// The same questions as the Genie space shows (resources/genie.yml), in plain language.
const GENIE_QUESTIONS = [
  "Wie won de laatste ronde?",
  "Welke unit liep vandaag het snelst?",
  "Wie liep sneller dan de vorige speeldag?",
  "Wie was gisteren de beste loper?",
];
const GENIE_STATUS = {
  SUBMITTED: "Genie leest de vraag…",
  FILTERING_CONTEXT: "Genie zoekt de juiste tabellen…",
  FETCHING_METADATA: "Genie zoekt de juiste tabellen…",
  ASKING_AI: "Genie schrijft de SQL…",
  PENDING_WAREHOUSE: "De SQL-warehouse start op…",
  EXECUTING_QUERY: "Genie voert de query uit…",
};
const GENIE_DONE = ["COMPLETED", "FAILED", "CANCELLED", "QUERY_RESULT_EXPIRED"];
let genieBusy = false;
let genieTurn = 0; // a new round makes an answer that is still on its way irrelevant

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

function clearGenie() {
  genieTurn += 1;
  $("genieAnswer").classList.add("hidden");
  $("genieText").textContent = "";
  $("genieLabel").textContent = "";
  $("genieTable").replaceChildren();
  $("genieSql").textContent = "";
  $("genieStatus").textContent = "";
  $("genieQ").value = "";
}

async function askGenie(question) {
  question = question.trim();
  if (genieBusy || question.length < 3) return;
  await followGenie(question, () => api("/api/genie", { method: "POST", body: { question } }));
}

// After the official result, once per round: the report of the round. The facts come from the governed function
// ronde_verslag, the sentences from ai_gen (Databricks SQL), each checked against its own fact; the app makes it
// once, whatever the number of screens. The label under the text says what the audience sees.
let recapRound = null;
let recapBusy = false;
function recapOn() {
  return $("recapOn").checked;
}
async function askRecap(roundId) {
  if (genieBusy || recapBusy || recapRound === roundId) return;
  recapBusy = true;
  const turn = ++genieTurn;
  if (document.activeElement !== $("genieQ")) $("genieQ").value = `Verslag van ronde ${roundId}`; // never over typing
  $("genieAnswer").classList.add("hidden");
  $("genieStatus").textContent = `AI schrijft het verslag van ronde ${roundId}…`;
  try {
    const rep = await api(`/api/rounds/${roundId}/verslag`, { timeoutMs: 80_000 }); // facts 30 s + ai_gen 45 s
    if (turn !== genieTurn) return;
    if (rep.status !== "klaar") {
      $("genieStatus").textContent = ""; // not official yet: the next poll asks again
      return;
    }
    recapRound = roundId;
    renderGenie({
      status: "COMPLETED",
      text: rep.tekst,
      label: rep.label,
      columns: ["feit", "wie", "unit", "waarde", "ter vergelijking"],
      rows: rep.feiten.map((f) => [f.feit, f.wie ?? "", f.unit ?? "", fmtNum(f.waarde), fmtNum(f.ter_vergelijking)]),
      sql: `-- De feiten uit de vaste functie ronde_verslag\n${rep.sql}`,
      sqlLabel: "Feiten en SQL achter het verslag",
    });
  } catch (err) {
    recapRound = roundId; // no second try this round: the question chips are still there
    if (turn === genieTurn) $("genieStatus").textContent = "Het verslag lukte even niet. Stel gerust zelf een vraag.";
  } finally {
    recapBusy = false;
    render();
  }
}

function fmtNum(v) {
  if (v == null) return "";
  return Number.isInteger(v) ? fmt(v) : String(v).replace(".", ",");
}

async function followGenie(label, start) {
  genieBusy = true;
  const turn = ++genieTurn;
  $("genieBtn").disabled = true;
  $("genieQ").value = label;
  $("genieAnswer").classList.add("hidden");
  $("genieStatus").textContent = GENIE_STATUS.SUBMITTED;
  try {
    const ids = await start();
    const deadline = Date.now() + 120_000;
    while (Date.now() < deadline) {
      await sleep(1500);
      if (turn !== genieTurn) return;
      const a = await api(`/api/genie/${encodeURIComponent(ids.conversation_id)}/${encodeURIComponent(ids.message_id)}`, { timeoutMs: 10_000 });
      if (turn !== genieTurn) return;
      if (GENIE_DONE.includes(a.status)) {
        renderGenie(a);
        return;
      }
      $("genieStatus").textContent = GENIE_STATUS[a.status] || "Genie denkt na…";
    }
    $("genieStatus").textContent = "Genie doet er te lang over. Probeer het zo nog eens.";
  } catch (err) {
    if (turn === genieTurn) $("genieStatus").textContent = errorText(err);
  } finally {
    genieBusy = false;
    $("genieBtn").disabled = false;
    render();
  }
}

function renderGenie(a) {
  if (a.status !== "COMPLETED" && !a.text) {
    $("genieStatus").textContent = `Genie kon dit niet beantwoorden${a.error ? `: ${a.error}` : "."}`;
    return;
  }
  $("genieStatus").textContent = "";
  $("genieText").textContent = a.text || a.description || "";
  $("genieLabel").textContent = a.label || ""; // only the round report has one
  const table = $("genieTable");
  table.replaceChildren();
  if (a.columns.length && a.rows.length) {
    table.append(el("thead", {}, el("tr", {}, ...a.columns.map((c) => el("th", {}, c)))));
    table.append(el("tbody", {}, ...a.rows.map((row) => el("tr", {}, ...row.map((v) => el("td", {}, v ?? ""))))));
  }
  $("genieSql").textContent = a.sql || "(geen SQL)";
  $("genieSqlLabel").textContent = a.sqlLabel || "De SQL van Genie";
  // A Genie answer is its table, so the table stays in view. The report already says its facts in the sentences:
  // there the table goes under the folded "Feiten en SQL", so nothing is cut off on a screen that cannot scroll.
  const report = Boolean(a.label);
  const details = $("genieDetails");
  if (report) details.insertBefore($("genieTableWrap"), $("genieSql"));
  else $("genieAnswer").insertBefore($("genieTableWrap"), details);
  details.open = !report;
  $("genieAnswer").classList.remove("hidden");
  $("genieTable").parentElement.scrollTop = 0;
}

for (const q of GENIE_QUESTIONS) {
  const chip = el("button", { class: "chip", type: "button" }, q);
  chip.addEventListener("click", () => askGenie(q));
  $("genieChips").append(chip);
}
$("genieForm").addEventListener("submit", (ev) => {
  ev.preventDefault();
  askGenie($("genieQ").value);
});

fillIcons();
poll();
platform();
setInterval(poll, 1000);
setInterval(render, 250);
setInterval(platform, 5000);
live();
setInterval(live, 1000);
window.addEventListener("resize", () => renderBoards());

try {
  $("recapOn").checked = localStorage.getItem("stappen.recap") !== "uit";
} catch {
  /* not essential */
}
$("recapOn").addEventListener("change", () => {
  try {
    localStorage.setItem("stappen.recap", $("recapOn").checked ? "aan" : "uit");
  } catch {
    /* not essential */
  }
});
