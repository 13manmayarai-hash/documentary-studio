"""Script Check. The splitting runs anywhere; the rest needs the hosted site's test database, like test_web.py."""
import base64
import io
import os
import re
import zipfile

import pytest
from test_web import Link, plan, site  # noqa: F401  shared fixtures

from studio import check
from studio.core import StudioError

SCRIPT = """# Cold open
The engineer closed the bridge on 4 March 1951. He had found 14 cracked rivets.

Mr. Hale, the mayor, took a bribe to open it again. What was he thinking?

# After
The council said \u201cthe east span must not carry traffic\u201d. It reopened on 12 March 1951."""
RIVETS = "after finding 14 cracked rivets in the east span"
CLOSED = "The engineer closed the bridge on 4 March 1951"


def texts(body):
    return [s for _, _, s in check.split(body)]


def test_sentences_are_split_where_a_reader_would():
    assert texts(SCRIPT) == [
        "The engineer closed the bridge on 4 March 1951.", "He had found 14 cracked rivets.",
        "Mr. Hale, the mayor, took a bribe to open it again.", "What was he thinking?",
        "The council said \u201cthe east span must not carry traffic\u201d.", "It reopened on 12 March 1951."]
    assert texts("The U.S. Navy paid $3.5 million. J. R. Smith signed.") == ["The U.S. Navy paid $3.5 million.",
                                                                          "J. R. Smith signed."]
    assert texts("He said no. Then he left... and came back.") == ["He said no.", "Then he left... and came back."]
    assert texts("It was dark\nand cold.\nA new line") == ["It was dark and cold.", "A new line"]
    assert texts("\u092f\u0939 \u090f\u0915 \u0939\u0948\u0964 \u092f\u0939 \u0926\u094b \u0939\u0948\u0964") == [
        "\u092f\u0939 \u090f\u0915 \u0939\u0948\u0964", "\u092f\u0939 \u0926\u094b \u0939\u0948\u0964"]


def test_no_word_is_lost():
    body = "One (two). \u201cThree four!\u201d Five\n\nVISUAL: a map\n- six, seven\n8. nine? Ten vs. eleven e.g. twelve. etc"
    assert "".join(texts(body)).replace(" ", "") == re.sub(r"\s", "", body)


def docx(xml):
    f = io.BytesIO()
    with zipfile.ZipFile(f, "w") as z:
        z.writestr("word/document.xml", xml)
    return f.getvalue()


def test_word_files():
    w = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
    p = lambda t, s="": f'<w:p><w:pPr>{s}</w:pPr><w:r><w:t>{t}</w:t></w:r><w:del><w:r><w:delText>gone</w:delText></w:r></w:del></w:p>'  # noqa: E731
    good = docx(f'<w:document {w}><w:body>{p("Opening", """<w:pStyle w:val="Heading1"/>""")}{p("A line.")}</w:body></w:document>')
    assert check.read_docx(good) == "# Opening\n\nA line."
    for bad in (b"x", docx('<!DOCTYPE a [<!ENTITY b "c">]><a>&b;</a>'), docx("<a>")):
        with pytest.raises(StudioError):
            check.read_docx(bad)


# ---------- on the site

