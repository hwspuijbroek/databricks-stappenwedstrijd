-- The semantic layer for Genie, the dashboard, the app and the AI report: one fact (uitslagen), the measurements
-- (metingen), two metric views and four functions. The app's read grants are in sql/rechten.sql, the tags in
-- sql/tags.sql, the checks in sql/toetsen.sql. Runs as task 'semantisch' of the bundle job stappen_opzet, after the
-- pipeline run (gold_standings must exist). All views: always current, no extra pipeline step, and the data is small.
-- Time: Dutch time via from_utc_timestamp, which assumes a session in UTC (the warehouse default).
--
-- The rules of the race, as Genie and the comments use them:
-- 1. A step counts when the runner had signed up and the update arrived at most 5 s after the end signal and passed
--    the five rules (see metingen). The final count is the highest counted count.
-- 2. A result is official when the lakehouse has the last update Zerobus took for that round; the app decides that
--    (green tick on the scoreboard). A round that is still running shows its current count.
-- 3. Compare steps only between rounds of the same length; compare days on pace (steps per minute).
-- 4. A bot is a computer runner on the same path; only Telefoon is a real runner. Sample history is a kind of round
--    (voorbeeld), not a kind of runner: the same bots walk live and in the sample history.

-- Sample history: made-up results of bots, filled by sql/historie.sql (optional). Created empty here, so the fact
-- always works; same columns as gold_standings.
CREATE TABLE IF NOT EXISTS {catalog}.{schema}.sample_history (
  round_id         BIGINT    COMMENT 'Negatief: voorbeeldhistorie.',
  round_started_at TIMESTAMP COMMENT 'Start van de verzonnen ronde (UTC).',
  player_id        STRING    COMMENT 'Id van de bot.',
  steps            BIGINT    COMMENT 'Eindstand van de bot in die ronde.',
  received_at      TIMESTAMP COMMENT 'Einde van de verzonnen ronde (UTC).',
  user_name        STRING    COMMENT 'Naam van de bot (op -bot).',
  unit             STRING    COMMENT 'Unit van de bot.',
  source           STRING    COMMENT 'Altijd historie.',
  round_duration_s INT       COMMENT 'Duur van de ronde in seconden.'
)
COMMENT 'Voorbeeldhistorie: verzonnen uitslagen van acht bots over drie weken (negatieve rondes, namen op -bot), gevuld door sql/historie.sql. Geen echte metingen.';

-- The fact: one row per runner per round, the final count from gold_standings plus the sample history.
CREATE OR REPLACE VIEW {catalog}.{schema}.uitslagen (
  ronde          COMMENT 'Nummer van de ronde (uit Lakebase); hoger is later; negatief is voorbeeldhistorie. Samen met startmoment de sleutel van een ronde (een nieuwe Lakebase-database begint weer bij 1).',
  startmoment    COMMENT 'Start van de ronde volgens de gateway (UTC).',
  loper_id       COMMENT 'Wie als loper telt: de telefoon (deelnemer_id); bij bots en voorbeeldhistorie de bijnaam.',
  deelnemer_id   COMMENT 'Id van de deelname op die telefoon, of van die bot.',
  bijnaam        COMMENT 'Bijnaam in die ronde, met toestemming opgegeven bij de aanmelding (persoonsgegeven).',
  loper          COMMENT 'De bijnaam van die loper: de laatst gebruikte, één per loper_id, ook als iemand van bijnaam wisselde (persoonsgegeven).',
  unit           COMMENT 'Unit of team; zonder unit als die niet is ingevuld (telt dan niet mee als unit).',
  bron           COMMENT 'live_web = telefoon, simulator = bot, historie = voorbeeldhistorie.',
  soort_loper    COMMENT 'Telefoon (een echte loper) of Bot (een computerloper, via dezelfde weg; ook de lopers van de voorbeeldhistorie).',
  soort_ronde    COMMENT 'live (telefoons of bots via Zerobus) of voorbeeld (voorbeeldhistorie).',
  stappen        COMMENT 'Eindstand: de hoogste getelde stand van die loper in die ronde. Een meting telt als de loper aangemeld was en hij uiterlijk 5 s na het eindsignaal binnen was (zie metingen).',
  duur_s         COMMENT 'Duur van de ronde in seconden. Vergelijk stappen alleen tussen rondes van gelijke duur; tussen dagen op tempo.',
  duur           COMMENT 'Duur in gewone taal, zoals 1 minuut of 2 minuten. Records en vorige ronde gelden per duur.',
  datum          COMMENT 'Dag van de ronde in Nederlandse tijd.',
  speeldag       COMMENT 'Speeldag: 1 is de eerste dag waarop gelopen is, 2 de volgende dag waarop gelopen is, enzovoort (dagen zonder rondes tellen niet).',
  starttijd      COMMENT 'Start van de ronde in Nederlandse tijd.',
  dagdeel        COMMENT 'Ochtend (6-12 uur), middag (12-18), avond (18-24) of nacht (0-6), Nederlandse tijd.',
  loopt_nog      COMMENT 'Waar zolang de ronde nog loopt (tot 5 s na het eindsignaal): dan is de stand een tussenstand.',
  laatste_meting COMMENT 'Laatste meting van die loper die de pipeline verwerkte (UTC); bij gelijke stand gaat wie er het eerst was voor.'
)
COMMENT 'Eindstand per loper per ronde (het feit van de wedstrijd), uit gold_standings plus de voorbeeldhistorie. Een ronde die nog loopt, staat er met de tussenstand in; of een uitslag officieel is, beslist de app. Bron van de metric view wedstrijdcijfers en van de functies.'
AS
WITH r AS (
  SELECT round_id, round_started_at, player_id, steps, received_at, user_name, unit, source, round_duration_s
  FROM {catalog}.{schema}.gold_standings
  UNION ALL
  SELECT round_id, round_started_at, player_id, steps, received_at, user_name, unit, source, round_duration_s
  FROM {catalog}.{schema}.sample_history
),
t AS (
  SELECT *,
         from_utc_timestamp(round_started_at, 'Europe/Amsterdam') AS nl,
         CASE WHEN source = 'live_web' THEN player_id ELSE user_name END AS lid
  FROM r
)
SELECT
  round_id,
  round_started_at,
  lid,
  player_id,
  user_name,
  max_by(user_name, round_started_at) OVER (PARTITION BY lid),
  CASE WHEN unit = '' THEN 'zonder unit' ELSE unit END,
  source,
  CASE WHEN source = 'live_web' THEN 'Telefoon' ELSE 'Bot' END,
  CASE WHEN source = 'historie' THEN 'voorbeeld' ELSE 'live' END,
  steps,
  round_duration_s,
  CASE WHEN round_duration_s = 60 THEN '1 minuut'
       WHEN round_duration_s % 60 = 0 THEN concat(CAST(round_duration_s DIV 60 AS STRING), ' minuten')
       ELSE concat(CAST(round_duration_s AS STRING), ' seconden') END,
  to_date(nl),
  CAST(DENSE_RANK() OVER (ORDER BY to_date(nl)) AS INT),
  CAST(nl AS TIMESTAMP_NTZ),
  CASE WHEN hour(nl) < 6 THEN 'nacht' WHEN hour(nl) < 12 THEN 'ochtend' WHEN hour(nl) < 18 THEN 'middag' ELSE 'avond' END,
  current_timestamp() < timestampadd(SECOND, round_duration_s + 5, round_started_at),
  received_at
