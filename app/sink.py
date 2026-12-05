"""The one way in: every accepted step update and sign-up goes to a bronze Delta table through Zerobus Ingest.

Requests only put the record on a bounded in-process queue and return. One worker
thread owns the Zerobus stream: it opens it, queues records without waiting
(ingest_record_offset; the SDK sends and confirms them in the background), and opens
a new stream after a pause when Zerobus fails. So a Zerobus problem never slows a
request; /api/health shows it instead.
"""

from __future__ import annotations

import logging
import os
import queue
import threading
import time
from collections import deque
from typing import Protocol

from live import Rolling

log = logging.getLogger("stappen.sink")


class EventSink(Protocol):
    def send(self, record: dict) -> bool: ...
    def status(self) -> dict: ...
    def close(self) -> None: ...


class NullSink:
    """Zerobus switched off (ZEROBUS_ENABLED=false) or not configured: nothing reaches the lakehouse."""

    def __init__(self, reason: str | None = None) -> None:
        self.reason = reason

    def send(self, record: dict) -> bool:
        return False

    def status(self) -> dict:
        return {"state": "disabled", "last_error": self.reason}

    def close(self) -> None:
        pass


class MemorySink:
    """For tests: keeps the records."""

    def __init__(self) -> None:
        self.records: list[dict] = []

    def send(self, record: dict) -> bool:
        self.records.append(record)
        return True

    def status(self) -> dict:
        return {"state": "ok", "sent": len(self.records), "acked": len(self.records)}

    def close(self) -> None:
        pass


