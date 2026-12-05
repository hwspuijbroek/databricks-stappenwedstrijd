-- Tags in Unity Catalog, als laatste taak ('tags') van de bundle-job stappen_opzet, na de rechten: een werkruimte
-- zonder de governed tag class.name (of zonder het recht om hem toe te kennen) laat deze taak falen, en daarmee de
-- uitrol; de tabellen, de pipeline, de semantische laag en de rechten van de app staan dan al (docs/VEREISTEN.md).
--
-- Bijnamen zijn persoonsgegevens: de systeemtag class.name ("a person's name, ... or nicknames") op elke kolom met een
-- bijnaam, en de metric views als gecertificeerd (system.certification_status). Elke uitrol zet ze opnieuw. De tag op
-- gold_standings (een view van de pipeline) staat als laatste: de runner stopt bij de eerste fout, dus een weigering
-- daar raakt de andere tags niet.
ALTER TABLE {catalog}.{schema}.bronze_step_events ALTER COLUMN user_name SET TAGS ('class.name');
ALTER TABLE {catalog}.{schema}.bronze_join_events ALTER COLUMN user_name SET TAGS ('class.name');
ALTER TABLE {catalog}.{schema}.silver_step_events ALTER COLUMN user_name SET TAGS ('class.name');
ALTER TABLE {catalog}.{schema}.silver_rejected ALTER COLUMN user_name SET TAGS ('class.name');
ALTER VIEW {catalog}.{schema}.uitslagen ALTER COLUMN bijnaam SET TAGS ('class.name');
ALTER VIEW {catalog}.{schema}.uitslagen ALTER COLUMN loper SET TAGS ('class.name');
ALTER VIEW {catalog}.{schema}.metingen ALTER COLUMN bijnaam SET TAGS ('class.name');
ALTER VIEW {catalog}.{schema}.wedstrijdcijfers SET TAGS ('system.certification_status' = 'certified');
ALTER VIEW {catalog}.{schema}.metingcijfers SET TAGS ('system.certification_status' = 'certified');
-- The domain of both metric views, so they are found and grouped by domain (Genie, Catalog Explorer).
ALTER VIEW {catalog}.{schema}.wedstrijdcijfers SET TAGS ('domain' = 'stappenwedstrijd');
ALTER VIEW {catalog}.{schema}.metingcijfers SET TAGS ('domain' = 'stappenwedstrijd');
ALTER VIEW {catalog}.{schema}.gold_standings ALTER COLUMN user_name SET TAGS ('class.name');
