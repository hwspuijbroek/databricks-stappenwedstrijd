#!/usr/bin/env bash
# Vóór en na een demo (Free Edition): Lakebase en de app aan of uit. De pipeline hoeft niet: die draait alleen
# tijdens een sessie, en de app (met de veiligheidswacht als tweede lijn) zet hem zelf weer uit.
#
#   tools/demo.sh aan    # Lakebase-endpoint aan, app starten (± 1 minuut)
#   tools/demo.sh uit    # app stoppen, Lakebase-endpoint uit (anders draait het tot 24 uur door)
set -euo pipefail

PROFILE="${PROFILE:-free-edition}"
APP="${APP:-stappenwedstrijd}"
cd "$(dirname "$0")/.." || exit 1

case "${1:-}" in
  aan)
    tools/lakebase.sh aan
    databricks apps start "$APP" --profile "$PROFILE" -o json | jq -r '"App: \(.compute_status.state) \(.url)"'
    ;;
  uit)
    # Whatever fails on the way, Lakebase goes off at the end (otherwise it runs for up to 24 hours).
    trap 'tools/lakebase.sh uit' EXIT
    set +e
    # First the continuous stand: the app is the brake, and it is about to stop.
    JOB=$(databricks jobs list --name stappenwedstrijd-stand-continu --profile "$PROFILE" -o json | jq -r '.[0].job_id // empty')
    if [ -n "$JOB" ]; then
      databricks jobs update --json "{\"job_id\": $JOB, \"new_settings\": {\"continuous\": {\"pause_status\": \"PAUSED\"}}}" --profile "$PROFILE" > /dev/null
      databricks jobs cancel-all-runs --job-id "$JOB" --profile "$PROFILE" > /dev/null && echo "Stand: gepauzeerd, runs geannuleerd"
    fi
    databricks apps stop "$APP" --profile "$PROFILE" -o json | jq -r '"App: \(.compute_status.state)"'
    ;;
  *) echo "Gebruik: tools/demo.sh aan|uit" >&2; exit 2 ;;
esac