FROM t;

-- The measurements: one row per step update, counted or not, with the reason in plain language.
CREATE OR REPLACE VIEW {catalog}.{schema}.metingen (
  meting_id    COMMENT 'Unieke id van de meting (een stap-update van een telefoon of bot).',
  ronde        COMMENT 'Nummer van de ronde volgens de meting zelf.',
  deelnemer_id COMMENT 'Id van de deelname op die telefoon, of van die bot.',
  bijnaam      COMMENT 'Bijnaam (persoonsgegeven). Noem namen alleen als iemand naar zichzelf vraagt.',
  bron         COMMENT 'live_web = telefoon, simulator = bot.',
  soort_loper  COMMENT 'Telefoon (een echte loper) of Bot (een computerloper).',
  stappen      COMMENT 'De stand die de telefoon meldde in deze meting (loopt op tijdens een ronde).',
  ontvangen    COMMENT 'Wanneer de gateway de meting ontving (UTC).',
  datum        COMMENT 'Dag waarop de meting binnenkwam, Nederlandse tijd.',
  uitkomst     COMMENT 'meegeteld of niet meegeteld.',
  regel        COMMENT 'Bij niet meegeteld: de regel die niet gehaald werd (aangemeld, niet_voor_de_start, niet_na_het_einde, tijd_klopt, telling_kan), dezelfde namen als de expectations in de pipeline.',
  reden        COMMENT 'Bij niet meegeteld: de reden in gewone taal. Een niet meegetelde meting is geen valsspelen; meestal kwam hij net voor de aanmelding of na het einde binnen.',
  verwerkt_s   COMMENT 'Bij meegeteld: seconden van ontvangen tot verwerkt in de pipeline (silver).'
)
COMMENT 'Elke stap-meting die binnenkwam, meegeteld of niet meegeteld, met de reden. Zerobus levert minstens een keer: een meting die eerst niet meetelde en daarna wel, telt als meegeteld. Bron van de metric view metingcijfers.'
AS
SELECT event_id, round_id, player_id, user_name, source,
       CASE source WHEN 'live_web' THEN 'Telefoon' ELSE 'Bot' END,
       steps, received_at, to_date(from_utc_timestamp(received_at, 'Europe/Amsterdam')), 'meegeteld',
       CAST(NULL AS STRING), CAST(NULL AS STRING), timestampdiff(MILLISECOND, received_at, verwerkt_op) / 1000.0
-- Zerobus delivers at least once: every event_id counts once.
FROM (SELECT *, row_number() OVER (PARTITION BY event_id ORDER BY received_at) AS nr
      FROM {catalog}.{schema}.silver_step_events) s
WHERE s.nr = 1
UNION ALL
SELECT event_id, round_id, player_id, user_name, source,
       CASE source WHEN 'live_web' THEN 'Telefoon' ELSE 'Bot' END,
       steps, received_at, to_date(from_utc_timestamp(received_at, 'Europe/Amsterdam')), 'niet meegeteld',
       CASE WHEN startswith(afkeurreden, 'onmogelijke telling') THEN 'telling_kan'
            ELSE CASE afkeurreden WHEN 'geen aanmelding' THEN 'aangemeld' WHEN 'voor de start' THEN 'niet_voor_de_start'
                                  WHEN 'na het einde' THEN 'niet_na_het_einde' WHEN 'tijd in de toekomst' THEN 'tijd_klopt' END END,
       CASE WHEN startswith(afkeurreden, 'onmogelijke telling') THEN 'meer stappen dan een mens kan zetten'
            ELSE CASE afkeurreden WHEN 'geen aanmelding' THEN 'kwam binnen vóór de aanmelding' WHEN 'voor de start' THEN 'kwam binnen vóór de start'
                                  WHEN 'na het einde' THEN 'kwam binnen na het einde' WHEN 'tijd in de toekomst' THEN 'klok van de telefoon liep voor' END END,
       CAST(NULL AS DOUBLE)
