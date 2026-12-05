-- De rechten van de service principal van de app, als taak 'rechten' van de bundle-job stappen_opzet, na de
-- semantische laag: pas dan bestaan het volume, de bronze-tabellen en de semantische laag. De taak zoekt de SP van de app op en vult
-- {catalog}, {schema} en {app_sp} in; bestaat de app nog niet (eerste installatie), dan slaat hij deze regels over.
-- Op tabelniveau, niet op het schema: Zerobus wil MODIFY en SELECT rechtstreeks op de tabel.

-- Zerobus: USE CATALOG, USE SCHEMA, en MODIFY + SELECT rechtstreeks op elke tabel (ALL PRIVILEGES is niet genoeg).
GRANT USE CATALOG ON CATALOG {catalog} TO `{app_sp}`;
GRANT USE SCHEMA ON SCHEMA {catalog}.{schema} TO `{app_sp}`;
GRANT MODIFY, SELECT ON TABLE {catalog}.{schema}.bronze_step_events TO `{app_sp}`;
GRANT MODIFY, SELECT ON TABLE {catalog}.{schema}.bronze_join_events TO `{app_sp}`;

-- De hartslag van een sessie (de veiligheidswacht leest hem).
GRANT READ VOLUME, WRITE VOLUME ON VOLUME {catalog}.{schema}.sessie TO `{app_sp}`;

-- De app leest de live stand (goud) via de warehouse, en Genie vanaf het scorebord draait zijn SQL als de app.
GRANT SELECT ON TABLE {catalog}.{schema}.gold_standings TO `{app_sp}`;
GRANT EXECUTE ON FUNCTION {catalog}.{schema}.vooruitgang TO `{app_sp}`;
GRANT EXECUTE ON FUNCTION {catalog}.{schema}.unit_vergelijking TO `{app_sp}`;
-- Na een ronde: de persoonlijke vergelijking en het verslag (de app, via de warehouse; Genie ook, als de app).
GRANT EXECUTE ON FUNCTION {catalog}.{schema}.ronde_persoonlijk TO `{app_sp}`;
GRANT EXECUTE ON FUNCTION {catalog}.{schema}.ronde_verslag TO `{app_sp}`;
-- De semantische laag (feit, metingen en de twee metric views): Genie op het scorebord leest ze als de app.
GRANT SELECT ON TABLE {catalog}.{schema}.uitslagen TO `{app_sp}`;
GRANT SELECT ON TABLE {catalog}.{schema}.metingen TO `{app_sp}`;
GRANT SELECT ON TABLE {catalog}.{schema}.wedstrijdcijfers TO `{app_sp}`;
GRANT SELECT ON TABLE {catalog}.{schema}.metingcijfers TO `{app_sp}`;
