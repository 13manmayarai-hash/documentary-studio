import http.server
import os
import subprocess
import sys
import threading
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from studio.core import Studio  # noqa: E402

# Invented material for tests only. It describes no real event.
REPORT = """<html><head><title>Inspection report</title><script>var x="hidden script words here";</script></head><body>
<h1>Inspection of Testville Bridge</h1><p>The engineer closed the bridge on 4 March 1951 after finding
<b>14 cracked</b> rivets in the east span.</p><p>Repairs were estimated at 1,200 pounds and the council was told
that \u201cthe east span must not carry traffic\u201d until they were finished.</p>
<p>Padding so the page is long enough to count as a complete document rather than a stub or a block page.</p></body></html>"""
NEWS = """<html><body><p>Residents said the bridge at Testville was reopened on 9 March 1951, before any repair had
been carried out, according to two shopkeepers on the east bank.</p><p>The council did not answer questions about
the decision. More text follows so that this page counts as a complete article in the archive.</p></body></html>"""


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        path = self.path.split("?")[0]
        pages = {"/report": REPORT, "/news": NEWS, "/copy": NEWS, "/stub": "<p>Subscribe</p>"}
        if path == "/moved":
            self.send_response(302)
            self.send_header("Location", "/report")
            return self.end_headers()
        if path == "/pdf":
            body, ct = PDF, "application/pdf"
        elif path in pages:
            body, ct = pages[path].encode(), "text/html; charset=utf-8"
        else:
            return self.send_error(404)
        self.send_response(200)
        self.send_header("Content-Type", ct)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def make_pdf(pages):
    """A small valid PDF, one line of text per page."""
    objs = ["<< /Type /Catalog /Pages 2 0 R >>",
            f"<< /Type /Pages /Count {len(pages)} /Kids [{' '.join(f'{4 + 2 * i} 0 R' for i in range(len(pages)))}] >>",
            "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    for i, t in enumerate(pages):
        s = f"BT /F1 10 Tf 40 700 Td ({t}) Tj ET"
        objs += [f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 600 800] /Contents {5 + 2 * i} 0 R "
                 "/Resources << /Font << /F1 3 0 R >> >> >>", f"<< /Length {len(s)} >>\nstream\n{s}\nendstream"]
    out, at = "%PDF-1.4\n", []
    for n, o in enumerate(objs, 1):
        at.append(len(out))
        out += f"{n} 0 obj\n{o}\nendobj\n"
    x = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n" + "".join(f"{a:010d} 00000 n \n" for a in at)
    return (out + f"trailer << /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{x}\n%%EOF").encode()


PDF = make_pdf(["First page about nothing in particular at all.",
                "The second page records that the toll was abolished in 1949."])


@pytest.fixture(scope="session")
def web():
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()


def database(tmp_path, name="studio.db"):
    """SQLite, or an emptied PostgreSQL database when STUDIO_TEST_PG names one. The rules must hold in both."""
    url = os.environ.get("STUDIO_TEST_PG")
    if not url:
        return tmp_path / name
    import psycopg
    with psycopg.connect(url, autocommit=True) as c:
        c.execute("DROP SCHEMA IF EXISTS studio CASCADE")
    return url


@pytest.fixture
def st(tmp_path, monkeypatch):
    monkeypatch.setenv("STUDIO_ALLOW_PRIVATE_HOSTS", "1")
    for v in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY", "all_proxy", "ALL_PROXY"):
        monkeypatch.delenv(v, raising=False)
    s = Studio(database(tmp_path), tmp_path / "PROJECTS")
    yield s
    s.close()


RD, SA, FC, US = "research_director", "story_architect", "fact_checker", "user"
CLOSED = "The engineer closed the bridge on 4 March 1951 after finding 14 cracked rivets in the east span"
REOPENED = "the bridge at Testville was reopened on 9 March 1951, before any repair had been carried out"
SCRIPT = """# Test film

## Cold open
> visual: The east span, seen from below
> opens: LOOP-001
The engineer closed the bridge on 4 March 1951. [CLM-001]
Then something changed.

## The answer
> graphic: Two dates on a calendar
> asset: VIS-001
Residents said it reopened on 9 March 1951. [CLM-002]
> closes: LOOP-001
"""


