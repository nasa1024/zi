"""Behavioural tests for the English AI-tone detector (novelforge.craft.ai_tone_en)."""

from __future__ import annotations

import time

import pytest

from novelforge.craft import ai_tone_en
from novelforge.craft.ai_tone import scan_ai_tone
from novelforge.craft.ai_tone_en import THRESHOLDS, scan

AI_PASSAGE = (
    "Mara took a deep breath. Her heart hammered against her ribs as she crossed the hall, "
    "a mix of pride and fear washing over her. She felt a flicker of doubt, a pang of guilt and "
    "a surge of anger all at once.\n\n"
    "Torren glared at the stuck window as if it had personally insulted him. It wasn't a request; "
    "it was a command. He was not angry, he was afraid.\n\n"
    '"Open it," he said, his voice barely above a whisper.\n\n'
    "The message was clear: nothing would ever be the same. Her breath caught in her throat."
)

# Plain, varied prose written for this test: one contrast, no stock phrases.
HUMAN_PASSAGE = (
    "The ferry was late again, and Odile counted the gulls on the railing to pass the time. "
    "There were eleven of them, and one with a bent foot that kept to the end of the rail. "
    "She seemed to be the only passenger who minded the wait. The man beside her read a "
    "newspaper folded into quarters; a boy kicked a crate across the planks until his mother "
    "caught his collar.\n\n"
    '"You\'ll miss the boat," the ticket clerk had told her that morning, and he had been right, '
    "though only by an hour. She had spent the hour in a cafe near the harbour, eating a roll "
    "she did not want and writing a letter she would not send.\n\n"
    "When the ferry finally came it was smaller than she remembered, painted a flat grey, "
    "with a rust stain under the name. She felt oddly fond of it. She carried her bag up the "
    "ramp and found a seat by the window, where the glass was cold against her shoulder and "
    "the town slid backwards into the haze.\n\n"
    "It was not only the weather that had changed, but the whole shape of the coast, which "
    "she noticed only now."
)


def _hit(report, rule):
    return next((h for h in report.hits if h.rule == rule), None)


def _check_examples(text, report):
    for hit in report.hits:
        assert 1 <= len(hit.examples) <= 3
        for ex in hit.examples:
            assert ex in text, (hit.rule, ex)
            assert len(ex) <= 160


def test_ai_passage_fires_expected_rules_with_anchorable_examples():
    report = scan(AI_PASSAGE)
    fired = {h.rule for h in report.hits}
    assert {
        "en.stock_phrase",
        "en.not_x_but_y",
        "en.abstract_noun_of",
        "en.meaning_naming",
        "en.personified_insult",
    } <= fired
    assert report.language == "en"
    _check_examples(AI_PASSAGE, report)
    insult = _hit(report, "en.personified_insult")
    assert insult.kind == "pattern"
    assert any("personally insulted" in ex for ex in insult.examples)
    assert all(h.fix.strip().endswith(".") for h in report.hits)


def test_hits_list_pattern_rules_first_then_by_density():
    report = scan(AI_PASSAGE)
    kinds = [h.kind for h in report.hits]
    assert kinds == sorted(kinds, key=lambda k: k != "pattern")
    for kind in ("pattern", "density"):
        values = [h.per_k for h in report.hits if h.kind == kind]
        assert values == sorted(values, reverse=True)


def test_plain_human_passage_fires_nothing():
    report = scan(HUMAN_PASSAGE)
    assert report.hits == ()
    assert report.out_of_band == 0


def test_counts_cover_every_rule_even_when_under_threshold():
    report = scan("A sense of dread filled the room. It was late.")
    assert set(report.counts) == set(THRESHOLDS)
    assert report.counts["en.abstract_noun_of"] == 1
    assert report.hits == ()


def test_empty_text_has_minimum_units():
    report = scan("")
    assert report.units == pytest.approx(0.1)
    assert report.hits == ()
    assert all(v == 0 for v in report.counts.values())


def test_units_count_narration_words_only():
    narration = "The tide went out. " * 100  # 400 words
    dialogue = '"' + "word " * 600 + '"'
    report = scan(narration + "\n" + dialogue)
    assert report.units == pytest.approx(0.4, abs=0.02)


