"""Platform contracts that need no Databricks: the expectations match the rejection rules, bronze stays append-only,
gold reads silver, and the alerts only run during a session (paused schedule, after the brake, behind the session
condition, with a timeout)."""

from __future__ import annotations

import json
import re
from pathlib import Path

import yaml

ROOT = Path(__file__).parent.parent
PIPELINE = ROOT / "src" / "pipeline" / "transformations"
CHECKED = (PIPELINE / "silver.sql").read_text(encoding="utf-8")
GOLD = (PIPELINE / "gold.sql").read_text(encoding="utf-8")
JOBS = yaml.safe_load((ROOT / "resources" / "jobs.yml").read_text(encoding="utf-8"))["resources"]["jobs"]
ALERTS = yaml.safe_load((ROOT / "resources" / "alerts.yml").read_text(encoding="utf-8"))["resources"]["alerts"]
DASHBOARD = json.loads((ROOT / "dashboards" / "stappenwedstrijd.lvdash.json").read_text(encoding="utf-8"))


def _case_reasons() -> list[str]:
    """The rejection reasons in the CASE, as the text they start with (the count rule adds the number)."""
    case = re.search(r"CASE(.*?)END AS afkeurreden", CHECKED, re.S).group(1)
    reasons = []
    for then in re.findall(r"THEN (.+)", case):
        literal = re.search(r"'([^']+)'", then).group(1)
        reasons.append(literal.rstrip(": "))
    return reasons


def _constraints() -> dict[str, str]:
    return dict(re.findall(r"CONSTRAINT (\w+)\s+EXPECT \((.+?)\),?\n", CHECKED))


def test_every_rejection_reason_has_exactly_one_expectation():
    reasons = _case_reasons()
    constraints = _constraints()
    assert len(reasons) == 5 and len(constraints) == 5
    for reason in reasons:
        matching = [name for name, expr in constraints.items() if f"'{reason}'" in expr]
        assert len(matching) == 1, f"{reason!r}: expectations {matching}"


def test_expectations_only_read_the_reason_and_never_drop():
    # WARN only: the quarantine keeps the update with its reason, and silver gets exactly the accepted updates.
    assert "ON VIOLATION" not in CHECKED
    for name, expr in _constraints().items():
        assert expr.startswith("afkeurreden IS NULL OR "), f"{name} must pass every accepted update"


def test_alerts_never_run_on_their_own_schedule():
    for key, alert in ALERTS.items():
        assert alert["schedule"]["pause_status"] == "PAUSED", f"{key} would wake the warehouse every day"
        assert "{{QUERY_RESULT_TABLE}}" in alert["custom_description"]


def test_each_alert_evaluates_a_column_its_query_returns():
    # A readable alias with spaces must match the evaluated column exactly, or the alert errors during a session.
    for key, alert in ALERTS.items():
        column = alert["evaluation"]["source"]["name"]
        assert f"AS `{column}`" in alert["query_text"], f"{key}: no column {column!r} in the query"


def test_alert_tasks_run_after_the_brake_and_only_during_a_session():
    tasks = {t["task_key"]: t for t in JOBS["stappen_wacht"]["tasks"]}
    assert "depends_on" not in tasks["wacht"], "the brake must never wait for anything"
    condition = tasks["sessie_loopt"]
    assert condition["depends_on"] == [{"task_key": "wacht"}]
    assert condition["condition_task"] == {
        "op": "EQUAL_TO",
        "left": "{{tasks.wacht.values.sessie_loopt}}",
        "right": "ja",
    }, "the alerts may only run while a session runs (otherwise they wake the warehouse)"
    alert_tasks = [t for t in tasks.values() if "alert_task" in t]
    assert {re.search(r"alerts\.(\w+)\.id", t["alert_task"]["alert_id"]).group(1) for t in alert_tasks} == set(ALERTS)
    for t in alert_tasks:
        assert t["depends_on"] == [{"task_key": "sessie_loopt", "outcome": "true"}]
        assert 0 < t["timeout_seconds"] <= 600


def test_the_watch_sets_the_session_value_it_is_read_by():
    watch = (ROOT / "src" / "wacht" / "veiligheidswacht.py").read_text(encoding="utf-8")
    assert 'key="sessie_loopt"' in watch and '"ja" if sessie_loopt else "nee"' in watch


def test_the_pipeline_is_sql_only_and_gold_reads_silver():
    # One straight line: bronze -> silver (and silver_rejected) -> gold. No Python, no AUTO CDC, no skipChangeCommits.
    assert sorted(p.name for p in PIPELINE.iterdir()) == ["gold.sql", "silver.sql"]
    assert "FROM STREAM(bronze_step_events)" in CHECKED
    assert "CREATE VIEW gold_standings" in GOLD and "FROM silver_step_events" in GOLD
    # A round is (round_id, round_started_at): a new Lakebase database numbers its rounds from 1 again.
    assert "GROUP BY round_id, round_started_at, player_id" in GOLD
    assert "AUTO CDC" not in CHECKED + GOLD and "skipChangeCommits" not in CHECKED + GOLD


def test_bronze_is_append_only_and_nothing_writes_to_it():
    bronze = (ROOT / "sql" / "bronze.sql").read_text(encoding="utf-8")
    assert bronze.count("'delta.appendOnly' = 'true'") == 2
    for path in [*(ROOT / "sql").glob("*.sql"), *(ROOT / "tools").glob("*")]:
        if path.is_file():
            text = path.read_text(encoding="utf-8", errors="ignore")
            for verb in ("DELETE FROM", "UPDATE ", "MERGE INTO", "TRUNCATE", "INSERT INTO", "INSERT OVERWRITE"):
                assert not re.search(rf"{verb}\s*\S*bronze_", text), f"{path.name} writes to bronze ({verb})"


def test_alerts_and_dashboard_never_copy_the_rules():
    # The five rules live in the pipeline only (the CASE); the plain reasons in the view metingen. A copied list would
    # silently show 0 forever after a renamed reason.
    queries = [a["query_text"] for a in ALERTS.values()] + [
        "".join(d.get("queryLines") or [d.get("query", "")]) for d in DASHBOARD["datasets"]
    ]
    for q in queries:
        for reason in _case_reasons():
            assert f"'{reason}'" not in q, f"rule {reason!r} copied into {q[:80]!r}"


def test_the_genie_agent_is_the_race_only_and_ready():
    # The checks Genie's own readiness scan uses: one source, every configured column described, short instructions
    # without SQL, enough example SQL and benchmarks, and every benchmark answered by SQL.
    genie = yaml.safe_load((ROOT / "resources" / "genie.yml").read_text(encoding="utf-8"))
    space = genie["resources"]["genie_spaces"]["stappen_genie"]["serialized_space"]
    views = space["data_sources"]["metric_views"]
    assert [v["identifier"].split(".")[-1] for v in views] == ["wedstrijdcijfers"]
    assert "metingcijfers" not in json.dumps(space)
    assert all(c.get("description") for v in views for c in v["column_configs"])
    text = "".join(x for t in space["instructions"]["text_instructions"] for x in t["content"])
    assert 50 < len(text) < 2000 and not re.search(r"\b(SELECT|FROM|WHERE|GROUP BY)\b", text)
    assert len(space["instructions"]["example_question_sqls"]) >= 8
    benchmarks = space["benchmarks"]["questions"]
    assert len(benchmarks) >= 10 and all(b["answer"][0]["format"] == "SQL" for b in benchmarks)
