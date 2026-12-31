import json
import re
import threading
import urllib.error
import urllib.request

import pytest

from conftest import CLOSED, FC, RD, REOPENED, SA, SCRIPT, US
from studio import coverage, export, fetch, lint, papers, textmatch
from studio.core import Studio, StudioError
from studio.server import make


def refuses(match):
    return pytest.raises(StudioError, match=match)


# ---- whole process

def test_full_run_reaches_delivery_and_exports(flow):
    st, p = flow.st, flow.p
    flow.research().approve().write().check().rights()
    assert st.stage(p) == "DELIVERY"
    st.decide_gate(p, "DELIVERY", "APPROVED", US)
    assert st.stage(p) == "DELIVERED"
    out = export.export(st, p)
    root = st.projects_dir / p
    for f in ("project_bundle.json", "02_SOURCES/source_register.json", "07_SCRIPT/final_script.md",
              "10_CREDITS/final_credits.md", "11_DELIVERY/quality_report.md", "06_STORY/approved_angle.md"):
        assert (root / f).stat().st_size, f
    narration = (root / "07_SCRIPT/final_narration.md").read_text()
    assert "CLM-" not in narration and "visual" not in narration
    assert "Testville Council" in (root / "10_CREDITS/sources.md").read_text()
    assert "approved for delivery" in (root / "11_DELIVERY/final_documentary_package.md").read_text()
    assert out["stage"] == "DELIVERED"


def test_stages_cannot_be_skipped(flow):
    st, p = flow.st, flow.p
    flow.research()
    with refuses("after the user approves"):
        st.put_script(p, SCRIPT, SA)
    with refuses("RESEARCH comes first"):
        st.decide_gate(p, "ANGLE", "APPROVED", US, angle="ANG-001")
    with refuses("open limitations"):
        st.decide_gate(p, "RESEARCH", "APPROVED", US)
    flow.approve()
    with refuses("not finished the self-audit"):
        st.audit(p, [], FC)


def test_research_gate_ignores_volume(st, web):
    p = st.create_project(title="Many", topic="t", central_question="Why?")["slug"]
    for i in range(40):
        st.add(p, "source", {"title": f"S{i}", "source_type": "SECONDARY", "url": f"{web}/x{i}"}, RD)
        st.add(p, "claim", {"claim": f"C{i}", "classification": "UNKNOWN"}, RD)
    with refuses("Central question QST-001 is UNINVESTIGATED"):
        st.decide_gate(p, "RESEARCH", "APPROVED", US, limitations="fine")


# ---- agent isolation

def test_roles_are_separate(flow):
    st, p = flow.st, flow.p
    flow.research()
    with refuses("may not add a claim"):
        st.add(p, "claim", {"claim": "x", "classification": "UNKNOWN"}, SA)
    with refuses("may not edit a claim"):
        st.update(p, "claim", "CLM-002", {"classification": "FACT"}, SA, "better story")
    with refuses("may not add a loop"):
        st.add(p, "loop", {"opening_question": "q", "stakes": "s"}, RD)
    with refuses("decided by the user"):
        st.decide_gate(p, "RESEARCH", "APPROVED", RD, limitations="x")
    flow.approve()
    with refuses("may not write the script"):
        st.put_script(p, SCRIPT, RD)
    flow.write()
    for r in (SA, RD, US):
        with refuses("Only the fact_checker"):
            st.audit(p, [], r)
    with refuses("decided by the fact_checker"):
        st.decide_gate(p, "FACT_CHECK", "APPROVED", SA)
    with refuses("Only the user imports"):
        st.import_source(p, "SRC-001", __file__, RD)


# ---- sources

def test_source_is_inspected_only_after_retrieval(flow):
    st, p = flow.st, flow.p
    flow.research()
    s = st.add(p, "source", {"title": "Gone", "source_type": "PRIMARY", "url": flow.web + "/missing"}, RD)
    assert s["access_status"] == "NOT_RETRIEVED"
    with refuses("worked out by the system"):
        st.update(p, "source", s["id"], {"access_status": "ACCESSIBLE"}, RD)
    r = st.fetch_source(p, s["id"], RD)
    assert "404" in r["error"] and r["access_status"] == "INACCESSIBLE" and r["link_status"] == "BROKEN"
    with refuses("needs a supporting excerpt"):
        st.add(p, "claim", {"claim": "c", "classification": "FACT",
                            "evidence": [{"source_id": s["id"], "excerpt": CLOSED}]}, RD)


