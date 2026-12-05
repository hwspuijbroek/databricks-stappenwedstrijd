"""Request models and the rules of a round.

A round is created by the organizer, then started with a short countdown. Phones
count steps only while the round runs; the server accepts step updates until a few
seconds after the end, so the last update of every phone still counts.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Literal

from pydantic import BaseModel, Field, field_validator

# Nicknames and unit names: letters (any script), digits, spaces and a few marks.
_NAME_RE = re.compile(r"^[\w .'\-]+$", re.UNICODE)
_ID_RE = r"^[A-Za-z0-9\-]{8,64}$"

MAX_STEPS_PER_ROUND = 2000  # far above what anyone walks in place in a few minutes
MAX_STEPS_PER_UPDATE = 500  # a phone that was offline for a while sends one larger delta
GRACE = timedelta(seconds=5)  # late updates after the end still count

RoundState = Literal["open", "countdown", "running", "finished"]


def _clean_name(value: str, *, allow_empty: bool) -> str:
    value = " ".join(value.split())
    if not value:
        if allow_empty:
            return ""
        raise ValueError("mag niet leeg zijn")
    if not _NAME_RE.match(value):
        raise ValueError("alleen letters, cijfers, spaties en . ' -")
    return value


class _Player(BaseModel):
    round_id: int = Field(ge=1, le=2**53)
    player_id: str = Field(pattern=_ID_RE)
    user_name: str = Field(max_length=30)
    unit: str = Field(default="", max_length=30)

    @field_validator("user_name")
    @classmethod
    def _user_name(cls, v: str) -> str:
        return _clean_name(v, allow_empty=False)

    @field_validator("unit")
    @classmethod
    def _unit(cls, v: str) -> str:
        return _clean_name(v, allow_empty=True)


class JoinIn(_Player):
    consent: bool
    source: Literal["live_web", "simulator"] = "live_web"  # the app's own bots join as simulator

    @field_validator("consent")
    @classmethod
    def _must_consent(cls, v: bool) -> bool:
        if not v:
            raise ValueError("meedoen kan alleen met toestemming")
        return v


class StepEventIn(_Player):
    event_id: str = Field(pattern=_ID_RE)
    steps: int = Field(ge=0, le=MAX_STEPS_PER_ROUND)  # cumulative within the round
    steps_delta: int = Field(ge=0, le=MAX_STEPS_PER_UPDATE)  # since the previous update
    event_time_ms: int = Field(ge=0, le=4_102_444_800_000)  # phone time (server-synced), epoch ms, before 2100
    source: Literal["live_web", "simulator"] = "live_web"  # tools/simulate.py marks its own players


MAX_RECORDING_SAMPLES = 40_000  # about 11 minutes at 60 Hz
RECORDING_COLUMNS = ["t_ms", "gx", "gy", "gz", "ax", "ay", "az", "rot_alpha", "rot_beta", "rot_gamma"]


class RecordingIn(BaseModel):
    """A counted walk with the raw motion data, to tune the step counter (see /opname)."""

    label: Literal["hand", "zak", "schudden", "anders"]
    counted_steps: int = Field(ge=0, le=5000)  # what the walker counted aloud: the truth
    new_count: int = Field(ge=0, le=100_000)  # what the counter of the game counted live
    device: str = Field(default="", max_length=300)
    note: str = Field(default="", max_length=300)
    samples: list[list[float | None]] = Field(max_length=MAX_RECORDING_SAMPLES)

    @field_validator("samples")
    @classmethod
    def _rows(cls, v: list[list[float | None]]) -> list[list[float | None]]:
        if any(len(row) != len(RECORDING_COLUMNS) for row in v):
            raise ValueError(f"elke meting heeft {len(RECORDING_COLUMNS)} waarden")
        return v


class GenieQuestionIn(BaseModel):
    question: str = Field(min_length=3, max_length=300)

    @field_validator("question")
    @classmethod
    def _tidy(cls, v: str) -> str:
        return " ".join(v.split())


class NewRoundIn(BaseModel):
    duration_s: int = Field(default=120, ge=10, le=600)


class BotsIn(BaseModel):
    count: int = Field(ge=0, le=12)


class StartRoundIn(BaseModel):
    countdown_s: int = Field(default=3, ge=0, le=10)


@dataclass(frozen=True)
class Round:
    round_id: int
    created_at: datetime
    started_at: datetime | None
    duration_s: int

    @property
    def ends_at(self) -> datetime | None:
        if self.started_at is None:
            return None
        return self.started_at + timedelta(seconds=self.duration_s)

    def state(self, now: datetime) -> RoundState:
        if self.started_at is None:
            return "open"
        if now < self.started_at:
            return "countdown"
        if now < self.ends_at:  # type: ignore[operator]
            return "running"
        return "finished"

    def accepts_steps(self, now: datetime) -> bool:
        if self.started_at is None:
            return False
        return self.started_at <= now <= self.ends_at + GRACE  # type: ignore[operator]

    def accepts_players(self, now: datetime) -> bool:
        """Join before the start or while running; not after the end."""
        return self.state(now) in ("open", "countdown", "running")

    def to_json(self, now: datetime) -> dict:
        return {
            "round_id": self.round_id,
            "state": self.state(now),
            "duration_s": self.duration_s,
            "started_at_ms": _ms(self.started_at),
            "ends_at_ms": _ms(self.ends_at),
        }


@dataclass(frozen=True)
class Player:
    """Who joined a round, with consent (operational state in Lakebase)."""

    player_id: str
    user_name: str
    unit: str
    consented_at: datetime


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _ms(dt: datetime | None) -> int | None:
    return None if dt is None else int(dt.timestamp() * 1000)


EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
_MICRO = timedelta(microseconds=1)


def to_micros(dt: datetime) -> int:
    """Zerobus takes TIMESTAMP columns as epoch microseconds. Exact (integer arithmetic, no float)."""
    return (dt - EPOCH) // _MICRO


def from_micros(us: int) -> datetime:
    return EPOCH + timedelta(microseconds=us)


def step_record(
    *,
    event_id: str,
    round_id: int,
    player_id: str,
    user_name: str,
    unit: str,
    steps: int,
    steps_delta: int,
    source: str,
    event_time: datetime,
    received_at: datetime,
    round_started_at: datetime,
    round_duration_s: int,
) -> dict:
    """One row for bronze_step_events as Zerobus takes it: every column, times in epoch microseconds.

    The one place that builds this row (phones and bots), so tests/test_schema.py guards them both."""
    return {
        "event_id": event_id,
        "round_id": round_id,
        "player_id": player_id,
        "user_name": user_name,
        "unit": unit,
        "steps": steps,
        "steps_delta": steps_delta,
        "source": source,
        "event_time": to_micros(event_time),
        "received_at": to_micros(received_at),
        # The round itself: the pipeline checks against it, and the history answers "yesterday" on its own.
        "round_started_at": to_micros(round_started_at),
        "round_duration_s": round_duration_s,
    }


def warehouse_settings() -> tuple[str, str, str] | None:
    """(warehouse id, catalog, schema) from the app config; catalog and schema are those of the bronze table."""
    warehouse_id = os.environ.get("DATABRICKS_WAREHOUSE_ID", "").strip()
    table = os.environ.get("STEP_EVENTS_TABLE", "").strip()
    if not warehouse_id or table.count(".") != 2:
        return None
    catalog, schema, _ = table.split(".")
    return warehouse_id, catalog, schema
