-- Bronze: the Zerobus landing tables, outside the pipeline, because Zerobus never creates or alters a table and the
-- pipeline only reads them. Append-only (delta.appendOnly): only Zerobus writes, and a DELETE or UPDATE is refused.
-- Erasing a nickname (it is personal data) therefore means: in both bronze tables switch the property off, delete,
-- switch it back on, run a full refresh of the pipeline, and VACUUM (a Delta DELETE keeps the old files until then);
-- also delete the sign-up in Lakebase (stappen.players). The schema comes from the bundle (bundle deploy first); the app's grants are in
-- sql/rechten.sql. Runs as task 'bronze' of the bundle job stappen_opzet (fills in {catalog} and {schema}; see
-- src/opzet/sql_stap.py). The columns must match exactly what the app sends (tests/test_schema.py guards that).

CREATE TABLE IF NOT EXISTS {catalog}.{schema}.bronze_step_events (
  event_id          STRING    NOT NULL COMMENT 'Unieke id per stap-update, gemaakt door de telefoon of de app (bots)',
  round_id          BIGINT    NOT NULL COMMENT 'Ronde van de wedstrijd (1, 2, 3, ...); samen met round_started_at de sleutel van een ronde',
  player_id         STRING    NOT NULL COMMENT 'Willekeurige id van de deelnemer op die telefoon',
  user_name         STRING    NOT NULL COMMENT 'Bijnaam zoals de telefoon hem stuurt (de pipeline neemt die uit de aanmelding)',
  unit              STRING    NOT NULL COMMENT 'Unit zoals de telefoon hem stuurt (de pipeline neemt die uit de aanmelding)',
  steps             BIGINT    NOT NULL COMMENT 'Stappen tot nu toe in deze ronde (loopt op)',
  steps_delta       BIGINT    NOT NULL COMMENT 'Stappen sinds de vorige update; kan dubbel tellen, gebruik voor uitslagen MAX(steps)',
  source            STRING    NOT NULL COMMENT 'Bron: live_web = echte telefoon; simulator = bot',
  event_time        TIMESTAMP NOT NULL COMMENT 'Tijdstip van de update volgens de telefoon, gelijkgezet met de server (UTC)',
  received_at       TIMESTAMP NOT NULL COMMENT 'Tijdstip waarop de gateway (de app) de update ontving (UTC)',
  round_started_at  TIMESTAMP NOT NULL COMMENT 'Starttijd van de ronde volgens de gateway (UTC)',
  round_duration_s  INT       NOT NULL COMMENT 'Duur van de ronde in seconden'
)
CLUSTER BY (round_started_at)
COMMENT 'Bronze: ruwe stap-updates zoals Zerobus ze aflevert (minstens een keer, dus soms dubbel). Alleen toevoegen. Gecontroleerd in silver_step_events en silver_rejected; de live stand is gold_standings.'
TBLPROPERTIES ('delta.appendOnly' = 'true');

CREATE TABLE IF NOT EXISTS {catalog}.{schema}.bronze_join_events (
  event_id      STRING    NOT NULL COMMENT 'Unieke id per aanmelding',
  round_id      BIGINT    NOT NULL COMMENT 'Ronde waarvoor de deelnemer zich aanmeldde',
  player_id     STRING    NOT NULL COMMENT 'Willekeurige id van de deelnemer op die telefoon',
  user_name     STRING    NOT NULL COMMENT 'Bijnaam, met toestemming opgegeven',
  unit          STRING    NOT NULL COMMENT 'Unit of team; leeg als die niet is ingevuld',
  source        STRING    NOT NULL COMMENT 'live_web = echte telefoon; simulator = bot',
  consented_at  TIMESTAMP NOT NULL COMMENT 'Tijdstip van de toestemming (UTC)',
  received_at   TIMESTAMP NOT NULL COMMENT 'Tijdstip waarop de gateway de aanmelding ontving (UTC)'
)
COMMENT 'Bronze: aanmeldingen met toestemming, via Zerobus. Alleen toevoegen. De pipeline accepteert alleen stappen van aangemelde deelnemers.'
TBLPROPERTIES ('delta.appendOnly' = 'true');