FROM (SELECT *, row_number() OVER (PARTITION BY event_id ORDER BY received_at) AS nr
      FROM {catalog}.{schema}.silver_rejected) a
WHERE a.nr = 1
  AND NOT EXISTS (SELECT 1 FROM {catalog}.{schema}.silver_step_events v WHERE v.event_id = a.event_id);

-- The metric view of the race: one definition of steps, rounds, runners, pace and records, for Genie and the
-- dashboard. Window measures only where they hold for every grouping (measured 4 December 2026): the best round so far
-- (by date) and the pace against the previous play day (by play day, a dense number). Fields derived from the date
-- (week, month, play day) are in the window as 'all', otherwise they split it (as the documentation asks for
-- derived fields).
CREATE OR REPLACE VIEW {catalog}.{schema}.wedstrijdcijfers
WITH METRICS
LANGUAGE YAML
AS $$
version: 1.1
source: {catalog}.{schema}.uitslagen
comment: "De stappenwedstrijd. Een rij is een loper in een ronde (de eindstand). Een stap telt als de loper aangemeld was en de meting uiterlijk 5 seconden na het eindsignaal binnen was; de eindstand is de hoogste getelde stand. Of een uitslag officieel is, beslist de app (groen vinkje op het scorebord); een ronde die nog loopt, staat er met de tussenstand in (Ronde loopt nog). Vergelijk stappen alleen tussen rondes van gelijke duur; vergelijk dagen op tempo (stappen per minuut). Soort loper: Telefoon is een echte loper, Bot een computerloper via dezelfde weg. Soort ronde: live, of voorbeeld (de voorbeeldhistorie). Datum, week en maand zijn in Nederlandse tijd. Beheer: wie de bundle uitrolt."
dimensions:
  - name: Datum
    expr: source.datum
    comment: "Dag van de ronde in Nederlandse tijd."
    synonyms: [dag, datum, wanneer]
  - name: Week
    expr: "CAST(DATE_TRUNC('WEEK', source.datum) AS DATE)"
    comment: "Maandag van de week van de ronde (weken beginnen op maandag)."
    synonyms: [week]
  - name: Maand
    expr: "CAST(DATE_TRUNC('MONTH', source.datum) AS DATE)"
    comment: "Eerste dag van de maand van de ronde."
    synonyms: [maand]
  - name: Speeldag
    expr: source.speeldag
    comment: "Speeldag: 1 is de eerste dag waarop gelopen is, 2 de volgende dag waarop gelopen is, enzovoort. De vorige speeldag is de laatste eerdere dag waarop gelopen is (niet altijd gisteren)."
    display_name: "Speeldag (nummer)"
    synonyms: [speeldag, wedstrijddag]
  - name: Starttijd
    expr: source.starttijd
    comment: "Starttijd van de ronde in Nederlandse tijd."
    synonyms: [tijdstip, starttijd, hoe laat]
  - name: Uur
    expr: HOUR(source.starttijd)
    comment: "Uur van de dag waarop de ronde startte (0 tot 23), Nederlandse tijd."
    synonyms: [uur, tijd van de dag]
  - name: Dagdeel
    expr: source.dagdeel
    comment: "Ochtend, middag, avond of nacht (Nederlandse tijd)."
    synonyms: [dagdeel, ochtend, middag, avond]
  - name: Ronde
    expr: source.ronde
    comment: "Nummer van de ronde; hoger is later. Negatief is voorbeeldhistorie."
    synonyms: [ronde, wedstrijd, race]
  - name: Duur
    expr: source.duur
    comment: "Duur van de ronde in gewone taal (1 minuut, 2 minuten). Records en de vorige ronde gelden per duur: zet Duur erbij als je stappen of records vergelijkt."
    synonyms: [duur, lengte, hoe lang]
  - name: Soort_ronde
    expr: source.soort_ronde
    comment: "live (telefoons of bots, via Zerobus) of voorbeeld (de voorbeeldhistorie, om vragen over eerdere dagen te kunnen tonen). Zonder voorbeeldhistorie: Soort ronde = live."
    display_name: "Soort ronde"
    synonyms: [soort ronde, live, voorbeeld]
  - name: Ronde_loopt_nog
    expr: source.loopt_nog
    comment: "Waar zolang de ronde nog loopt: dan is de stand een tussenstand. Tel voor een uitslag alleen afgelopen rondes."
    display_name: "Ronde loopt nog"
    synonyms: [loopt nog, tussenstand, bezig]
  - name: Loper
    expr: source.loper
    comment: "Bijnaam van de loper (de laatst gebruikte: één naam per loper, net als de maat Lopers). Namen op -bot zijn computerlopers."
    synonyms: [naam, deelnemer, persoon, speler, bijnaam]
  - name: Soort_loper
    expr: source.soort_loper
    comment: "Telefoon is een echte loper, Bot een computerloper via dezelfde weg. Bots tellen mee in de stand, tenzij je naar echte lopers vraagt. Voorbeeldhistorie is een soort ronde (Soort ronde = voorbeeld)."
    display_name: "Soort loper"
    synonyms: [type, soort, echte loper, mens, telefoon, bot]
  - name: Unit
    expr: source.unit
    comment: "Unit of team van de loper; zonder unit als die niet is ingevuld."
    synonyms: [team, groep, afdeling, ploeg]
  - name: Telt_als_unit
    expr: source.unit <> 'zonder unit'
    comment: "Waar voor een echte unit; zonder unit doet niet mee in de uitslag per unit."
    display_name: "Telt als unit"
    synonyms: [echte unit]
