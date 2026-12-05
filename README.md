# Stappenwedstrijd

![De stappenwedstrijd op Databricks, uitgelegd: één stap van telefoon tot scorebord](docs/uitgelegd.gif)

Telefoons als stappentellers, een ranglijst op het grote scherm, en na elke ronde een verslag en vragen aan je
data. Een Databricks-demo die je in je eigen werkruimte uitrolt, ook op de Free Edition.

*In English: a step race on Databricks. Phones count steps in the browser; a Databricks App is the gateway and
pushes every update through Zerobus Ingest into an append-only bronze table; a Lakeflow pipeline in two SQL files
checks each update (silver) and keeps the standings as a view (gold); Lakebase holds rounds and sign-ups. One
semantic layer in Unity Catalog (metric views and SQL functions) feeds the dashboard, Genie, the phone message and
an `ai_gen` round report whose every sentence is checked against its fact. Deployed as code with one script,
proven from zero. The docs are in Dutch.*

## Drie scènes

1. **Lopen.** Scan de QR-code met een telefoon die in je werkruimte is ingelogd, meld je aan en loop. Elke stap
   gaat via Zerobus naar Delta, de pipeline controleert hem, en de ranglijst schuift mee. Na het eindsignaal wordt
   de uitslag *officieel*, zodra het lakehouse de laatste stap heeft.
2. **De cijfers.** Het dashboard en Genie lezen dezelfde metric view. Vraag "wie was gisteren de beste loper?" en je
   krijgt het antwoord met de SQL erbij.
3. **Het verslag.** `ai_gen` zet de feiten van de ronde in zinnen, en de app toetst elke zin aan zijn eigen feit.
   Die toets is bewust streng: met alleen "elk getal met zijn woord" kwamen 8 van de 20 bekende foute zinnen door,
   en bij de bouw kwamen 407 van de 408 AI-zinnen er wel door. Op elke telefoon staat een vast bericht over je eigen
   vooruitgang, zonder AI.

Draaiboek, met waarom het zo gebouwd is: [draaiboek/DEMO.md](draaiboek/DEMO.md). Technische plaat:
[architectuur](docs/architectuur.png).

## Uitrollen

Eerst de [vereisten](docs/VEREISTEN.md) (een paar instellingen per werkruimte). Dan:

```bash
printf '%s' 'kies-een-eigen-code' > .organizer-code   # organisatorcode, minstens 8 tekens, niet in git
tools/deploy.sh                                       # bundle, opzet, toetsen, app
tools/setup.sh sql/historie.sql                       # optioneel: drie weken voorbeeldrondes van bots
```

**Aan, uit en opruimen.** `tools/demo.sh aan` vóór een demo, `tools/demo.sh uit` erna, ook na een uitrol
(`tools/deploy.sh` laat de app aan staan). Alles weg, ook brons en de Lakebase-database: `databricks bundle destroy`
en `databricks secrets delete-scope stappenwedstrijd --profile free-edition`.

**Kosten.** Alles is serverless, en na `tools/demo.sh uit` draait er niets. De Free Edition kost niets; boven het
dagquotum stopt de compute tot de volgende dag. [sql/kosten.sql](sql/kosten.sql) laat het verbruik per dag zien.

## Wat zit erin

| Je ziet | Onder de motorkap |
|---|---|
| Telefoonpagina en scorebord | **Databricks Apps**: de gateway, met een eigen service principal; houdt geen stand bij |
| Stappen in een tiende seconde vastgelegd | **Zerobus Ingest** naar `bronze_step_events` (alleen toevoegen) |
| Eerlijk geteld, fouten apart | **Lakeflow Spark Declarative Pipelines**: silver en `silver_rejected`, expectations per regel |
| De live stand | `gold_standings`: een view, de hoogste telling per loper per ronde |
| Rondes en aanmelden, direct | **Lakebase** (Postgres) |
| Dashboard, Genie, verslag, bericht | **Unity Catalog**: het feit `uitslagen`, metric views en vier functies; tags op persoonsgegevens |
| Twee mails als het misgaat | **SQL-alerts**, alleen tijdens een sessie |
| Alles als code | **Declarative Automation Bundle** plus [tools/deploy.sh](tools/deploy.sh); catalog en schema zijn instelbaar |

## Gemeten (Free Edition, 5 december 2026)

- **Van nul uitgerold** met `bundle destroy` en één keer `tools/deploy.sh`. De stappen in brons zijn daarna
  teruggezet, en de pipeline rekende precies dezelfde stand uit als vóór het weggooien: 116 uitslagen (een loper in een ronde), 16.947 stappen.
- **Zerobus bevestigt een stap in ± 0,1 s.** Het scorebord loopt p50 7 s en p95 ± 10 s achter, en zegt dat ook.
  Een uitslag is ± 7 s na het eindsignaal officieel. De eerste ronde van een sessie is trager (de pipeline start).
- **Genie** haalt 23 van de 24 vaste vragen (de ingebouwde benchmarks, drie runs op rij), en `sql/toetsen.sql`
  toetst de semantische laag bij elke uitrol.

## Grenzen

- **Databricks Apps zijn niet openbaar**: een eigen telefoon komt op de Databricks-login. Lopers gebruiken daarom
  telefoons die vooraf zijn ingelogd, en elk daarvan draagt een volledige werkruimtesessie van wie inlogde (met
  jouw account: een beheerderssessie). Houd ze bij je en log na afloop uit.
- *Officieel* betekent: goud heeft de laatste stap die de app voor Zerobus in de rij zette. Gaat een stap daarna in de
  app verloren, dan merkt de uitslag dat niet.
- De app-SP heeft `CAN_MANAGE` op twee jobs, om ze te pauzeren. Die jobs draaien als wie uitrolt, dus een SP die ze
  mag bewerken, kan code draaien als die persoon. In productie: een eigen service principal met `run_as`.
- Het dashboard toont de data met de rechten van wie uitrolt (`embed_credentials`).
- Een bijnaam wissen (persoonsgegeven): in beide bronstabellen `delta.appendOnly` uit, verwijderen en weer aan; de
  pipeline volledig verversen; `VACUUM` draaien (een Delta-DELETE laat de oude bestanden staan tot dan); en de
  aanmelding in Lakebase (`stappen.players`) verwijderen.
- De stappenteller zit binnen 10 % van een getelde loop (de tests bewaken dat), telt te weinig bij heel snel lopen,
  en stopt als het scherm uitgaat.

[CI](.github/workflows/tests.yml) draait lint en tests bij elke push naar `main` en elke pull request; lokaal
testen staat in de [vereisten](docs/VEREISTEN.md#lokaal-testen). De plaatjes staan in [docs/](docs/), ook een
staande versie voor sociale media. Licentie: [MIT](LICENSE). Geïnspireerd door **Zerostream** (`databricks/tmm`) en
de blog *Building a Near-Real-Time Application with Zerobus Ingest and Lakebase* (Databricks, 6 maart 2026); er is
geen code van overgenomen.
