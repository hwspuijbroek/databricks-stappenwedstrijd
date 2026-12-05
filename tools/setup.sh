#!/usr/bin/env bash
# Eén SQL-bestand van dit project vanaf je laptop uitvoeren, statement voor statement, met de tekst letterlijk.
# Voor wat niet bij elke uitrol hoort, zoals de voorbeeldhistorie. Bronze, de semantische laag en de rechten
# draaien bij elke uitrol in de bundle-job stappen_opzet (tools/deploy.sh).
#
#   tools/setup.sh sql/historie.sql
#   PROFILE=x TARGET=y tools/setup.sh sql/historie.sql
set -euo pipefail

PROFILE="${PROFILE:-free-edition}"
TARGET="${TARGET:-fe}"
SQL_FILE="${1:?Geef een SQL-bestand, bijvoorbeeld sql/historie.sql}"

cd "$(dirname "$0")/.." || exit 1
command -v jq > /dev/null || { echo "jq ontbreekt (brew install jq)." >&2; exit 1; }

# Catalogus, schema en warehouse uit de bundle, zodat dit altijd hetzelfde doel raakt als de uitrol.
CONFIG=$(databricks bundle validate -t "$TARGET" --profile "$PROFILE" -o json)
var() { printf '%s' "$CONFIG" | jq -r --arg v "$1" '.variables[$v].value'; }

uv run --quiet python src/opzet/sql_stap.py "$SQL_FILE" --profile "$PROFILE" \
  --catalog "$(var catalog)" --schema "$(var schema)" --warehouse-id "$(var warehouse_id)"
