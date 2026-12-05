"""The round report never shows a line with a wrong relation between numbers.

Each AI line is checked against its own fact sentence only. The fact sentences below are
what ronde_verslag gives for round 12 of 4 December 2026 and round 8 (one runner renamed to a bot). The wrong lines
are the real ones of 4 December, the ones the measurement found, and constructed ones.
"""

from __future__ import annotations

import re

import pytest

from verslag import REPORT_PROMPT, ai_prompt, check_line, checked_lines, label_for, pick

WINNER = {
    "feit": "winnaar",
    "wie": "Julia-bot",
    "unit": "Blauw",
    "waarde": 136.0,
    "ter_vergelijking": 135.0,
    "uitleg": "Julia-bot (Blauw) won nipt met 136 stappen, een voorsprong van 1 stap op de nummer twee.",
}
UNIT = {
    "feit": "winnende unit",
    "wie": None,
    "unit": "Blauw",
    "waarde": 271.0,
    "ter_vergelijking": 135.5,
    "uitleg": "De beste unit was Blauw, met samen 271 stappen.",
}
AVERAGE = {
    "feit": "gemiddeld per loper",
    "wie": None,
    "unit": None,
    "waarde": 125.8,
    "ter_vergelijking": 133.1,
    "uitleg": "Een loper zette gemiddeld 125,8 stappen, minder dan in eerdere rondes van dezelfde duur (toen 133,1).",
}
RECORD = {
    "feit": "persoonlijk record",
    "wie": "Evi-bot",
    "unit": "Groen",
    "waarde": 113.0,
    "ter_vergelijking": 86.0,
    "uitleg": "Evi-bot verbeterde het persoonlijk record naar 113 stappen; het oude record was 86.",
}
JUMP = {
    "feit": "grootste sprong",
    "wie": "Evi-bot",
    "unit": "Groen",
    "waarde": 113.0,
    "ter_vergelijking": 86.0,
    "uitleg": "Evi-bot maakte de grootste sprong: plus 27 stappen vergeleken met de eigen vorige ronde.",
}
ROUND_12 = [WINNER, UNIT, AVERAGE, RECORD, JUMP]
RECORD_8 = {
    "feit": "persoonlijk record",
    "wie": "Noor-bot",
    "unit": "Oranje",
    "waarde": 205.0,
    "ter_vergelijking": 37.0,
    "uitleg": "Noor-bot verbeterde het persoonlijk record naar 205 stappen; het oude record was 37.",
}
NAMES_12 = {"Julia-bot", "Blauw", "Evi-bot", "Groen"}

