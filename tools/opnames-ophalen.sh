#!/usr/bin/env bash
# Haal de opnames van /opname uit het Unity Catalog-volume naar tests/opnames (bestaande blijven staan).
set -euo pipefail
PROFILE="${PROFILE:-free-edition}"
SRC="${SRC:-dbfs:/Volumes/workspace/stappenwedstrijd/sessie/opnames}"
cd "$(dirname "$0")/.." || exit 1
mkdir -p tests/opnames
databricks fs cp -r "$SRC" tests/opnames --profile "$PROFILE"
ls -1 tests/opnames/*.json 2>/dev/null | wc -l | xargs echo "opnames in tests/opnames:"
