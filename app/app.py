"""Stappenwedstrijd: the app is a gateway, the lakehouse keeps the stand (one way in, via Zerobus).

    phone (/) --POST /api/stream--> app (gateway: checks, forwards) --Zerobus--> bronze_step_events
                                                                                    |
                                    pipeline: checks -> silver_step_events (and silver_rejected)
                                                                                    |
    leaderboard (/stand) <--GET /api/standings-- app <--warehouse, 2 s cache-- gold_standings (view)

    Lakebase holds the operational state the phones need at once: rounds and who joined.

Settings (environment):
    STORE              lakebase (default) | memory
    STAND              memory: a local pipeline in memory, for a run without Databricks
    ZEROBUS_ENABLED    true (default) | false;  ZEROBUS_SINK=memory for tests
    ORGANIZER_CODE     rounds and sessions need this code (at least 8 characters); without it they are refused,
                       unless ALLOW_OPEN=true (a local run). Comes from a secret scope (resources/app.yml).
    STEP_EVENTS_TABLE, JOIN_EVENTS_TABLE, ZEROBUS_REGION, LAKEBASE_ENDPOINT,
    DATABRICKS_WAREHOUSE_ID, PIPELINE_JOB_ID, WATCH_JOB_ID, HEARTBEAT_PATH: from the bundle (resources/app.yml)
    DASHBOARD_URL, GENIE_URL, GENIE_SPACE_ID (GENIE=fake: canned answers)
    OPNAME_DIR         where /opname stores counted walks: a UC volume path (/Volumes/...) or a local folder
"""

from __future__ import annotations

import hmac
import io
import json
import logging
import os
import re
import threading
import time
import uuid
from collections import deque
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles

from bots import BotRunner
from genie import DatabricksGenie, FakeGenie, GenieAsker, GenieBusy
from live import LiveStats
from models import (
    GRACE,
    RECORDING_COLUMNS,
    BotsIn,
    GenieQuestionIn,
    JoinIn,
    NewRoundIn,
    RecordingIn,
    Round,
    StartRoundIn,
    StepEventIn,
    step_record,
    to_micros,
    utcnow,
)
from session import JobSession, LocalSession, Session
from sink import EventSink, MemorySink, NullSink, ZerobusSink
from stand import LocalPipeline, StandPending, StandRow, StandSource, WarehouseStand
from store import LakebaseStore, MemoryStore, ReadyGate, RoundBusy, Store
from verslag import (
    LocalPersonal,
    LocalReport,
    PersonalSource,
    RoundReportSource,
    WarehousePersonal,
    WarehouseReport,
    bericht,
)

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
log = logging.getLogger("stappen.app")

STATIC = Path(__file__).parent / "static"


def _static_version() -> str:
    """A short hash of the pages and scripts: open pages compare it and reload themselves after a deploy."""
    import hashlib

    h = hashlib.sha1()
    for f in sorted(p for p in STATIC.rglob("*") if p.is_file()):
        h.update(f.relative_to(STATIC).as_posix().encode())
        h.update(f.read_bytes())
    return h.hexdigest()[:12]


APP_VERSION = _static_version()
NO_STORE = {"Cache-Control": "no-store"}
MAX_CLOCK_BEHIND = timedelta(days=1)  # a phone clock further behind than this gets the server time
MAX_CLOCK_AHEAD = timedelta(
    minutes=1
)  # the pipeline refuses 'tijd in de toekomst' beyond this, so the gateway fixes it
MAX_STEPS_PER_SECOND = 6  # the pipeline refuses more than duration x 6 ('onmogelijke telling'), so does the gateway
OFFICIAL_WAIT = timedelta(seconds=45)  # after this the result is shown as provisional
MIN_CODE_LEN = 8
MAX_RECORDING_BYTES = 6_000_000  # 40,000 samples of ten values fit in about 3-4 MB
CODE_TRIES, CODE_LOCK_S = 5, 60  # after 5 wrong codes within a minute: a minute of 429
_APP_HOST = re.compile(r"^[a-z0-9-]+(\.[a-z0-9-]+)*\.databricksapps\.com$|^(localhost|127\.0\.0\.1)(:\d+)?$")
_GENIE_ID = re.compile(r"^[A-Za-z0-9\-]{1,64}$")