measures:
  - name: Stappen
    expr: SUM(source.stappen)
    comment: "Totaal aantal getelde stappen (eindstanden opgeteld over rondes en lopers)."
    synonyms: [stappen, totaal, gelopen, score]
  - name: Rondes
    expr: COUNT(DISTINCT source.ronde, source.startmoment)
    comment: "Aantal gelopen rondes."
    synonyms: [aantal rondes, wedstrijden]
  - name: Lopers
    expr: COUNT(DISTINCT source.loper_id)
    comment: "Aantal verschillende lopers (een telefoon, of een bot met dezelfde naam, telt een keer)."
    synonyms: [deelnemers, aantal lopers, hoeveel mensen]
  - name: Deelnames
    expr: COUNT(1)
    comment: "Aantal keren dat iemand een ronde liep."
  - name: Gemiddeld_per_ronde
    expr: MEASURE(Stappen) / MEASURE(Deelnames)
    comment: "Gemiddeld aantal stappen per loper per ronde. Alleen eerlijk tussen rondes van gelijke duur; vergelijk anders het tempo."
    display_name: "Gemiddeld per ronde"
    format:
      type: number
      decimal_places:
        type: exact
        places: 1
    synonyms: [gemiddeld, gemiddelde]
  - name: Stappen_per_loper
    expr: MEASURE(Stappen) / MEASURE(Lopers)
    comment: "Stappen per loper: eerlijk vergelijken tussen units van verschillende grootte."
    display_name: "Stappen per loper"
    format:
      type: number
      decimal_places:
        type: exact
        places: 1
    synonyms: [per loper, naar verhouding, eerlijk, per persoon]
  - name: Beste_ronde
    expr: MAX(source.stappen)
    comment: "Hoogste aantal stappen van een loper in een ronde: het record. Een record geldt per duur (zoals op de telefoon): zet Duur erbij."
    display_name: "Beste ronde"
    synonyms: [record, beste prestatie, hoogste score]
  - name: Eindstand_bereikt
    expr: MIN(source.laatste_meting)
    comment: "Wanneer de loper zijn eindstand bereikte (UTC). Bij gelijke stand wint wie er het eerst was, net als op het scorebord: sorteer op Stappen aflopend en dan hierop oplopend."
    display_name: "Eindstand bereikt"
    synonyms: [eerst binnen, wie was eerst]
  - name: Tempo
    expr: CAST(try_divide(SUM(source.stappen) * 60, SUM(source.duur_s)) AS DOUBLE)
    comment: "Stappen per minuut, gewogen over de gelopen rondes. Eerlijk tussen rondes van verschillende duur."
    display_name: "Tempo (stappen per minuut)"
    format:
      type: number
      decimal_places:
        type: exact
        places: 0
    synonyms: [snelheid, tempo, cadans, stappen per minuut, snelst]
  - name: Hoogste_ronde_tot_nu_toe
    expr: MAX(source.stappen)
    window:
      - order: Datum
        range: cumulative
        semiadditive: last
      - order: Week
        range: all
        semiadditive: last
      - order: Maand
        range: all
        semiadditive: last
      - order: Speeldag
        range: all
        semiadditive: last
    comment: "De beste ronde tot en met die dag (zet Datum in de vraag): hoe groeide de beste ronde van een loper, een unit of iedereen. Per duur, net als het record: zet Duur erbij. Niet per ronde vragen."
    display_name: "Hoogste ronde tot nu toe"
    synonyms: [hoogste tot nu toe, beste tot dan toe]
  - name: Tempo_op_de_speeldag
    expr: CAST(try_divide(SUM(source.stappen) * 60, SUM(source.duur_s)) AS DOUBLE)
    window:
      - order: Speeldag
        range: current
        semiadditive: last
      - order: Datum
        range: all
        semiadditive: last
      - order: Week
        range: all
        semiadditive: last
      - order: Maand
        range: all
        semiadditive: last
    comment: "Tempo (stappen per minuut) op de speeldag zelf; zonder Speeldag in de vraag: op de laatste speeldag van die loper, unit of groep. De tegenhanger van Tempo vorige speeldag."
    display_name: "Tempo op de speeldag"
    format:
      type: number
      decimal_places:
        type: exact
        places: 0
    synonyms: [tempo vandaag, tempo deze speeldag]
  - name: Tempo_vorige_speeldag
    expr: CAST(try_divide(SUM(source.stappen) * 60, SUM(source.duur_s)) AS DOUBLE)
    window:
      - order: Speeldag
        range: trailing 1
        semiadditive: last
      - order: Datum
        range: all
        semiadditive: last
      - order: Week
        range: all
        semiadditive: last
      - order: Maand
        range: all
        semiadditive: last
    comment: "Tempo (stappen per minuut) op de vorige speeldag: de laatste eerdere dag waarop gelopen is. Zet Speeldag in de vraag. Leeg als die loper, unit of groep toen niet liep. Niet per ronde vragen."
    display_name: "Tempo vorige speeldag"
    format:
      type: number
      decimal_places:
        type: exact
        places: 0
    synonyms: [tempo vorige keer, tempo vorige speeldag]
  - name: Sneller_dan_vorige_speeldag
    expr: CAST(try_divide((MEASURE(Tempo_op_de_speeldag) - MEASURE(Tempo_vorige_speeldag)) * 100, MEASURE(Tempo_vorige_speeldag)) AS DOUBLE)
    comment: "Hoeveel procent sneller (of, negatief, langzamer) het tempo op de speeldag was dan op de vorige speeldag; zonder Speeldag in de vraag: de laatste speeldag van die loper, unit of groep. Op tempo, omdat rondes niet even lang zijn. Noem altijd beide tempo's en de datums erbij."
    display_name: "Sneller dan de vorige speeldag (%)"
    format:
      type: number
      decimal_places:
        type: exact
        places: 0
    synonyms: [vooruitgang, sneller, langzamer, verbetering, beter dan gisteren]
  - name: Stappen_alle_units
    expr: SUM(source.stappen)
    window:
      - order: Unit
        range: all
        semiadditive: last
    comment: "De stappen van alle units samen, binnen de rest van de vraag (met Telt als unit = waar: alleen de echte units): de noemer van het aandeel."
    display_name: "Stappen van alle units"
  - name: Aandeel
    expr: CAST(try_divide(MEASURE(Stappen) * 100, MEASURE(Stappen_alle_units)) AS DOUBLE)
    comment: "Aandeel van een unit in alle stappen (zet Unit in de vraag), binnen de gekozen dag en lopers; met Telt als unit = waar tellen de echte units samen 100 procent."
    display_name: "Aandeel in de stappen (%)"
    format:
      type: number
      decimal_places:
        type: exact
        places: 1
    synonyms: [aandeel, deel van het totaal, naar verhouding]
