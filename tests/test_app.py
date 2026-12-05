"""The gateway and the leaderboard, with the in-memory store, sinks, stand and session (no Databricks)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

import app as appmod
import bots as botsmod
from models import GRACE, MAX_STEPS_PER_UPDATE, to_micros
from session import LocalSession
from sink import MemorySink, NullSink
from stand import LocalPipeline, StandRow
from store import MemoryStore

T0 = datetime(2026, 12, 3, 19, 0, 0, tzinfo=timezone.utc)
PLAYER = "11111111-aaaa-bbbb-cccc-000000000001"
OTHER = "22222222-aaaa-bbbb-cccc-000000000002"


class Clock:
    def __init__(self) -> None:
        self.now = T0

    def __call__(self) -> datetime:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += timedelta(seconds=seconds)


@pytest.fixture
def clock(monkeypatch) -> Clock:
    c = Clock()
    monkeypatch.setattr(appmod, "utcnow", c)
    monkeypatch.setattr(botsmod, "utcnow", c)
    return c


class Parts:
    def __init__(self, stand=None) -> None:
        self.store = MemoryStore()
        self.steps = MemorySink()
        self.joins = MemorySink()
        self.stand = stand if stand is not None else LocalPipeline()
        self.session = LocalSession()

    def app(self, **extra):
        return appmod.create_app(
            store=self.store,
            steps_sink=self.steps,
            joins_sink=self.joins,
            stand=self.stand,
            session=self.session,
            **extra,
        )


@pytest.fixture
def parts() -> Parts:
    return Parts()


@pytest.fixture
def client(clock, parts):
    with TestClient(parts.app()) as c:
        yield c


def new_round(client, duration=60) -> int:
    r = client.post("/api/rounds", json={"duration_s": duration})
    assert r.status_code == 200, r.text
    return r.json()["round_id"]


def join(client, round_id, player=PLAYER, name="Tim", unit="Blauw", consent=True):
    return client.post(
        "/api/join",
        json={"round_id": round_id, "player_id": player, "user_name": name, "unit": unit, "consent": consent},
    )


_counter = 0


def step(client, round_id, steps, player=PLAYER, name="Tim", unit="Blauw", delta=1, event_time_ms=None):
    global _counter
    _counter += 1
    return client.post(
        "/api/stream",
        json={
            "event_id": f"evt-0000-{_counter:08d}",
            "round_id": round_id,
            "player_id": player,
            "user_name": name,
            "unit": unit,
            "steps": steps,
            "steps_delta": delta,
            "event_time_ms": event_time_ms if event_time_ms is not None else int(T0.timestamp() * 1000) + _counter,
        },
    )


def test_full_round_through_the_gateway(client, clock, parts):
    rid = new_round(client)
    assert parts.session.active  # a round needs the pipeline: the session starts by itself
    assert join(client, rid).status_code == 200
    assert join(client, rid, player=OTHER, name="Sara", unit="Rood").status_code == 200
    assert [j["user_name"] for j in parts.joins.records] == ["Tim", "Sara"]  # joins go to Zerobus too
    assert client.post(f"/api/rounds/{rid}/start", json={"countdown_s": 0}).json()["state"] == "running"

    clock.advance(10)
    assert step(client, rid, 5).status_code == 200
    assert step(client, rid, 12).status_code == 200
    assert step(client, rid, 8).status_code == 200  # late and out of order: the stand stays 12
    assert step(client, rid, 3, player=OTHER, name="Sara", unit="Rood").status_code == 200

    body = client.get("/api/standings").json()
    assert body["round"]["state"] == "running"
    assert [(p["user_name"], p["steps"], p["rank"]) for p in body["players"]] == [("Tim", 12, 1), ("Sara", 3, 2)]
    assert [(u["unit"], u["steps"], u["participants"]) for u in body["units"]] == [("Blauw", 12, 1), ("Rood", 3, 1)]
    assert body["stand"]["lag_s"] == 0.0  # the local pipeline has no delay

    # Every update the gateway let through went to Zerobus, in the shape of the Delta table.
    assert len(parts.steps.records) == 4
    rec = parts.steps.records[0]
    assert rec["source"] == "live_web"
    assert rec["received_at"] == int((T0 + timedelta(seconds=10)).timestamp() * 1_000_000)
    assert rec["round_started_at"] == int(T0.timestamp() * 1_000_000) and rec["round_duration_s"] == 60

    clock.advance(60)
    body = client.get("/api/standings").json()
    assert body["round"]["state"] == "finished" and body["stand"]["result"] == "officieel"


def test_joined_players_show_with_zero_before_their_first_step(client):
    rid = new_round(client)
    join(client, rid)
    players = client.get("/api/standings").json()["players"]
    assert players == [{"rank": 1, "player_id": PLAYER, "user_name": "Tim", "unit": "Blauw", "steps": 0}]


def test_gateway_only_forwards_during_the_round(client, clock, parts):
    rid = new_round(client, duration=30)
    join(client, rid)
    assert step(client, rid, 1).status_code == 409  # not started
    client.post(f"/api/rounds/{rid}/start", json={"countdown_s": 3})
    assert step(client, rid, 1).status_code == 409  # countdown
    clock.advance(3)
    assert step(client, rid, 2).status_code == 200
    clock.advance(30)
    assert step(client, rid, 40).status_code == 200  # just after the end: within the grace period
    clock.advance(GRACE.total_seconds() + 1)
    assert step(client, rid, 50).status_code == 409
    assert [r["steps"] for r in parts.steps.records] == [2, 40]


def test_join_is_required_and_needs_consent(client, parts):
    rid = new_round(client)
    client.post(f"/api/rounds/{rid}/start", json={"countdown_s": 0})
    assert step(client, rid, 5).status_code == 409  # never joined
    assert join(client, rid, consent=False).status_code == 422
    assert parts.steps.records == [] and parts.joins.records == []


@pytest.mark.parametrize("name", ["", "   ", "<script>", "a" * 31, "Tim;DROP"])
def test_bad_names_are_refused(client, name):
    rid = new_round(client)
    assert join(client, rid, name=name).status_code == 422


def test_names_are_tidied(client):
    rid = new_round(client)
    assert join(client, rid, name="  Anne  Marie ", unit=" Team  Groen ").status_code == 200
    p = client.get("/api/standings").json()["players"][0]
    assert (p["user_name"], p["unit"]) == ("Anne Marie", "Team Groen")


def test_history_keeps_the_joined_name(client, clock, parts):
    rid = new_round(client)
    join(client, rid, name="Tim", unit="Blauw")
    client.post(f"/api/rounds/{rid}/start", json={"countdown_s": 0})
    assert step(client, rid, 3, name="Iemand Anders", unit="Rood").status_code == 200
    assert (parts.steps.records[0]["user_name"], parts.steps.records[0]["unit"]) == ("Tim", "Blauw")


def test_wild_phone_clock_gets_server_time(client, clock, parts):
    rid = new_round(client)
    join(client, rid)
    client.post(f"/api/rounds/{rid}/start", json={"countdown_s": 0})
    assert step(client, rid, 1, event_time_ms=1_000_000_000_000).status_code == 200  # 2001
    assert parts.steps.records[0]["event_time"] == int(T0.timestamp() * 1_000_000)
    assert step(client, rid, 2, event_time_ms=10**30).status_code == 422
    # Five minutes ahead: the pipeline would refuse it ('tijd in de toekomst'), so the gateway uses its own time.
    ahead = int((T0 + timedelta(minutes=5)).timestamp() * 1000)
    assert step(client, rid, 3, event_time_ms=ahead).status_code == 200
    assert parts.steps.records[-1]["event_time"] == to_micros(T0)


def test_step_limits(client):
    rid = new_round(client)
    join(client, rid)
    client.post(f"/api/rounds/{rid}/start", json={"countdown_s": 0})
    assert step(client, rid, 10, delta=MAX_STEPS_PER_UPDATE + 1).status_code == 422
    assert step(client, rid, -1).status_code == 422
    # The same limit as the pipeline ('onmogelijke telling'): at most 6 steps per second of the round.
    assert step(client, rid, 60 * 6).status_code == 200
    assert step(client, rid, 60 * 6 + 1).status_code == 422


def test_round_rules(client, clock):
    rid = new_round(client)
    assert new_round(client) == rid  # a double click makes one round
    assert client.post(f"/api/rounds/{rid}/start", json={"countdown_s": 0}).status_code == 200
    assert client.post(f"/api/rounds/{rid}/start", json={"countdown_s": 0}).status_code == 409
    assert client.post("/api/rounds", json={"duration_s": 60}).status_code == 409  # still running
    assert client.post("/api/rounds/999/start", json={}).status_code == 404
    clock.advance(61)
    assert join(client, rid).status_code == 409  # finished: wait for the next one
    assert client.post("/api/rounds", json={"duration_s": 60}).status_code == 409  # grace period
    clock.advance(GRACE.total_seconds())
    assert new_round(client) == rid + 1


def test_default_round_is_two_minutes(client):
    r = client.post("/api/rounds", json={}).json()
    assert r["duration_s"] == 120


class LaggingStand:
    """A stand that trails the gateway, like the real lakehouse."""

    def __init__(self) -> None:
        self.rows: dict[str, StandRow] = {}
        self.last_query_ms = 900.0
        self.last_error = None
        self.fail = False

    def read(self, round_id: int, started_at=None) -> dict[str, StandRow]:
        self.started_at = started_at  # the app reads by round and start (a new Lakebase database restarts at 1)
        if self.fail:
            raise RuntimeError("warehouse sleeps")
        return dict(self.rows)


def test_official_result_waits_for_the_lakehouse(clock):
    stand = LaggingStand()
    parts = Parts(stand=stand)
    with TestClient(parts.app()) as c:
        rid = new_round(c, duration=30)
        join(c, rid)
        c.post(f"/api/rounds/{rid}/start", json={"countdown_s": 0})
        clock.advance(29)
        step(c, rid, 50)  # the last update the gateway let through
        behind = {PLAYER: StandRow(PLAYER, 40, to_micros(T0 + timedelta(seconds=20)))}  # the lakehouse is behind
        stand.rows = behind
        live = c.get("/api/standings").json()
        assert live["stand"]["lag_s"] == 9.0 and live["players"][0]["steps"] == 40
        assert stand.started_at is not None  # read by round and start: round numbers repeat after a new Lakebase

        clock.advance(3)  # the round ended, but late updates still count during the grace period
        stand.rows = {PLAYER: StandRow(PLAYER, 50, to_micros(T0 + timedelta(seconds=29)))}
        assert c.get("/api/standings").json()["stand"]["result"] == "bevestigen"

        clock.advance(4)  # after the grace period
        stand.rows = behind
        assert c.get("/api/standings").json()["stand"]["result"] == "bevestigen"
        stand.rows = {PLAYER: StandRow(PLAYER, 50, to_micros(T0 + timedelta(seconds=29)))}  # caught up, to the us
        assert c.get("/api/standings").json()["stand"]["result"] == "officieel"

        stand.rows = behind
        clock.advance(60)  # never caught up within 45 s
        assert c.get("/api/standings").json()["stand"]["result"] == "voorlopig"


def test_result_is_never_official_when_zerobus_dropped_an_update(clock):
    stand = LaggingStand()
    parts = Parts(stand=stand)
    parts.steps = NullSink(reason="down")
    with TestClient(parts.app()) as c:
        rid = new_round(c, duration=30)
        join(c, rid)
        c.post(f"/api/rounds/{rid}/start", json={"countdown_s": 0})
        clock.advance(10)
        assert step(c, rid, 20).json()["forwarded"] is False
        clock.advance(30)
        assert c.get("/api/standings").json()["stand"]["result"] == "bevestigen"
        clock.advance(60)
        assert c.get("/api/standings").json()["stand"]["result"] == "voorlopig"


def test_result_after_a_restart_is_provisional(clock):
    """The app started after the round began: it may have missed updates, so it cannot call the result official."""
    stand = LaggingStand()
    parts = Parts(stand=stand)
    with TestClient(parts.app()) as c:
        rid = new_round(c, duration=30)
        join(c, rid)
        c.post(f"/api/rounds/{rid}/start", json={"countdown_s": 0})
    clock.advance(20)
    with TestClient(parts.app()) as c:  # restarted, same Lakebase
        clock.advance(20)
        assert c.get("/api/standings").json()["stand"]["result"] == "bevestigen"
        clock.advance(60)
        assert c.get("/api/standings").json()["stand"]["result"] == "voorlopig"


def test_nobody_walked_is_official_at_zero(clock):
    parts = Parts(stand=LaggingStand())
    with TestClient(parts.app()) as c:
        rid = new_round(c, duration=30)
        join(c, rid)
        c.post(f"/api/rounds/{rid}/start", json={"countdown_s": 0})
        clock.advance(40)
        assert c.get("/api/standings").json()["stand"]["result"] == "officieel"


def test_stand_error_still_shows_who_plays(clock):
    stand = LaggingStand()
    stand.fail = True
    parts = Parts(stand=stand)
    with TestClient(parts.app()) as c:
        rid = new_round(c)
        join(c, rid)
        body = c.get("/api/standings").json()
        assert body["players"][0]["steps"] == 0 and "lakehouse" in body["stand"]["error"]


CODE = "stap-4321-x"


def test_session_rules(client, monkeypatch):
    monkeypatch.setenv("ORGANIZER_CODE", CODE)
    assert client.post("/api/session/start").status_code == 403
    code = {"x-organizer-code": CODE}
    assert client.post("/api/session/start", headers=code).json()["active"] is True
    assert client.get("/api/session").json()["active"] is True
    stopped = client.post("/api/session/stop", headers=code).json()
    assert stopped["active"] is False and "organisator" in stopped["last_stop_reason"]


def test_session_brake_stops_when_idle_or_too_long():
    s = LocalSession(idle_min=10, max_min=60)
    s.start()
    t = s._brake.started_at
    assert s.check(t + 9 * 60) is None and s.active
    assert "geen ronde" in s.check(t + 11 * 60) and not s.active
    s.start()
    t = s._brake.started_at
    s._brake.activity(t + 59 * 60)
    assert "langer dan" in s.check(t + 61 * 60)


def test_session_idle_time_counts_from_the_end_of_the_round(client, parts):
    rid = new_round(client, duration=600)
    client.post(f"/api/rounds/{rid}/start", json={"countdown_s": 5})
    t = parts.session._brake.last_activity
    assert parts.session.check(t - 1) is None  # still inside the ten-minute round: no brake


def test_organizer_code_fails_closed(client, monkeypatch):
    monkeypatch.delenv("ALLOW_OPEN")
    assert client.post("/api/session/start").status_code == 403  # no code set: nobody may start compute
    monkeypatch.setenv("ORGANIZER_CODE", "1234")
    r = client.post("/api/session/start", headers={"x-organizer-code": "1234"})
    assert r.status_code == 403 and "8 tekens" in r.json()["detail"]  # too short to count as a code


def test_organizer_code_guessing_is_slowed_down(client, monkeypatch):
    monkeypatch.setenv("ORGANIZER_CODE", CODE)
    for _ in range(5):
        assert client.post("/api/session/start", headers={"x-organizer-code": "wrong-code"}).status_code == 403
    assert client.post("/api/session/start", headers={"x-organizer-code": CODE}).status_code == 429


def test_organizer_code_for_rounds(client, monkeypatch):
    monkeypatch.setenv("ORGANIZER_CODE", CODE)
    assert client.post("/api/rounds", json={"duration_s": 60}).status_code == 403
    ok = client.post("/api/rounds", json={"duration_s": 60}, headers={"x-organizer-code": CODE})
    assert ok.status_code == 200
    rid = ok.json()["round_id"]
    assert client.post(f"/api/rounds/{rid}/start", json={}).status_code == 403
    assert join(client, rid).status_code == 200  # phones need no code


def test_bots_walk_through_the_gateway(client, clock, parts):
    rid = new_round(client)
    assert client.post(f"/api/rounds/{rid}/bots", json={"count": 5}).json() == {"bots": 5}
    assert client.post(f"/api/rounds/{rid}/bots", json={"count": 5}).json() == {"bots": 5}  # no doubles
    assert len(parts.joins.records) == 5 and all(j["source"] == "simulator" for j in parts.joins.records)
    client.post(f"/api/rounds/{rid}/start", json={"countdown_s": 0})
    assert client.post(f"/api/rounds/{rid}/bots", json={"count": 2}).status_code == 409  # already running
    runner = client.app.state.bots
    for _ in range(5):
        clock.advance(1)
        runner.tick()
    players = client.get("/api/standings").json()["players"]
    assert len(players) == 5 and sum(p["steps"] for p in players) > 0
    assert parts.steps.records and all(r["source"] == "simulator" for r in parts.steps.records)
    assert all(r["user_name"].endswith("-bot") for r in parts.steps.records)


def test_live_numbers_and_ticker(client, clock):
    rid = new_round(client)
    join(client, rid)
    client.post(f"/api/rounds/{rid}/start", json={"countdown_s": 0})
    clock.advance(2)
    step(client, rid, 4, delta=4)
    client.get("/api/standings")
    live = client.get("/api/live").json()
    assert live["updates_per_s"] > 0
    assert live["ticker"][0]["name"] == "Tim" and live["ticker"][0]["steps"] == 4
    assert live["stand_lag_s"] == 0.0
    assert live["zerobus"]["state"] == "ok"


def test_without_zerobus_the_gateway_says_so(clock):
    parts = Parts()
    with TestClient(
        appmod.create_app(
            store=parts.store, steps_sink=NullSink(), joins_sink=NullSink(), stand=parts.stand, session=parts.session
        )
    ) as c:
        rid = new_round(c)
        join(c, rid)
        c.post(f"/api/rounds/{rid}/start", json={"countdown_s": 0})
        r = step(c, rid, 7)
        assert r.status_code == 200 and r.json()["forwarded"] is False
        assert c.get("/api/health").json()["zerobus"]["state"] == "disabled"


def test_genie_question_and_answer(clock):
    from genie import FakeGenie

    genie = FakeGenie()
    with TestClient(Parts().app(genie=genie)) as c:
        ids = c.post("/api/genie", json={"question": "  Welke unit   heeft gewonnen? "}).json()
        assert genie.questions == ["Welke unit heeft gewonnen?"]
        ans = c.get(f"/api/genie/{ids['conversation_id']}/{ids['message_id']}").json()
        assert (
            ans["status"] == "COMPLETED" and ans["sql"].startswith("SELECT") and ans["rows"] == [["7", "Blauw", "412"]]
        )
        assert c.post("/api/genie", json={"question": "x"}).status_code == 422
        assert c.get("/api/genie/c1/m1;drop").status_code == 400


def test_genie_not_configured(client):
    assert client.post("/api/genie", json={"question": "Wie won?"}).status_code == 503
    assert client.get("/api/health").json()["genie"]["state"] == "disabled"


def test_no_round_yet(client):
    body = client.get("/api/standings").json()
    assert body["round"] is None and body["players"] == [] and body["units"] == []


def test_pages_and_health(client):
    assert "Doe mee" in client.get("/").text
    assert "Ranglijst" in client.get("/stand").text
    qr = client.get("/api/qr.svg", headers={"x-forwarded-host": "stappenwedstrijd-123.aws.databricksapps.com"})
    assert qr.status_code == 200 and qr.headers["content-type"].startswith("image/svg+xml")
    assert client.get("/api/qr.svg", headers={"x-forwarded-host": "evil.example.com"}).status_code == 400
    h = client.get("/api/health").json()
    assert h["lakebase"]["state"] == "ok" and h["zerobus"]["state"] == "ok" and h["stand"]["state"] == "ok"


def test_workspace_links_get_the_host(client, monkeypatch):
    monkeypatch.setenv("DASHBOARD_URL", "/sql/dashboardsv3/abc/published")
    monkeypatch.setenv("DATABRICKS_HOST", "dbc-123.cloud.databricks.com")
    links = client.get("/api/health").json()["links"]
    assert links["dashboard_url"] == "https://dbc-123.cloud.databricks.com/sql/dashboardsv3/abc/published"


def test_starting_an_open_round_starts_the_session(client, parts):
    """A round can stay open while the session stops (idle brake, redeploy): Start must turn the pipeline on."""
    rid = new_round(client)
    parts.session.stop("10 minuten geen ronde")
    assert client.post(f"/api/rounds/{rid}/start", json={"countdown_s": 5}).status_code == 200
    assert parts.session.status()["active"] is True


def test_recording_is_stored_with_the_count(client, monkeypatch, tmp_path):
    monkeypatch.setenv("OPNAME_DIR", str(tmp_path))
    rows = [[i * 16.7, 0.1, 6.9, 6.9, 0.0, 0.1, -0.2, 1.0, 2.0, 3.0] for i in range(120)]
    body = {
        "label": "hand",
        "counted_steps": 100,
        "new_count": 97,
        "device": "iPhone",
        "samples": rows,
    }
    r = client.post("/api/opnames", json=body)
    assert r.status_code == 200, r.text
    saved = list(tmp_path.glob("*_hand_100.json"))
    assert len(saved) == 1
    import json as _json

    data = _json.loads(saved[0].read_text())
    assert data["counted_steps"] == 100 and len(data["samples"]) == 120 and data["columns"][0] == "t_ms"


def test_recording_needs_the_organizer_code_and_valid_rows(client, monkeypatch, tmp_path):
    monkeypatch.setenv("OPNAME_DIR", str(tmp_path))
    body = {"label": "zak", "counted_steps": 100, "new_count": 0, "samples": [[1, 2, 3]]}
    assert client.post("/api/opnames", json=body).status_code == 422  # a row needs all columns
    monkeypatch.delenv("ALLOW_OPEN")
    body["samples"] = []
    assert client.post("/api/opnames", json=body).status_code == 403


def test_pages_learn_the_version_to_reload_after_a_deploy(client):
    v = client.get("/api/standings").json()["version"]
    assert v and v == client.get("/api/health").json()["version"] and len(v) == 12


def _finished_round(client, clock, players):
    """A 30 s round in which each (player_id, name, steps) walked, then the result is official."""
    rid = new_round(client, duration=30)
    for pid, name, _ in players:
        join(client, rid, player=pid, name=name)
    client.post(f"/api/rounds/{rid}/start", json={"countdown_s": 0})
    clock.advance(10)
    for pid, name, steps in players:
        assert step(client, rid, steps, player=pid, name=name).status_code == 200
    clock.advance(40)  # past the end and the grace period
    return rid


def test_personal_message_after_the_round(client, clock):
    r1 = _finished_round(client, clock, [(PLAYER, "Tim", 100), (OTHER, "Noor", 80)])
    first = client.get(f"/api/rounds/{r1}/mijn", params={"player_id": PLAYER}).json()
    assert first["status"] == "klaar" and first["soort"] == "welkom" and first["plek"] == 1
    r2 = _finished_round(client, clock, [(PLAYER, "Tim", 120), (OTHER, "Noor", 70)])
    tim = client.get(f"/api/rounds/{r2}/mijn", params={"player_id": PLAYER}).json()
    noor = client.get(f"/api/rounds/{r2}/mijn", params={"player_id": OTHER}).json()
    assert tim["soort"] == "beter" and "20 stappen meer" in tim["regel"]  # one earlier round: not yet a record
    assert noor["soort"] == "nog_een" and "80" in noor["regel"] and "70" in noor["regel"]
    assert client.get(f"/api/rounds/{r2}/mijn", params={"player_id": "99999999-aaaa"}).status_code == 404
    r3 = _finished_round(client, clock, [(PLAYER, "Tim", 150)])
    tim = client.get(f"/api/rounds/{r3}/mijn", params={"player_id": PLAYER}).json()
    assert tim["soort"] == "record" and "150 stappen" in tim["kop"] and "120" in tim["regel"]


def test_personal_message_waits_for_the_official_result(client, clock):
    rid = new_round(client, duration=30)
    join(client, rid)
    client.post(f"/api/rounds/{rid}/start", json={"countdown_s": 0})
    clock.advance(10)
    step(client, rid, 40)
    assert client.get(f"/api/rounds/{rid}/mijn", params={"player_id": PLAYER}).json() == {"status": "wacht"}


def test_round_report_once_per_round_after_the_official_result(clock):
    class CountingReport:
        def __init__(self):
            self.calls = 0

        def get(self, round_id):
            self.calls += 1
            return {"ronde": round_id, "tekst": "Tim won.", "feiten": [], "sql": "SELECT 1", "bron": "test"}

    report = CountingReport()
    parts = Parts()
    with TestClient(parts.app(report=report)) as c:
        rid = new_round(c, duration=30)
        join(c, rid)
        c.post(f"/api/rounds/{rid}/start", json={"countdown_s": 0})
        clock.advance(10)
        step(c, rid, 50)
        assert c.get(f"/api/rounds/{rid}/verslag").json() == {"status": "wacht"}  # not before the official result
        assert report.calls == 0
        clock.advance(40)
        body = c.get(f"/api/rounds/{rid}/verslag").json()
        assert body["status"] == "klaar" and body["tekst"] == "Tim won."


def test_local_round_report_names_the_winner(client, clock):
    rid = _finished_round(client, clock, [(PLAYER, "Tim", 100), (OTHER, "Noor", 80)])
    a = client.get(f"/api/rounds/{rid}/verslag").json()
    b = client.get(f"/api/rounds/{rid}/verslag").json()
    assert a == b and "Tim won ronde" in a["tekst"] and a["feiten"][0]["ter_vergelijking"] == 80.0


def test_report_caches_per_round():
    from verslag import _PerRound

    calls = []
    cache = _PerRound(lambda rid: calls.append(rid) or {"r": rid})
    assert cache.get(1) == cache.get(1) == {"r": 1} and calls == [1]


def test_message_texts():
    from verslag import PersonalRow, bericht

    def row(**kw):
        base = {
            "player_id": "p",
            "loper": "Tim",
            "plek": 2,
            "lopers": 5,
            "stappen": 90,
            "vorige": 80,
            "record": 95,
            "rondes_eerder": 3,
            "gisteren": None,
        }
        return PersonalRow(**{**base, **kw})

    assert bericht(row())["kop"] == "Goed bezig!" and "10 stappen meer" in bericht(row())["regel"]
    assert "1 stap meer" in bericht(row(stappen=81))["regel"]
    assert bericht(row(vorige=95, gisteren=85))["soort"] == "gisteren"
    assert bericht(row(stappen=80))["soort"] == "gelijk"


def test_personal_and_report_only_for_the_latest_round(client, clock):
    r1 = _finished_round(client, clock, [(PLAYER, "Tim", 100)])
    _finished_round(client, clock, [(PLAYER, "Tim", 110)])
    assert client.get(f"/api/rounds/{r1}/mijn", params={"player_id": PLAYER}).status_code == 404
    assert client.get(f"/api/rounds/{r1}/verslag").status_code == 404


def test_cache_remembers_a_failure_and_lets_waiters_go():
    from verslag import _PerRound

    calls = []

    def broken(rid):
        calls.append(rid)
        raise RuntimeError("geen recht")

    cache = _PerRound(broken)
    for _ in range(3):
        try:
            cache.get(1)
        except RuntimeError:
            pass
    assert calls == [1]  # remembered: no storm of queries


def test_big_recording_is_refused_before_parsing(client):
    r = client.post(
        "/api/opnames", content=b"x", headers={"content-length": "7000000", "content-type": "application/json"}
    )
    assert r.status_code == 413
