-- Silver: one check for every step update in bronze (the Zerobus landing table: append-only, outside the pipeline).
-- Each update gets a rejection reason, or NULL when it passes. Accepted updates go to silver_step_events, rejected ones
-- to silver_rejected with their reason: nothing disappears silently. Name and unit come from the sign-up (given with
-- consent), not from the update itself. The sign-ups are a stream-static join: every micro-batch reads the latest
-- bronze_join_events. An update that arrives just before its sign-up is rejected; that heals itself, because steps is
-- cumulative and the next update carries the total again. The round check uses the gateway clock (received_at), with
-- 5 s grace after the end signal.
--
-- Expectations count per rule how many updates pass and fail (pipeline UI and the event log, table pipeline_logboek).
-- They warn and never drop: they read the reason from the CASE, so the CASE is the only definition of the rules and a
-- rejected update counts for exactly the rule of its reason. Two flows read this view, so the event log reports every
-- count twice: read them from the flow silver_rejected.
--
-- Zerobus delivers at least once, so silver can hold the same update twice. Nothing counts its rows: gold takes the
-- highest count per runner, and the view metingen counts every event_id once.

CREATE TEMPORARY VIEW checked_step_events (
  CONSTRAINT aangemeld          EXPECT (afkeurreden IS NULL OR afkeurreden <> 'geen aanmelding'),
  CONSTRAINT niet_voor_de_start EXPECT (afkeurreden IS NULL OR afkeurreden <> 'voor de start'),
  CONSTRAINT niet_na_het_einde  EXPECT (afkeurreden IS NULL OR afkeurreden <> 'na het einde'),
  CONSTRAINT tijd_klopt         EXPECT (afkeurreden IS NULL OR afkeurreden <> 'tijd in de toekomst'),
  CONSTRAINT telling_kan        EXPECT (afkeurreden IS NULL OR NOT startswith(afkeurreden, 'onmogelijke telling'))
) AS
SELECT
  s.event_id,
  s.round_id,
  s.player_id,
  coalesce(j.user_name, s.user_name) AS user_name,
  coalesce(j.unit, s.unit)           AS unit,
  s.steps,
  s.steps_delta,
  s.source,
  s.event_time,
  s.received_at,
  s.round_started_at,
  s.round_duration_s,
  CASE
    WHEN j.player_id IS NULL THEN 'geen aanmelding'
    WHEN s.received_at < s.round_started_at THEN 'voor de start'
    WHEN s.received_at > timestampadd(SECOND, s.round_duration_s + 5, s.round_started_at) THEN 'na het einde'
    WHEN s.event_time > timestampadd(MINUTE, 1, s.received_at) THEN 'tijd in de toekomst'
    WHEN s.steps < 0 OR s.steps > s.round_duration_s * 6 THEN concat('onmogelijke telling: ', s.steps, ' stappen')
  END AS afkeurreden
FROM STREAM(bronze_step_events) s
LEFT JOIN (
  SELECT round_id,
         player_id,
         max_by(user_name, received_at) AS user_name,
         max_by(unit, received_at)      AS unit
  FROM bronze_join_events
  GROUP BY round_id, player_id
) j
  ON s.round_id = j.round_id AND s.player_id = j.player_id;

CREATE OR REFRESH STREAMING TABLE silver_step_events
CLUSTER BY (round_started_at)
COMMENT 'Goedgekeurde stap-updates, met verwerkt_op (wanneer de pipeline ze verwerkte). Zerobus levert minstens één keer: een update kan er twee keer in staan.'
AS SELECT * EXCEPT (afkeurreden), current_timestamp() AS verwerkt_op
FROM STREAM(checked_step_events)
WHERE afkeurreden IS NULL;

CREATE OR REFRESH STREAMING TABLE silver_rejected
COMMENT 'Stap-updates die de controle niet doorstonden, met de afkeurreden'
AS SELECT *
FROM STREAM(checked_step_events)
WHERE afkeurreden IS NOT NULL;