class Job:
    def __init__(self, site, body=SCRIPT):  # noqa: F811
        self.site, self.link = site, Link(site)
        self.p = site.post("/api/checks", {"title": "The bridge", "body": body})["id"]
        self.begin()

    def begin(self):
        self.job = re.search(r"^job: (\S+)$", self.link.call("begin_script_check", check=self.p), re.M)[1]

    def do(self, name, bad=False, **a):
        return self.link.call(name, bad=bad, job=self.job, **a)

    def sources(self):
        self.do("add_records", kind="source", records=[
            {"title": "Report", "source_type": "PRIMARY", "url": self.site.pages + "/report"},
            {"title": "News", "source_type": "SECONDARY", "url": self.site.pages + "/news"},
            {"title": "Wiki", "source_type": "TERTIARY", "url": self.site.pages + "/copy"}])
        for i in ("SRC-001", "SRC-002", "SRC-003"):
            self.do("fetch_source", id=i)
        self.do("add_records", kind="search", records=[{"query": "Hale bribe", "route": "DIRECT", "result_summary": "Nothing"}])

    def find(self, n, finding, bad=False, **k):
        return self.do("record_findings", bad=bad, items=[{"line_id": f"L-{n:03d}", "finding": finding, **k}])

    def view(self):
        return self.site.get(f"/api/checks/{self.p}")

    def words(self):
        r = self.site.get(f"/api/checks/{self.p}/report")
        xml = zipfile.ZipFile(io.BytesIO(r.get_data())).read("word/document.xml").decode()
        return re.sub(r"<[^>]+>", "", xml.replace("</w:p>", "\n"))


q = lambda t, s="SRC-001", **k: {"source_id": s, "passage": t, **k}  # noqa: E731
AGAINST = {"stance": "CONTRADICTS"}


@pytest.fixture
def job(plan):  # noqa: F811
    j = Job(plan)
    j.sources()
    return j


HOSTED = pytest.mark.skipif(not os.environ.get("STUDIO_TEST_PG"), reason="set STUDIO_TEST_PG to test the hosted site")


def finish(j):
    j.find(1, "SOURCE_FOUND", passages=[q(CLOSED)])
    j.find(2, "SOURCE_FOUND", passages=[q(RIVETS)])
    j.find(3, "NO_SOURCE", search_ids=["SCH-001"], correction="Cut the line.", legal="Accuses a named mayor of a crime.")
    j.find(4, "NOTHING_TO_CHECK")
    j.find(5, "SOURCE_FOUND", passages=[q("the east span must not carry traffic")])
    j.find(6, "CONTRADICTED", passages=[q("the bridge at Testville was reopened on 9 March 1951", "SRC-002", **AGAINST)],
           correction="It reopened on 9 March 1951.")


@HOSTED
def test_a_check_from_paste_to_report(job):
    assert "UNFINISHED" in job.words().upper() and "6 of 6 lines have not been checked" in job.words()
    finish(job)
    v = job.view()
    assert v["done"] and v["status"] == "Every line has been looked at. 2 lines need attention"
    text = job.words()
    for part in ("Contradicted", "It reopened on 9 March 1951.", "Searched for: Hale bribe", "Accuses a named mayor",
                 "Claude\u2019s judgement".replace("\u2019", "'"), "Used for lines 1, 2, 5"):
        assert part in text, part
    assert "verified" not in text.lower() and "Unfinished" not in text
    assert f"/checks#{job.p}" in job.do("finish_work", report="Done.")
    assert "not valid" in job.do("get_lines", bad=True)
    assert "Every line" in job.link.call("begin_script_check", bad=True, check=job.p)


@HOSTED
def test_a_finding_cannot_say_more_than_was_done(job):
    refuse = lambda n, f, why, **k: why in job.find(n, f, bad=True, **k) or pytest.fail(job.find(n, f, bad=True, **k))  # noqa: E731
    refuse(1, "SOURCE_FOUND", "quote the passage")
    refuse(1, "SOURCE_FOUND", "not in the saved copy", passages=[q("The engineer closed the bridge on 5 March 1951")])
    refuse(1, "SOURCE_FOUND", "1951, 4 is not", passages=[q("until they were finished. Padding so the page")])
    refuse(1, "SOURCE_FOUND", "a source contradicts", passages=[q(CLOSED), q(RIVETS, **AGAINST)])
    refuse(6, "SOURCE_FOUND", "encyclopedia", passages=[q("was reopened on 9 March 1951, before any repair", "SRC-003")])
    refuse(5, "SOURCE_FOUND", "the quoted words", passages=[q("the bridge at Testville was reopened", "SRC-002")])
    refuse(6, "CONTRADICTED", "quote the passage that contradicts", correction="x")
    refuse(6, "CONTRADICTED", "wording you suggest", passages=[q("was reopened on 9 March 1951, before", "SRC-002", **AGAINST)])
    refuse(6, "DISPUTED", "each side", passages=[q(CLOSED)], correction="x")
    refuse(3, "NO_SOURCE", "Without a search", correction="x")
    refuse(3, "NO_SOURCE", "No search", correction="x", search_ids=["SCH-009"])
    refuse(3, "NEEDS_CAVEAT", "use NO_SOURCE", correction="x")
    refuse(3, "NOTHING_TO_CHECK", "why there is nothing")
    refuse(4, "NOTHING_TO_CHECK", "something to check", passages=[q(CLOSED)])
    refuse(99, "NOTHING_TO_CHECK", "not in the current script")
    assert job.view()["tally"]["PENDING"] == 6


