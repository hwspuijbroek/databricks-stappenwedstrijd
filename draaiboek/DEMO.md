# Draaiboek

Wat je doet en wat je laat zien, per scène. Vooraf: de [vereisten](../docs/VEREISTEN.md). Technische plaat:
[architectuur](../docs/architectuur.png).

**Vooraf (± 15 minuten)**

1. `tools/demo.sh aan`: Lakebase gaat aan en de app start.
2. Open `/api/health`: Lakebase, Zerobus en de stand staan op **ok**.
3. Log de telefoons in: de app-URL in Safari of Chrome, ingelogd met je Databricks-account. Op een iPhone eventueel
   *Begeleide toegang* aan.
4. **Draai eerst één botronde**:
   `uv run tools/simulate.py --lopers 8 --start --duur 30 --code <organisatorcode>`. De eerste ronde van een sessie
   start de pipeline en is trager (gemeten: verwerking p95 23 s, tegen 7,5 s daarna). Daarna loopt het scorebord
   binnen ± 10 s bij.
5. Zet het scorebord (`/stand`) schermvullend op de tv. Open het dashboard en Genie in andere tabbladen (de links
   staan onderaan het scorebord).

## Scène 1: Lopen

1. Scorebord: **Nieuwe ronde** (of de spatiebalk). Deelnemers scannen de QR-code met een ingelogde telefoon, vullen een bijnaam en eventueel
   een unit in, vinken **Ik doe vrijwillig mee** aan en tikken **Doe mee**. Schudden laat zien of de sensor werkt.
2. Voor een vol veld: kies **bots** op het scorebord. Ze lopen via dezelfde weg als een telefoon.
3. **Start**: vijf tellen aftellen, dan lopen tot de klok op nul staat. De telefoon telt de eigen stappen meteen.
   De ranglijst komt uit goud en zegt hoe ver hij achterloopt ("Live uit het lakehouse · … s vertraging").
4. Na het eindsignaal: *Uitslag wordt nageteld in het lakehouse…*, en ± 7 s later de **officiële uitslag**: het
   lakehouse heeft dan de laatste stap van elke telefoon.

**Te laten zien:**
- **Databricks Apps** als gateway: houdt geen stand bij, alles gaat door één ingang.
- **Zerobus Ingest**: elke update bevestigd, gemeten in ± 0,1 s. Het paneel *Het platform, live* (links op het
  scorebord) telt de vastgelegde updates mee.
- **Lakeflow SDP**: de pipeline in twee SQL-bestanden; *Data quality* toont de vijf regels.
- **Lakebase** voor rondes en aanmeldingen.

## Scène 2: De cijfers

1. Dashboard, tab *Wedstrijd*: de race per loper, units en tempo, op de metric view `wedstrijdcijfers`.
2. Genie: "Wie won de laatste ronde?", "Welke unit liep vandaag het snelst?", "Wie liep sneller dan de vorige
   speeldag?". Genie vergelijkt dagen op tempo (stappen per minuut) en geeft de SQL erbij. Op het scorebord kan het
   ook, pas nadat de uitslag er is.
3. Catalog Explorer › `bronze_step_events` › *Lineage*: van brons via silver en goud naar de metric view en het
   dashboard.

**Te laten zien:**
- **AI/BI-dashboards** en **Genie** op dezelfde metric view.
- **Metric views** met window measures: sneller dan de vorige speeldag, hoogste ronde tot nu toe.
- **Unity Catalog**: lineage, rechten per tabel, en de tag `class.name` op elke bijnaam.

## Scène 3: Het verslag

1. Scorebord: na de uitslag het **AI-verslag**. `ai_gen` herschrijft drie feiten van de ronde; onder de tekst
   staan de feiten en de SQL.
2. Telefoon: "Goed bezig! … stappen meer dan je vorige ronde", of "Nieuw persoonlijk record". Een vaste tekst, geen AI.

**Te laten zien:**
- **AI Functions** (`ai_gen`) op vaste, getoetste feiten uit de functie `ronde_verslag`. Elke zin wordt getoetst
  aan zijn eigen feit; klopt er iets niet, dan staat er de vaste feitzin.
- **Functies in Unity Catalog** (`ronde_persoonlijk`): één keer per ronde opgevraagd, voor alle telefoons.

**Voor de presentator:** de dashboardpagina *Loopt alles goed?* (niet voor het publiek). Tijdens een sessie mailt
een alert als het scorebord meer dan 30 s achterloopt, of als meer dan 5 % van de metingen niet meetelt.

**Na afloop:** `tools/demo.sh uit`, en log de telefoons uit.

## Waarom zo: vragen die je kunt verwachten

- *Waarom geen materialized view voor goud?* Een MV ververst in een continue pipeline standaard eens per minuut. De
  view is even vers als silver, en omdat de teller oploopt, is `max()` ongevoelig voor dubbele en late metingen.
- *Waarom draait de pipeline niet altijd?* Kosten: buiten een sessie hoeft niets te draaien. De pipeline is
  getriggerd; tijdens een sessie laat een continue job hem doorlopen. De app pauzeert die job, en een tweede job (de veiligheidswacht) doet dat als de app wegvalt.
- *Waarom niet via een Lakebase synced table naar het scorebord?* Eén pad en één kopie; ± 10 s is genoeg voor een spel.
- *Waarom een Python-taak voor de opzet, en geen SQL-bestandstaak?* `GRANT` en de YAML van een metric view nemen
  geen parameters.
- *Waarom staat brons buiten de pipeline?* Zerobus maakt of wijzigt nooit een tabel. Dus vaste DDL, alleen
  toevoegen, en een volledige verversing van de pipeline raakt brons niet.
- *Waarom gooien de expectations niets weg?* De CASE is de enige definitie van de vijf regels. Afgekeurde metingen
  blijven opvraagbaar, met hun reden.
- *De app controleert ook. Is dat niet dubbel?* Bewust: de app controleert aan de rand, voor snelle terugkoppeling op
  de telefoon. De pipeline vertrouwt de zender niet en is de bron van waarheid. In de praktijk vangt de pipeline
  alleen de race tussen de aanmelding en de eerste stap.
- *Waarom Zerobus en geen Kafka?* Eén zender en één bestemming: geen bus om te beheren, bevestigd in ± 0,1 s. De
  prijs: minstens één keer, en geen replay.
- *Waarom Lakebase naast Delta?* Rondes en aanmelden vragen direct lezen-na-schrijven. Lakebase houdt alleen die
  staat bij, nooit de feiten.
- *Waarom staat de secret scope buiten de bundle?* Een scope in de bundle beheert zijn hele toegangslijst en kan de
  service principal van de app niet noemen; dan verliest de app zijn leesrecht.
- *Wat als een telefoon iets dubbel stuurt?* Zerobus levert minstens één keer. Goud neemt het maximum per loper, en
  de metingen tellen elke meting één keer.