def test_link_that_breaks_later_keeps_the_inspected_copy(flow):
    st, p = flow.st, flow.p
    flow.research()
    st.con.execute("UPDATE sources SET url=? WHERE id='SRC-001'", (flow.web + "/missing",))
    s = st.fetch_source(p, "SRC-001", RD)
    assert (s["access_status"], s["link_status"]) == ("ACCESSIBLE", "BROKEN")
    assert st.support(p, "CLM-001")


def test_duplicates_do_not_count_as_corroboration(flow):
    st, p = flow.st, flow.p
    flow.research()
    with refuses("already registered as SRC-002"):
        st.add(p, "source", {"title": "Again", "source_type": "SECONDARY",
                             "url": flow.web + "/news/?utm_source=x#top"}, RD)
    st.add(p, "source", {"title": "Reprint", "source_type": "SECONDARY", "url": flow.web + "/copy"}, RD)
    assert st.fetch_source(p, "SRC-003", RD)["duplicate_of"] == "SRC-002"
    st.add(p, "evidence", {"claim_id": "CLM-002", "source_id": "SRC-003", "excerpt": REOPENED}, RD)
    assert len(st.support(p, "CLM-002")) == 2 and len(st.origins(p, "CLM-002")) == 1
    st.update(p, "source", "SRC-002", {"origin_note": "Wire report"}, RD)
    assert len(st.origins(p, "CLM-002")) == 1
    assert "CLM-002" in coverage.coverage(st, p)["single_origin"]


def test_stub_redirect_and_original_bytes(flow):
    st, p = flow.st, flow.p
    flow.research()
    st.add(p, "source", {"title": "Paywall", "source_type": "SECONDARY", "url": flow.web + "/stub"}, RD)
    assert st.fetch_source(p, "SRC-003", RD)["access_status"] == "PARTIAL"
    st.add(p, "source", {"title": "Moved", "source_type": "SECONDARY", "url": flow.web + "/moved"}, RD)
    st.fetch_source(p, "SRC-004", RD)
    d = st.document(p, "SRC-004")
    assert d["final_url"].endswith("/report")
    assert fetch.sha256((st.projects_dir / p / d["file"]).read_bytes()) == d["sha256"]


def test_pdf_quotes_get_their_page(flow):
    st, p = flow.st, flow.p
    flow.research()
    st.add(p, "source", {"title": "Paper", "source_type": "PRIMARY", "url": flow.web + "/pdf"}, RD)
    st.fetch_source(p, "SRC-003", RD)
    st.add(p, "claim", {"claim": "The toll ended in 1949.", "classification": "FACT", "evidence": [
        {"source_id": "SRC-003", "excerpt": "the toll was abolished in 1949"}]}, RD)
    assert st.support(p, "CLM-003")[0]["page_or_timestamp"] == "p. 2"


def test_private_addresses_are_refused(monkeypatch):
    monkeypatch.delenv("STUDIO_ALLOW_PRIVATE_HOSTS", raising=False)
    for u in ("http://127.0.0.1/", "http://localhost/", "http://169.254.169.254/x", "http://[::1]/", "file:///etc/passwd"):
        with pytest.raises(fetch.FetchError):
            fetch.check_url(u)


@pytest.mark.parametrize("quote,ok", [
    ("The engineer CLOSED the bridge on 4  March 1951", True),
    ("the east span must not carry traffic\" until they were finished", True),
    ("closed the bridge on 4 March 1951 ... cracked rivets in the east span", True),
    ("cracked rivets in the east span ... closed the bridge on 4 March 1951", False),
    ("closed the bridge on 5 March 1951 after finding", False),
    ("the bridge", False),
    ("hidden script words here", False),
    ("", False),
])
def test_passage_matching(quote, ok):
    from conftest import REPORT
    assert textmatch.find(quote, fetch.extract(REPORT.encode(), "text/html")[1])[0] is ok


# ---- claims