def test_dialogue_is_masked_for_prose_rules():
    quoted = (
        '"I took a deep breath, my voice barely above a whisper, and it was not fear; it was '
        'a sense of dread," she said.\n"He took a deep breath," Tom said.\n'
        "“Her breath caught in her throat. The message was clear.”\n"
    ) * 3
    report = scan(quoted)
    assert report.counts["en.stock_phrase"] == 0
    assert report.counts["en.not_x_but_y"] == 0
    assert report.counts["en.meaning_naming"] == 0
    assert report.hits == ()
    # The same words as narration do count.
    narrated = "He took a deep breath. Her breath caught in her throat. The message was clear."
    assert scan(narrated).counts["en.stock_phrase"] == 2
    assert scan(narrated).counts["en.meaning_naming"] == 1


def test_open_quote_masks_until_paragraph_end():
    text = '"He took a deep breath and kept talking about the harbour\nand then he left.'
    # The unclosed quote hides only its own paragraph.
    assert scan(text).counts["en.stock_phrase"] == 0


def test_single_density_hit_does_not_fire():
    one = "Mara took a deep breath and opened the door. " + "The hall was empty. " * 40
    report = scan(one)
    assert report.counts["en.stock_phrase"] == 1
    assert _hit(report, "en.stock_phrase") is None
    one_contrast = "It wasn't fear; it was hunger. " + "The hall was empty. " * 40
    report = scan(one_contrast)
    assert report.counts["en.not_x_but_y"] == 1
    assert _hit(report, "en.not_x_but_y") is None


def test_density_rule_needs_both_count_and_density():
    # Two stock phrases fire in a short text but not when diluted in a long one.
    short = (
        "She took a deep breath. Her breath caught in her throat. " + "The hall was quiet. " * 20
    )
    assert _hit(scan(short), "en.stock_phrase") is not None
    long = (
        "She took a deep breath. Her breath caught in her throat. " + "The hall was quiet. " * 1500
    )
    report = scan(long)
    assert report.counts["en.stock_phrase"] == 2
    assert _hit(report, "en.stock_phrase") is None


def test_stock_phrase_matches_across_possessive_pronouns():
    text = (
        "His breath caught in his throat. Her breath caught in her throat. "
        "Their breath caught in their throat. Its heart hammered against its ribs."
    )
    assert scan(text).counts["en.stock_phrase"] == 4


def test_stock_phrase_is_case_and_space_insensitive_and_takes_curly_apostrophes():
    text = "He  TOOK a deep\nbreath. She couldn’t help but feel small."
    assert scan(text).counts["en.stock_phrase"] == 2


def test_repeated_stock_phrase_is_a_pattern_hit():
    text = "She took a deep breath. " + "The hall was empty. " * 30 + "Later he took a deep breath."
    report = scan(text)
    repeat = _hit(report, "en.stock_phrase_repeat")
    assert repeat is not None and repeat.kind == "pattern"
    assert "took a deep breath" in repeat.examples[0]
    assert report.counts["en.stock_phrase_repeat"] == 1
    # The same phrase with different possessives still counts as one phrase.
    mixed = (
        "His breath caught in his throat. "
        + "The hall was empty. " * 30
        + "Her breath caught in her throat."
    )
    assert scan(mixed).counts["en.stock_phrase_repeat"] == 1


def test_whitelist_ignores_matching_text():
    text = (
        "She took a deep breath. His voice barely above a whisper, he waited. "
        "Her breath caught in her throat."
    )
    assert scan(text).counts["en.stock_phrase"] == 3
    assert scan(text, whitelist=["voice barely above a whisper"]).counts["en.stock_phrase"] == 2
    assert scan(text, whitelist=["TOOK A DEEP BREATH", "caught in"]).counts["en.stock_phrase"] == 1
    contrast = "It wasn't fear; it was hunger."
    assert scan(contrast, whitelist=["wasn't fear"]).counts["en.not_x_but_y"] == 0


def test_not_x_but_y_forms():
    text = (
        "It wasn't a threat. It was a promise. "
        "This does not mean she was safe. It means she was watched. "
        "He was not a cruel man, but a tired one. "
        "The shard glowed, not with heat, but with signal."
    )
    report = scan(text)
    assert report.counts["en.not_x_but_y"] == 4
    assert _hit(report, "en.not_x_but_y") is not None


def test_ordinary_negation_is_not_a_contrast():
    text = (
        "He did not know the way, so he asked. She was not sure about the door, however, "
        "and she wasn't going to knock. It was not until noon that anyone came. "
        "They were not alone, but nobody spoke." + " The road was long." * 40
    )
    assert scan(text).counts["en.not_x_but_y"] == 0


