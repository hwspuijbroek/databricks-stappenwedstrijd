"""Virtual walkers for the stappenwedstrijd: rehearsal, load and dashboard data.

They use the real API of the deployed app, signed in with your Databricks CLI profile
(OAuth, the same login as the browser). Every update they send carries
source = 'simulator', so the dashboard and Genie can always tell them from real phones.

    uv run tools/simulate.py --lopers 12            # join the open round, wait for Start on /stand
    uv run tools/simulate.py --lopers 12 --start    # create a round and start it as well
    uv run tools/simulate.py --rondes 3 --start     # three rounds in a row (dashboard data)
    uv run tools/simulate.py --url http://localhost:8765 --lokaal   # local test server, no login
"""

from __future__ import annotations

import argparse
import os
import random
import sys
import time
import uuid
from concurrent.futures import ThreadPoolExecutor

import httpx

NAMES = [
    "Noor",
    "Daan",
    "Sem",
    "Julia",
    "Liam",
    "Mila",
    "Finn",
    "Tess",
    "Lucas",
    "Zoë",
    "Levi",
    "Saar",
    "Milan",
    "Evi",
    "Bram",
    "Lotte",
    "Jesse",
    "Fenna",
    "Thijs",
    "Roos",
]
UNITS = ["Blauw", "Rood", "Groen", "Oranje"]


class App:
    def __init__(self, base_url: str, auth, organizer_code: str = "") -> None:
        self.base_url = base_url.rstrip("/")
        self._auth = auth  # callable -> headers, or None
        self._code = organizer_code
        self._client = httpx.Client(timeout=10, follow_redirects=False)
        self.offset_ms = 0

    def _headers(self) -> dict:
        headers = dict(self._auth()) if self._auth else {}
        if self._code:
            headers["X-Organizer-Code"] = self._code
        return headers

    def call(self, method: str, path: str, body: dict | None = None) -> dict:
        r = self._client.request(method, self.base_url + path, json=body, headers=self._headers())
        if "application/json" not in r.headers.get("content-type", ""):
            raise SystemExit(
                f"Geen JSON van de app ({r.status_code}): log in met de Databricks CLI, of controleer de URL."
            )
        data = r.json()
        if r.status_code >= 400:
            raise RuntimeError(f"{method} {path}: {r.status_code} {data.get('detail')}")
        return data

    def standings(self) -> dict:
        data = self.call("GET", "/api/standings")
        self.offset_ms = data["server_now_ms"] - int(time.time() * 1000)
        return data

    def now_ms(self) -> int:
        return int(time.time() * 1000) + self.offset_ms


def databricks_app(profile: str, app_name: str, organizer_code: str) -> App:
    from databricks.sdk import WorkspaceClient

    w = WorkspaceClient(profile=profile)
    url = w.apps.get(app_name).url
    if not url:
        raise SystemExit(f"App {app_name} heeft (nog) geen URL; is hij gestart?")
    return App(url, w.config.authenticate, organizer_code)


class Walker:
    def __init__(self, app: App, round_id: int, name: str, unit: str, rng: random.Random) -> None:
        self.app = app
        self.round_id = round_id
        self.player_id = str(uuid.uuid4())
        self.name = name
        self.unit = unit
        self.rng = rng
        self.cadence = rng.uniform(1.4, 3.0)  # steps per second, walking in place
        self.steps = 0
        self.sent = 0

    def join(self) -> None:
        self.app.call(
            "POST",
            "/api/join",
            {
                "round_id": self.round_id,
                "player_id": self.player_id,
                "user_name": self.name,
                "unit": self.unit,
                "consent": True,
            },
        )

    def send(self) -> None:
        delta = self.steps - self.sent
        self.app.call(
            "POST",
            "/api/stream",
            {
                "event_id": str(uuid.uuid4()),
                "round_id": self.round_id,
                "player_id": self.player_id,
                "user_name": self.name,
                "unit": self.unit,
                "steps": self.steps,
                "steps_delta": min(500, max(0, delta)),
                "event_time_ms": int(time.time() * 1000),
                "source": "simulator",
            },
        )
        self.sent = self.steps

    def run(self, start_ms: int, end_ms: int) -> int:
        while self.app.now_ms() < start_ms:
            time.sleep(0.05)
        time.sleep(self.rng.uniform(0, 0.9))  # phones do not send in lockstep
        while (now := self.app.now_ms()) < end_ms:
            left_s = (end_ms - now) / 1000
            pace = self.cadence * (1.25 if left_s < 10 else 1.0)  # a sprint at the end
            if self.rng.random() < 0.04:
                pace = 0  # a short stop
            self.steps += max(0, round(self.rng.gauss(pace, 0.4)))
            try:
                self.send()
            except Exception as exc:  # noqa: BLE001 - keep walking, the next update carries the total
                print(f"  {self.name}: {exc}", file=sys.stderr)
            time.sleep(1.0)
        try:
            self.send()  # the final count, inside the server's grace period
        except Exception as exc:  # noqa: BLE001
            print(f"  {self.name}: {exc}", file=sys.stderr)
        return self.steps