def test_invented_quote_cannot_become_fact(flow):
    st, p = flow.st, flow.p
    flow.research()
    ev = [{"source_id": "SRC-001", "excerpt": "The mayor personally ordered the bridge reopened"}]
    with refuses("needs a supporting excerpt"):
        st.add(p, "claim", {"claim": "The mayor did it", "classification": "FACT", "evidence": ev}, RD)
    assert len(st.list(p, "claim")) == 2 and len(st.list(p, "evidence")) == 2      # nothing half-saved
    c = st.add(p, "claim", {"claim": "The mayor did it", "classification": "REPORTED_CLAIM", "evidence": ev}, RD)
    assert coverage.coverage(st, p)["quotes_not_found"]
    with refuses("needs a supporting excerpt"):
        st.update(p, "claim", c["id"], {"classification": "FACT"}, RD, "sounds right")
    with refuses("needs a reason"):
        st.update(p, "claim", "CLM-002", {"classification": "FACT"}, RD)


def test_inference_and_hypothesis_rules(flow):
    st, p = flow.st, flow.p
    flow.research()
    with refuses("needs basis_claim_ids"):
        st.add(p, "claim", {"claim": "So it was unsafe", "classification": "INFERENCE"}, RD)
    with refuses("cannot be VERIFIED"):
        st.add(p, "claim", {"claim": "h", "classification": "HYPOTHESIS", "verification_status": "VERIFIED"}, RD)
    with refuses("disproof_attempt"):
        st.add(p, "hypothesis", {"hypothesis": "h", "supporting_evidence": ["CLM-001"], "status": "SUPPORTED"}, RD)
    with refuses("is a CORRELATION"):
        st.add(p, "connection", {"entity_a": "a", "entity_b": "b", "relationship": "caused", "nature": "CAUSAL",
                                 "evidence_ids": ["CLM-001"]}, RD)
    with refuses("every cited claim VERIFIED"):
        st.add(p, "connection", {"entity_a": "a", "entity_b": "b", "relationship": "r", "nature": "CORRELATION",
                                 "evidence_ids": ["CLM-002"], "confidence": "HIGH"}, RD)


def test_fact_from_an_encyclopedia_alone_is_flagged(flow):
    st, p = flow.st, flow.p
    flow.research()
    assert not coverage.coverage(st, p)["facts_on_tertiary_only"]
    st.update(p, "source", "SRC-001", {"source_type": "TERTIARY"}, RD)
    assert coverage.coverage(st, p)["facts_on_tertiary_only"] == ["CLM-001"]
    with refuses("resting only on an encyclopedia"):
        st.decide_gate(p, "RESEARCH", "APPROVED", US)


def test_disputed_is_never_also_verified(flow):
    st, p = flow.st, flow.p
    flow.research()
    r = st.update(p, "claim", "CLM-001", {"classification": "DISPUTED"}, RD)
    assert r["verification_status"] == "PARTIAL"
    with refuses("DISPUTED cannot be VERIFIED"):
        st.update(p, "claim", "CLM-001", {"verification_status": "VERIFIED"}, RD, "x")


def test_contradictory_evidence_must_be_faced(flow):
    st, p = flow.st, flow.p
    flow.research()
    st.add(p, "evidence", {"claim_id": "CLM-001", "source_id": "SRC-002", "stance": "CONTRADICTS",
                           "excerpt": REOPENED}, RD)
    with refuses("contradicting evidence"):
        st.decide_gate(p, "RESEARCH", "APPROVED", US, limitations="ok")
    st.add(p, "contradiction", {"summary": "Closed or open?", "claim_ids": ["CLM-001", "CLM-002"]}, RD)
    with refuses("Contradictions still open: CTR-001"):
        st.decide_gate(p, "RESEARCH", "APPROVED", US, limitations="ok")
    with refuses("resolution"):
        st.update(p, "contradiction", "CTR-001", {"status": "RESOLVED"}, RD)
    st.update(p, "contradiction", "CTR-001", {"status": "RESOLVED", "resolution": "Both hold on different days"}, RD)
    flow.approve()


def test_downgrade_exposes_records_that_relied_on_it(flow):
    st, p = flow.st, flow.p
    flow.research()
    st.update(p, "claim", "CLM-001", {"classification": "DISPUTED", "verification_status": "PARTIAL"}, RD)
    with refuses("EVT-001: a VERIFIED event needs VERIFIED claims"):
        st.decide_gate(p, "RESEARCH", "APPROVED", US, limitations="ok")


