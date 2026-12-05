"""Veiligheidswacht (rem, tweede lijn): zet de continue stand uit als de app weg is of de sessie te lang loopt.

Draait elk kwartier als serverless job, alleen tijdens een sessie (de app zet hem aan bij de start).
De eerste lijn is de app zelf (10 minuten geen ronde, of 60 minuten sessie). Deze wacht vangt op wat de
app niet kan: een app die gestopt of gecrasht is. Regels:
1. De app schrijft elke minuut een hartslag. Is die ouder dan 10 minuten, dan stopt de stand.
2. Loopt de sessie langer dan 70 minuten, dan ook.
3. Een run van de stand die langer dan 70 minuten loopt, wordt gestopt.
Loopt er daarna niets meer, dan pauzeert de wacht zichzelf, zodat hij buiten een sessie geen compute kost.
Daarna zet hij de taakwaarde sessie_loopt (ja/nee): de alert-taken na deze taak draaien alleen bij ja.

Parameters (uit de bundle): <job-id van de stand> <job-id van deze wacht> <pad van de hartslag>
"""

import json
import sys
import time
from datetime import datetime, timezone

from databricks.sdk import WorkspaceClient
from databricks.sdk.errors import NotFound
from databricks.sdk.service.jobs import Continuous, CronSchedule, JobSettings, PauseStatus

MAX_HARTSLAG_MINUTEN = 10
MAX_SESSIE_MINUTEN = 70
MAX_RUN_MINUTEN = 70

STAND_JOB, WACHT_JOB, HARTSLAG = int(sys.argv[1]), int(sys.argv[2]), sys.argv[3]
w = WorkspaceClient()


def pauzeer(job_id: int) -> None:
    s = w.jobs.get(job_id).settings
    if s.continuous is not None:
        w.jobs.update(job_id, new_settings=JobSettings(continuous=Continuous(pause_status=PauseStatus.PAUSED)))
    elif s.schedule is not None:
        w.jobs.update(
            job_id,
            new_settings=JobSettings(
                schedule=CronSchedule(
                    quartz_cron_expression=s.schedule.quartz_cron_expression,
                    timezone_id=s.schedule.timezone_id,
                    pause_status=PauseStatus.PAUSED,
                )
            ),
        )


def staat_aan(job_id: int) -> bool:
    s = w.jobs.get(job_id).settings
    return bool(s.continuous and s.continuous.pause_status == PauseStatus.UNPAUSED)


def zet_taakwaarde(sessie_loopt: bool) -> None:
    """Voor de alert-taken na deze taak: alleen als de sessie nog loopt (anders maken ze de warehouse wakker)."""
    try:
        from databricks.sdk.runtime import dbutils

        dbutils.jobs.taskValues.set(key="sessie_loopt", value="ja" if sessie_loopt else "nee")
    except Exception as exc:  # noqa: BLE001 - outside a job run there are no task values; the brake already ran
        print(f"Taakwaarde sessie_loopt niet gezet ({exc}); de rem hierboven is wel uitgevoerd, de alerts slaan over.")


def lees_hartslag() -> tuple[float, float]:
    """(minuten sinds de laatste hartslag, minuten sinds de start van de sessie). Ontbreekt hij: (inf, inf).
    Andere fouten twee keer opnieuw; blijft het mislukken, dan geldt de app als weg (veilige kant)."""
    for poging in range(3):
        try:
            data = json.loads(w.files.download(HARTSLAG).contents.read())
            nu = datetime.now(timezone.utc)
            laatste = datetime.fromisoformat(data["ts"])
            start = datetime.fromisoformat(data.get("start_ts", data["ts"]))
            return (nu - laatste).total_seconds() / 60, (nu - start).total_seconds() / 60
        except NotFound:
            return float("inf"), float("inf")
        except Exception as exc:  # noqa: BLE001
            print(f"Hartslag lezen mislukt (poging {poging + 1}): {exc}")
            time.sleep(10)
    return float("inf"), float("inf")


nu_ms = int(time.time() * 1000)
hartslag_min, sessie_min = lees_hartslag()
app_weg = hartslag_min > MAX_HARTSLAG_MINUTEN or sessie_min > MAX_SESSIE_MINUTEN
runs = list(w.jobs.list_runs(job_id=STAND_JOB, active_only=True))
te_lang = any(r.start_time and (nu_ms - r.start_time) > MAX_RUN_MINUTEN * 60_000 for r in runs)

if (app_weg and (runs or staat_aan(STAND_JOB))) or te_lang:
    pauzeer(STAND_JOB)
    for r in runs:
        w.jobs.cancel_run(r.run_id)
    reden = "app weg of sessie te lang" if app_weg else f"run langer dan {MAX_RUN_MINUTEN} min"
    print(f"Stand: {reden}; gepauzeerd en {len(runs)} run(s) geannuleerd.")
    runs = []

sessie_loopt = bool(runs or staat_aan(STAND_JOB))
if not sessie_loopt:
    pauzeer(WACHT_JOB)
    print("Niets actief; de veiligheidswacht pauzeert zichzelf.")
else:
    print(f"Sessie loopt (hartslag {hartslag_min:.1f} min oud, sessie {sessie_min:.1f} min).")
zet_taakwaarde(sessie_loopt)