def test_abstract_noun_wrapper_needs_abstract_object():
    wrapped = (
        "A sense of dread settled in. A wave of nausea followed, then a flicker of hope and "
        "a pang of guilt." + " The road was long." * 20
    )
    assert scan(wrapped).counts["en.abstract_noun_of"] == 4
    assert _hit(scan(wrapped), "en.abstract_noun_of") is not None
    physical = (
        "He gave a wave of the hand and a rush of the wind took the hat. "
        + "The road was long. " * 20
    )
    assert scan(physical).counts["en.abstract_noun_of"] == 0


def test_meaning_naming_forms():
    for line in (
        "The message was clear.",
        "It was a lesson in patience.",
        "Something had shifted between them.",
        "In that moment, she understood.",
        "This was only the beginning.",
    ):
        report = scan("The kettle boiled. " + line)
        assert report.counts["en.meaning_naming"] == 1, line
        assert _hit(report, "en.meaning_naming").kind == "pattern"


def test_personified_insult_simile():
    text = "He kicked the door as though it had personally offended him, then glared at it."
    report = scan(text)
    hit = _hit(report, "en.personified_insult")
    assert hit is not None and hit.kind == "pattern"
    assert hit.examples == (text,)
    assert scan("He recoiled as if the metal had bitten him.").counts["en.personified_insult"] == 0


def test_meta_leak_is_scanned_over_the_whole_text():
    for text in (
        "Certainly! Here is the chapter you asked for.\n\nShe ran.",
        "```draft\nShe ran.\n```",
        "# Chapter 1\n\nShe ran.",
        "She ran.\n\n- first point\n- second point",
        "She ran.\n\n**Note:** this is a draft.",
        "She ran. I hope this helps!",
        '"As an AI language model, I cannot say," the clerk read aloud.',
    ):
        report = scan(text)
        hit = _hit(report, "en.meta_leak")
        assert hit is not None, text
        assert hit.kind == "pattern"
        _check_examples(text, report)


def test_meta_leak_ignores_ordinary_fiction_formatting():
    text = (
        "Of course, nobody believed him.\n\n* * *\n\nCertainly, the roof leaked.\n\n"
        '"Sure, I can wait," she said.\n\n---\n\nShe ran.'
    )
    assert scan(text).counts["en.meta_leak"] == 0


def test_examples_are_exact_substrings_within_limits_even_for_long_sentences():
    filler = (
        " and the corridor kept going past one closed door after another until the light failed"
    )
    text = (
        "Mara walked on" + filler * 4 + ", and she took a deep breath" + filler * 3 + ". "
        "Later she took a deep breath, and it was quiet.\n"
        "A second paragraph began here and her breath caught in her throat.\n"
    )
    report = scan(text)
    hit = _hit(report, "en.stock_phrase")
    assert hit is not None
    _check_examples(text, report)
    assert any("took a deep breath" in ex for ex in hit.examples)
    assert len(hit.examples) <= 3


def test_examples_prefer_the_whole_sentence():
    text = "The hall was empty. Mara took a deep breath and opened the door. Rain fell."
    assert scan(text).counts["en.stock_phrase"] == 1
    from novelforge.craft.ai_tone_en import _excerpt

    start = text.index("took")
    assert _excerpt(text, start, start + 18) == "Mara took a deep breath and opened the door."


def test_dispatcher_routes_english_to_this_module():
    report = scan_ai_tone(AI_PASSAGE, "en")
    assert report.language == "en"
    assert report.out_of_band >= 4
    assert scan_ai_tone(AI_PASSAGE, "en-US").counts == report.counts


def test_scan_three_thousand_words_is_fast():
    words = len(AI_PASSAGE.split()) + len(HUMAN_PASSAGE.split())
    text = (AI_PASSAGE + "\n\n" + HUMAN_PASSAGE + "\n\n") * (3000 // words + 1)
    assert len(text.split()) >= 3000
    scan(text)  # warm-up (lazy regex caches)
    started = time.perf_counter()
    scan(text)
    assert time.perf_counter() - started < 0.5


def test_thresholds_table_shape():
    assert set(THRESHOLDS) == set(ai_tone_en.RULE_IDS)
    for rule, th in THRESHOLDS.items():
        assert rule.startswith("en.")
        assert th.kind in {"pattern", "density"}
        if th.kind == "density":
            assert th.min_count >= 2 and th.min_per_k > 0
