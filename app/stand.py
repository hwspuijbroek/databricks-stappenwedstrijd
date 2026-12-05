"""The live stand, read from the lakehouse (gold_standings): one way in, one source of truth.

The pipeline turns the step updates that came in through Zerobus into silver, and gold_standings
is the highest count per round and player over silver (a view). The app reads it through the SQL
warehouse and keeps the answer for two seconds, so any number of screens costs one
query every two seconds.

LocalPipeline does the same in memory, for tests and a local run without Databricks:
it takes the accepted updates directly (no Zerobus, no delay).
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from models import from_micros, to_micros, warehouse_settings


@dataclass(frozen=True)
class StandRow:
    player_id: str
    steps: int
    received_us: int  # when the gateway received the update behind this count, epoch microseconds (exact)

    @property
    def received_at(self) -> datetime:
        return from_micros(self.received_us)


class StandPending(Exception):
    """The stand is being fetched for the first time (another query is under way): not known yet, not zero."""


class StandSource(Protocol):
    def read(self, round_id: int, started_at: datetime | None = None) -> dict[str, StandRow]: ...


class _RoundCache:
    """The last answer per round (a few rounds, so two screens on different rounds do not evict each other)."""

    KEEP = 3

    def __init__(self) -> None:
        self._rows: dict[int, tuple[float, dict[str, StandRow]]] = {}

    def get(self, round_id: int) -> tuple[float, dict[str, StandRow]] | None:
        return self._rows.get(round_id)

    def put(self, round_id: int, rows: dict[str, StandRow]) -> None:
        self._rows[round_id] = (time.monotonic(), rows)
        for old in sorted(self._rows, key=lambda k: self._rows[k][0])[: -self.KEEP]:
            del self._rows[old]


class WarehouseStand:
    CACHE_S = 2.0

    def __init__(self, warehouse_id: str, catalog: str, schema: str) -> None:
        from databricks.sdk import WorkspaceClient

        self._w = WorkspaceClient()
        self._warehouse_id = warehouse_id
        self._catalog = catalog
        self._schema = schema
        self._lock = threading.Lock()
        self._cache = _RoundCache()
        self.last_query_ms: float | None = None
        self.last_error: str | None = None

    @classmethod
    def from_env(cls) -> "WarehouseStand | None":
        settings = warehouse_settings()
        return cls(*settings) if settings else None

    def read(self, round_id: int, started_at: datetime | None = None) -> dict[str, StandRow]:
        if started_at is None:
            return {}  # a round that has not started has no stand yet
        hit = self._cache.get(round_id)
        if hit and time.monotonic() - hit[0] < self.CACHE_S:
            return hit[1]
        # One query at a time. Never wait for someone else's query (a cold warehouse can take
        # a while): show the last known stand instead, or say it is not known yet.
        if not self._lock.acquire(blocking=False):
            if hit:
                return hit[1]
            raise StandPending()
        try:
            rows = self._query(round_id, started_at)
            self._cache.put(round_id, rows)
            self.last_error = None
            return rows
        except Exception as exc:
            self.last_error = f"{type(exc).__name__}: {exc}"[:300]
            if hit:
                return hit[1]
            raise
        finally:
            self._lock.release()

    def _query(self, round_id: int, started_at: datetime) -> dict[str, StandRow]:
        from databricks.sdk.service.sql import (
            ExecuteStatementRequestOnWaitTimeout,
            StatementParameterListItem,
            StatementState,
        )

        t0 = time.perf_counter()
        resp = self._w.statement_execution.execute_statement(
            warehouse_id=self._warehouse_id,
            catalog=self._catalog,
            schema=self._schema,
            # unix_micros: an exact integer, compared with what the gateway sent (no text format, no time zone).
            # A round is (round_id, round_started_at): a new Lakebase database numbers its rounds from 1 again.
            statement="SELECT player_id, steps, unix_micros(received_at) FROM gold_standings "
            "WHERE round_id = :rid AND round_started_at = timestamp_micros(:start_us)",
            parameters=[
                StatementParameterListItem(name="rid", value=str(round_id), type="BIGINT"),
                StatementParameterListItem(name="start_us", value=str(to_micros(started_at)), type="BIGINT"),
            ],
            wait_timeout="20s",
            on_wait_timeout=ExecuteStatementRequestOnWaitTimeout.CANCEL,  # a cold warehouse: do not pile up
        )
        self.last_query_ms = (time.perf_counter() - t0) * 1000
        state = resp.status.state if resp.status else None
        if state != StatementState.SUCCEEDED:
            message = resp.status.error.message if resp.status and resp.status.error else str(state)
            raise RuntimeError(f"gold_standings lezen: {message}")
        out: dict[str, StandRow] = {}
        for player_id, steps, received_us in (resp.result.data_array if resp.result else None) or []:
            out[player_id] = StandRow(player_id, int(steps), int(received_us))
        return out


class LocalPipeline:
    """In memory: what the pipeline would make of the accepted updates, without delay."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._rows: dict[tuple[int, str], StandRow] = {}
        self.last_query_ms: float | None = 0.0
        self.last_error: str | None = None

    def apply(self, round_id: int, player_id: str, steps: int, received_us: int) -> None:
        with self._lock:
            old = self._rows.get((round_id, player_id))
            # Same rule as gold_standings: the highest count, and the last update the pipeline accepted.
            if old is None:
                self._rows[(round_id, player_id)] = StandRow(player_id, steps, received_us)
            else:
                self._rows[(round_id, player_id)] = StandRow(
                    player_id, max(steps, old.steps), max(received_us, old.received_us)
                )

    def read(self, round_id: int, started_at: datetime | None = None) -> dict[str, StandRow]:
        with self._lock:
            return {pid: row for (rid, pid), row in self._rows.items() if rid == round_id}