WRONG = [
    # 4 December, round 8: the old record read as the improvement.
    (RECORD_8, "Noor-bot heeft het record verbeterd met 37 stappen naar 205."),
    (RECORD_8, "Noor-bot zette een record van 205 stappen neer, een verbetering van 37."),
    (RECORD_8, "Noor-bot verbeterde het record met 168 naar 205 stappen."),  # calculated
    # 4 December, round 12: a number from another fact, and a unit total next to an average per runner.
    (
        RECORD,
        "Evi-bot liep een record van 113 stappen, een verbetering van 27 ten opzichte van het oude record van 86.",
    ),
    (UNIT, "De beste unit was Blauw met 271 stappen, veel meer dan het gemiddelde van 125,8 per deelnemer."),
    # Found in the measurement.
    (RECORD, "Evi-bot verbeterde het persoonlijk record naar 113 stappen, omdat het oude record 86 was."),
    (RECORD, "Evi-bot scherpt het persoonlijk record aan: plus 27 stappen!"),
    (WINNER, "Julia-bot is de grote winnaar met 136 stappen!"),
    (WINNER, "Julia-bot won met 136 stappen, een nieuw record!"),
    (WINNER, "Unit Blauw wint dankzij Julia-bot met 136 stappen!"),
    (WINNER, "Julia-bot wint opnieuw, voor de derde ronde op rij, met 136 stappen."),
    (WINNER, "Julia-bot won met 136 stappen per minuut."),
    (WINNER, "Julia-bot won met 136 stappen, één stap voor Piet."),
    (WINNER, "Julia-bot won niet met 136 stappen."),
    (WINNER, "Julia-bot won met 1 stap."),
    (UNIT, "Blauw liep gemiddeld samen 271 stappen per loper."),
    (JUMP, "Evi-bot liep 27 stappen."),
    (JUMP, "Nog nooit werd er zo hard gelopen!"),
    (AVERAGE, "Een loper zette gemiddeld 125,8 stappen, meer dan Blauw."),
    (WINNER, "Evi-bot won met 136 stappen."),  # another runner of the round
]
RIGHT = [
    (WINNER, "Julia-bot won nipt met 136 stappen en had een voorsprong van 1 stap op de nummer twee."),
    (WINNER, "Met een voorsprong van 1 stap won Julia-bot (Blauw) nipt met 136 stappen."),
    (WINNER, "Julia-bot won ronde 12 met 136 stappen!"),
    (UNIT, "Met in totaal 271 stappen was Blauw de beste unit."),
    (AVERAGE, "Een loper zette gemiddeld 125,8 stappen, minder dan eerder (toen 133,1)."),
    (RECORD, "Evi-bot verbeterde het persoonlijk record naar 113 stappen, terwijl het oude record 86 stappen was."),
    (RECORD_8, "Noor-bot verbeterde het persoonlijk record naar 205 stappen (was 37)!"),
    (JUMP, "Evi-bot maakte een sprong van plus 27 stappen vergeleken met de eigen vorige ronde."),
]


@pytest.mark.parametrize("fact,line", WRONG)
def test_a_line_with_a_wrong_relation_is_refused(fact, line):
    assert check_line(line, fact, NAMES_12 | {"Noor-bot", "Oranje"}, 12) is not None


@pytest.mark.parametrize("fact,line", RIGHT)
def test_a_right_line_in_other_words_passes(fact, line):
    assert check_line(line, fact, NAMES_12 | {"Noor-bot", "Oranje"}, 12) is None


def test_a_failing_line_falls_back_to_its_own_fact_sentence_only():
    chosen = pick(ROUND_12)
    text = "\n".join(
        [
            "1. Julia-bot won nipt met 136 stappen.",
            "2. De beste unit was Blauw met 271 stappen, veel meer dan gemiddeld.",
            "3. Evi-bot verbeterde het persoonlijk record naar 113 stappen; het oude record was 86!",
        ]
    )
    lines = checked_lines(text, chosen, ROUND_12, 12)
    assert [x["bron"] for x in lines] == ["ai", "feit", "ai"]
    assert lines[1]["tekst"] == UNIT["uitleg"]
    assert lines[0]["tekst"] == "Julia-bot won nipt met 136 stappen."  # the numbering is stripped
    assert label_for(lines).endswith("1 zin is de vaste feitzin: de AI-zin kwam niet door de toets")


def test_the_wrong_number_of_lines_shows_all_fact_sentences():
    chosen = pick(ROUND_12)
    lines = checked_lines("Julia-bot won nipt met 136 stappen. Blauw was de beste unit.", chosen, ROUND_12, 12)
    assert [x["tekst"] for x in lines] == [f["uitleg"] for f in chosen]
    assert label_for(lines).startswith("De vaste feitzinnen")
    assert [x["tekst"] for x in checked_lines(None, chosen, ROUND_12, 12)] == [f["uitleg"] for f in chosen]


def test_labels():
    ai = [{"tekst": "a", "bron": "ai"}] * 3
    assert label_for(ai) == "Geschreven door AI (ai_gen), per zin getoetst aan de feiten"
    assert (
        label_for([{"tekst": "a", "bron": "feit"}], ai_answered=False) == "De vaste feitzinnen: de AI gaf geen antwoord"
    )


