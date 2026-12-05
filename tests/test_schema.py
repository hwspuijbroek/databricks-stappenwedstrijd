"""Zerobus never changes a table: the records the app sends must match the bronze tables exactly.

Also checks that the metric view YAML in sql/semantic.sql parses, so a typo fails here
instead of at deploy.
"""

from __future__ import annotations

import re
from pathlib import Path

import yaml
from fastapi.testclient import TestClient

import app as appmod
from session import LocalSession
from sink import MemorySink
from stand import LocalPipeline
from store import MemoryStore

SQL = Path(__file__).parent.parent / "sql"
BRONZE = (SQL / "bronze.sql").read_text(encoding="utf-8")
SEMANTIC = (SQL / "semantic.sql").read_text(encoding="utf-8")


def table_columns(table: str = "bronze_step_events") -> dict[str, str]:
    body = re.search(rf"CREATE TABLE IF NOT EXISTS \S+\.{table} \((.*?)\n\)", BRONZE, re.S).group(1)
    cols = {}
    for line in body.strip().splitlines():
        name, coltype = line.split()[:2]
        cols[name] = coltype
    return cols


def test_records_match_the_delta_tables():
    sink, joins = MemorySink(), MemorySink()
    with TestClient(
        appmod.create_app(
            store=MemoryStore(), steps_sink=sink, joins_sink=joins, stand=LocalPipeline(), session=LocalSession()
        )
    ) as c:
        rid = c.post("/api/rounds", json={"duration_s": 30}).json()["round_id"]
        pid = "33333333-aaaa-bbbb-cccc-000000000003"
        c.post("/api/join", json={"round_id": rid, "player_id": pid, "user_name": "Tim", "unit": "", "consent": True})
        c.post(f"/api/rounds/{rid}/start", json={"countdown_s": 0})
        r = c.post(
            "/api/stream",
            json={
                "event_id": "evt-schema-0001",
                "round_id": rid,
                "player_id": pid,
                "user_name": "Tim",
                "unit": "",
                "steps": 3,
                "steps_delta": 3,
                "event_time_ms": 1_796_000_000_000,
            },
        )
        assert r.status_code == 200
    for table, record in (("bronze_step_events", sink.records[0]), ("bronze_join_events", joins.records[0])):
        cols = table_columns(table)
        assert set(record) == set(cols), f"{table}: record {sorted(record)} vs table {sorted(cols)}"
        for name, value in record.items():
            expected = {"STRING": str, "BIGINT": int, "INT": int, "TIMESTAMP": int}[cols[name]]
            assert isinstance(value, expected), f"{table}.{name}: {type(value).__name__} for {cols[name]}"


def _sent_statements(text: str) -> list[str]:
    """The statements exactly as src/opzet/sql_stap.py sends them to the warehouse."""
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "sql_stap", Path(__file__).parent.parent / "src" / "opzet" / "sql_stap.py"
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.statements(text, "workspace", "stappenwedstrijd", "none")


def _metric_views() -> dict[str, dict]:
    """Every metric view in semantic.sql, parsed as sent (a tool that strips indentation broke this YAML once)."""
    views = {}
    for sent in _sent_statements(SEMANTIC):
        if "WITH METRICS" in sent:
            name = re.search(r"VIEW \S+\.(\w+)", sent).group(1)
            views[name] = yaml.safe_load(re.search(r"AS \$\$\n(.*?)\$\$", sent, re.S).group(1))
    return views


def test_metric_view_yaml_parses():
    views = _metric_views()
    assert {"wedstrijdcijfers", "metingcijfers"} <= set(views)
    for name, spec in views.items():
        assert spec.get("comment"), f"{name} has no comment (Genie needs it)"
        for item in spec["dimensions"] + spec["measures"]:
            assert item.get("comment"), f"{name}.{item['name']} has no comment (Genie needs it)"


def test_the_match_metric_view_reads_one_fact():
    # The attributes of a round, a runner and a unit are columns of the fact: no joins to aggregates of itself.
    spec = _metric_views()["wedstrijdcijfers"]
    assert spec["source"] == "workspace.stappenwedstrijd.uitslagen" and "joins" not in spec
    dims = {d["name"] for d in spec["dimensions"]}
    measures = {m["name"] for m in spec["measures"]}
    assert {"Datum", "Speeldag", "Duur", "Loper", "Soort_loper", "Unit", "Ronde_loopt_nog"} <= dims
    assert {"Stappen", "Tempo", "Beste_ronde", "Tempo_vorige_speeldag", "Sneller_dan_vorige_speeldag"} <= measures
    # One name per runner, like the measure Lopers (COUNT DISTINCT loper_id): the last nickname of that loper_id.
    assert next(d for d in spec["dimensions"] if d["name"] == "Loper")["expr"] == "source.loper"
    assert "max_by(user_name, round_started_at) OVER (PARTITION BY lid)" in SEMANTIC
    created = " ".join(s.split("\n")[0] for s in _sent_statements(SEMANTIC) if s.startswith("CREATE"))
    assert not any(f".{view} " in created for view in ("lopers", "rondes", "units")) and "DROP" not in SEMANTIC


def test_the_report_builds_on_the_personal_function():
    # One definition of a round's places, previous round and record: ronde_verslag reads ronde_persoonlijk.
    verslag = next(s for s in _sent_statements(SEMANTIC) if "FUNCTION workspace.stappenwedstrijd.ronde_verslag" in s)
    assert "FROM workspace.stappenwedstrijd.ronde_persoonlijk(ronde_verslag.ronde)" in verslag
    assert "ROW_NUMBER() OVER (ORDER BY x.stappen DESC" not in verslag


def test_window_measures_do_not_split_on_fields_derived_from_their_order():
    # Measured 4 December: with Datum in the question, the previous play day came back empty unless Datum is 'all'.
    measures = {m["name"]: m for m in _metric_views()["wedstrijdcijfers"]["measures"]}
    previous = {w["order"]: w["range"] for w in measures["Tempo_vorige_speeldag"]["window"]}
    assert previous == {"Speeldag": "trailing 1", "Datum": "all", "Week": "all", "Maand": "all"}
    # The percentage compares the play day itself (not every day in the group) with the one before.
    same_day = {w["order"]: w["range"] for w in measures["Tempo_op_de_speeldag"]["window"]}
    assert same_day == {"Speeldag": "current", "Datum": "all", "Week": "all", "Maand": "all"}
    assert "MEASURE(Tempo_op_de_speeldag)" in measures["Sneller_dan_vorige_speeldag"]["expr"]
    best = {w["order"]: w["range"] for w in measures["Hoogste_ronde_tot_nu_toe"]["window"]}
    assert best["Datum"] == "cumulative" and all(r == "all" for o, r in best.items() if o != "Datum")
    # A record holds per round length, like on the phone: only Beste_ronde carries the word.
    assert "record" in measures["Beste_ronde"]["synonyms"]
    assert all("record" not in m.get("synonyms", []) for n, m in measures.items() if n != "Beste_ronde")