@HOSTED
def test_a_batch_is_saved_whole_or_not_at_all(job):
    job.do("record_findings", bad=True, items=[{"line_id": "L-004", "finding": "NOTHING_TO_CHECK"},
                                              {"line_id": "L-001", "finding": "SOURCE_FOUND"}])
    assert job.view()["tally"]["PENDING"] == 6


@HOSTED
def test_a_withdrawn_source_takes_its_findings_along(job):
    finish(job)
    job.do("withdraw_record", kind="source", id="SRC-001", reason="A forgery")
    v = job.view()
    assert v["tally"]["PENDING"] == 3 and not v["done"]


@HOSTED
def test_a_corrected_version_is_checked_again_where_it_changed(job):
    finish(job)
    rev = lambda b, code=200: job.site.post(f"/api/checks/{job.p}/script", {"body": b}, code)  # noqa: E731
    rev(SCRIPT, 400)
    rev(SCRIPT.replace("12 March", "9 March"))
    v = job.view()
    assert [x["finding"] and x["finding"]["finding"] for x in v["lines"]] == [
        "SOURCE_FOUND", "SOURCE_FOUND", "NO_SOURCE", "NOTHING_TO_CHECK", None, None]
    assert v["version"] == 2 and v["lines"][5]["id"] == "L-008"         # a changed line is a new line
    rev(SCRIPT.replace("The engineer closed", "Nobody closed"))         # the paragraph after a change is read again too
    assert [bool(x["finding"]) for x in job.view()["lines"]] == [False] * 6
    other = " ".join(f"Completely different sentence number{n} about volcano{n} eruptions." for n in range(30))
    assert "different script" in rev(other, 400)["error"]


@HOSTED
def test_only_its_owner_opens_a_check(job):
    c, _ = job.site.guest()
    for path in ("", "/report"):
        job.site.get(f"/api/checks/{job.p}{path}", 404, c)
    for what in ("script", "reply", "stop", "source"):
        job.site.post(f"/api/checks/{job.p}/{what}", {}, 404, c)
    assert job.site.get("/api/checks", c=c)["checks"] == []
    theirs = job.site.post("/api/checks", {"title": "Mine", "body": SCRIPT}, c=c)["id"]
    job.site.get(f"/api/checks/{theirs}", 404)                          # not even the site's owner
    assert "no such script" in job.link.call("begin_script_check", bad=True, check=theirs)
    anyone = job.site.app.test_client()
    job.site.get(f"/api/checks/{job.p}", 401, anyone)
    assert anyone.get("/checks").status_code == 302
    job.site.post("/api/checks", {"title": "x", "body": "A line."}, 403, headers={})


@HOSTED
def test_a_check_is_not_a_film_and_a_film_is_not_a_check(job):
    assert job.site.get("/api/projects").get_json() == []
    job.site.get(f"/api/projects/{job.p}", 404)
    assert "no such film" in job.link.call("begin_work", bad=True, film=job.p)
    for tool, a in (("put_script", {"body": "x", "note": "x"}), ("status", {}), ("decide_gate", {"gate": "RIGHTS", "decision": "APPROVED"})):
        assert "has no tool" in job.do(tool, bad=True, **a)
    assert "only the kinds" in job.do("add_records", bad=True, kind="claim", records=[{"claim": "x"}])
    film = job.site.film()
    key = job.link.begin(film)
    assert "no tool" in job.link.call("get_lines", bad=True, job=key)


