-- Toetsen op het platform, als taak 'toetsen' van de bundle-job stappen_opzet, na de semantische laag. Een verschil
-- laat de taak falen (assert_true), en daarmee de job en de uitrol (tools/deploy.sh stopt dan vóór de app).
-- Wat ze bewaken: het feit is goud plus de voorbeeldhistorie, en de getallen die de telefoon en Genie tonen kloppen met
-- een losse berekening.

-- 1. Het feit is goud plus de voorbeeldhistorie: evenveel rijen.
SELECT assert_true((SELECT count(*) FROM {catalog}.{schema}.uitslagen)
                   = (SELECT count(*) FROM {catalog}.{schema}.gold_standings) + (SELECT count(*) FROM {catalog}.{schema}.sample_history),
                   'uitslagen heeft niet evenveel rijen als gold_standings plus sample_history');

-- 2. Eén naam per loper: de dimensie Loper (kolom loper) en de maat Lopers (loper_id) spreken elkaar niet tegen.
SELECT assert_true((SELECT count(*) FROM (SELECT loper_id FROM {catalog}.{schema}.uitslagen GROUP BY loper_id HAVING count(DISTINCT loper) > 1)) = 0,
                   'uitslagen: een loper_id heeft meer dan één naam in de kolom loper');

-- 3. De metric view telt dezelfde stappen, ook ingedeeld.
SELECT assert_true(
  (SELECT coalesce(sum(steps), 0) FROM {catalog}.{schema}.gold_standings) + (SELECT coalesce(sum(steps), 0) FROM {catalog}.{schema}.sample_history)
  = (SELECT coalesce(sum(s), 0) FROM (SELECT MEASURE(Stappen) AS s FROM {catalog}.{schema}.wedstrijdcijfers GROUP BY Soort_loper, Duur, Telt_als_unit)),
  'wedstrijdcijfers: de stappen wijken af van gold_standings plus sample_history');

-- 4. Het record in het persoonlijke bericht (laatste live ronde) = de beste eerdere ronde van dezelfde duur. Is er
--    een live ronde, dan moet de functie ook iets teruggeven (anders slaagt de vergelijking vanzelf).
SELECT assert_true((SELECT count(*) FROM {catalog}.{schema}.uitslagen WHERE ronde > 0) = 0
                   OR (SELECT count(*) FROM {catalog}.{schema}.ronde_persoonlijk()) > 0,
                   'ronde_persoonlijk: geen rijen voor de laatste live ronde');
SELECT assert_true(count_if(NOT (f.record_voor_deze_ronde <=> o.record)) = 0, 'ronde_persoonlijk: het record wijkt af van een losse berekening')
FROM {catalog}.{schema}.ronde_persoonlijk() f
JOIN (
  SELECT d.deelnemer_id, max(e.stappen) AS record
  FROM {catalog}.{schema}.uitslagen d
  LEFT JOIN {catalog}.{schema}.uitslagen e
    ON e.loper_id = d.loper_id AND e.startmoment < d.startmoment AND e.duur_s = d.duur_s
  WHERE d.startmoment = (SELECT max(startmoment) FROM {catalog}.{schema}.uitslagen WHERE ronde > 0)
  GROUP BY d.deelnemer_id
) o ON o.deelnemer_id = f.player_id;

-- 5. Het tempo op de vorige speeldag (window measure) = een losse berekening, per unit op de laatste speeldag.
SELECT assert_true(count_if(NOT coalesce((m.tv IS NULL AND o.tv IS NULL) OR abs(m.tv - o.tv) < 0.000001, false)) = 0, 'wedstrijdcijfers: het tempo op de vorige speeldag wijkt af van een losse berekening')
FROM (
  SELECT Unit AS unit, MEASURE(Tempo_vorige_speeldag) AS tv
  FROM {catalog}.{schema}.wedstrijdcijfers
  WHERE Speeldag = (SELECT max(speeldag) FROM {catalog}.{schema}.uitslagen)
  GROUP BY Unit
) m
LEFT JOIN (
  SELECT unit, CAST(sum(stappen) * 60 / sum(duur_s) AS DOUBLE) AS tv
  FROM {catalog}.{schema}.uitslagen
  WHERE speeldag = (SELECT max(speeldag) FROM {catalog}.{schema}.uitslagen) - 1
  GROUP BY unit
) o ON o.unit = m.unit;

