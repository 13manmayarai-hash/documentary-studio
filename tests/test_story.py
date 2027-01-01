"""How the story is built: loops that move, turns that rest on evidence, plants that are paid off."""
import pytest

from studio import export, lint
from studio.core import StudioError

SA = "story_architect"
TEN = "one two three four five six seven eight nine ten."


def issues(body, wpm=60):
    """At 60 words a minute one line of TEN lasts ten seconds."""
    parsed = lint.parse_script(body)
    assert not parsed["bad"]
    return {code: (level, msg) for level, code, msg in lint.story_issues(parsed, lint.cut(parsed, wpm))}


def lines(n):
    return "\n".join([TEN] * n)


def test_story_marks_stay_out_of_the_crews_directions():
    parsed = lint.parse_script("## A\n> visual: x\n> opens: LOOP-001\nOne two.\n> advances: LOOP-001\n> turn: y\n"
                               "> plants: a lamp\nThree.\n> pays: A lamp.\n> closes: LOOP-001")
    c = lint.cut(parsed, 60)
    assert [q["cue"] for s in c["sections"] for b in s["beats"] for q in b["cues"]] == ["visual"]
    assert [(m["mark"], m["time"]) for m in c["marks"]] == [("advances", 2), ("turn", 2), ("plants", 2), ("pays", 3)]
    assert "PLANT_NEVER_PAID" not in issues("## A\nOne.\n> plants: a lamp\nTwo.\n> pays: A lamp.")
    assert lint.parse_script("## A\n> advances: the question\nOne.")["bad"]


@pytest.mark.parametrize("body,code", [
    ("One.\n> plants: a lamp\nTwo.", "PLANT_NEVER_PAID"),
    ("One.\n> pays: a lamp\nTwo.", "PAYOFF_NOT_PLANTED"),
    ("One.\n> pays: a lamp\nTwo.\n> plants: a lamp\nThree.", "PAYOFF_BEFORE_PLANT"),
    ("One.\n> advances: LOOP-001\nTwo.\n> opens: LOOP-001\nThree.\n> closes: LOOP-001", "LOOP_NOT_OPEN"),
    ("> opens: LOOP-001\nOne.\n> closes: LOOP-001\nTwo.\n> advances: LOOP-001\nThree.", "LOOP_NOT_OPEN"),
])
def test_marks_that_contradict_the_script_block_it(body, code):
    assert issues("## A\n" + body)[code][0] == "HARD"


def test_a_turn_needs_evidence_close_behind_it():
    assert "TURN_WITHOUT_EVIDENCE" in issues("## A\n> turn: x\nOne.\nTwo.\nThree.\nFour. [CLM-001]")
    assert "TURN_WITHOUT_EVIDENCE" not in issues("## A\n> turn: x\nOne.\nTwo.\nThree. [CLM-001]")


def test_a_long_loop_has_to_move():
    # 50 lines are 500 seconds. The loop is left alone for all of them, then for no more than 250, then for 240.
    whole = "## A\n> opens: LOOP-001\n{}\n> closes: LOOP-001"
    assert "NO_STORY_MARKS" in issues(whole.format(lines(50)))
    late = issues(whole.format(lines(25) + "\n> advances: LOOP-001\n" + lines(25)))
    assert late["LOOP_FORGOTTEN"][0] == "WARN" and "FLAT_STRETCH" in late
    assert not issues(whole.format(lines(24) + "\n> advances: LOOP-001\n" + lines(24)))


def test_shape_of_the_questions():
    n = range(1, 6)
    together = "## A\n" + "".join(f"> opens: LOOP-00{i}\n{TEN}\n" for i in n) + "".join(f"> closes: LOOP-00{i}\n" for i in n)
    assert {"TOO_MANY_OPEN", "ANSWERS_BUNCHED"} == set(issues(together))
    chain = "## A\n" + "".join(f"> opens: LOOP-00{i}\n{lines(6)}\n> closes: LOOP-00{i}\n" for i in n)
    found = issues(chain + "> advances: LOOP-005")
    assert set(found) == {"NO_THROUGH_LINE"} and found["NO_THROUGH_LINE"][0] == "WARN"


def test_marks_are_checked_when_a_script_is_saved_and_shown_in_the_export(flow):
    st, p = flow.st, flow.p
    flow.research().approve().write()
    body = st.script(p)["body"]
    with pytest.raises(StudioError, match="LOOP-009"):
        st.put_script(p, body + "> advances: LOOP-009\n", SA)
    st.put_script(p, body.replace("Then something", "> plants: the east span\nThen something"), SA)
    with pytest.raises(StudioError, match="never paid off"):
        flow.self_audit()
    st.put_script(p, body.replace("Then something", "> plants: the east span\nThen something") + "> pays: The east span\n", SA)
    flow.self_audit()
    text = export.story_map(st, p)
    assert text.index("Question opens") < text.index("Plant") < text.index("Payoff") < text.index("Question closes")
    assert "Who reopened it?" in text
