-- Sample history: three weeks of rounds by eight bots, so Genie and the dashboard can answer questions such as "who was
-- best yesterday?" and "who improved most?" before real days have been walked. These are results, not measurements:
-- one row per bot per round, the final count, in the columns of gold_standings. They never go through bronze or the
-- pipeline. Clearly labelled: source 'historie', negative round numbers, names ending in -bot.
-- Load or replace it with tools/setup.sh sql/historie.sql; running it again replaces it in one go (the dates move
-- with the day). The table itself is created empty by the semantic layer (sql/semantic.sql).

INSERT OVERWRITE {catalog}.{schema}.sample_history
  (round_id, round_started_at, player_id, steps, received_at, user_name, unit, source, round_duration_s)
WITH dagen AS (
  SELECT explode(sequence(1, 21)) AS d
),
rondes AS (
  SELECT d, r FROM dagen LATERAL VIEW explode(sequence(1, 1 + pmod(hash(d), 3))) x AS r
),
bots AS (
  SELECT * FROM VALUES
    ('Noor-bot',  'Blauw',  2.0,  0.020),
    ('Daan-bot',  'Rood',   2.4, -0.005),
    ('Sem-bot',   'Groen',  1.8,  0.030),
    ('Julia-bot', 'Oranje', 2.2,  0.010),
    ('Finn-bot',  'Blauw',  1.6,  0.040),
    ('Tess-bot',  'Rood',   2.6,  0.000),
    ('Lucas-bot', 'Groen',  2.1,  0.015),
    ('Mila-bot',  'Oranje', 1.9,  0.025)
  AS b(naam, unit, basis, groei)
),
starts AS (
  SELECT d, r,
         to_utc_timestamp(
           timestamp(date_sub(to_date(from_utc_timestamp(current_timestamp(), 'Europe/Amsterdam')), d))
             + make_interval(0, 0, 0, 0, 9 + 2 * r, pmod(hash(d, r), 50), 0),
           'Europe/Amsterdam') AS t0
  FROM rondes
),
lopen AS (
  SELECT s.d, s.r, s.t0, b.naam, b.unit,
         CAST(60 * (b.basis + b.groei * (21 - s.d)) * (0.85 + 0.3 * pmod(hash(s.d, s.r, b.naam), 1000) / 1000.0) AS BIGINT) AS steps
  FROM starts s CROSS JOIN bots b
  WHERE pmod(hash(s.d, s.r, b.naam, 'mee'), 10) < 8
)
SELECT -(d * 10 + r)                AS round_id,
       t0                           AS round_started_at,
       concat('hist-', naam)        AS player_id,
       steps,
       timestampadd(SECOND, 60, t0) AS received_at,
       naam                         AS user_name,
       unit,
       'historie'                   AS source,
       60                           AS round_duration_s
FROM lopen;