class Flow:
    """Walks one invented project through the whole process."""
    p = "test_film"

    def __init__(self, st, web):
        self.st, self.web = st, web

    def research(self):
        st, p = self.st, self.p
        st.create_project(title="Test film", topic="An invented bridge",
                          central_question="Why did the bridge reopen?", duration_minutes=1)
        a = st.add(p, "source", {"title": "Inspection report", "source_type": "PRIMARY", "url": self.web + "/report",
                                 "document_date": "1951-03-05", "institution": "Testville Council"}, RD)
        b = st.add(p, "source", {"title": "News story", "source_type": "SECONDARY", "url": self.web + "/news",
                                 "publication_date": "1951-03-12"}, RD)
        st.fetch_source(p, a["id"], RD)
        st.fetch_source(p, b["id"], RD)
        st.add(p, "claim", {"claim": "The engineer closed the bridge on 4 March 1951.", "classification": "FACT",
                            "verification_status": "VERIFIED",
                            "evidence": [{"source_id": "SRC-001", "excerpt": CLOSED}]}, RD)
        st.add(p, "claim", {"claim": "The bridge reopened on 9 March 1951 without repair.",
                            "classification": "REPORTED_CLAIM", "verification_status": "PARTIAL",
                            "evidence": [{"source_id": "SRC-002", "excerpt": REOPENED}]}, RD)
        st.add(p, "event", {"event": "Bridge closed", "date": "1951-03-04", "date_precision": "EXACT",
                            "evidence_ids": ["CLM-001"], "certainty": "VERIFIED"}, RD)
        st.add(p, "event", {"event": "Bridge reopened", "date": "1951-03-09", "date_precision": "EXACT",
                            "evidence_ids": ["CLM-002"], "after_event_ids": ["EVT-001"]}, RD)
        st.add(p, "angle", {"title": "Five days", "premise": "A closed bridge reopened unrepaired.",
                            "driving_question": "Who reopened it?", "evidence_ids": ["CLM-001"]}, RD)
        for d in ("research_strategy", "research_brief", "alternative_explanations"):
            st.put_doc(p, d, f"# {d}\nSee CLM-001.", RD)
        st.update(p, "question", "QST-001", {"status": "PARTIALLY_ANSWERED", "notes": "No council minutes found",
                                             "claim_ids": ["CLM-002"]}, RD)
        return self

    def approve(self):
        self.st.decide_gate(self.p, "RESEARCH", "APPROVED", US, limitations="One origin per claim is accepted")
        self.st.decide_gate(self.p, "ANGLE", "APPROVED", US, angle="ANG-001")
        return self

    def write(self, body=SCRIPT):
        st, p = self.st, self.p
        st.put_doc(p, "story_outline", "Cold open, then the answer. CLM-001", SA)
        st.add(p, "loop", {"opening_question": "Who reopened it?", "stakes": "Public safety", "status": "LEFT_UNRESOLVED",
                           "resolution": "No minutes survive"}, SA)
        st.add(p, "asset", {"description": "Calendar graphic", "media_type": "GRAPHIC", "nature": "ORIGINAL"}, SA)
        st.put_script(p, body, SA)
        return self.self_audit()

    def self_audit(self):
        from studio.schema import SELF_AUDIT_SCORES
        self.st.decide_gate(self.p, "SELF_AUDIT", "APPROVED", SA,
                            scores={k: {"score": 7, "evidence": "Cold open"} for k in SELF_AUDIT_SCORES})
        return self

    def check(self):
        self.st.audit(self.p, [
            {"sentence_id": "SENT-001", "verdict": "SUPPORTED", "passages": [{"source_id": "SRC-001", "passage": CLOSED}]},
            {"sentence_id": "SENT-002", "verdict": "NOT_FACTUAL"},
            {"sentence_id": "SENT-003", "verdict": "SUPPORTED", "passages": [{"source_id": "SRC-002", "passage": REOPENED}]},
        ], FC)
        self.st.decide_gate(self.p, "FACT_CHECK", "APPROVED", FC)
        return self

    def rights(self):
        self.st.update(self.p, "asset", "VIS-001", {
            "license": "OWN_WORK", "creator": "The studio", "rights_owner": "The studio", "commercial_use": "YES",
            "attribution_required": "NO", "verification_status": "CLEARED"}, FC)
        self.st.decide_gate(self.p, "RIGHTS", "APPROVED", FC)
        return self


@pytest.fixture
def flow(st, web):
    return Flow(st, web)