# ---- timeline

@pytest.mark.parametrize("date,precision", [("1951", "EXACT"), ("1951-02-30", "EXACT"), ("1951-3", "MONTH"),
                                            ("1951", "UNKNOWN"), ("1951", "RANGE"), (None, "YEAR")])
def test_false_date_precision_is_refused(flow, date, precision):
    flow.research()
    with pytest.raises(StudioError):
        flow.st.add(flow.p, "event", {"event": "e", "date": date, "date_precision": precision}, RD)


def test_chronology_conflicts_block_the_gate(flow):
    st, p = flow.st, flow.p
    flow.research()
    st.add(p, "event", {"event": "Inquiry", "date": "1950", "date_precision": "YEAR",
                        "after_event_ids": ["EVT-002"], "evidence_ids": ["CLM-001"]}, RD)
    st.add(p, "event", {"event": "Demolition", "date": "1960", "date_precision": "YEAR", "evidence_ids": ["CLM-001"]}, RD)
    codes = {i["code"] for i in lint.lint_timeline(st, p)}
    assert codes == {"CHRONOLOGY", "SOURCE_PREDATES_EVENT"}
    with refuses("Chronology conflicts"):
        st.decide_gate(p, "RESEARCH", "APPROVED", US, limitations="ok")


# ---- approved research and revision history

def test_approved_research_is_not_overwritten(flow):
    st, p = flow.st, flow.p
    flow.research().approve()
    r = st.update(p, "claim", "CLM-001", {"claim": "The mayor closed it."}, RD, "clearer")
    assert r["pending_change"] == "CHG-002" and "engineer" in st.get(p, "claim", "CLM-001")["claim"]
    with refuses("Only the user decides"):
        st.decide_change(p, "CHG-002", True, RD)
    st.decide_change(p, "CHG-002", True, US)
    assert st.get(p, "claim", "CLM-001")["claim"] == "The mayor closed it."
    c = st.changes(p)[-1]
    assert "engineer" in c["previous_value"]["claim"] and c["approval_status"] == "APPROVED"


def test_late_claims_wait_for_the_user(flow):
    st, p = flow.st, flow.p
    flow.research().approve()
    c = st.add(p, "claim", {"claim": "14 rivets were cracked.", "classification": "FACT", "evidence": [
        {"source_id": "SRC-001", "excerpt": "finding 14 cracked rivets in the east span"}]}, RD)
    assert not c["approved"] and len(st.changes(p, "PENDING")) == 1
    with refuses("added after research approval"):
        flow.write(SCRIPT.replace("Then something changed.", "Fourteen rivets were cracked. [CLM-003]"))
    st.decide_change(p, "CHG-002", True, US)
    flow.self_audit()
    assert st.support(p, "CLM-003")


def test_rejecting_a_late_claim_flags_the_script(flow):
    st, p = flow.st, flow.p
    flow.research().approve()
    st.add(p, "claim", {"claim": "Something.", "classification": "UNKNOWN"}, RD)
    with pytest.raises(StudioError):
        flow.write(SCRIPT.replace("Then something changed.", "It may have changed. [CLM-003]"))
    st.decide_change(p, "CHG-002", False, US)
    assert "WITHDRAWN_CLAIM" in {i["code"] for i in st.lint(p)}


def test_withdraw_keeps_the_record_and_protects_users(flow):
    st, p = flow.st, flow.p
    flow.research()
    with refuses("still used by"):
        st.withdraw(p, "claim", "CLM-001", RD, "no longer needed")
    with refuses("needs a supporting excerpt"):
        st.withdraw(p, "evidence", "EVD-001", RD, "oops")
    c = st.add(p, "claim", {"claim": "x", "classification": "UNKNOWN"}, RD)
    st.withdraw(p, "claim", c["id"], RD, "duplicate")
    assert st.get(p, "claim", c["id"])["withdrawn"] and len(st.list(p, "claim")) == 2
    with refuses("withdrawn"):
        st.add(p, "event", {"event": "e", "date_precision": "UNKNOWN", "evidence_ids": [c["id"]]}, RD)