def test_pick_the_winner_first_then_the_unit_then_one_more():
    assert pick(ROUND_12) == [WINNER, UNIT, RECORD]  # a record goes before the jump and the average
    assert pick([WINNER, UNIT, AVERAGE, JUMP]) == [WINNER, UNIT, JUMP]
    assert pick([WINNER, UNIT, AVERAGE]) == [WINNER, UNIT, AVERAGE]
    assert pick([UNIT, AVERAGE]) == []  # nobody won: nothing to tell


def test_pick_with_one_runner_skips_the_unit_and_the_average():
    alone = dict(WINNER, ter_vergelijking=None, uitleg="Julia-bot (Blauw) won met 136 stappen.")
    assert pick([alone, UNIT, AVERAGE]) == [alone]
    assert pick([alone, UNIT, AVERAGE, JUMP]) == [alone, JUMP]


def test_a_nickname_with_digits_or_punctuation_carries_no_number():
    fact = dict(
        WINNER,
        wie="Tim2!",
        uitleg="Tim2! (Blauw) won nipt met 136 stappen, een voorsprong van 1 stap op de nummer twee.",
    )
    names = {"Tim2!", "Blauw"}
    assert check_line("Tim2! won nipt met 136 stappen, wat een loper!", fact, names, 12) is None
    assert check_line("Tim2! won met 2 stappen voorsprong.", fact, names, 12) is not None


def test_thousands_are_the_same_number():
    fact = dict(UNIT, waarde=1234.0, uitleg="De beste unit was Blauw, met samen 1234 stappen.")
    assert check_line("Unit Blauw liep samen 1.234 stappen.", fact, {"Blauw"}, 12) is None


def test_the_round_number_only_counts_after_ronde():
    assert check_line("Julia-bot won ronde 12 met 136 stappen.", WINNER, NAMES_12, 12) is None
    assert check_line("Julia-bot won met 136 stappen, 12 voor de rest.", WINNER, NAMES_12, 12) is not None


def test_the_prompt_has_no_digits_and_numbers_the_sentences():
    # The measurement: a number in an example came back as a result ('won met 136' where it was 146). The only
    # digits are the line numbers of the measured wording ('regel 1 herschrijft zin 1, regel 2 zin 2').
    rules = REPORT_PROMPT.format(n="drie").replace("regel 1 herschrijft zin 1, regel 2 zin 2", "")
    assert not re.search(r"\d", rules)
    prompt = ai_prompt([WINNER, UNIT])
    assert "precies 2 regels" in prompt
    assert prompt.endswith(f"1. {WINNER['uitleg']}\n2. {UNIT['uitleg']}\n</zinnen>")


def test_a_line_is_one_sentence_and_not_much_longer_than_its_fact():
    assert check_line("Julia-bot won met 136 stappen. Karel volgde.", WINNER, NAMES_12, 12) is not None
    # Lower case and no number: only the length stops an extra claim smuggled in through a nickname.
    long = (
        "Julia-bot won nipt met 136 stappen, en iedereen in de zaal vond dat het publiek vandaag "
        "heel hard moest lachen om de organisatie en de muziek in de pauze"
    )
    assert check_line(long, WINNER, NAMES_12, 12) == "veel langer dan de feitzin"


def test_the_winner_may_be_named_with_the_own_unit_but_the_unit_did_not_win():
    assert check_line("Julia-bot van unit Blauw won nipt met 136 stappen.", WINNER, NAMES_12, 12) is None
    assert check_line("Unit Blauw won nipt met 136 stappen.", WINNER, NAMES_12, 12) is not None


def test_a_numeric_nickname_falls_back_to_the_fact_sentence():
    fact = dict(
        WINNER, wie="50", uitleg="50 (Rood) won met 80 stappen, een voorsprong van 30 stappen op de nummer twee."
    )
    line = "50 won met 80 stappen, een voorsprong van 50 stappen op de nummer twee."
    assert check_line(line, dict(fact, unit="Rood"), {"50", "Rood"}, 12) is not None


def test_no_answer_from_ai_gen_says_so():
    lines = checked_lines(None, [WINNER], ROUND_12, 12)
    assert label_for(lines, ai_answered=False) == "De vaste feitzinnen: de AI gaf geen antwoord"