$$;

-- De metric view van de metingen: hoeveel metingen er binnenkwamen, hoeveel niet meetelden en waarom.
CREATE OR REPLACE VIEW {catalog}.{schema}.metingcijfers
WITH METRICS
LANGUAGE YAML
AS $$
version: 1.1
source: {catalog}.{schema}.metingen
comment: "Elke stap-meting die binnenkwam, meegeteld of niet meegeteld, met de reden. Een niet meegetelde meting is geen valsspelen: meestal kwam hij net voor de aanmelding of na het einde binnen. Noem namen alleen als iemand naar zichzelf vraagt. Nul niet meegeteld is normaal. Beheer: wie de bundle uitrolt."
dimensions:
  - name: Datum
    expr: datum
    comment: "Dag waarop de meting binnenkwam, Nederlandse tijd."
    synonyms: [dag, datum, wanneer]
  - name: Ronde
    expr: ronde
    comment: "Nummer van de ronde volgens de meting."
    synonyms: [ronde]
  - name: Uitkomst
    expr: uitkomst
    comment: "meegeteld of niet meegeteld."
    synonyms: [geteld, meegeteld, niet meegeteld]
  - name: Reden
    expr: reden
    comment: "Waarom een meting niet meetelde, in gewone taal: kwam binnen vóór de aanmelding, vóór de start of na het einde, de klok van de telefoon liep voor, of meer stappen dan een mens kan zetten."
    synonyms: [reden, waarom]
  - name: Soort_loper
    expr: soort_loper
    comment: "Telefoon (een echte loper) of Bot (een computerloper)."
    display_name: "Soort loper"
    synonyms: [type, soort, telefoon, bot]
  - name: Bijnaam
    expr: bijnaam
    comment: "Bijnaam van de loper. Noem namen alleen als iemand naar zichzelf vraagt."
    synonyms: [naam, loper, ik, mijn]
measures:
  - name: Metingen
    expr: COUNT(1)
    comment: "Aantal metingen dat binnenkwam."
    synonyms: [metingen, updates, aantal metingen]
  - name: Niet_meegeteld
    expr: COUNT(1) FILTER (WHERE uitkomst = 'niet meegeteld')
    comment: "Aantal metingen dat niet meetelde (zie Reden). Nul is normaal."
    display_name: "Niet meegeteld"
    synonyms: [niet meegeteld, afgekeurd, niet geteld, telde niet]
  - name: Niet_meegeteld_pct
    expr: CAST(try_divide(MEASURE(Niet_meegeteld) * 100, MEASURE(Metingen)) AS DOUBLE)
    comment: "Percentage van de metingen dat niet meetelde."
    display_name: "Niet meegeteld (%)"
    format:
      type: number
      decimal_places:
        type: exact
        places: 1
    synonyms: [aandeel niet meegeteld]
  - name: Verwerkingstijd
    expr: PERCENTILE(verwerkt_s, 0.95)
    comment: "Seconden waarbinnen 19 van de 20 meegetelde metingen verwerkt waren (van ontvangen tot verwerkt in de pipeline). Het doel voor het scorebord is 30 s."
    display_name: "Verwerkt: 19 van de 20 binnen (s)"
    format:
      type: number
      decimal_places:
        type: exact
        places: 1
    synonyms: [verwerkingstijd, vertraging, hoe snel]
$$;

-- Fixed functions for questions that are not a plain sum. Genie uses them as trusted answers. Arguments are text
-- with a default: Genie does not support a DATE argument (measured 4 December 2026: INVALID_CERTIFIED_ANSWER_FUNCTION
-- ... argument type is not supported: date), and without a day the functions pick the last play day themselves, so
-- "who improved most?" has one fixed meaning.

