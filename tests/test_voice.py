"""The voice checks: each one fires on a script that breaks it, and stays quiet on one that does not."""
from conftest import SA
from studio import voice

GOOD = """An engineer closes a bridge.
It is 4 March 1951, and fourteen rivets in the east span are cracked.
Nobody may cross.
Five days later the road is open again, and the repair has not begun.
Two shopkeepers on the east bank say they watched the barriers go.
The council's minutes do not mention it.
No order. No signature.
So who moved them?"""


def rows(text, section="A", claims=()):
    return [{"id": f"SENT-{i:03d}", "section": section, "text": t, "claim_ids": list(claims)}
            for i, t in enumerate(text.splitlines(), 1)]


def codes(text, **k):
    return {i["code"]: i for i in voice.check(rows(text, **k))}


def test_plain_varied_narration_is_left_alone():
    assert voice.check(rows(GOOD)) == [] and voice.check([]) == []


def test_slow_openings():
    for t in ("In this documentary, we look at a bridge.", "Throughout history, bridges have mattered.",
              "Have you ever wondered who closes a bridge?", "It was " + "very " * 20 + "late."):
        assert codes(t)["SLOW_OPENING"]["sentence_id"] == "SENT-001"
    assert "SLOW_OPENING" not in codes("A bridge is shut.\nIn this film it opens again.")
    assert "SLOW_OPENING" not in codes("Today Weston is a quiet town.")


def test_flat_rhythm_needs_an_unbroken_run_in_one_section():
    same = [f"{w} man walked over the old bridge to town." for w in ("One", "Another", "This", "That", "Every", "Some")]
    assert codes("\n".join(same))["FLAT_RHYTHM"]["sentence_id"] == "SENT-001"
    assert "FLAT_RHYTHM" not in codes("\n".join([*same[:3], "Then nobody.", *same[3:]]))
    late = codes("\n".join(["A longer line comes first here and it does not match the rest at all.", *same]))
    assert late["FLAT_RHYTHM"]["sentence_id"] == "SENT-002"
    split = rows("\n".join(same[:3])) + rows("\n".join(same[3:]), section="B")
    assert not voice.check(split)


def test_same_start_and_stacked_questions():
    assert "SAME_START" in codes("He ran.\nHe fell.\nHe got up again.\nHe left.")
    assert "SAME_START" not in codes("He ran.\nHe fell.\nHe got up again.\nThen he left.")
    assert "QUESTIONS_STACKED" in codes("A bridge.\nWho?\nWhy?\nWhen?")
    assert "QUESTIONS_STACKED" not in codes("A bridge.\nWho?\nWhy?\nNobody says.")
    assert "MANY_QUESTIONS" in codes("\n".join(["Who shut it?", "Nobody says."] * 5))


def test_thoughts_need_a_source():
    line = "The barrier is down.\nHe quietly feared the worst."
    assert codes(line)["MIND_READING"]["sentence_id"] == "SENT-002"
    assert "MIND_READING" not in codes(line, claims=["CLM-001"])
    assert "MIND_READING" not in codes('The note is short.\nIt reads "he knew".')


def test_averages_wait_for_a_real_sample():
    long = "The engineer walked slowly along the whole of the closed east span with a lamp and a notebook that cold {} night."
    text = "\n".join(long.format(i) for i in range(voice.SAMPLE))
    assert {"HEAVY_SENTENCES", "FEW_SHORT_LINES"} <= set(codes(text))
    assert not {"HEAVY_SENTENCES", "FEW_SHORT_LINES"} & set(codes("\n".join(text.splitlines()[:-1])))


def test_written_english_is_heard():
    stiff = ["It is a long bridge.", "The council does not say why.", "There is no order.", "Nobody saw it.",
             "He will not answer.", "They could not confirm it.", "That is one name."]
    assert "SOUNDS_WRITTEN" in codes("\n".join(stiff))
    assert "SOUNDS_WRITTEN" not in codes("\n".join(stiff[:4]))
    # Curly apostrophes count, and a few full forms for weight are fine.
    assert "SOUNDS_WRITTEN" not in codes("\n".join([*stiff, "It\u2019s shut.", "She didn\u2019t ask.", "They\u2019re gone."]))
    # A source may speak as it likes, and "it is." cannot be shortened.
    assert "SOUNDS_WRITTEN" not in codes("\n".join(['The note reads "it is not safe and it will not be".'] * 6))
    assert "SOUNDS_WRITTEN" not in codes("\n".join(["Nobody knows where it is."] * 6))


def test_sources_that_split_the_sentence():
    split = ["The captain, they said, had signed it.", "So he, the clerk said, took the key.", "It was, he says, a gift."]
    assert codes("\n".join(split))["SPLIT_BY_SOURCE"]["sentence_id"] == "SENT-001"
    assert "SPLIT_BY_SOURCE" not in codes("\n".join(split[:2]))
    assert "SPLIT_BY_SOURCE" not in codes("\n".join(["They said the captain had signed it.", "He left, she said."] * 3))


def test_research_notes_are_not_narration():
    assert codes("A bridge.\nNo paper read for this film gives a date.")["DESK_TALK"]["sentence_id"] == "SENT-002"
    assert "DESK_TALK" not in codes("None of the papers we read gives a date.")


def test_short_forms_do_not_change_what_counts_as_doubt():
    from studio.lint import _HEDGE
    for t in ("We can\u2019t know for sure.", "Historians don\u2019t know."):
        assert _HEDGE.search(voice.straight(t))
    assert not _HEDGE.search("He can't swim.")


def test_stock_phrases_belong_to_the_narrator_not_the_source():
    assert voice.stock_phrases("You won\u2019t believe it.") == ["you won't believe"]
    assert voice.stock_phrases("The mayor said \u201cit changed everything\u201d that week.") == []
    assert "REPEATED_TURN" in codes("\n".join(["It was not just a bridge.", "A road.", "This wasn't only a road.", "No.",
                                               "They are not merely late."]))


def test_voice_reaches_the_check_and_never_blocks(flow):
    st, p = flow.st, flow.p
    flow.research().approve().write("## A\n> visual: x\n> opens: LOOP-001\nIn this documentary, we follow a bridge.\n"
                                    "She knew.\n> closes: LOOP-001\n")
    found = {i["code"]: i["level"] for i in st.lint(p)}
    assert found["SLOW_OPENING"] == found["MIND_READING"] == "WARN"
    assert st.script(p) and st.passed(p, "SELF_AUDIT") and SA


def test_the_writer_is_told_the_style():
    import pytest
    pytest.importorskip("anthropic")
    from web import runner
    from studio.schema import FC, RD
    assert "# NARRATION STYLE" in runner.system(SA)
    assert "## WRITE IT AS SPEECH" in runner.system(SA)
    assert "# NARRATION STYLE" not in runner.system(RD) + runner.system(FC)
