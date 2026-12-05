"""Bots in the game: virtual walkers that the app itself runs during a round.

The organizer adds them to an open round from the leaderboard. During the round the
app gives every bot a step update each second, through exactly the same path as a
phone: the gateway, Zerobus and the pipeline, with
source = 'simulator' and a name ending in "-bot", so they are never mistaken for
real walkers.
"""

from __future__ import annotations

import logging
import random
import threading
import uuid
from dataclasses import dataclass, field
from typing import Callable

from models import JoinIn, Round, StepEventIn, utcnow

BOT_NAMESPACE = uuid.UUID("5b0f1c7e-3d2a-4c1e-9f61-7a2d0e5c8b40")  # fixed: the same bot name gives the same id

log = logging.getLogger("stappen.bots")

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
MAX_BOTS = 12


@dataclass
class Bot:
    player_id: str
    name: str
    unit: str
    cadence: float  # steps per second
    rng: random.Random
    steps: int = 0
    sent: int = 0

    def step(self, left_s: float) -> None:
        pace = self.cadence * (1.25 if left_s < 10 else 1.0)  # a sprint at the end
        if self.rng.random() < 0.04:
            pace = 0  # a short stop
        self.steps += max(0, round(self.rng.gauss(pace, 0.4)))


@dataclass
class _RoundBots:
    round_id: int
    bots: list[Bot] = field(default_factory=list)
    final_sent: bool = False


class BotRunner:
    """Keeps the bots per round and moves them once a second while their round runs.

    get_store() returns the store (or None while it is not ready); join(round, join_in) and
    submit(round, event) go through the gateway exactly like a phone's /api/join and /api/stream.
    """

    def __init__(
        self,
        get_store: Callable,
        submit: Callable[[Round, StepEventIn], None],
        join: Callable[[Round, JoinIn], None],
        seed: int | None = None,
    ) -> None:
        self._get_store = get_store
        self._submit = submit
        self._join = join
        self._rng = random.Random(seed)
        self._lock = threading.Lock()
        self._rounds: dict[int, _RoundBots] = {}
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="bots", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def close(self) -> None:
        self._stop.set()

    def count(self, round_id: int) -> int:
        with self._lock:
            rb = self._rounds.get(round_id)
            return len(rb.bots) if rb else 0

    def add(self, r: Round, count: int) -> int:
        """Up to `count` bots join round r (in total at most MAX_BOTS). Returns how many are in."""
        with self._lock:
            rb = self._rounds.setdefault(r.round_id, _RoundBots(r.round_id))
            taken = {b.name for b in rb.bots}
            free = [n for n in NAMES if f"{n}-bot" not in taken]
            self._rng.shuffle(free)
            for name in free[: max(0, min(count, MAX_BOTS) - len(rb.bots))]:
                bot = Bot(
                    # Stable per name: a bot is one runner across rounds (Lopers in the metric view counts it once).
                    player_id=str(uuid.uuid5(BOT_NAMESPACE, name)),
                    name=f"{name}-bot",
                    unit=UNITS[len(rb.bots) % len(UNITS)],
                    cadence=self._rng.uniform(1.4, 3.0),
                    rng=random.Random(self._rng.random()),
                )
                self._join(
                    r,
                    JoinIn(
                        round_id=r.round_id,
                        player_id=bot.player_id,
                        user_name=bot.name,
                        unit=bot.unit,
                        consent=True,
                        source="simulator",
                    ),
                )
                rb.bots.append(bot)
            # Forget older rounds.
            for rid in [rid for rid in self._rounds if rid < r.round_id]:
                del self._rounds[rid]
            return len(rb.bots)

    def tick(self) -> None:
        """One second of walking for the bots of the latest round (also used by the tests)."""
        store = self._get_store()
        if store is None:
            return
        with self._lock:
            if not self._rounds:
                return
            rb = self._rounds[max(self._rounds)]
        r = store.get_round(rb.round_id)
        if r is None or r.started_at is None:
            return
        now = utcnow()
        state = r.state(now)
        if state == "running":
            left_s = (r.ends_at - now).total_seconds()  # type: ignore[operator]
            for bot in rb.bots:
                bot.step(left_s)
                self._send(r, bot)
        elif state == "finished" and not rb.final_sent and r.accepts_steps(now):
            rb.final_sent = True  # nothing new, but the last count is in for sure
            for bot in rb.bots:
                self._send(r, bot)

    def _send(self, r: Round, bot: Bot) -> None:
        if bot.steps == bot.sent and bot.sent > 0:
            return
        event = StepEventIn(
            event_id=uuid.uuid4().hex,
            round_id=r.round_id,
            player_id=bot.player_id,
            user_name=bot.name,
            unit=bot.unit,
            steps=min(bot.steps, 2000),
            steps_delta=min(500, max(0, bot.steps - bot.sent)),
            event_time_ms=int(utcnow().timestamp() * 1000),
            source="simulator",
        )
        try:
            self._submit(r, event)
            bot.sent = bot.steps
        except Exception as exc:  # noqa: BLE001 - a bot never stops the game
            log.warning("Bot %s update failed: %s", bot.name, exc)

    def _run(self) -> None:
        while not self._stop.wait(1.0):
            try:
                self.tick()
            except Exception as exc:  # noqa: BLE001
                log.warning("Bot tick failed: %s", exc)
