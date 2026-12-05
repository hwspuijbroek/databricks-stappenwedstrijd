#!/usr/bin/env bash
# Rem op Lakebase (Free Edition): het endpoint aan vóór een sessie, uit erna.
#
# Free Edition staat niet toe dat je de scale-to-zero aanpast (gemeten 4 december 2026: "Auto-suspend timeout cannot
# be modified for this workspace tier"); aangezet draait het endpoint tot 24 uur na het laatste gebruik. Daarom zet
# je het na de demo zelf uit. Het project wordt gedeeld (Free Edition heeft er één per account): uit = ook uit voor
# de andere database in dat project.
#
#   tools/lakebase.sh aan
#   tools/lakebase.sh uit
#   tools/lakebase.sh            # alleen de stand tonen
set -euo pipefail

PROFILE="${PROFILE:-free-edition}"
cd "$(dirname "$0")/.." || exit 1
TARGET="${TARGET:-fe}"
OVERRIDES=".databricks/bundle/$TARGET/variable-overrides.json"  # per werkruimte, niet in git (zie docs/VEREISTEN.md)
PROJECT="${PROJECT:-$(jq -r '.lakebase_project // empty' "$OVERRIDES" 2>/dev/null || true)}"
if [ -z "$PROJECT" ]; then
  echo "Geen Lakebase-project: zet lakebase_project in $OVERRIDES (zie docs/VEREISTEN.md)." >&2
  exit 1
fi
BRANCH="${BRANCH:-production}"
ENDPOINT="projects/$PROJECT/branches/$BRANCH/endpoints/primary"

case "${1:-}" in
  aan) DISABLED=false ;;
  uit) DISABLED=true ;;
  "") DISABLED="" ;;
  *) echo "Gebruik: tools/lakebase.sh [aan|uit]" >&2; exit 2 ;;
esac

if [ -n "$DISABLED" ]; then
  databricks postgres update-endpoint "$ENDPOINT" spec.disabled --json "{\"spec\": {\"disabled\": $DISABLED}}" \
    --profile "$PROFILE" > /dev/null
fi
databricks postgres get-endpoint "$ENDPOINT" --profile "$PROFILE" -o json \
  | jq -r '"Lakebase \(.name): \(if .status.disabled then "UIT" else "AAN" end) (\(.status.current_state), scale-to-zero \(.status.suspend_timeout_duration))"'
