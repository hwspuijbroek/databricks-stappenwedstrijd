// Replay recorded walks (from /opname) through the step counter, and tune its settings on them.
//
//   node tools/opnames.mjs tests/opnames                 # each recording: truth, live counts, replayed count
//   node tools/opnames.mjs tests/opnames --sweep         # try settings, show the best five
//   node tools/opnames.mjs tests/opnames --set cutoffHz=2.5,minSwing=0.4
//
// Recordings come from the Unity Catalog volume:  tools/opnames-ophalen.sh
import { readdirSync, readFileSync, statSync } from "node:fs";
import { join } from "node:path";
import { CADENCE_DEFAULTS, CadenceCounter } from "../app/static/js/stepdetector.js";

export function loadRecordings(path) {
  const files = statSync(path).isDirectory()
    ? readdirSync(path).filter((f) => f.endsWith(".json")).sort().map((f) => join(path, f))
    : [path];
  return files.map((file) => ({ file, ...JSON.parse(readFileSync(file, "utf8")) }));
}

// Count the steps in one recording with the given settings (the counter of the game: CadenceCounter).
export function replay(rec, options = {}, Counter = CadenceCounter) {
  const c = new Counter(options);
  for (const row of rec.samples) {
    const [t, gx, gy, gz, ax, ay, az] = row;
    if (gx != null && gy != null && gz != null) c.push({ t, ax: gx, ay: gy, az: gz });
    else if (ax != null && ay != null && az != null) c.push({ t, ax, ay, az, linear: true });
  }
  return c.steps;
}

// Error of one recording: walking = relative error; shaking = steps counted where there were none.
export function score(rec, count) {
  if (rec.label === "schudden" || rec.counted_steps === 0) return count / 20; // 20 false steps = as bad as 100%
  return Math.abs(count - rec.counted_steps) / rec.counted_steps;
}

function parseSet(text) {
  return Object.fromEntries((text || "").split(",").filter(Boolean).map((kv) => {
    const [k, v] = kv.split("=");
    return [k, Number(v)];
  }));
}

function report(recs, options) {
  let total = 0;
  for (const r of recs) {
    const n = replay(r, options);
    const err = score(r, n);
    total += err;
    const secs = r.samples.length ? (r.samples.at(-1)[0] / 1000).toFixed(0) : 0;
    console.log(
      `${r.file.split("/").at(-1).padEnd(36)} ${r.label.padEnd(9)} echt ${String(r.counted_steps).padStart(4)}` +
      `  live ${String(r.new_count).padStart(4)}` +
      `  afgespeeld ${String(n).padStart(4)}  fout ${(err * 100).toFixed(1)}%  (${secs} s)`,
    );
  }
  console.log(`gemiddelde fout ${((total / recs.length) * 100).toFixed(1)}%  instellingen ${JSON.stringify({ ...CADENCE_DEFAULTS, ...options })}`);
}

function sweep(recs) {
  const grid = {
    cutoffHz: [2, 2.5, 3, 3.5, 4],
    minSwing: [0.3, 0.45, 0.6, 0.8],
    hysteresis: [0.05, 0.1, 0.15, 0.25],
    strideHalfR: [0.1, 0.2, 0.3, 0.4],
    historyMs: [3000, 4000, 6000],
  };
  const keys = Object.keys(grid);
  const results = [];
  const walk = (i, opts) => {
    if (i === keys.length) {
      const errs = recs.map((r) => score(r, replay(r, opts)));
      results.push({ mean: errs.reduce((a, b) => a + b, 0) / errs.length, worst: Math.max(...errs), opts: { ...opts } });
      return;
    }
    for (const v of grid[keys[i]]) walk(i + 1, { ...opts, [keys[i]]: v });
  };
  walk(0, {});
  // Best on the worst recording, then on average: a setting must work for every way of carrying the phone.
  results.sort((a, b) => a.worst - b.worst || a.mean - b.mean);
  for (const r of results.slice(0, 5)) {
    console.log(`gemiddeld ${(r.mean * 100).toFixed(1)}%  slechtste ${(r.worst * 100).toFixed(1)}%  ${JSON.stringify(r.opts)}`);
  }
  console.log(`(${results.length} combinaties geprobeerd)`);
}

if (import.meta.url === `file://${process.argv[1]}`) {
  const [path = "tests/opnames", ...rest] = process.argv.slice(2);
  const recs = loadRecordings(path);
  if (!recs.length) {
    console.log(`Geen opnames in ${path}.`);
    process.exit(0);
  }
  if (rest.includes("--sweep")) sweep(recs);
  else report(recs, parseSet(rest[rest.indexOf("--set") + 1] && rest.includes("--set") ? rest[rest.indexOf("--set") + 1] : ""));
}