-- 6. Het percentage sneller is het tempo op de speeldag tegenover de vorige speeldag, ook zonder speeldag in de vraag
--    (dan de laatste speeldag van elke unit), per unit tegen een losse berekening.
SELECT assert_true(count_if(NOT coalesce((m.pct IS NULL AND o.pct IS NULL) OR abs(m.pct - o.pct) < 0.000001, false)) = 0, 'wedstrijdcijfers: sneller dan de vorige speeldag wijkt af van een losse berekening')
FROM (
  SELECT Unit AS unit, MEASURE(Sneller_dan_vorige_speeldag) AS pct FROM {catalog}.{schema}.wedstrijdcijfers GROUP BY Unit
) m
LEFT JOIN (
  SELECT d.unit, CAST(try_divide((d.t - v.t) * 100, v.t) AS DOUBLE) AS pct
  FROM (SELECT u.unit, max(l.dag) AS dag, CAST(try_divide(sum(u.stappen) * 60, sum(u.duur_s)) AS DOUBLE) AS t
        FROM {catalog}.{schema}.uitslagen u
        JOIN (SELECT unit, max(speeldag) AS dag FROM {catalog}.{schema}.uitslagen GROUP BY unit) l
          ON l.unit = u.unit AND u.speeldag = l.dag
        GROUP BY u.unit) d
  LEFT JOIN (SELECT unit, speeldag, CAST(try_divide(sum(stappen) * 60, sum(duur_s)) AS DOUBLE) AS t
             FROM {catalog}.{schema}.uitslagen GROUP BY unit, speeldag) v
    ON v.unit = d.unit AND v.speeldag = d.dag - 1
) o ON o.unit = m.unit;

-- 7. Het verslag: in elke feitzin van de laatste live ronde staat het getal uit de kolom, achter het eigen woord.
--    De app toetst de AI-zinnen aan die woorden (app/verslag.py, check_line), dus zin en kolom moeten gelijk blijven.
--    Is er een live ronde, dan moet de functie ook iets teruggeven (anders slaagt de vergelijking vanzelf).
SELECT assert_true((SELECT count(*) FROM {catalog}.{schema}.uitslagen WHERE ronde > 0) = 0
                   OR (SELECT count(*) FROM {catalog}.{schema}.ronde_verslag()) > 0,
                   'ronde_verslag: geen feiten voor de laatste live ronde');
SELECT assert_true(count_if(NOT coalesce(ok, false)) = 0, 'ronde_verslag: een feitzin noemt een ander getal dan de kolom, of zonder het eigen woord')
FROM (
  SELECT CASE feit
    WHEN 'winnaar' THEN uitleg LIKE concat('% met ', CAST(waarde AS BIGINT), ' stap%')
                        AND (ter_vergelijking IS NULL
                             OR (waarde = ter_vergelijking AND uitleg LIKE '%evenveel als de nummer twee%')
                             OR uitleg LIKE concat('% voorsprong van ', CAST(waarde - ter_vergelijking AS BIGINT), ' stap%'))
    WHEN 'winnende unit' THEN uitleg LIKE concat('% met% ', CAST(waarde AS BIGINT), ' stap%')
    WHEN 'gemiddeld per loper' THEN
      uitleg LIKE concat('% gemiddeld ', CASE WHEN waarde = ROUND(waarde) THEN CAST(CAST(waarde AS BIGINT) AS STRING)
                                              ELSE replace(CAST(waarde AS STRING), '.', ',') END, ' stap%')
      AND (ter_vergelijking IS NULL
           OR uitleg LIKE concat('%(toen ', CASE WHEN ter_vergelijking = ROUND(ter_vergelijking)
                                                 THEN CAST(CAST(ter_vergelijking AS BIGINT) AS STRING)
                                                 ELSE replace(CAST(ter_vergelijking AS STRING), '.', ',') END, ').'))
    WHEN 'persoonlijk record' THEN uitleg LIKE concat('% naar ', CAST(waarde AS BIGINT), ' stap%')
                                   AND uitleg LIKE concat('% was ', CAST(ter_vergelijking AS BIGINT), '.')
    WHEN 'grootste sprong' THEN uitleg LIKE concat('% plus ', CAST(waarde - ter_vergelijking AS BIGINT), ' stap%')
    ELSE false END AS ok
  FROM {catalog}.{schema}.ronde_verslag()
);
