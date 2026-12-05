// Shared helpers for the phone page and the leaderboard.

export class ApiError extends Error {
  // kind: "offline" (no network), "auth" (session expired), "http" (the app said no)
  constructor(message, status, kind) {
    super(message);
    this.status = status;
    this.kind = kind;
  }
}

// JSON call to the app. The Databricks Apps proxy answers with a login page (HTML)
// when the session has expired.
export async function api(path, { method = "GET", body, keepalive = false, headers = {}, timeoutMs = 4000 } = {}) {
  let res;
  // A hanging request on mobile must not block the next update: give up after a few seconds.
  const abort = new AbortController();
  const timer = setTimeout(() => abort.abort(), timeoutMs);
  try {
    res = await fetch(path, {
      method,
      headers: { ...(body ? { "Content-Type": "application/json" } : {}), ...headers },
      body: body ? JSON.stringify(body) : undefined,
      credentials: "same-origin",
      cache: "no-store",
      keepalive,
      signal: abort.signal,
    });
  } catch {
    throw new ApiError("Even geen verbinding.", 0, "offline");
  } finally {
    clearTimeout(timer);
  }
  const type = res.headers.get("content-type") || "";
  if (!type.includes("application/json")) {
    throw new ApiError("Uitgelogd.", res.status, "auth");
  }
  const data = await res.json();
  if (!res.ok) {
    const detail = Array.isArray(data.detail) ? data.detail.map((d) => d.msg.replace(/^Value error, /, "")).join("; ") : data.detail;
    throw new ApiError(detail || `Fout ${res.status}`, res.status, "http");
  }
  return data;
}

// The server's clock decides when a round starts and ends.
export class ServerClock {
  constructor() {
    this.offset = 0;
  }
  sync(serverNowMs) {
    if (typeof serverNowMs === "number") this.offset = serverNowMs - Date.now();
  }
  now() {
    return Date.now() + this.offset;
  }
}

const AVATAR_COLORS = ["#8be3ff", "#ffc857", "#a3f7bf", "#ffa69e", "#c8b6ff", "#ffd6a5", "#9bf6ff", "#fdffb6"];

export function avatarColor(name) {
  let h = 0;
  for (const ch of name || "?") h = (h * 31 + ch.codePointAt(0)) >>> 0;
  return AVATAR_COLORS[h % AVATAR_COLORS.length];
}

export function initial(name) {
  const first = [...(name || "?").trim()][0] || "?";
  return first.toUpperCase();
}

export function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k === "class") node.className = v;
    else if (k === "style") node.setAttribute("style", v);
    else node.setAttribute(k, v);
  }
  for (const c of children) {
    if (c == null) continue;
    node.append(c instanceof Node ? c : document.createTextNode(String(c)));
  }
  return node;
}

export function fmt(n) {
  return new Intl.NumberFormat("nl-NL").format(n);
}

// The SVG ring: fraction 0..1.
export function setRing(circle, fraction) {
  const r = Number(circle.getAttribute("r"));
  const c = 2 * Math.PI * r;
  const f = Math.max(0, Math.min(1, fraction));
  circle.style.strokeDasharray = `${c}`;
  circle.style.strokeDashoffset = `${c * (1 - f)}`;
}

// Line icons (18 px, stroke = currentColor), drawn for this project.
const ICON_PATHS = {
  clock: '<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/>',
  bolt: '<path d="M13 3 5 14h6l-1 7 8-11h-6l1-7z"/>',
  trophy: '<path d="M8 21h8M12 17v4M7 4h10v4a5 5 0 0 1-10 0V4z"/><path d="M7 6H4v1a3 3 0 0 0 3 3M17 6h3v1a3 3 0 0 1-3 3"/>',
  users: '<circle cx="9" cy="8" r="3.5"/><path d="M2.5 20a6.5 6.5 0 0 1 13 0"/><path d="M16 4.5a3.5 3.5 0 0 1 0 7M18 14a6 6 0 0 1 3.5 6"/>',
  teams: '<rect x="3" y="4" width="7" height="7" rx="2"/><rect x="14" y="4" width="7" height="7" rx="2"/><rect x="3" y="14" width="7" height="7" rx="2"/><rect x="14" y="14" width="7" height="7" rx="2"/>',
  steps: '<ellipse cx="8" cy="8" rx="3" ry="4.5"/><ellipse cx="16" cy="15.5" rx="3" ry="4.5"/>',
  spark: '<path d="M12 3l1.8 4.7 4.7 1.8-4.7 1.8L12 16l-1.8-4.7-4.7-1.8 4.7-1.8z"/><path d="M19 15l.8 2.2 2.2.8-2.2.8L19 21l-.8-2.2-2.2-.8 2.2-.8z"/>',
};

export function fillIcons(root = document) {
  for (const node of root.querySelectorAll("[data-icon]")) {
    node.innerHTML = `<svg viewBox="0 0 24 24" width="18" height="18" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">${ICON_PATHS[node.dataset.icon] || ""}</svg>`;
  }
}

