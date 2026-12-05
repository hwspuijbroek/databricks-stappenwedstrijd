#!/usr/bin/env bash
# Uitrollen. Alles staat in de bundle (databricks.yml en resources/); dit script zet de stappen in de goede
# volgorde en doet wat niet in een bundle hoort:
#   0. rem: een lopende continue stand stoppen (een deploy pauzeert de trigger, maar stopt geen lopende run)
#   1. de organisatorcode in een secret scope, uit .organizer-code. Niet in de bundle: een secret scope in de bundle
#      beheert zijn hele toegangslijst, en de bundle kan daar de service principal van de app niet in zetten
#      (CLI 1.30, 4 december 2026: de verwijzing blijft letterlijk staan). Dan verloor de app zijn leesrecht.
#   2. bundle deploy: schema, volume, Lakebase-database, pipeline, jobs, dashboard, Genie, app
#   3. bundle run stappen_opzet: bronze-tabellen -> pipeline-run -> semantische laag -> toetsen, rechten -> tags
#   4. alleen bij een eerste installatie: de Genie-ruimte leest de metric view uit stap 3, en de app verwijst
#      naar Genie; die twee kunnen in stap 2 dus nog niet. Nu: nog een bundle deploy, en de rechten opnieuw.
#   5. app starten, en een rooktest: Genie moet een vraag beantwoorden
#
#   tools/deploy.sh                # profiel free-edition, target fe
#   PROFILE=x TARGET=y tools/deploy.sh
set -euo pipefail

PROFILE="${PROFILE:-free-edition}"
TARGET="${TARGET:-fe}"

cd "$(dirname "$0")/.." || exit 1
grep -q '^  name: stappenwedstrijd$' databricks.yml || { echo "Dit is niet de bundle stappenwedstrijd." >&2; exit 1; }
command -v jq > /dev/null || { echo "jq ontbreekt (brew install jq)." >&2; exit 1; }

# De organisatorcode is verplicht: zonder code weigert de app rondes en sessies (die kosten compute).
CODE="$(tr -d '[:space:]' < .organizer-code 2>/dev/null || true)"
if [ "${#CODE}" -lt 8 ]; then
  echo "Zet eerst een organisatorcode van minstens 8 tekens in .organizer-code (staat niet in git)." >&2
  exit 1
fi

# De instellingen uit de bundle zelf; stopt hier als variable-overrides.json of het profiel niet klopt.
CONFIG=$(databricks bundle validate -t "$TARGET" --profile "$PROFILE" -o json)
var() { printf '%s' "$CONFIG" | jq -r --arg v "$1" '.variables[$v].value'; }
CATALOG=$(var catalog); SCHEMA=$(var schema); APP=$(var app_name); SCOPE=$(var secret_scope)
# Ids van wat al is uitgerold; leeg als het (nog) niet bestaat.
summary() { { databricks bundle summary -t "$TARGET" --profile "$PROFILE" -o json 2> /dev/null || echo '{}'; } | jq -r "$1 // empty"; }

if databricks tables get "$CATALOG.$SCHEMA.wedstrijdcijfers" --profile "$PROFILE" > /dev/null 2>&1; then
  FIRST=0
else
  FIRST=1
  echo "Eerste installatie: $CATALOG.$SCHEMA.wedstrijdcijfers bestaat nog niet."
fi

echo "== 0/5 rem: geen continue stand tijdens de uitrol"
STAND_JOB=$(summary '.resources.jobs.stappen_stand.id')
if [ -n "$STAND_JOB" ]; then
  databricks jobs cancel-all-runs --job-id "$STAND_JOB" --profile "$PROFILE"
fi
PIPELINE_ID=$(summary '.resources.pipelines.stappen_pipeline.id')
if [ -n "$PIPELINE_ID" ]; then
  databricks pipelines stop "$PIPELINE_ID" --profile "$PROFILE" > /dev/null
fi

echo "== 1/5 organisatorcode in secret scope $SCOPE"
if ! databricks secrets list-scopes --profile "$PROFILE" -o json | jq -e --arg s "$SCOPE" '.[] | select(.name == $s)' > /dev/null; then
  databricks secrets create-scope "$SCOPE" --profile "$PROFILE"
fi
printf '%s' "$CODE" | databricks secrets put-secret "$SCOPE" organizer-code --profile "$PROFILE"

echo "== 2/5 bundle deploy"
if [ "$FIRST" = 0 ]; then
  databricks bundle deploy -t "$TARGET" --profile "$PROFILE"
elif ! databricks bundle deploy -t "$TARGET" --profile "$PROFILE"; then
  # Alleen verder als de opzet-job er staat; Genie en de app volgen in stap 4.
  if [ -z "$(summary '.resources.jobs.stappen_opzet.id')" ]; then
    echo "De deploy mislukte, en niet alleen op de Genie-ruimte of de app. Zie de melding hierboven." >&2
    exit 1
  fi
  echo "   Verwacht bij een eerste installatie: Genie en de app volgen in stap 4."
fi

echo "== 3/5 opzet: bronze, pipeline-run, semantische laag, toetsen, rechten, tags"
databricks bundle run stappen_opzet -t "$TARGET" --profile "$PROFILE"

if [ "$FIRST" = 1 ]; then
  echo "== 4/5 eerste installatie: Genie, app en de rechten van de app"
  databricks bundle deploy -t "$TARGET" --profile "$PROFILE"
  databricks bundle run stappen_opzet --only rechten -t "$TARGET" --profile "$PROFILE"
else
  echo "== 4/5 (alleen bij een eerste installatie)"
fi

echo "== 5/5 app starten"
databricks bundle run stappen_app -t "$TARGET" --profile "$PROFILE"

echo "== rooktest Genie: een vraag moet een antwoord geven (een fout in de instellingen meldt de uitrol niet)"
SPACE_ID=$(summary '.resources.genie_spaces.stappen_genie | (.space_id // .id)')
if [ -n "$SPACE_ID" ]; then
  STATUS=$(databricks genie start-conversation "$SPACE_ID" "Hoeveel rondes zijn er gelopen?" \
    --profile "$PROFILE" -o json | jq -r '.status // empty')
  echo "   Genie: $STATUS"
  if [ "$STATUS" != "COMPLETED" ]; then
    echo "LET OP: Genie beantwoordt geen vragen ($STATUS). Kijk in de Genie-ruimte naar de foutmelding." >&2
  fi
fi

databricks apps get "$APP" --profile "$PROFILE" -o json | jq -r '"App: \(.url)\nScorebord: \(.url)/stand"'