def test_audit_log_cannot_be_edited(flow):
    flow.research()
    for sql in ("UPDATE log SET actor='x'", "DELETE FROM log"):
        with pytest.raises(Exception, match="append-only"):
            flow.st.con.execute(sql)


# ---- script and fact-check

def test_script_problems_are_found(flow):
    st, p = flow.st, flow.p
    flow.research().approve()
    with refuses("CLM-099"):
        st.put_script(p, "## A\nLine. [CLM-099]", SA)
    with refuses("Unknown cue"):
        st.put_script(p, "## A\n> Visul: x\nLine.", SA)
    bad = """## A
> opens: LOOP-001
Mayor Smith knew by 1950.
It reopened on 9 March 1951. [CLM-002]
The bridge closed on 4 March 1952. [CLM-001]
The report said "nobody was ever told about the danger". [CLM-001]
Buckle up.
"""
    with refuses("(?s)Quoted words.*nothing marks where it is answered"):
        flow.write(bad)
    codes = {(i["code"], i["sentence_id"]) for i in st.lint(p)}
    assert {("LOOKS_FACTUAL", "SENT-001"), ("NEEDS_HEDGE", "SENT-002"), ("NUMBER_NOT_IN_EVIDENCE", "SENT-003"),
            ("QUOTE_NOT_IN_SOURCE", "SENT-004"), ("CLICHE", "SENT-005"), ("LOOP_NEVER_CLOSED", None)} <= codes


def test_fact_checker_cannot_rubber_stamp(flow):
    st, p = flow.st, flow.p
    flow.research().approve().write()
    with refuses("quote the passage"):
        st.audit(p, {"sentence_id": "SENT-001", "verdict": "SUPPORTED"}, FC)
    with refuses("not in the retrieved text"):
        st.audit(p, {"sentence_id": "SENT-001", "verdict": "SUPPORTED",
                     "passages": [{"source_id": "SRC-001", "passage": "The bridge was closed by order of the mayor"}]}, FC)
    with refuses("must cite a claim"):
        st.audit(p, {"sentence_id": "SENT-002", "verdict": "SUPPORTED"}, FC)
    with refuses("cites claims is factual"):
        st.audit(p, {"sentence_id": "SENT-001", "verdict": "NOT_FACTUAL"}, FC)
    with refuses("3 sentences have not been audited"):
        st.decide_gate(p, "FACT_CHECK", "APPROVED", FC)
    st.audit(p, {"sentence_id": "SENT-001", "verdict": "INCORRECT", "correction": "Wrong year"}, FC)
    with refuses("1 sentences are incorrect"):
        st.decide_gate(p, "FACT_CHECK", "APPROVED_WITH_QUALIFICATIONS", FC)
    st.decide_gate(p, "FACT_CHECK", "REJECTED", FC, notes="Fix SENT-001")
    assert st.stage(p) == "SELF_AUDIT"


def test_revision_rechecks_the_whole_section_only(flow):
    st, p = flow.st, flow.p
    flow.research().approve().write().check()
    st.put_script(p, SCRIPT.replace("Then something changed.", "Five days later, something changed."), SA)
    s = {x["id"]: x["audit"] for x in st.sentences(p)}
    assert s["SENT-001"] is None and s["SENT-003"] and "SENT-004" in s and "SENT-002" not in s
    assert st.stage(p) == "SELF_AUDIT"
    assert [r["version"] for r in st.q("SELECT version FROM scripts ORDER BY version")] == [1, 2]


def test_claim_change_reopens_an_approved_fact_check(flow):
    st, p = flow.st, flow.p
    flow.research().approve().write().check().rights()
    st.decide_gate(p, "DELIVERY", "APPROVED", US)
    with refuses("never strengthen"):
        st.update(p, "claim", "CLM-002", {"classification": "FACT"}, FC, "x")
    st.update(p, "claim", "CLM-002", {"classification": "DISPUTED"}, FC, "Found a conflicting account")
    assert st.stage(p) == "FACT_CHECK" and not st.passed(p, "DELIVERY")
    assert next(s for s in st.sentences(p) if s["id"] == "SENT-003")["audit"] is None
    export.export(st, p)
    assert not (st.projects_dir / p / "07_SCRIPT/final_script.md").exists()