@HOSTED
def test_the_owners_file_and_answer_are_shown_as_theirs(job):
    data = base64.b64encode(b"Interview: the mayor told us that he took a bribe to open the bridge again.").decode()
    s = job.site.post(f"/api/checks/{job.p}/source", {"title": "Interview", "source_type": "PRIMARY", "name": "a.txt", "data": data})
    job.find(3, "NEEDS_CAVEAT", passages=[q("the mayor told us that he took a bribe", s["id"])], correction="By his own account.")
    job.site.post(f"/api/checks/{job.p}/reply", {"line_id": "L-003", "text": "We have the tape."})
    text = job.words()
    assert "File supplied by the script's owner" in text and "The owner's answer: We have the tape." in text
    assert job.view()["lines"][2]["finding"]["finding"] == "NEEDS_CAVEAT"
    job.site.post(f"/api/checks/{job.p}/source", {"title": "x", "source_type": "PRIMARY", "name": "a.bin", "data": "AAAA"}, 400)
    assert len(job.view()["sources"]) == 4                              # a file nobody can read is not kept


@HOSTED
def test_a_new_conversation_takes_over_and_limits_hold(job):
    old = job.job
    job.begin()
    assert "not valid" in job.link.call("get_lines", bad=True, job=old)
    assert '"total": 6' in job.do("get_lines")
    job.site.post("/api/checks", {"title": "x", "body": "word " * 15_001}, 400)
    job.site.post("/api/checks", {"title": "", "body": "A line."}, 400)
    job.site.post("/api/connection", {})
    assert job.view()["run"]["status"] == "STOPPED"


def customer(site, monkeypatch, checks_left):  # noqa: F811
    """Somebody who signed up, on a free plan with this many checks."""
    import psycopg

    from web import plans
    monkeypatch.setitem(plans.PLANS["free"], "checks", checks_left)
    c, _ = site.guest()
    with psycopg.connect(os.environ["DATABASE_URL"]) as con:
        con.execute("UPDATE studio.users SET origin='signup' WHERE is_admin=0")
    return c


@HOSTED
def test_a_check_is_paid_for_once_when_work_starts(plan, monkeypatch):  # noqa: F811
    c = customer(plan, monkeypatch, 1)
    left = lambda: plan.get("/api/account", c=c)["checks"]["left"]  # noqa: E731
    monkeypatch.setattr(plan, "c", c)
    first = plan.post("/api/checks", {"title": "First", "body": SCRIPT})["id"]
    assert left() == 1                                                  # pasting costs nothing
    job = Job(plan)
    assert left() == 0
    plan.post(f"/api/checks/{job.p}/script", {"body": SCRIPT + " More."})
    job.begin()                                                         # a corrected version is part of the same check
    assert "no script checks left" in job.link.call("begin_script_check", bad=True, check=first)
    assert not plan.get(f"/api/checks/{first}")["started"]


@HOSTED
def test_a_check_can_be_deleted_for_good(job):
    finish(job)
    job.site.post(f"/api/checks/{job.p}/delete", {"title": "Something else"}, 400)
    job.site.post(f"/api/checks/{job.p}/delete", {"title": "The bridge"})
    import psycopg

    from web import plans
    from web.store import WebStudio
    st = WebStudio()
    tables = plans.project_tables(st)
    st.close()
    assert {"checks", "check_scripts", "check_lines", "check_findings", "check_replies"} <= set(tables)
    with psycopg.connect(os.environ["DATABASE_URL"]) as con:
        for t in tables:
            assert con.execute(f"SELECT count(*) FROM studio.{t} WHERE project=%s", (job.p,)).fetchone()[0] == 0, t
    assert "not valid" in job.do("get_lines", bad=True)
