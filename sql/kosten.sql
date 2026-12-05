-- Wat de stappenwedstrijd verbruikt, per dag en per onderdeel, uit system.billing.usage (ook leesbaar op Free
-- Edition). Jobs en pipeline herken je aan de tag project = stappenwedstrijd (databricks.yml, presets.tags; vanaf
-- de uitrol na 4 december 2026), de app aan zijn naam. SQL, Genie en AI Functions tellen de hele werkruimte en
-- Lakebase het hele project (gedeeld met andere projecten): een bovengrens, geen bedrag voor deze demo. De tabel
-- loopt een paar uur achter.
SELECT
  usage_date,
  CASE
    WHEN custom_tags['project'] = 'stappenwedstrijd' AND usage_metadata.dlt_pipeline_id IS NOT NULL THEN 'pipeline'
    WHEN custom_tags['project'] = 'stappenwedstrijd' THEN 'jobs'
    WHEN usage_metadata.app_name = 'stappenwedstrijd' THEN 'app'
    WHEN billing_origin_product = 'LAKEBASE' THEN 'Lakebase (hele project)'
    WHEN billing_origin_product = 'SQL' THEN 'SQL-warehouse (hele werkruimte)'
    WHEN billing_origin_product = 'GENIE' THEN 'Genie (hele werkruimte)'
    WHEN billing_origin_product = 'MODEL_SERVING' THEN 'AI Functions (hele werkruimte)'
  END AS onderdeel,
  round(sum(usage_quantity), 2) AS dbu
FROM system.billing.usage
WHERE usage_date >= current_date() - 7
GROUP BY ALL
HAVING onderdeel IS NOT NULL
ORDER BY usage_date, dbu DESC;
