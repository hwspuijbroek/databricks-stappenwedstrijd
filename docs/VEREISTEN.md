# Vereisten

Loop dit na vóór je uitrolt. De uitrol zelf staat in de [README](../README.md#uitrollen).

## Vóór je uitrolt

- **Een werkruimte met Databricks Apps, Lakebase en Zerobus Ingest.** Op de Free Edition kan het: maximaal 3 apps
  en 1 Lakebase-project per account. Deze demo maakt een eigen database in een bestaand project.
- **Een Lakebase-project** met een tak (standaard `production`) en een Postgres-rol die eigenaar mag worden
  (meestal je eigen gebruiker).
- **Een SQL-warehouse** met de naam *Serverless Starter Warehouse* (de standaard op de Free Edition). Een andere
  naam: zet `warehouse_id` in de instellingen hieronder.
- **Op je laptop:** de Databricks CLI (getest met 1.30) met een profiel `free-edition`, plus `uv` en `jq`. Voor de
  tests ook Node 22.
- **De governed tag `class.name`** (persoonsgegevens) en het recht om hem toe te kennen. Ontbreekt die, dan stopt
  de uitrol bij de laatste taak (`tags`); alles daarvoor staat dan al.
- **Een organisatorcode** in `.organizer-code`, minstens 8 tekens. Alleen wie die code kent, start rondes, want
  rondes kosten compute. `tools/deploy.sh` zet hem in een secret scope.

## Instellingen per werkruimte

Wat van je werkruimte afhangt, staat niet in git maar in `.databricks/bundle/fe/variable-overrides.json`:

```json
{
  "zerobus_region": "us-east-2",
  "lakebase_project": "mijn-lakebase-project",
  "lakebase_owner_role": "mijn-postgres-rol"
}
```

`zerobus_region` is de AWS-regio van je werkruimte. De rollen in je project zie je met
`databricks postgres list-roles projects/<project>/branches/production --profile free-edition`. Ontbreekt het
bestand, dan stopt `tools/deploy.sh` vóór er iets wordt uitgerold. Een andere catalog of een ander schema kan hier
ook (`catalog`, `schema`).

## Wat elke scène nodig heeft

| Scène | Nodig | Optioneel |
|---|---|---|
| 1. Lopen | Apps, Zerobus Ingest, Lakebase, een serverless pipeline | bots (`tools/simulate.py`) voor een vol veld |
| 2. De cijfers | het dashboard en de Genie Agent, voorheen Genie Space (zitten in de bundle) | de voorbeeldhistorie, voor vragen over gisteren en vorige week |
| 3. Het verslag | AI Functions (`ai_gen`) op de warehouse | |

Status van wat de demo gebruikt, nagekeken in de docs op 5 december 2026:
- zonder preview-label: [Zerobus Ingest](https://docs.databricks.com/aws/en/ingestion/zerobus-overview),
  [Lakebase](https://docs.databricks.com/aws/en/oltp/), [metric views](https://docs.databricks.com/aws/en/metric-views/)
  (ook de window measures) en de [benchmarks van een Genie Agent](https://docs.databricks.com/aws/en/genie-agents/monitor);
- [`ai_gen`](https://docs.databricks.com/aws/en/sql/language-manual/functions/ai_gen) is Public Preview en
  "tuned for English"; wij vragen in het Nederlands, en de app toetst elke zin;
- de Zerobus-systeemtabellen op de pagina *Loopt alles goed?* zijn Beta.

Op de Free Edition geldt onder meer [één actieve pipeline per pipelinetype](https://docs.databricks.com/aws/en/getting-started/free-edition-limitations):
laat tijdens een sessie dus geen andere pipeline van hetzelfde type draaien. Zie je iets niet in je werkruimte, kijk
dan bij *Previews* of vraag je beheerder.

## Werkt het?

1. Na `tools/deploy.sh`: de laatste regels geven de app en het scorebord, en *Genie: COMPLETED*. Bij een eerste
   installatie meldt de eerste `bundle deploy` een fout op Genie en de app. Dat hoort zo: de Genie Agent heeft de
   metric view nodig, en die bestaat pas na de opzet. Het script rolt ze daarna alsnog uit.
2. `tools/demo.sh aan`, open `/stand`, en laat bots één ronde lopen:
   `uv run tools/simulate.py --lopers 8 --start --code <organisatorcode>`.
3. Na het eindsignaal staat er op het scorebord *Officiële uitslag*, met het verslag eronder.
4. `tools/demo.sh uit`.

## Als het niet werkt

| Wat je ziet | Wat er aan de hand is |
|---|---|
| De eerste `bundle deploy` meldt een fout op Genie en de app | Hoort zo bij een eerste installatie; `tools/deploy.sh` rolt ze na de opzet alsnog uit. |
| `/api/health` zegt dat Lakebase niet werkt | Het endpoint staat uit. `tools/demo.sh aan`, en geef het een minuut. |
| De uitrol stopt bij de taak `tags` | De governed tag `class.name` ontbreekt, of je mag hem niet toekennen. Alles daarvoor staat al. |
| De stand blijft leeg of loopt ver achter | De eerste ronde van een sessie start de pipeline en is trager. Op de Free Edition mag er maar één pipeline van dit type tegelijk draaien: stop een andere. |
| Een telefoon krijgt de Databricks-login | Die telefoon is niet ingelogd in de werkruimte. Apps zijn niet openbaar: log hem eerst in. |
| De stappen stoppen tijdens een ronde | Het scherm ging uit, en dan stopt de telefoon de sensor. Houd het scherm aan. |
| Een uitslag blijft *voorlopig* | De app is tijdens of na die ronde opnieuw gestart en weet niet meer welke stappen hij doorstuurde. Bij de volgende ronde is het weer goed. |

## Lokaal testen

```bash
uv sync && uv run pytest && npm test        # app, SQL-contract en stappenteller, zonder Databricks (Node 22)
STORE=memory STAND=memory ZEROBUS_SINK=memory ALLOW_OPEN=true uv run uvicorn app:app --app-dir app --port 8765
```

Open `http://localhost:8765/stand` en `http://localhost:8765/?test=1` (knoppen voor nepstappen: een laptop heeft geen
bewegingssensor). De plaatjes opnieuw tekenen: `uv run --with pillow python tools/uitgelegd.py` (Google Chrome op
macOS nodig).