def test_qualified_script_needs_written_acceptance(flow):
    st, p = flow.st, flow.p
    flow.research().approve().write()
    st.audit(p, [{"sentence_id": "SENT-001", "verdict": "SUPPORTED",
                  "passages": [{"source_id": "SRC-001", "passage": CLOSED}]},
                 {"sentence_id": "SENT-002", "verdict": "NOT_FACTUAL"},
                 {"sentence_id": "SENT-003", "verdict": "NEEDS_QUALIFICATION", "qualification": "Two shopkeepers only"}], FC)
    with refuses("need qualification"):
        st.decide_gate(p, "FACT_CHECK", "APPROVED", FC)
    st.decide_gate(p, "FACT_CHECK", "APPROVED_WITH_QUALIFICATIONS", FC)
    flow.rights()
    with refuses("passed with qualifications"):
        st.decide_gate(p, "DELIVERY", "APPROVED", US)
    st.decide_gate(p, "DELIVERY", "APPROVED", US, limitations="Accepted: two witnesses")


# ---- rights

def test_rights_are_never_assumed(flow):
    st, p = flow.st, flow.p
    flow.research().approve().write().check()
    up = lambda role=FC, **f: st.update(p, "asset", "VIS-001", f, role)
    with refuses("Only fact_checker or user"):
        up(SA, verification_status="CLEARED")
    with refuses("unknown rights"):
        up(verification_status="CLEARED")
    known = dict(creator="A", rights_owner="A", asset_url="http://a", license_evidence_url="http://a/l",
                 attribution_required="YES", attribution_text="A, CC BY-NC")
    with refuses("commercial use"):
        up(license="CC_BY_NC", commercial_use="YES", verification_status="CLEARED", **known)
    with refuses("risk decision"):
        up(license="FAIR_USE_ASSESSMENT", commercial_use="YES", verification_status="CLEARED", **known)
    with refuses("modifications"):
        up(license="CC_BY_ND", commercial_use="YES", modifications="cropped", verification_status="CLEARED", **known)
    with refuses("Only the user can accept"):
        up(verification_status="USER_ACCEPTED_RISK", rights_notes="x")
    with refuses("Rights unresolved: VIS-001"):
        st.decide_gate(p, "RIGHTS", "APPROVED", FC)
    with refuses("on_screen_label"):
        st.add(p, "asset", {"description": "d", "media_type": "IMAGE", "nature": "AI_GENERATED"}, SA)
    assert "do not publish" in export.build(st, p)["10_CREDITS/final_credits.md"]
    flow.rights()
    st.add(p, "asset", {"description": "Late map", "media_type": "MAP", "nature": "ORIGINAL"}, SA)
    assert st.stage(p) == "RIGHTS"                  # nothing slips in after the rights were approved
    with refuses("Rights unresolved: VIS-002"):
        st.decide_gate(p, "RIGHTS", "APPROVED", FC)
    st.withdraw(p, "asset", "VIS-002", SA, "Not needed")
    st.decide_gate(p, "RIGHTS", "APPROVED", FC)
    up(license="UNKNOWN")
    assert st.get(p, "asset", "VIS-001")["verification_status"] == "HOLD" and st.stage(p) == "RIGHTS"


# ---- recovery and robustness

def test_project_survives_loss_of_the_database(flow, tmp_path):
    st, p = flow.st, flow.p
    flow.research().approve().write().check()
    before = export.build(st, p)
    new = Studio(tmp_path / "other.db", st.projects_dir)
    new.create_project(title="Filler", topic="x", slug="filler")
    new.add("filler", "source", {"title": "s", "source_type": "PRIMARY", "url": flow.web + "/news"}, RD)
    new.fetch_source("filler", "SRC-001", RD)                      # shifts internal row numbers
    bundle = json.loads(before["project_bundle.json"])
    with refuses("Only the user"):
        new.restore(bundle, RD)
    new.restore(bundle)
    after = export.build(new, p)
    for f in before:
        if f not in ("project_bundle.json", "12_CHANGELOG/project_history.md"):
            assert before[f] == after[f], f
    assert new.stage(p) == "RIGHTS"
    row = new.one("SELECT r.source_id, r.project FROM evidence e JOIN retrievals r ON r.id=e.retrieval_id "
                  "WHERE e.project=? AND e.id='EVD-002'", p)
    assert row == {"source_id": "SRC-002", "project": p}
    with refuses("already exists"):
        new.restore(bundle)
    bundle["project"]["slug"] = "../../evil"
    with refuses("invalid project name"):
        new.restore(bundle)
    new.close()