def wait_for_round(app: App, *, start: bool, duration: int) -> dict:
    data = app.standings()
    r = data["round"]
    if start and (r is None or r["state"] == "finished"):
        r = app.call("POST", "/api/rounds", {"duration_s": duration})
        print(f"Ronde {r['round_id']} aangemaakt ({duration} s)")
    while r is None or r["state"] == "finished":
        print("Wacht op een nieuwe ronde (maak er een op /stand)...")
        time.sleep(2)
        r = app.standings()["round"]
    return r


def play_round(app: App, args, rng: random.Random) -> None:
    r = wait_for_round(app, start=args.start, duration=args.duur)
    names = rng.sample(NAMES, k=min(args.lopers, len(NAMES)))
    # "-bot" in the name: everyone on the leaderboard can see who is virtual.
    walkers = [
        Walker(app, r["round_id"], f"{n}-bot", UNITS[i % len(UNITS)], random.Random(rng.random()))
        for i, n in enumerate(names)
    ]
    for w in walkers:
        w.join()
    print(f"{len(walkers)} virtuele lopers doen mee met ronde {r['round_id']}")

    if args.start and r["state"] == "open":
        app.call("POST", f"/api/rounds/{r['round_id']}/start", {"countdown_s": 5})
    while (r := app.standings()["round"])["started_at_ms"] is None:
        time.sleep(1)  # waiting for Start on /stand
    print(f"Start! Ronde loopt tot {time.strftime('%H:%M:%S', time.localtime(r['ends_at_ms'] / 1000))}")

    with ThreadPoolExecutor(max_workers=len(walkers)) as pool:
        totals = list(pool.map(lambda w: w.run(r["started_at_ms"], r["ends_at_ms"]), walkers))
    best = max(zip(totals, (w.name for w in walkers), strict=False))
    print(f"Klaar: {sum(totals)} stappen samen, beste: {best[1]} met {best[0]}")


def main() -> None:
    p = argparse.ArgumentParser(description="Virtuele lopers voor de stappenwedstrijd")
    p.add_argument("--lopers", type=int, default=8, help="aantal virtuele lopers (max 20)")
    p.add_argument("--start", action="store_true", help="zelf een ronde aanmaken en starten")
    p.add_argument("--rondes", type=int, default=1, help="aantal rondes na elkaar (met --start)")
    p.add_argument("--duur", type=int, default=60, help="duur van een nieuwe ronde in seconden")
    p.add_argument("--profile", default="free-edition", help="Databricks CLI-profiel")
    p.add_argument("--app", default="stappenwedstrijd", help="naam van de Databricks App")
    p.add_argument("--url", help="eigen URL in plaats van de Databricks App")
    p.add_argument("--lokaal", action="store_true", help="geen login (lokale testserver)")
    p.add_argument("--seed", type=int, default=None)
    p.add_argument(
        "--code",
        default=os.environ.get("STAPPEN_ORGANIZER_CODE", ""),
        help="organisatorcode (of STAPPEN_ORGANIZER_CODE)",
    )
    args = p.parse_args()

    app = App(args.url, None, args.code) if args.lokaal else databricks_app(args.profile, args.app, args.code)
    rng = random.Random(args.seed)
    for i in range(args.rondes if args.start else 1):
        if i:
            time.sleep(3)
        play_round(app, args, rng)


if __name__ == "__main__":
    main()
