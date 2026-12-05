-- Gold: the live standings, the highest count per runner per round, as a plain view over silver. steps is a
-- cumulative counter, so max() is immune to duplicate and late updates, and a view keeps no state: it is exactly as
-- fresh as silver. (A materialized view refreshes once a minute by default while the pipeline runs continuously.)
-- received_at is the last update the pipeline accepted for that runner: before it calls a result official, the app
-- compares it with the last update it queued for Zerobus in that round, exact to the microsecond.
-- A round is (round_id, round_started_at): a new Lakebase database numbers its rounds from 1 again.

CREATE VIEW gold_standings
COMMENT 'Live stand: de hoogste telling per loper per ronde, met naam en unit uit de aanmelding'
AS SELECT
  round_id,
  round_started_at,
  player_id,
  max(steps)                     AS steps,
  max(received_at)               AS received_at,
  max_by(user_name, received_at) AS user_name,
  max_by(unit, received_at)      AS unit,
  any_value(source)              AS source,
  any_value(round_duration_s)    AS round_duration_s
FROM silver_step_events
GROUP BY round_id, round_started_at, player_id;
