"""A session: the pipeline runs continuously only while people are playing.

Free Edition has a daily compute quota, so the continuous pipeline (a job with a
continuous trigger) is paused outside a session. The organizer starts a session on the
leaderboard. The brake sits on the server, not on a laptop:

- the app stops the session after IDLE_MIN minutes without a round, or after MAX_MIN
  minutes in total: it pauses the continuous trigger AND cancels the running run
  (pausing alone does not stop a running update);
- every minute the app writes a heartbeat to a volume; the safety watcher job
  (src/wacht/veiligheidswacht.py, every quarter of an hour during a session) stops
  everything when the heartbeat is old (the app is gone) or the session is too long;
- after a restart (or a redeploy during a session) the app reconciles: a running stand
  without a session in memory is adopted (the brake applies again), and a run that is
  still going while the trigger is paused is cancelled.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from datetime import datetime, timezone
from typing import Protocol

log = logging.getLogger("stappen.session")

IDLE_MIN = 10
MAX_MIN = 60


class Session(Protocol):
    def status(self) -> dict: ...
    def start(self) -> dict: ...
    def stop(self, reason: str) -> dict: ...
    def activity(self, extra_s: float = 0.0) -> None: ...
    def close(self) -> None: ...


class _Brake:
    """The shared rules: when does a session stop by itself?"""

    def __init__(self, idle_min: float = IDLE_MIN, max_min: float = MAX_MIN) -> None:
        self.idle_s = idle_min * 60
        self.max_s = max_min * 60
        self.started_at: float | None = None
        self.last_activity: float | None = None

    def begin(self, now: float) -> None:
        self.started_at = now
        self.last_activity = now

    def activity(self, now: float, extra_s: float = 0.0) -> None:
        """Something happened; with extra_s the session counts as active until then (the end of a round)."""
        at = now + extra_s
        if self.last_activity is None or at > self.last_activity:
            self.last_activity = at

    def reason_to_stop(self, now: float) -> str | None:
        if self.started_at is None:
            return None
        if now - self.started_at > self.max_s:
            return f"sessie langer dan {int(self.max_s // 60)} minuten"
        if self.last_activity is not None and now - self.last_activity > self.idle_s:
            return f"{int(self.idle_s // 60)} minuten geen ronde"
        return None


class JobSession:
    """Session control through the Jobs API, as the app's service principal (CAN_MANAGE on both jobs)."""

    TICK_S = 60
    STATUS_CACHE_S = 10.0  # /api/health asks every 5 s per screen; the jobs API need not

    def __init__(self, pipeline_job_id: int, watch_job_id: int | None, heartbeat_path: str | None) -> None:
        from databricks.sdk import WorkspaceClient

        self._w = WorkspaceClient()
        self.pipeline_job_id = pipeline_job_id
        self.watch_job_id = watch_job_id
        self.heartbeat_path = heartbeat_path
        self._brake = _Brake()
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self.last_stop_reason: str | None = None
        self._started_wall: datetime | None = None
        self._status_cache: tuple[float, bool] | None = None
        self._thread = threading.Thread(target=self._run, name="session-brake", daemon=True)
        self._thread.start()

    @classmethod
    def from_env(cls) -> "JobSession | None":
        job = os.environ.get("PIPELINE_JOB_ID", "").strip()
        if not job.isdigit():
            return None
        watch = os.environ.get("WATCH_JOB_ID", "").strip()
        return cls(int(job), int(watch) if watch.isdigit() else None, os.environ.get("HEARTBEAT_PATH") or None)

    # --- jobs API -------------------------------------------------------------------

    def _set_pause(self, job_id: int, paused: bool) -> None:
        from databricks.sdk.service.jobs import Continuous, CronSchedule, JobSettings, PauseStatus

        status = PauseStatus.PAUSED if paused else PauseStatus.UNPAUSED
        settings = self._w.jobs.get(job_id).settings
        if settings.continuous is not None:
            new = JobSettings(continuous=Continuous(pause_status=status))
        else:
            new = JobSettings(
                schedule=CronSchedule(
                    quartz_cron_expression=settings.schedule.quartz_cron_expression,
                    timezone_id=settings.schedule.timezone_id,
                    pause_status=status,
                )
            )
        self._w.jobs.update(job_id, new_settings=new)

    def _unpaused(self) -> bool:
        from databricks.sdk.service.jobs import PauseStatus

        settings = self._w.jobs.get(self.pipeline_job_id).settings
        return bool(settings.continuous and settings.continuous.pause_status == PauseStatus.UNPAUSED)

    def _active_runs(self) -> list:
        return list(self._w.jobs.list_runs(job_id=self.pipeline_job_id, active_only=True))

    def _running(self) -> bool:
        """Active = the trigger is on OR a run is still going (a deploy pauses the trigger, not the run)."""
        hit = self._status_cache
        if hit and time.monotonic() - hit[0] < self.STATUS_CACHE_S:
            return hit[1]
        active = self._unpaused() or bool(self._active_runs())
        self._status_cache = (time.monotonic(), active)
        return active

    def _read_heartbeat_start(self) -> datetime | None:
        if not self.heartbeat_path:
            return None
        try:
            data = json.loads(self._w.files.download(self.heartbeat_path).contents.read())
            return datetime.fromisoformat(data["start_ts"])
        except Exception:  # noqa: BLE001 - no heartbeat: the session counts from now
            return None

    def reconcile(self) -> str | None:
        """After a restart or redeploy: make what runs match the session in memory. Returns what it did."""
        with self._lock:
            if self._brake.started_at is not None:
                return None
            unpaused, runs = self._unpaused(), self._active_runs()
            if unpaused:
                # A session is on but this app did not start it (restart): adopt it, so the brake applies again.
                now_wall = datetime.now(timezone.utc)
                started = self._read_heartbeat_start() or now_wall
                age_s = max(0.0, (now_wall - started).total_seconds())
                self._brake.begin(time.monotonic() - age_s)
                self._brake.activity(time.monotonic())
                self._started_wall = started
                self._write_heartbeat()
                if self.watch_job_id:
                    self._set_pause(self.watch_job_id, paused=False)
                log.info("Session adopted after a restart (%.0f min old)", age_s / 60)
                return "adopted"
            if runs:
                # The trigger is paused (a deploy) but a run still goes: nobody brakes it, so stop it now.
                for run in runs:
                    self._w.jobs.cancel_run(run.run_id)
                log.info("Cancelled %d run(s) left running without a session", len(runs))
                return "cancelled"
            return None

    def _write_heartbeat(self) -> None:
        if not self.heartbeat_path or self._brake.started_at is None:
            return
        import io

        now = datetime.now(timezone.utc)
        started = self._started_wall or now
        body = json.dumps({"ts": now.isoformat(), "start_ts": started.isoformat()}).encode()
        self._w.files.upload(self.heartbeat_path, io.BytesIO(body), overwrite=True)

    # --- session ---------------------------------------------------------------------

    def status(self) -> dict:
        try:
            active = self._running()
        except Exception as exc:  # noqa: BLE001
            return {"active": None, "error": f"{type(exc).__name__}: {exc}"[:200]}
        minutes = None
        if active and self._brake.started_at is not None:
            minutes = round((time.monotonic() - self._brake.started_at) / 60, 1)
        return {
            "active": active,
            "minutes": minutes,
            "last_stop_reason": self.last_stop_reason,
            "idle_min": IDLE_MIN,
            "max_min": MAX_MIN,
        }

    def start(self) -> dict:
        with self._lock:
            self._brake.begin(time.monotonic())
            self._started_wall = datetime.now(timezone.utc)
            self.last_stop_reason = None
            self._write_heartbeat()
            # The second line first: if turning on the stand fails halfway, the watcher is already on.
            if self.watch_job_id:
                self._set_pause(self.watch_job_id, paused=False)
            self._set_pause(self.pipeline_job_id, paused=False)
            self._status_cache = None
            log.info("Session started")
        return self.status()

    def stop(self, reason: str) -> dict:
        with self._lock:
            self._set_pause(self.pipeline_job_id, paused=True)
            for run in self._w.jobs.list_runs(job_id=self.pipeline_job_id, active_only=True):
                self._w.jobs.cancel_run(run.run_id)
            if self.watch_job_id:
                self._set_pause(self.watch_job_id, paused=True)
            self._brake.started_at = None
            self.last_stop_reason = reason
            # Paused and cancelled: a cancelled run may still be TERMINATING for a few seconds; that is not a session.
            self._status_cache = (time.monotonic(), False)
            log.info("Session stopped: %s", reason)
        return self.status()

    def activity(self, extra_s: float = 0.0) -> None:
        self._brake.activity(time.monotonic(), extra_s)

    def close(self) -> None:
        self._stop.set()

    def _run(self) -> None:
        first = True
        while first or not self._stop.wait(self.TICK_S):
            first = False
            try:
                if self._brake.started_at is None:
                    self.reconcile()  # at start-up, and every minute: nothing may run without a brake
                    continue
                reason = self._brake.reason_to_stop(time.monotonic())
                if reason:
                    self.stop(reason)
                else:
                    self._write_heartbeat()
            except Exception as exc:  # noqa: BLE001 - the watcher job is the second line
                log.warning("Session brake tick failed: %s", exc)


class LocalSession:
    """For tests and a local run: the same rules, no jobs."""

    def __init__(self, idle_min: float = IDLE_MIN, max_min: float = MAX_MIN) -> None:
        self._brake = _Brake(idle_min, max_min)
        self.active = False
        self.last_stop_reason: str | None = None

    def status(self) -> dict:
        return {
            "active": self.active,
            "minutes": None,
            "last_stop_reason": self.last_stop_reason,
            "idle_min": IDLE_MIN,
            "max_min": MAX_MIN,
        }

    def start(self) -> dict:
        self.active = True
        self._brake.begin(time.monotonic())
        self.last_stop_reason = None
        return self.status()

    def stop(self, reason: str) -> dict:
        self.active = False
        self._brake.started_at = None
        self.last_stop_reason = reason
        return self.status()

    def activity(self, extra_s: float = 0.0) -> None:
        self._brake.activity(time.monotonic(), extra_s)

    def check(self, now: float) -> str | None:
        """Used by the tests: apply the brake as if the tick ran at `now` (monotonic)."""
        reason = self._brake.reason_to_stop(now)
        if reason and self.active:
            self.stop(reason)
        return reason

    def close(self) -> None:
        pass
