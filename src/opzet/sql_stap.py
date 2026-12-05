"""Run one SQL file of this project on a SQL warehouse, statement by statement, with the text exactly as written.

Two callers:
- the bundle job `stappen_opzet` (resources/jobs.yml): bronze tables, semantic layer and the app's rights, in order,
  with a pipeline run in between. In a job the workspace credentials come from the run itself.
- tools/setup.sh, from a laptop with a CLI profile, for an optional file such as the sample history.

The placeholders {catalog}, {schema} and {app_sp} are filled in after a strict check of the values. Without an app
service principal (the app does not exist yet on a first install) the GRANT statements are skipped.

Why not a SQL file task: GRANT does not take IDENTIFIER() for the table or the principal, and the YAML of a metric
view cannot hold a parameter at all, so the catalog, schema and app principal have to be filled in as text. Why on
the SQL warehouse and not spark.sql in this task: the warehouse is where this SQL is read afterwards (the app,
Genie, the dashboard) and where it was proven; this task only reads the file and sends the statements. Why not
`databricks experimental aitools tools query`: it strips the indentation of every line, which breaks that YAML.

    uv run python src/opzet/sql_stap.py sql/historie.sql --profile free-edition --warehouse-id <id>
"""

from __future__ import annotations

import argparse
import re
import sys
import time

_NAME = re.compile(r"[A-Za-z0-9_]+")  # catalog and schema: the SQL does not quote them
_PRINCIPAL = re.compile(r"[A-Za-z0-9\-]+")  # an application id; the SQL quotes it with backticks
MAX_STATEMENT_S = 600  # never wait more than ten minutes for one statement


def statements(text: str, catalog: str, schema: str, app_sp: str) -> list[str]:
    """Fill in the placeholders, drop comment lines, split on ';' at a line end. Without an app SP: no GRANTs."""
    for name, value, pattern in (
        ("catalog", catalog, _NAME),
        ("schema", schema, _NAME),
        ("app_sp", app_sp, _PRINCIPAL),
    ):
        if not pattern.fullmatch(value):
            sys.exit(f"ongeldige waarde voor {name}: {value!r}")
    text = text.replace("{catalog}", catalog).replace("{schema}", schema).replace("{app_sp}", app_sp)
    text = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("--"))
    out = []
    for stmt in re.split(r";\s*\n", text):
        stmt = stmt.strip().rstrip(";")
        if stmt and not (app_sp == "none" and stmt.upper().startswith("GRANT")):
            out.append(stmt)
    return out


def run(w, warehouse_id: str, stmt: str) -> None:
    from databricks.sdk.service.sql import ExecuteStatementRequestOnWaitTimeout, StatementState

    r = w.statement_execution.execute_statement(
        statement=stmt,
        warehouse_id=warehouse_id,
        wait_timeout="50s",
        on_wait_timeout=ExecuteStatementRequestOnWaitTimeout.CONTINUE,
    )
    deadline = time.monotonic() + MAX_STATEMENT_S
    while r.status and r.status.state in (StatementState.PENDING, StatementState.RUNNING):
        if time.monotonic() > deadline:
            w.statement_execution.cancel_execution(r.statement_id)
            sys.exit(f"Afgebroken: het statement liep langer dan {MAX_STATEMENT_S // 60} minuten.")
        time.sleep(2)
        r = w.statement_execution.get_statement(r.statement_id)
    if not r.status or r.status.state != StatementState.SUCCEEDED:
        message = r.status.error.message if r.status and r.status.error else str(r.status)
        sys.exit(f"Mislukt: {message}")


def app_service_principal(w, app_name: str) -> str:
    """The client id of the app's service principal, or 'none' when the app does not exist yet."""
    from databricks.sdk.errors import NotFound

    try:
        return w.apps.get(app_name).service_principal_client_id or "none"
    except NotFound:
        return "none"


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("file")
    p.add_argument("--catalog", default="workspace")
    p.add_argument("--schema", default="stappenwedstrijd")
    p.add_argument("--warehouse-id", required=True)
    p.add_argument("--app-name", help="app whose service principal gets the GRANTs; without it no GRANT runs")
    p.add_argument("--profile", help="CLI profile (laptop); in a job the run's own credentials are used")
    args = p.parse_args()

    from databricks.sdk import WorkspaceClient

    w = WorkspaceClient(profile=args.profile) if args.profile else WorkspaceClient()
    app_sp = app_service_principal(w, args.app_name) if args.app_name else "none"
    if args.app_name and app_sp == "none":
        print(f"App {args.app_name} bestaat nog niet: de GRANT-regels sla ik over (eerste installatie).")
    with open(args.file, encoding="utf-8") as f:
        todo = statements(f.read(), args.catalog, args.schema, app_sp)
    for stmt in todo:
        print(f"-> {stmt.splitlines()[0][:100]}", flush=True)
        run(w, args.warehouse_id, stmt)
    print(f"Klaar: {args.file} ({len(todo)} statements)")


if __name__ == "__main__":
    main()
