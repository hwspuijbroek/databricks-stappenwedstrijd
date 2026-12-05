"""The Zerobus sink: a request never waits for Zerobus, and a failure shows in the status."""

from __future__ import annotations

import time

from sink import ZerobusSink


def make_sink() -> ZerobusSink:
    return ZerobusSink(
        "workspace.s.step_events", "https://1.zerobus.x.cloud.databricks.com", "https://h", "id", "secret"
    )


class FakeStream:
    def __init__(self) -> None:
        self.records: list[dict] = []
        self.closed = False

    def ingest_record_offset(self, record: dict) -> int:
        self.records.append(record)
        return len(self.records) - 1

    def close(self) -> None:
        self.closed = True


def wait_for(cond, timeout=3.0) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.02)
    return False


def test_records_reach_the_stream_and_close_is_quick(monkeypatch):
    stream = FakeStream()
    sink = make_sink()
    monkeypatch.setattr(sink, "_open", lambda: stream)
    sink.start()
    for i in range(5):
        assert sink.send({"i": i}) is True
    assert wait_for(lambda: len(stream.records) == 5)
    assert sink.status()["state"] == "ok"
    t0 = time.monotonic()
    sink.close()
    assert stream.closed and time.monotonic() - t0 < 5


def test_no_error_yet_is_ok_on_a_freshly_booted_machine(monkeypatch):
    # time.monotonic() counts from boot; a CI runner can be up for less than the 60 s error window.
    sink = make_sink()
    sink._stream = FakeStream()
    monkeypatch.setattr(time, "monotonic", lambda: 5.0)
    assert sink.status()["state"] == "ok"
    sink._error("boom")
    assert sink.status()["state"] == "degraded"


def test_zerobus_down_never_blocks_a_request(monkeypatch):
    def broken():
        time.sleep(0.5)  # a slow, failing connect
        raise ConnectionError("no route to zerobus")

    sink = make_sink()
    monkeypatch.setattr(sink, "_open", broken)
    sink.start()
    t0 = time.monotonic()
    for i in range(100):
        sink.send({"i": i})
    assert time.monotonic() - t0 < 0.1  # queued, not waited for
    assert wait_for(lambda: sink.status()["state"] == "down")
    assert "no route" in sink.status()["last_error"]
    sink.close()


def test_full_queue_drops_and_counts(monkeypatch):
    sink = make_sink()
    monkeypatch.setattr(ZerobusSink, "QUEUE_MAX", 3)
    sink = make_sink()  # not started: nothing drains the queue
    results = [sink.send({"i": i}) for i in range(5)]
    assert results == [True, True, True, False, False]
    assert sink.status()["dropped"] == 2


def test_ack_time_is_measured(monkeypatch):
    stream = FakeStream()
    sink = make_sink()
    monkeypatch.setattr(sink, "_open", lambda: stream)
    sink.start()
    for i in range(3):
        sink.send({"i": i})
    assert wait_for(lambda: len(stream.records) == 3)
    time.sleep(0.05)
    sink._on_ack_timing(2)  # Zerobus confirms everything up to offset 2
    assert sink.status()["ack_ms"] >= 40
    sink.close()