class ZerobusSink:
    RETRY_AFTER_S = 30
    QUEUE_MAX = 20_000  # ± 10 minutes of 30 phones; beyond that records are dropped (and counted)
    FLUSH_TIMEOUT_MS = 6_000  # shutdown must fit in the 15 s after SIGTERM

    def __init__(
        self, table: str, server_endpoint: str, workspace_url: str, client_id: str, client_secret: str
    ) -> None:
        self.table = table
        self._server_endpoint = server_endpoint
        self._workspace_url = workspace_url
        self._client_id = client_id
        self._client_secret = client_secret
        self._queue: queue.Queue[dict | None] = queue.Queue(maxsize=self.QUEUE_MAX)
        self._stream = None
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name=f"zerobus-{table.rsplit('.', 1)[-1]}", daemon=True)
        # Counters, read by status(); only the worker and the SDK callback write them.
        self._queued = 0
        self._sent = 0
        self._dropped = 0
        self._acked_offset: int | None = None
        self._acked_total = 0  # over all streams; offsets restart at 0 per stream
        self._ack_base = 0
        self._errors = 0
        self._last_error: str | None = None
        self._last_error_at = 0.0
        # Time from handing a record to the SDK until Zerobus confirms it is durable.
        self._sent_at: deque[tuple[int, float]] = deque(maxlen=50_000)  # (offset, monotonic) per stream
        self._sent_lock = threading.Lock()
        self.ack_ms = Rolling()

    @classmethod
    def from_env(cls, table_env: str = "STEP_EVENTS_TABLE") -> "ZerobusSink":
        """Settings from the Databricks Apps runtime and the app config; one sink (stream) per table."""
        host = os.environ["DATABRICKS_HOST"]
        workspace_url = host if host.startswith("https://") else f"https://{host}"
        server_endpoint = os.environ.get("ZEROBUS_SERVER_ENDPOINT") or (
            f"https://{os.environ['DATABRICKS_WORKSPACE_ID']}.zerobus.{os.environ['ZEROBUS_REGION']}.cloud.databricks.com"
        )
        return cls(
            table=os.environ[table_env],
            server_endpoint=server_endpoint,
            workspace_url=workspace_url,
            client_id=os.environ["DATABRICKS_CLIENT_ID"],
            client_secret=os.environ["DATABRICKS_CLIENT_SECRET"],
        )

    # --- request side -------------------------------------------------------------

    def start(self) -> None:
        self._thread.start()

    def send(self, record: dict) -> bool:
        try:
            self._queue.put_nowait(record)
            self._queued += 1
            return True
        except queue.Full:
            self._dropped += 1
            return False

    def status(self) -> dict:
        if self._stream is not None:
            # monotonic() counts from boot: on a machine up for under a minute, "no error yet" must not look recent.
            recent_error = self._last_error is not None and time.monotonic() - self._last_error_at < 60
            state = "degraded" if recent_error else "ok"
        elif self._last_error:
            state = "down"
        else:
            state = "starting"
        return {
            "state": state,
            "table": self.table,
            "sent": self._sent,
            "acked_offset": self._acked_offset,
            "acked": self._acked_total,
            "backlog": self._queue.qsize(),
            "dropped": self._dropped,
            "errors": self._errors,
            "last_error": self._last_error,
            "ack_ms": None if (m := self.ack_ms.median()) is None else round(m),
        }

    def close(self) -> None:
        """At shutdown (SIGTERM gives 15 s): let the worker drain briefly, then close the stream."""
        self._stop.set()
        try:
            self._queue.put_nowait(None)
        except queue.Full:
            pass
        self._thread.join(timeout=4)
        stream, self._stream = self._stream, None
        if stream is not None:
            try:
                stream.close()  # flushes, bounded by flush_timeout_ms
            except Exception as exc:  # noqa: BLE001
                log.warning("Zerobus close at shutdown failed: %s", exc)

    # --- worker side --------------------------------------------------------------

    def _error(self, message: str) -> None:
        self._errors += 1
        self._last_error = message[:300]
        self._last_error_at = time.monotonic()

    def _open(self):
        from zerobus.sdk.shared import AckCallback, StreamConfigurationOptions, TableProperties
        from zerobus.sdk.sync import ZerobusSdk

        sink = self

        class _Acks(AckCallback):
            # Runs on an SDK thread: only update counters.
            def on_ack(self, offset: int) -> None:
                sink._acked_offset = offset
                sink._acked_total = sink._ack_base + offset + 1
                sink._on_ack_timing(offset)

            def on_error(self, offset: int, error_message: str) -> None:
                sink._error(f"offset {offset}: {error_message}")

        self._ack_base = self._acked_total
        with self._sent_lock:
            self._sent_at.clear()  # offsets start again at 0 on a new stream
        sdk = ZerobusSdk(self._server_endpoint, self._workspace_url)
        stream = sdk.create_stream(
            self._client_id,
            self._client_secret,
            TableProperties(self.table),
            StreamConfigurationOptions(ack_callback=_Acks(), flush_timeout_ms=self.FLUSH_TIMEOUT_MS),
        )
        log.info("Zerobus stream open to %s", self.table)
        return stream

    def _on_ack_timing(self, offset: int) -> None:
        """Acks are cumulative: everything up to `offset` is durable. Time the newest of them."""
        now = time.monotonic()
        newest = None
        with self._sent_lock:
            while self._sent_at and self._sent_at[0][0] <= offset:
                newest = self._sent_at.popleft()
        if newest is not None:
            self.ack_ms.add((now - newest[1]) * 1000)

    def _drop_stream(self, exc: BaseException) -> None:
        self._error(f"{type(exc).__name__}: {exc}")
        log.warning("Zerobus unavailable, retry in %ss: %s", self.RETRY_AFTER_S, self._last_error)
        stream, self._stream = self._stream, None
        if stream is not None:
            try:
                stream.close()
            except Exception:  # noqa: BLE001 - the stream is broken already
                pass

    def _run(self) -> None:
        retry_at = 0.0
        while True:
            if self._stream is None and not self._stop.is_set() and time.monotonic() >= retry_at:
                try:
                    self._stream = self._open()
                except Exception as exc:  # noqa: BLE001
                    self._drop_stream(exc)
                    retry_at = time.monotonic() + self.RETRY_AFTER_S
            try:
                record = self._queue.get(timeout=1)
            except queue.Empty:
                if self._stop.is_set():
                    return
                continue
            if record is None:  # shutdown marker
                return
            if self._stream is None:
                self._dropped += 1  # Zerobus is down; steps is cumulative, so the next update carries the count
                continue
            try:
                offset = self._stream.ingest_record_offset(record)  # queues in the SDK and returns
                if isinstance(offset, int):
                    with self._sent_lock:
                        self._sent_at.append((offset, time.monotonic()))
                self._sent += 1
            except Exception as exc:  # noqa: BLE001 - the SDK already retried and recovered what it could
                self._dropped += 1
                self._drop_stream(exc)
                retry_at = time.monotonic() + self.RETRY_AFTER_S