-- Progress per runner: a thin function on the window measures of wedstrijdcijfers. The calculation lives in the
-- metric view; the function only picks the day and fixes the grouping (per runner and play day, the one grouping
-- where those measures hold). On pace, because rounds differ in length; the previous play day is the race's (who did
-- not walk then is not in it).
CREATE OR REPLACE FUNCTION {catalog}.{schema}.vooruitgang(
  dag  STRING DEFAULT NULL COMMENT 'De speeldag die je vergelijkt met de vorige speeldag, als jjjj-mm-dd (Nederlandse tijd). Leeg (standaard): de laatste speeldag, meestal vandaag.',
  bots STRING DEFAULT 'ja' COMMENT 'ja (standaard): iedereen, ook bots; nee: alleen echte lopers met een telefoon.'
)
RETURNS TABLE (loper STRING, unit STRING, tempo INT, tempo_vorige_speeldag INT, sneller_pct INT, vorige_speeldag DATE)
COMMENT 'Alleen voor vooruitgang per loper: wie ging het meest vooruit, of liep sneller dan de vorige speeldag. Niet voor wie de beste of snelste loper was (gebruik daarvoor de metric view wedstrijdcijfers). Geeft het tempo (stappen per minuut) op de speeldag tegenover de vorige speeldag van de wedstrijd (de laatste eerdere dag waarop gelopen is); op tempo, omdat rondes niet even lang zijn. Snelste vooruitgang eerst. Zonder dag: de laatste speeldag.'
RETURN
  WITH keuze AS (
    -- Genie geeft tekstargumenten soms met aanhalingstekens erin door: die en spaties eraf.
    SELECT coalesce(try_to_date(trim(BOTH '\'' FROM trim(vooruitgang.dag))),
                    (SELECT max(datum) FROM {catalog}.{schema}.uitslagen)) AS d,
           lower(trim(BOTH '\'' FROM trim(coalesce(vooruitgang.bots, 'ja')))) NOT IN ('nee', 'no', 'false', '0', 'n') AS met_bots
  ),
  dagen AS (SELECT DISTINCT datum, speeldag FROM {catalog}.{schema}.uitslagen),
  units AS (SELECT loper, max_by(unit, startmoment) AS unit FROM {catalog}.{schema}.uitslagen GROUP BY loper),
  m AS (
    SELECT Loper AS loper, Soort_loper AS soort, Speeldag AS speeldag,
           MEASURE(Tempo_op_de_speeldag) AS tempo, MEASURE(Tempo_vorige_speeldag) AS vorige,
           MEASURE(Sneller_dan_vorige_speeldag) AS sneller
    FROM {catalog}.{schema}.wedstrijdcijfers
    GROUP BY Loper, Soort_loper, Speeldag
  )
  SELECT m.loper, u.unit, CAST(round(m.tempo) AS INT), CAST(round(m.vorige) AS INT), CAST(round(m.sneller) AS INT), v.datum
  FROM m
  CROSS JOIN keuze k
  JOIN dagen g ON g.speeldag = m.speeldag AND g.datum = k.d
  JOIN dagen v ON v.speeldag = m.speeldag - 1
  LEFT JOIN units u ON u.loper = m.loper
  WHERE m.vorige IS NOT NULL AND (k.met_bots OR m.soort = 'Telefoon')
  ORDER BY m.sneller DESC;

-- Units compared: per unit the pace on the play day against the previous play day, and the share of the steps that
-- day, from the window measures of wedstrijdcijfers. Only real units. Two questions to the metric view (with and
-- without bots), because the choice must apply before the window.
CREATE OR REPLACE FUNCTION {catalog}.{schema}.unit_vergelijking(
  dag  STRING DEFAULT NULL COMMENT 'De speeldag die je vergelijkt met de vorige speeldag, als jjjj-mm-dd (Nederlandse tijd). Leeg (standaard): de laatste speeldag, meestal vandaag. Beter dan gisteren: leeg laten.',
  bots STRING DEFAULT 'ja' COMMENT 'ja (standaard): iedereen, ook bots; nee: alleen echte lopers met een telefoon.'
)
RETURNS TABLE (unit STRING, tempo INT, tempo_vorige_speeldag INT, sneller_pct INT, aandeel_pct INT, vorige_speeldag DATE)
COMMENT 'Alleen voor units vergelijken met de vorige speeldag, of naar verhouding (aandeel in de stappen). Niet voor welke unit het snelst liep of een ronde won (gebruik daarvoor de metric view wedstrijdcijfers). Geeft per unit op de speeldag het tempo (stappen per minuut) tegenover de vorige speeldag van de wedstrijd (met de datum), hoeveel procent sneller, en het aandeel van de unit in alle stappen van die dag (echte units samen 100 procent, op afronding na). Snelste verbetering eerst. Zonder dag: de laatste speeldag.'
RETURN
  WITH keuze AS (
    SELECT coalesce(try_to_date(trim(BOTH '\'' FROM trim(unit_vergelijking.dag))),
                    (SELECT max(datum) FROM {catalog}.{schema}.uitslagen)) AS d,
           lower(trim(BOTH '\'' FROM trim(coalesce(unit_vergelijking.bots, 'ja')))) NOT IN ('nee', 'no', 'false', '0', 'n') AS met_bots
  ),
  dagen AS (SELECT DISTINCT datum, speeldag FROM {catalog}.{schema}.uitslagen),
  m AS (
    SELECT true AS met_bots, Unit AS unit, Speeldag AS speeldag,
           MEASURE(Tempo_op_de_speeldag) AS tempo, MEASURE(Tempo_vorige_speeldag) AS vorige,
           MEASURE(Sneller_dan_vorige_speeldag) AS sneller, MEASURE(Aandeel) AS aandeel
    FROM {catalog}.{schema}.wedstrijdcijfers
    WHERE Telt_als_unit
    GROUP BY Unit, Speeldag
    UNION ALL
    SELECT false, Unit, Speeldag, MEASURE(Tempo_op_de_speeldag), MEASURE(Tempo_vorige_speeldag),
           MEASURE(Sneller_dan_vorige_speeldag), MEASURE(Aandeel)
    FROM {catalog}.{schema}.wedstrijdcijfers
    WHERE Telt_als_unit AND Soort_loper = 'Telefoon'
    GROUP BY Unit, Speeldag
  )
  SELECT m.unit, CAST(round(m.tempo) AS INT), CAST(round(m.vorige) AS INT), CAST(round(m.sneller) AS INT),
         CAST(round(m.aandeel) AS INT), v.datum
  FROM m
  CROSS JOIN keuze k
  JOIN dagen g ON g.speeldag = m.speeldag AND g.datum = k.d
  LEFT JOIN dagen v ON v.speeldag = m.speeldag - 1
  WHERE m.met_bots = k.met_bots
  ORDER BY m.sneller DESC NULLS LAST, m.aandeel DESC;