def test_research_resumes_after_restart(flow):
    flow.research()
    again = Studio(flow.st.db_path, flow.st.projects_dir)
    assert again.stage(flow.p) == "RESEARCH" and len(again.list(flow.p, "claim")) == 2
    again.close()


def test_batch_add_is_all_or_nothing(st, monkeypatch, capsys):
    from studio import cli
    monkeypatch.setenv("STUDIO_DB", st.db_path)
    monkeypatch.setenv("STUDIO_PROJECTS", str(st.projects_dir))
    assert cli.main(["project", "new", "--title", "T", "--topic", "x"]) == 0
    data = json.dumps([{"claim": "a", "classification": "UNKNOWN"}, {"claim": "b", "classification": "NOPE"}])
    assert cli.main(["add", "claim", "-p", "t", "--as", RD, "--json", data]) == 2
    assert "must be one of" in capsys.readouterr().err and st.list("t", "claim") == []


def test_web_interface_is_guarded(flow):
    flow.research()
    st = flow.st
    srv, token = make(st.db_path, st.projects_dir, 0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"

    def call(path, key=token, body=None, host=None, raw=False):
        h = {"X-Studio-Token": key} | ({"Host": host} if host else {})
        try:
            with urllib.request.urlopen(urllib.request.Request(base + path, body, h)) as r:
                d = r.read()
                return r.status, (d if raw else json.loads(d)), r.headers
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode(), e.headers
    assert call("/api/projects", "wrong")[0] == 403
    assert call("/api/projects", host="evil.example")[0] == 403
    assert call(f"/api/projects/{flow.p}")[1]["project"]["stage"] == "RESEARCH"
    code, msg, _ = call(f"/api/projects/{flow.p}/gate/RESEARCH", body=b'{"decision":"APPROVED"}')
    assert code == 400 and "open limitations" in msg
    assert call(f"/api/projects/{flow.p}/original/SRC-001", raw=True)[2]["Content-Disposition"].startswith("attachment")
    r = call(f"/api/projects/{flow.p}/source/SRC-001/upload?name=../../x.html", body=b"<p>new text</p>")
    assert r[0] == 200 and "/../" not in r[1]["file"]
    assert call(f"/api/projects/{flow.p}/nonsense", body=b"{}")[0] == 400
    srv.shutdown()


def test_embedded_page_data_cannot_break_out(flow):
    st, p = flow.st, flow.p
    flow.research()
    st.update(p, "source", "SRC-001", {"title": "</script><img src=x onerror=alert(1)>"}, RD)
    html = export.snapshot(st, p)
    assert "</script><img" not in html and len(re.findall("</script>", html)) == 1


def test_a_name_cannot_turn_private_after_the_check(web, monkeypatch):
    for v in ("STUDIO_ALLOW_PRIVATE_HOSTS", "http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY", "all_proxy", "ALL_PROXY"):
        monkeypatch.delenv(v, raising=False)
    monkeypatch.setattr(fetch, "check_url", lambda url: None)       # as if the name had looked public a moment ago
    with pytest.raises(fetch.FetchError, match="private address"):
        fetch.download(web + "/report", tries=1)


def test_pdf_without_pdftotext(monkeypatch):
    pytest.importorskip("pypdf")
    from conftest import PDF
    kind, text, meta = fetch._pypdf(PDF)
    assert kind == "pdf" and meta["pages"] == 2 and "abolished in 1949" in text.split("\f")[1]
    assert "could not be read" in fetch._pypdf(b"%PDF-1.4 broken")[2]["note"]
    monkeypatch.setattr(fetch, "PDF_SECONDS", -1)
    assert "Only the first 0 pages" in fetch._pypdf(PDF)[2]["note"]


# ---------- what the crew gets

def words_in(docx):
    """The visible text of a Word file. Parsing every part also proves that the XML is well formed."""
    import io
    import xml.etree.ElementTree as ET
    import zipfile
    with zipfile.ZipFile(io.BytesIO(docx)) as z:
        parts = {n: ET.fromstring(z.read(n)) for n in z.namelist()}
    return "\n".join("".join(t.text or "" for t in par.iter() if t.tag.endswith("}t"))
                     for par in parts["word/document.xml"].iter() if par.tag.endswith("}p"))


def test_documents_never_make_a_draft_look_checked(flow):
    st, p = flow.st, flow.p
    flow.research().approve()
    with refuses("no script yet"):
        papers.paper(st, p, "narration")
    flow.write()
    st.update_project(p, {"title": "Bridge <w:t> & \"quotes\" \x07"}, US)
    for kind in papers.KINDS:
        name, body = papers.paper(st, p, kind)
        text = words_in(body)
        assert name.endswith("_v1.docx") and "DRAFT" in text and "Fact-checked" not in text
        assert "Bridge <w:t> & \"quotes\"" in text and body == papers.paper(st, p, kind)[1]
    assert "CLM-" not in words_in(papers.paper(st, p, "narration")[1])
    assert "Rights not cleared" in words_in(papers.paper(st, p, "shooting")[1])
    assert "07_SCRIPT/shooting_script.docx" not in export.build(st, p)
    flow.check()
    assert "Fact-checked" in words_in(export.build(st, p)["07_SCRIPT/shooting_script.docx"])
    with refuses("no such document"):
        papers.paper(st, p, "../secrets")


def test_a_changed_script_is_a_draft_again(flow):
    st, p = flow.st, flow.p
    flow.research().approve().write().check()
    st.put_script(p, SCRIPT + "\nOne more thing nobody has checked.\n", US)
    assert "DRAFT" in words_in(papers.paper(st, p, "narration")[1])
    export.export(st, p)
    assert not (st.projects_dir / p / "07_SCRIPT" / "final_narration.docx").exists()


def test_cut_places_every_sentence_and_cue_once():
    parsed = lint.parse_script("## A\n> visual: x\n> opens: LOOP-001\nOne two three.\nFour five.\n> text: y\nSix.\n"
                               "> closes: LOOP-001\n> visual: z\n## B\nSeven eight.\n> shot: end")
    c = lint.cut(parsed, 60)
    beats = [b for s in c["sections"] for b in s["beats"]]
    assert [i for b in beats for i in b["sentences"]] == [0, 1, 2, 3]
    assert [q["value"] for b in beats for q in b["cues"]] == ["x", "y", "z", "end"]
    assert [(s["title"], s["start"], s["end"]) for s in c["sections"]] == [("A", 0, 6), ("B", 6, 8)]
    assert c["loops"] == [{"id": "LOOP-001", "opens": 0, "closes": 6}] and c["seconds"] == 8


def test_delivery_checks(flow):
    st, p = flow.st, flow.p
    flow.research().approve()
    long = "It was " + "very " * 30 + "late."
    filler = "\n".join(f"Then came quiet line number {w}, and it said nothing new." for w in "abcdefghijklmnopqrstu")
    flow.write(f"## A\n> visual: x\n> opens: LOOP-001\nWho reopened it?\n> closes: LOOP-001\n{long}\n{filler}\n")
    codes = {i["code"]: i for i in st.lint(p)}
    assert codes["LONG_SENTENCE"]["sentence_id"] == "SENT-002"
    assert "NO_OPEN_QUESTION" in codes and "OFF_LENGTH" in codes
    assert all(codes[k]["level"] == "WARN" for k in ("LONG_SENTENCE", "NO_OPEN_QUESTION", "OFF_LENGTH"))
    st.put_script(p, f"## A\n> visual: x\n> opens: LOOP-001\nWho reopened it?\n{filler}\n> closes: LOOP-001\nNobody.", SA)
    assert not {"NO_OPEN_QUESTION", "LONG_SENTENCE"} & {i["code"] for i in st.lint(p)}


def test_a_snapshot_needs_nothing_from_the_network(flow):
    from studio import export
    page = export.snapshot(flow.research().st, flow.p)
    assert "/*FONTS*/" not in page and "data:font/woff2;base64," in page and "/fonts/" not in page
