# Opnames van getelde loopjes

Ruwe bewegingsdata van een echte telefoon, opgenomen met `/opname`: iemand loopt een vast aantal stappen en telt
hardop mee (`counted_steps` is de waarheid). `tests/stepdetector.test.mjs` speelt elke opname af door de
stappenteller (`CadenceCounter`, niet op deze opnames afgesteld): lopen moet binnen 10% kloppen, schudden mag hooguit
5 stappen geven.

Ophalen uit het volume: `tools/opnames-ophalen.sh`. Afstellen: `node tools/opnames.mjs tests/opnames --sweep`.
Er staan geen namen in, alleen beweging en de user agent van de browser.