-- After a round: per runner their own comparison (for the personal message on the phone; the app asks for it once per
-- round, not per phone), and the base of ronde_verslag. A runner is loper_id: the phone, or for bots the name. A round
-- number that occurs more than once (a new Lakebase database numbers from 1 again) means the latest round with it.
CREATE OR REPLACE FUNCTION {catalog}.{schema}.ronde_persoonlijk(
  ronde STRING DEFAULT NULL COMMENT 'Nummer van de ronde. Leeg (standaard): de laatste gelopen ronde.'
)
RETURNS TABLE (ronde BIGINT, player_id STRING, loper STRING, type STRING, unit STRING, stappen BIGINT, plek INT, lopers INT,
               vorige_ronde_stappen BIGINT, record_voor_deze_ronde BIGINT, rondes_eerder INT, beste_ronde_gisteren BIGINT,
               startmoment TIMESTAMP, duur_s INT, laatste_meting TIMESTAMP)
COMMENT 'Per loper van een ronde: stappen en plek, vergeleken met de eigen vorige ronde, het eigen record tot deze ronde en de eigen beste ronde van de dag ervoor, steeds alleen rondes van dezelfde duur. Zonder ronde: de laatste gelopen ronde.'
RETURN
  WITH keuze AS (
    SELECT coalesce(try_cast(trim(BOTH '\'' FROM trim(ronde_persoonlijk.ronde)) AS BIGINT),
                    (SELECT max_by(ronde, startmoment) FROM {catalog}.{schema}.uitslagen WHERE ronde > 0)) AS r
  ),
  ronde_rijen AS (
    SELECT x.*
    FROM {catalog}.{schema}.uitslagen x JOIN keuze k ON x.ronde = k.r
    QUALIFY x.startmoment = max(x.startmoment) OVER ()
  ),
  deze AS (
    SELECT x.ronde, x.deelnemer_id, x.loper_id, x.bijnaam, x.soort_loper, x.unit, x.stappen, x.startmoment, x.datum,
           x.duur_s, x.laatste_meting,
           -- The same order as the scoreboard: most steps, then who got there first, then the name.
           CAST(ROW_NUMBER() OVER (ORDER BY x.stappen DESC, x.laatste_meting, x.bijnaam) AS INT) AS plek,
           CAST(COUNT(*) OVER () AS INT) AS lopers
    FROM ronde_rijen x
  ),
  eerder AS (
    SELECT d.loper_id,
           max_by(e.stappen, e.startmoment)                                     AS vorige,
           max(e.stappen)                                                       AS record,
           CAST(count(*) AS INT)                                                AS n,
           max(CASE WHEN e.datum = date_sub(d.datum, 1) THEN e.stappen END)     AS gisteren
    FROM deze d
    -- Only rounds of the same length: a 2-minute round is not a record after a 1-minute one.
    JOIN {catalog}.{schema}.uitslagen e ON e.loper_id = d.loper_id AND e.startmoment < d.startmoment
                                       AND e.duur_s = d.duur_s
    GROUP BY d.loper_id
  )
  SELECT d.ronde, d.deelnemer_id, d.bijnaam, d.soort_loper, d.unit, d.stappen, d.plek, d.lopers,
         e.vorige, e.record, coalesce(e.n, 0), e.gisteren, d.startmoment, d.duur_s, d.laatste_meting
  FROM deze d LEFT JOIN eerder e ON e.loper_id = d.loper_id
  ORDER BY d.plek, d.bijnaam;