// A friends-style leaderboard that keeps its rows: bars grow and rows slide to their
// new place (FLIP), so overtaking is visible. rows: [{key, rank, name, sub, steps}]
export function renderBoard(listEl, rows, { meKey = null, emptyText = "Nog niemand doet mee.", more = 0 } = {}) {
  const known = listEl._rows || (listEl._rows = new Map());
  const before = new Map();
  for (const [key, li] of known) before.set(key, li.getBoundingClientRect().top);

  if (!rows.length) {
    known.clear();
    listEl.replaceChildren(el("li", { class: "empty" }, emptyText));
    return;
  }

  const max = Math.max(1, ...rows.filter((r) => !r.gap).map((r) => r.steps));
  const nodes = [];
  const seen = new Set();
  // The "···" and "+ N anderen" lines are kept too: a new one each time would re-insert every row.
  const extra = listEl._extra || (listEl._extra = {
    gap: el("li", { class: "gap", "aria-hidden": "true" }, "···"),
    more: el("li", { class: "more" }),
  });
  for (const row of rows) {
    if (row.gap) {
      nodes.push(extra.gap);
      continue;
    }
    seen.add(row.key);
    let li = known.get(row.key);
    if (!li) {
      li = el(
        "li",
        {},
        el("div", { class: "rank" }),
        el("div", { class: "avatar" }),
        el("div", { class: "who" }, el("div", { class: "n" }), el("div", { class: "u" }), el("div", { class: "bar" }, el("span"))),
        el("div", { class: "steps num" }, el("b"), el("small", {}, "stappen"))
      );
      li.dataset.key = row.key;
      known.set(row.key, li);
    }
    // Change only the classes that changed: removing and re-adding a class (e.g. "done" on the
    // leaderboard) would restart its animation.
    const prevRank = Number(li.dataset.rank || 0);
    li.dataset.rank = row.rank;
    const rankClass = `r${row.rank}`;
    for (const c of [...li.classList]) if (/^r\d+$/.test(c) && c !== rankClass) li.classList.remove(c);
    li.classList.add(rankClass);
    li.classList.toggle("nil", !(row.steps > 0)); // medal colours only for a place earned with steps
    li.classList.toggle("me", row.key === meKey);
    if (prevRank && row.rank < prevRank) {
      li.classList.add("up");
      setTimeout(() => li.classList.remove("up"), 1000);
    }
    const [rank, avatar, who, steps] = li.children;
    rank.textContent = row.rank;
    avatar.textContent = initial(row.name);
    avatar.style.background = avatarColor(row.name);
    who.children[0].textContent = row.name;
    who.children[1].textContent = row.sub || "—";
    who.children[2].firstChild.style.width = `${(100 * row.steps) / max}%`;
    steps.firstChild.textContent = fmt(row.steps);
    nodes.push(li);
  }
  for (const key of [...known.keys()]) if (!seen.has(key)) known.delete(key);
  if (more > 0) {
    const text = `+ ${more} ${more === 1 ? "ander" : "anderen"}`;
    if (extra.more.textContent !== text) extra.more.textContent = text;
    nodes.push(extra.more);
  }
  // Re-inserting a row restarts its animations: only touch the DOM when the order changed.
  const same = listEl.children.length === nodes.length && nodes.every((n, i) => listEl.children[i] === n);
  if (!same) listEl.replaceChildren(...nodes);

  // FLIP: start each row where it was, then let it slide to its new place.
  for (const li of nodes) {
    const key = li.dataset.key;
    if (key === undefined || !before.has(key)) continue;
    const dy = before.get(key) - li.getBoundingClientRect().top;
    if (Math.abs(dy) < 1) continue;
    li.style.transition = "none";
    li.style.transform = `translateY(${dy}px)`;
    requestAnimationFrame(() => {
      li.style.transition = "";
      li.style.transform = "";
    });
  }
}

export function playerRows(players, overrideMe = null) {
  return players.map((p) => ({
    key: p.player_id,
    rank: p.rank,
    name: p.user_name,
    sub: p.unit,
    steps: overrideMe && p.player_id === overrideMe.key ? Math.max(p.steps, overrideMe.steps) : p.steps,
  }));
}

export function unitRows(units) {
  return units
    .filter((u) => u.unit)
    .map((u, i) => ({
      key: `unit:${u.unit}`,
      rank: i + 1,
      name: u.unit,
      sub: `${u.participants} ${u.participants === 1 ? "loper" : "lopers"}`,
      steps: u.steps,
    }));
}

// Bars per 5 seconds on a fixed axis (the whole round); the bucket still filling is dimmed.
export function renderBars(svg, buckets, total, current = -1) {
  const w = 300, h = 90, pad = 4;
  const n = Math.max(1, total);
  const slot = (w - 2 * pad) / n;
  const bw = Math.max(2, slot * 0.66);
  const max = Math.max(1, ...buckets);
  const parts = [];
  for (let i = 0; i < n; i++) {
    const v = buckets[i] || 0;
    const x = pad + i * slot + (slot - bw) / 2;
    if (v === 0) {
      parts.push(`<rect x="${x.toFixed(1)}" y="${h - pad - 2}" width="${bw.toFixed(1)}" height="2" rx="1" class="nil"/>`);
    } else {
      const bh = Math.max(3, ((h - 2 * pad) * v) / max);
      parts.push(`<rect x="${x.toFixed(1)}" y="${(h - pad - bh).toFixed(1)}" width="${bw.toFixed(1)}" height="${bh.toFixed(1)}" rx="3" class="${i === current ? "live" : ""}"/>`);
    }
  }
  svg.setAttribute("viewBox", `0 0 ${w} ${h}`);
  svg.innerHTML = parts.join("");
}


// After a deploy, open pages still run the old scripts. The app sends a version with every answer: when it
// changes and the page may reload (no round or recording running), reload, so every phone runs the same code.
let seenVersion = null;
export function watchVersion(version, canReload) {
  if (!version) return;
  if (seenVersion == null) seenVersion = version;
  else if (version !== seenVersion && canReload()) location.reload();
}