def _env_true(name: str, default: str) -> bool:
    return os.environ.get(name, default).strip().lower() in ("1", "true", "yes", "ja")


def build_store() -> Store:
    return MemoryStore() if os.environ.get("STORE", "lakebase") == "memory" else LakebaseStore()


def build_sink(table_env: str) -> EventSink:
    if not _env_true("ZEROBUS_ENABLED", "true"):
        return NullSink()
    if os.environ.get("ZEROBUS_SINK") == "memory":
        return MemorySink()
    try:
        sink = ZerobusSink.from_env(table_env)
    except KeyError as exc:
        log.warning("Zerobus not configured for %s, missing %s", table_env, exc)
        return NullSink(reason=f"instelling ontbreekt: {exc}")
    sink.start()
    return sink


def build_stand() -> StandSource | None:
    if os.environ.get("STAND") == "memory":
        return LocalPipeline()
    try:
        return WarehouseStand.from_env()
    except Exception as exc:  # noqa: BLE001 - reported via /api/health
        log.warning("Stand reader not available: %s", exc)
        return None


def build_personal(gate, stand) -> PersonalSource | None:
    """After a round: each runner's comparison. In memory next to the local pipeline, else ronde_persoonlijk."""
    if isinstance(stand, LocalPipeline):
        return LocalPersonal(lambda: gate.store, stand)
    try:
        return WarehousePersonal.from_env()
    except Exception as exc:  # noqa: BLE001 - the game works without it
        log.warning("Personal results not available: %s", exc)
        return None


def build_report(personal) -> RoundReportSource | None:
    """The round report: next to the local pipeline a fixed sentence, else ronde_verslag + ai_gen on the warehouse."""
    if isinstance(personal, LocalPersonal):
        return LocalReport(personal)
    try:
        return WarehouseReport.from_env()
    except Exception as exc:  # noqa: BLE001 - the game works without it
        log.warning("Round report not available: %s", exc)
        return None


def build_session() -> Session:
    try:
        return JobSession.from_env() or LocalSession()
    except Exception as exc:  # noqa: BLE001
        log.warning("Session control not available, local only: %s", exc)
        return LocalSession()


def build_genie() -> GenieAsker | None:
    if os.environ.get("GENIE") == "fake":
        return FakeGenie()
    space_id = os.environ.get("GENIE_SPACE_ID", "").strip()
    if not space_id:
        return None
    try:
        return DatabricksGenie(space_id)
    except Exception as exc:  # noqa: BLE001 - the game works without Genie
        log.warning("Genie not available: %s", exc)
        return None


def _workspace_link(name: str) -> str | None:
    """A link into the workspace. The bundle may leave the host out (measured: ${workspace.host} was empty), so
    a relative path gets the host that Databricks Apps injects (DATABRICKS_HOST)."""
    url = os.environ.get(name) or None
    if url and url.startswith("/"):
        host = os.environ.get("DATABRICKS_HOST", "").strip().rstrip("/")
        if host:
            url = (host if host.startswith("http") else f"https://{host}") + url
    return url


def save_recording(name: str, data: bytes) -> str:
    """Store one recording: in the Unity Catalog volume when OPNAME_DIR is /Volumes/..., else in a local folder."""
    folder = os.environ.get("OPNAME_DIR", "").rstrip("/")
    if not folder:
        raise HTTPException(503, "Opnames zijn niet ingesteld (OPNAME_DIR).")
    path = f"{folder}/{name}"
    if folder.startswith("/Volumes/"):
        from databricks.sdk import WorkspaceClient

        w = WorkspaceClient()
        w.files.create_directory(folder)  # idempotent; a fresh volume has no opnames folder yet
        w.files.upload(path, io.BytesIO(data), overwrite=False)
    else:
        Path(folder).mkdir(parents=True, exist_ok=True)
        Path(path).write_bytes(data)
    return path