-- The report of a round: fixed, checked facts; ai_gen turns them into a few sentences after the round
-- (app/verslag.py), and Genie can use the function for questions about a round. It builds on ronde_persoonlijk (the
-- same round, places, previous round and record). No subqueries on steps that depend on the argument (Databricks does
-- not allow that in a function: UNSUPPORTED_SUBQUERY_EXPRESSION_CATEGORY, measured 4 December 2026); window functions
-- do the same. Every relation is already in the sentence (uitleg), with its own word before every number; the app
-- checks the AI against it.
CREATE OR REPLACE FUNCTION {catalog}.{schema}.ronde_verslag(
  ronde STRING DEFAULT NULL COMMENT 'Nummer van de ronde. Leeg (standaard): de laatste gelopen ronde.'
)
RETURNS TABLE (ronde BIGINT, feit STRING, wie STRING, unit STRING, waarde DOUBLE, ter_vergelijking DOUBLE, uitleg STRING)
COMMENT 'Alleen voor een samenvatting of verslag van een ronde (wat gebeurde er, vat samen). Niet voor alleen de winnaar of de winnende unit (gebruik daarvoor de metric view wedstrijdcijfers). De feiten van een ronde voor een kort verslag: winnaar (met de stappen van nummer twee), winnende unit (met stappen per loper), gemiddeld per loper tegenover eerdere rondes van dezelfde duur, persoonlijke records (met het oude record) en de grootste sprong tegenover de eigen vorige ronde van dezelfde duur. Zonder ronde: de laatste gelopen ronde.'
RETURN
  WITH p AS (
    SELECT d.ronde, d.loper, d.unit, d.stappen, d.plek, d.startmoment, d.duur_s,
           d.vorige_ronde_stappen AS vorige, d.record_voor_deze_ronde AS record, d.rondes_eerder AS n,
           MAX(CASE WHEN d.plek > 1 THEN d.stappen END) OVER ()                                     AS tweede,
           -- On a tie: did the winner reach that count first (the scoreboard's order)?
           MAX(CASE WHEN d.plek = 1 THEN d.laatste_meting END) OVER ()
             < MAX(CASE WHEN d.plek = 2 THEN d.laatste_meting END) OVER ()                         AS eerst_binnen,
           ROW_NUMBER() OVER (ORDER BY CASE WHEN d.vorige_ronde_stappen IS NOT NULL AND d.stappen > d.vorige_ronde_stappen
                                            THEN d.stappen - d.vorige_ronde_stappen END DESC NULLS LAST,
                                       d.loper)                                                    AS sprong_rang
    FROM {catalog}.{schema}.ronde_persoonlijk(ronde_verslag.ronde) d
  ),
  units AS (
    SELECT unit, SUM(stappen) AS s, COUNT(*) AS l, ROW_NUMBER() OVER (ORDER BY SUM(stappen) DESC, unit) AS rang
    FROM p WHERE unit <> 'zonder unit' GROUP BY unit
  ),
  eerdere_rondes AS (
    SELECT AVG(e.stappen) AS g
    FROM {catalog}.{schema}.uitslagen e
    JOIN (SELECT min(startmoment) AS start, min(duur_s) AS duur FROM p) i
      ON e.startmoment < i.start AND e.duur_s = i.duur
  ),
  -- Each fact carries a finished Dutch sentence (uitleg): every relation is worked out here (the lead, a tie, more or
  -- less than before, 'nipt' or 'ruim'), and every number has its own word right before it, a different one within
  -- a fact (met/van, samen, gemiddeld/toen, naar/was, plus). The app checks each AI line against that sentence
  -- (app/verslag.py, checked_lines); a language model does not calculate reliably (4 December 2026).
  -- Whole numbers without ',0'; '1 stap', otherwise 'stappen'.
  feiten AS (
    SELECT 1 AS volgorde, 'winnaar' AS feit, loper AS wie, unit, CAST(stappen AS DOUBLE) AS waarde,
           CAST(tweede AS DOUBLE) AS ter_vergelijking,
           concat(CASE WHEN unit = 'zonder unit' THEN loper ELSE concat(loper, ' (', unit, ')') END, ' won',
                  CASE WHEN tweede IS NULL OR stappen = tweede THEN ''
                       WHEN stappen - tweede <= 2 THEN ' nipt'
                       WHEN (stappen - tweede) * 10 >= stappen THEN ' ruim'
                       ELSE '' END,
                  ' met ', stappen, CASE WHEN stappen = 1 THEN ' stap' ELSE ' stappen' END,
                  CASE WHEN tweede IS NULL THEN '.'
                       WHEN stappen = tweede AND coalesce(eerst_binnen, false)
                         THEN ': evenveel als de nummer twee, maar eerder op dat aantal.'
                       WHEN stappen = tweede THEN ': evenveel als de nummer twee.'
                       ELSE concat(', een voorsprong van ', stappen - tweede,
                                   CASE WHEN stappen - tweede = 1 THEN ' stap' ELSE ' stappen' END,
                                   ' op de nummer twee.') END) AS uitleg
    FROM p WHERE plek = 1
    UNION ALL
    SELECT 2, 'winnende unit', NULL, unit, CAST(s AS DOUBLE), ROUND(try_divide(s, l), 1),
           concat('De beste unit was ', unit, CASE WHEN l = 1 THEN ', met ' ELSE ', met samen ' END, s,
                  CASE WHEN s = 1 THEN ' stap.' ELSE ' stappen.' END)
    FROM units WHERE rang = 1
    UNION ALL
    SELECT 3, 'gemiddeld per loper', NULL, NULL, a, g,
           concat('Een loper zette gemiddeld ',
                  CASE WHEN a = ROUND(a) THEN CAST(CAST(a AS BIGINT) AS STRING) ELSE replace(CAST(a AS STRING), '.', ',') END,
                  CASE WHEN a = 1 THEN ' stap' ELSE ' stappen' END,
                  CASE WHEN g IS NULL THEN '.'
                       ELSE concat(CASE WHEN a > g THEN ', meer dan' WHEN a < g THEN ', minder dan' ELSE ', evenveel als' END,
                                   ' in eerdere rondes van dezelfde duur (toen ',
                                   CASE WHEN g = ROUND(g) THEN CAST(CAST(g AS BIGINT) AS STRING)
                                        ELSE replace(CAST(g AS STRING), '.', ',') END, ').') END)
    -- Rounded first, so 'meer' or 'minder' fits the numbers in the sentence.
    FROM (SELECT ROUND(AVG(p.stappen), 1) AS a, ROUND(MAX(g.g), 1) AS g, COUNT(*) AS n
          FROM p CROSS JOIN eerdere_rondes g) gem
    WHERE n > 0
    UNION ALL
    SELECT 4, 'persoonlijk record', loper, unit, CAST(stappen AS DOUBLE), CAST(record AS DOUBLE),
           concat(loper, ' verbeterde het persoonlijk record naar ', stappen,
                  CASE WHEN stappen = 1 THEN ' stap' ELSE ' stappen' END, '; het oude record was ', record, '.')
    FROM p WHERE n >= 2 AND stappen > record  -- the same rule as the phone: a record needs a history
    UNION ALL
    SELECT 5, 'grootste sprong', loper, unit, CAST(stappen AS DOUBLE), CAST(vorige AS DOUBLE),
           concat(loper, ' maakte de grootste sprong: plus ', stappen - vorige,
                  CASE WHEN stappen - vorige = 1 THEN ' stap' ELSE ' stappen' END,
                  ' vergeleken met de eigen vorige ronde.')
    FROM p WHERE sprong_rang = 1 AND vorige IS NOT NULL AND stappen > vorige
  )
  SELECT r.ronde, f.feit, f.wie, f.unit, f.waarde, f.ter_vergelijking, f.uitleg
  FROM feiten f CROSS JOIN (SELECT DISTINCT ronde FROM p) r
  WHERE f.waarde IS NOT NULL
  ORDER BY f.volgorde, f.waarde DESC;