def _ms(dt: datetime | None) -> int | None:
    return None if dt is None else int(dt.timestamp() * 1000)


class _CodeGuard:
    """Wrong organizer codes: after CODE_TRIES within CODE_LOCK_S seconds, refuse everything for CODE_LOCK_S."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._fails: deque[float] = deque(maxlen=CODE_TRIES)
        self._locked_until = 0.0

    def locked(self, now: float) -> bool:
        return now < self._locked_until

    def fail(self, now: float) -> None:
        with self._lock:
            self._fails.append(now)
            if len(self._fails) == CODE_TRIES and now - self._fails[0] <= CODE_LOCK_S:
                self._locked_until = now + CODE_LOCK_S
                self._fails.clear()


def create_app(
    store: Store | None = None,
    steps_sink: EventSink | None = None,
    joins_sink: EventSink | None = None,
    genie: GenieAsker | None = None,
    stand: StandSource | None = None,
    session: Session | None = None,
    personal: PersonalSource | None = None,
    report: RoundReportSource | None = None,
) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.live = LiveStats()
        app.state.steps_sink = steps_sink or build_sink("STEP_EVENTS_TABLE")
        app.state.joins_sink = joins_sink or build_sink("JOIN_EVENTS_TABLE")
        app.state.session = session or build_session()
        app.state.genie = genie or build_genie()
        # Per round: the received_at (epoch us) of the last update Zerobus took; gold_standings must reach it.
        app.state.last_accepted: dict[int, int] = {}
        app.state.lost_rounds: set[int] = set()  # rounds with an update Zerobus did not take: never official
        app.state.accepted_lock = threading.Lock()
        app.state.started_at = utcnow()  # a round older than this app may have updates it never saw
        app.state.code_guard = _CodeGuard()
        app.state.gate = ReadyGate((lambda: store) if store is not None else build_store)
        app.state.stand = stand if stand is not None else build_stand()
        app.state.personal = personal if personal is not None else build_personal(app.state.gate, app.state.stand)
        app.state.report = report if report is not None else build_report(app.state.personal)
        # Connect to Lakebase in the background: the app serves pages (and 503s) meanwhile.
        threading.Thread(target=app.state.gate.ensure, name="store-setup", daemon=True).start()
        gate = app.state.gate
        app.state.bots = BotRunner(
            get_store=lambda: gate.store if gate.ready else None,
            submit=lambda r, event: forward_update(r, event, gate.store),
            join=lambda r, j: do_join(r, j, gate.store),
        )
        app.state.bots.start()
        yield
        app.state.bots.close()
        app.state.session.close()
        app.state.steps_sink.close()
        app.state.joins_sink.close()
        close = getattr(app.state.gate.store, "close", None)
        if close:
            close()

    app = FastAPI(title="Stappenwedstrijd", lifespan=lifespan, docs_url=None, redoc_url=None)
    app.mount("/static", StaticFiles(directory=STATIC), name="static")

    @app.middleware("http")
    async def revalidate_static(request: Request, call_next):
        # Phones stay logged in for days: let them check for a newer script or style each load.
        if request.url.path == "/api/opnames" and int(request.headers.get("content-length") or 0) > MAX_RECORDING_BYTES:
            return JSONResponse({"detail": "Deze opname is te groot."}, status_code=413)  # before parsing a big body
        response = await call_next(request)
        if request.url.path.startswith("/static/"):
            response.headers["Cache-Control"] = "no-cache"
        return response

    def _store(request: Request) -> Store:
        gate: ReadyGate = request.app.state.gate
        if not gate.ensure():
            raise HTTPException(503, "Even geen verbinding met Lakebase. Probeer het zo opnieuw.")
        return gate.store  # type: ignore[return-value]

    def _round_or_404(store: Store, round_id: int) -> Round:
        r = store.get_round(round_id)
        if r is None:
            raise HTTPException(404, "Deze ronde bestaat niet.")
        return r

    def _organizer(request: Request) -> None:
        """Rounds and sessions are for the organizer: the phones share the same login, not this code.

        Fails closed: without a code of at least MIN_CODE_LEN characters nobody may start a session (it costs
        compute), unless ALLOW_OPEN=true for a local run. Guessing is slowed down by _CodeGuard.
        """
        code = os.environ.get("ORGANIZER_CODE", "").strip()
        if not code and _env_true("ALLOW_OPEN", "false"):
            return
        if len(code) < MIN_CODE_LEN:
            raise HTTPException(403, "De app heeft geen geldige organisatorcode (minstens 8 tekens).")
        guard: _CodeGuard = request.app.state.code_guard
        now = time.monotonic()
        if guard.locked(now):
            raise HTTPException(429, "Te vaak een verkeerde code. Probeer het over een minuut opnieuw.")
        if not hmac.compare_digest(request.headers.get("x-organizer-code", "").encode(), code.encode()):
            guard.fail(now)
            raise HTTPException(403, "Organisatorcode nodig.")

    # --- the gateway: joins and step updates go to Zerobus ------------------------------

    def do_join(r: Round, body: JoinIn, store: Store) -> bool:
        """Operational state in Lakebase (the phone may play at once) and the fact via Zerobus (history)."""
        now = utcnow()
        if not r.accepts_players(now):
            raise HTTPException(409, "Deze ronde is al afgelopen. Wacht op de volgende.")
        store.join(body, now)
        app.state.session.activity()
        return app.state.joins_sink.send(
            {
                "event_id": uuid.uuid4().hex,
                "round_id": body.round_id,
                "player_id": body.player_id,
                "user_name": body.user_name,
                "unit": body.unit,
                "source": body.source,
                "consented_at": to_micros(now),
                "received_at": to_micros(now),
            }
        )

    def forward_update(r: Round, body: StepEventIn, store: Store) -> bool:
        """Check and forward one step update to Zerobus. Phones and bots both come here.

        The gateway keeps no stand: the pipeline computes it. Returns whether Zerobus took the
        update; raises 409 when it does not count.
        """
        now = utcnow()
        if not r.accepts_steps(now):
            raise HTTPException(409, "Stappen tellen alleen tijdens de ronde.")
        player = store.player(body.round_id, body.player_id)
        if player is None:
            raise HTTPException(409, "Doe eerst mee met deze ronde.")
        if body.steps > r.duration_s * MAX_STEPS_PER_SECOND:  # the same limit as the pipeline
            raise HTTPException(422, "Zoveel stappen kunnen niet in deze ronde.")
        event_time = datetime.fromtimestamp(body.event_time_ms / 1000, tz=timezone.utc)
        if event_time - now > MAX_CLOCK_AHEAD or now - event_time > MAX_CLOCK_BEHIND:
            event_time = now  # the pipeline would refuse it; the server time is the honest fallback
        received_us = to_micros(now)
        sent = app.state.steps_sink.send(
            step_record(
                event_id=body.event_id,
                round_id=body.round_id,
                player_id=body.player_id,
                user_name=player.user_name,  # as given at join (with consent), not as sent now
                unit=player.unit,
                steps=body.steps,
                steps_delta=body.steps_delta,
                source=body.source,
                event_time=event_time,
                received_at=now,
                round_started_at=r.started_at,  # type: ignore[arg-type]
                round_duration_s=r.duration_s,
            )
        )
        with app.state.accepted_lock:
            if sent:  # queued for Zerobus; a record the worker drops later is a known limit (README)
                prev = app.state.last_accepted.get(r.round_id)
                if prev is None or received_us > prev:
                    app.state.last_accepted[r.round_id] = received_us
            else:
                app.state.lost_rounds.add(r.round_id)
        if isinstance(app.state.stand, LocalPipeline) and sent:
            app.state.stand.apply(r.round_id, body.player_id, body.steps, received_us)  # no lakehouse locally
        app.state.live.record_update(
            name=player.user_name,
            unit=player.unit,
            steps=body.steps,
            delta=body.steps_delta,
            source=body.source,
            phone_ms=(now - event_time).total_seconds() * 1000 if body.source == "live_web" else None,
        )
        return sent

    # --- pages -------------------------------------------------------------

    @app.get("/", include_in_schema=False)
    def phone_page() -> FileResponse:
        return FileResponse(STATIC / "index.html", headers=NO_STORE)

    @app.get("/stand", include_in_schema=False)
    def leaderboard_page() -> FileResponse:
        return FileResponse(STATIC / "stand.html", headers=NO_STORE)

    @app.get("/opname", include_in_schema=False)
    def recording_page() -> FileResponse:
        return FileResponse(STATIC / "opname.html", headers=NO_STORE)

    @app.get("/api/qr.svg", include_in_schema=False)
    def qr(request: Request) -> Response:
        """QR code for the phone page, shown on the leaderboard."""
        import segno

        url = os.environ.get("APP_URL")
        if not url:
            host = request.headers.get("x-forwarded-host") or request.url.netloc
            if not _APP_HOST.match(host):
                raise HTTPException(400, "Onbekend adres.")
            url = f"{'http' if host.startswith(('localhost', '127.')) else 'https'}://{host}/"
        buf = io.BytesIO()
        segno.make(url, error="m").save(buf, kind="svg", scale=8, border=2, dark="#0b1d24", light="#ffffff")
        return Response(buf.getvalue(), media_type="image/svg+xml", headers=NO_STORE)

    # --- api ---------------------------------------------------------------

    @app.get("/api/health")
    def health(request: Request) -> dict:
        gate: ReadyGate = request.app.state.gate
        gate.ensure()
        store_ok = gate.ready and gate.store is not None and gate.store.ping()
        st = request.app.state.stand
        return {
            "lakebase": {"state": "ok" if store_ok else "down", "last_error": gate.last_error},
            "zerobus": request.app.state.steps_sink.status(),
            "zerobus_joins": request.app.state.joins_sink.status(),
            "stand": {
                "state": "disabled" if st is None else ("down" if st.last_error else "ok"),
                "last_error": None if st is None else st.last_error,
            },
            "session": request.app.state.session.status(),
            # Shown under the leaderboard, so the demo can jump to the analytics side.
            "links": {"dashboard_url": _workspace_link("DASHBOARD_URL"), "genie_url": _workspace_link("GENIE_URL")},
            "genie": {"state": "ok" if request.app.state.genie else "disabled"},
            "version": APP_VERSION,
        }

    @app.post("/api/genie")
    def ask_genie(request: Request, body: GenieQuestionIn) -> dict:
        """Start a question to Genie; the page polls /api/genie/{conversation}/{message}."""
        asker: GenieAsker | None = request.app.state.genie
        if asker is None:
            raise HTTPException(503, "Genie is niet ingesteld.")
        try:
            return asker.ask(body.question)
        except GenieBusy:
            raise HTTPException(429, "Genie denkt nog na over een andere vraag. Even geduld.") from None
        except Exception as exc:  # noqa: BLE001
            log.warning("Genie question failed: %s", exc)
            raise HTTPException(502, "Genie kon de vraag niet aannemen.") from None

    @app.get("/api/genie/{conversation_id}/{message_id}")
    def genie_answer(request: Request, conversation_id: str, message_id: str) -> dict:
        asker: GenieAsker | None = request.app.state.genie
        if asker is None:
            raise HTTPException(503, "Genie is niet ingesteld.")
        if not (_GENIE_ID.match(conversation_id) and _GENIE_ID.match(message_id)):
            raise HTTPException(400, "Onbekende vraag.")
        try:
            return asker.answer(conversation_id, message_id)
        except Exception as exc:  # noqa: BLE001
            log.warning("Genie answer failed: %s", exc)
            raise HTTPException(502, "Genie gaf geen antwoord.") from None

    @app.get("/api/standings")
    def standings(request: Request, round_id: int | None = None) -> Response:
        """Who joined (Lakebase) with their steps from the lakehouse (gold_standings)."""
        store = _store(request)
        now = utcnow()
        r = store.get_round(round_id) if round_id else store.latest_round()
        body: dict = {
            "server_now_ms": _ms(now),
            "version": APP_VERSION,
            "round": None,
            "players": [],
            "units": [],
            "stand": {"as_of_ms": None, "lag_s": None, "result": None, "error": None},
        }
        if r is None:
            return JSONResponse(body, headers=NO_STORE)
        body["round"] = r.to_json(now)
        rows: dict[str, StandRow] = {}
        source: StandSource | None = request.app.state.stand
        if source is None:
            body["stand"]["error"] = "Geen stand ingesteld."
        else:
            try:
                rows = source.read(r.round_id, r.started_at)
            except StandPending:
                body["stand"]["error"] = "De stand wordt opgehaald uit het lakehouse."
            except Exception as exc:  # noqa: BLE001 - shown on the leaderboard
                log.warning("Stand read failed: %s", exc)
                body["stand"]["error"] = "De stand uit het lakehouse is even niet leesbaar."
        players = store.players(r.round_id)
        ranked = sorted(
            (
                {
                    "player_id": p.player_id,
                    "user_name": p.user_name,
                    "unit": p.unit,
                    "steps": rows[p.player_id].steps if p.player_id in rows else 0,
                    "_at": rows[p.player_id].received_at if p.player_id in rows else None,
                }
                for p in players
            ),
            key=lambda x: (-x["steps"], x["_at"] or datetime.max.replace(tzinfo=timezone.utc), x["user_name"]),
        )
        body["players"] = [{"rank": i + 1, **{k: v for k, v in p.items() if k != "_at"}} for i, p in enumerate(ranked)]
        units: dict[str, list[int]] = {}
        for p in ranked:
            u = units.setdefault(p["unit"], [0, 0])
            u[0] += p["steps"]
            u[1] += 1
        body["units"] = [
            {"rank": i + 1, "unit": unit, "steps": s, "participants": n}
            for i, (unit, (s, n)) in enumerate(sorted(units.items(), key=lambda kv: (-kv[1][0], kv[0])))
        ]
        as_of_us = max((row.received_us for row in rows.values()), default=None)
        as_of = max((row.received_at for row in rows.values()), default=None)
        body["stand"]["as_of_ms"] = _ms(as_of)
        if as_of is not None and r.state(now) in ("running", "finished"):
            lag = (now - as_of).total_seconds() if r.state(now) == "running" else None
            body["stand"]["lag_s"] = None if lag is None else round(max(0.0, lag), 1)
            if lag is not None:
                request.app.state.live.stand_lag_s.add(max(0.0, lag))
        if r.state(now) == "finished":
            body["stand"]["result"] = _result(request, r, now, as_of_us, bool(players), body["stand"]["error"])
        return JSONResponse(body, headers=NO_STORE)

    def _result(
        request: Request, r: Round, now: datetime, as_of_us: int | None, has_players: bool, error: str | None
    ) -> str:
        """Official as soon as gold_standings has the last update Zerobus took for this round (exact microseconds).

        Judged only after the grace period (late updates still count until then). When this app started after the
        round began, it may not have seen every update: then the result can only be provisional.
        """
        if now <= r.ends_at + GRACE:  # type: ignore[operator]
            return "bevestigen"
        with request.app.state.accepted_lock:
            last = request.app.state.last_accepted.get(r.round_id)
            lost = r.round_id in request.app.state.lost_rounds
        if error is None and not lost:
            if last is not None and as_of_us is not None and as_of_us >= last:
                return "officieel"
            app_saw_all = request.app.state.started_at <= r.started_at  # type: ignore[operator]
            if last is None and (not has_players or app_saw_all):
                return "officieel"  # nobody's update got through: zero is the official count
        if now > r.ends_at + OFFICIAL_WAIT:  # type: ignore[operator]
            return "voorlopig"
        return "bevestigen"

    def _latest_or_404(store: Store, round_id: int) -> Round:
        """Only the latest round: an old round must not start a query (or an AI call) again and again."""
        latest = store.latest_round()
        if latest is None or latest.round_id != round_id:
            raise HTTPException(404, "Alleen voor de laatste ronde.")
        return latest

    def _official(request: Request, store: Store, r: Round, now: datetime) -> bool:
        """Only after the official result: then gold_standings (and uitslagen) has every update of the round."""
        if r.state(now) != "finished" or request.app.state.stand is None:
            return False
        try:
            rows = request.app.state.stand.read(r.round_id, r.started_at)
        except Exception:  # noqa: BLE001
            return False
        as_of_us = max((row.received_us for row in rows.values()), default=None)
        return _result(request, r, now, as_of_us, bool(store.players(r.round_id)), None) == "officieel"

    @app.get("/api/rounds/{round_id}/mijn")
    def my_result(request: Request, round_id: int, player_id: str) -> dict:
        """The phone's own comparison after the round (one query per round for all phones), as a fixed message."""
        store = _store(request)
        r = _latest_or_404(store, round_id)
        if not _official(request, store, r, utcnow()):
            return {"status": "wacht"}
        source: PersonalSource | None = request.app.state.personal
        if source is None:
            raise HTTPException(503, "De persoonlijke uitslag is niet ingesteld.")
        try:
            rows = source.get(round_id)
        except TimeoutError:
            return {"status": "wacht"}
        except Exception as exc:  # noqa: BLE001
            log.warning("Personal results for round %s failed: %s", round_id, exc)
            raise HTTPException(502, "De persoonlijke uitslag is even niet op te halen.") from None
        row = rows.get(player_id)
        if row is None:
            raise HTTPException(404, "Je liep deze ronde niet mee.")
        return {"status": "klaar", "plek": row.plek, "lopers": row.lopers, "stappen": row.stappen, **bericht(row)}

    @app.get("/api/rounds/{round_id}/verslag")
    def round_report(request: Request, round_id: int) -> dict:
        """The report of a round: the governed facts (ronde_verslag) in sentences by ai_gen. Once per round, after the
        official result, cached (several screens share it)."""
        store = _store(request)
        r = _latest_or_404(store, round_id)
        if not _official(request, store, r, utcnow()):
            return {"status": "wacht"}
        source: RoundReportSource | None = request.app.state.report
        if source is None:
            raise HTTPException(503, "Het rondeverslag is niet ingesteld.")
        try:
            return {"status": "klaar", **source.get(round_id)}
        except TimeoutError:
            return {"status": "wacht"}
        except Exception as exc:  # noqa: BLE001
            log.warning("Round report for round %s failed: %s", round_id, exc)
            raise HTTPException(502, "Het verslag kon even niet worden gemaakt.") from None

    @app.get("/api/live")
    def live(request: Request) -> JSONResponse:
        """What the platform does right now: rates, timings and the latest updates (from memory)."""
        z = request.app.state.steps_sink.status()
        body = request.app.state.live.snapshot()
        body["zerobus"] = {k: z.get(k) for k in ("state", "acked", "ack_ms", "backlog", "dropped")}
        st = request.app.state.stand
        body["stand_query_ms"] = None if st is None or st.last_query_ms is None else round(st.last_query_ms)
        return JSONResponse(body, headers=NO_STORE)

    # --- recordings of counted walks (to tune the step counter) ----------------------

    @app.post("/api/opnames")
    def new_recording(request: Request, body: RecordingIn) -> dict:
        _organizer(request)
        now = utcnow()
        name = f"{now:%Y%m%dT%H%M%SZ}_{body.label}_{body.counted_steps}.json"
        data = json.dumps(
            {**body.model_dump(), "columns": RECORDING_COLUMNS, "saved_at": now.isoformat()}, separators=(",", ":")
        ).encode()
        path = save_recording(name, data)
        log.info("Recording saved: %s (%d samples)", path, len(body.samples))
        return {"ok": True, "path": path, "samples": len(body.samples)}

    # --- session (the continuous pipeline runs only while people play) --------------

    @app.get("/api/session")
    def session_status(request: Request) -> dict:
        return request.app.state.session.status()

    @app.post("/api/session/start")
    def session_start(request: Request) -> dict:
        _organizer(request)
        return request.app.state.session.start()

    @app.post("/api/session/stop")
    def session_stop(request: Request) -> dict:
        _organizer(request)
        return request.app.state.session.stop("gestopt door de organisator")

    # --- rounds ------------------------------------------------------------

    @app.post("/api/rounds")
    def new_round(request: Request, body: NewRoundIn) -> dict:
        """A new round, or the one that is still open (two clicks make one round). Starts a session if needed."""
        _organizer(request)
        store = _store(request)
        now = utcnow()
        try:
            r = store.create_round(body.duration_s, now)
        except RoundBusy:
            raise HTTPException(409, "Er loopt nog een ronde.") from None
        sess = request.app.state.session
        if not sess.status().get("active"):
            sess.start()  # the stand comes from the pipeline, so a round needs a session
        sess.activity()
        log.info("Round %s ready (%ss)", r.round_id, r.duration_s)
        return r.to_json(now)

    @app.post("/api/rounds/{round_id}/start")
    def start_round(request: Request, round_id: int, body: StartRoundIn) -> dict:
        _organizer(request)
        store = _store(request)
        r = _round_or_404(store, round_id)
        now = utcnow()
        if r.state(now) != "open":
            raise HTTPException(409, "Deze ronde is al gestart.")
        sess = request.app.state.session
        if not sess.status().get("active"):
            sess.start()  # a round that stayed open while the session stopped: the stand needs the pipeline
            now = utcnow()  # starting the session takes seconds: the countdown starts after it, not before
        r = store.start_round(round_id, now + timedelta(seconds=body.countdown_s))
        # Idle time counts from the end of the round (plus the grace period), not from its start.
        sess.activity(body.countdown_s + r.duration_s + GRACE.total_seconds())  # type: ignore[union-attr]
        log.info("Round %s starts at %s", round_id, r.started_at if r else None)
        return r.to_json(utcnow())  # type: ignore[union-attr]

    @app.post("/api/join")
    def join(request: Request, body: JoinIn) -> dict:
        store = _store(request)
        r = _round_or_404(store, body.round_id)
        do_join(r, body, store)
        return {"ok": True}

    @app.post("/api/stream")
    def stream(request: Request, body: StepEventIn) -> dict:
        """One step update from a phone: checked here, then on to Zerobus."""
        store = _store(request)
        r = _round_or_404(store, body.round_id)
        return {"ok": True, "forwarded": forward_update(r, body, store)}

    @app.post("/api/rounds/{round_id}/bots")
    def add_bots(request: Request, round_id: int, body: BotsIn) -> dict:
        """Virtual walkers in an open round; the app moves them while the round runs."""
        _organizer(request)
        store = _store(request)
        r = _round_or_404(store, round_id)
        if r.state(utcnow()) != "open":
            raise HTTPException(409, "Bots kunnen alleen mee in een ronde die nog niet gestart is.")
        return {"bots": request.app.state.bots.add(r, body.count)}

    return app


app = create_app()
