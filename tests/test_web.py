"""The hosted site. Needs a PostgreSQL database that may be emptied: STUDIO_TEST_PG=postgresql://... pytest"""
import base64
import hashlib
import http.server
import io
import json
import os
import re
import threading
import zipfile
from urllib.parse import parse_qs, urlsplit

import pytest

from conftest import CLOSED, FC, RD, REOPENED, SA, SCRIPT, database

pytestmark = pytest.mark.skipif(not os.environ.get("STUDIO_TEST_PG"), reason="set STUDIO_TEST_PG to test the hosted site")
OWNER, GUEST, PW, CODE = "owner@example.com", "guest@example.com", "a long password", "setup-code-for-tests"
H = {"X-Studio-Token": "web"}


class Claude(http.server.BaseHTTPRequestHandler):
    """Stands in for Anthropic's API. The real client library talks to it, so request shapes are the real ones."""
    calls, sessions, fail, events = [], {}, None, []

    def log_message(self, *a):
        pass

    def out(self, body, code=200):
        raw = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        path = self.path.split("?")[0].removeprefix("/v1/")
        if path.endswith("/events"):
            want = self.path
            return self.out({"data": [e for e in Claude.events if e["type"].replace(".", "%2E") in want or e["type"] in want],
                             "next_page": None})
        kind, id = path.split("/")[:2]
        self.out(Claude.sessions[id] if kind == "sessions" else {"id": id, "version": 1})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        path = self.path.split("?")[0].removeprefix("/v1/")
        Claude.calls.append((path, body))
        if Claude.fail and path.startswith(Claude.fail[0]):
            return self.out({"type": "error", "error": {"type": "x", "message": "no"}}, Claude.fail[1])
        if path == "sessions":
            id = f"sesn_{len(Claude.sessions) + 1}"
            Claude.sessions[id] = {"id": id, "status": "running", "usage": {"list_cost": {"amount": "100", "currency": "USD"}}}
            return self.out(Claude.sessions[id])
        self.out({"id": path.split("/")[0] + "_1", "version": 1, "data": []})


@pytest.fixture
def site(tmp_path, monkeypatch, web):
    url = database(tmp_path)
    for v in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY", "all_proxy", "ALL_PROXY", "VERCEL"):
        monkeypatch.delenv(v, raising=False)
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Claude)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    Claude.calls, Claude.sessions, Claude.fail, Claude.events = [], {}, None, []
    for k, v in {"STUDIO_ALLOW_PRIVATE_HOSTS": "1", "DATABASE_URL": url, "SETUP_CODE": CODE, "ANTHROPIC_API_KEY": "test",
                 "ANTHROPIC_BASE_URL": f"http://127.0.0.1:{srv.server_address[1]}", "PUBLIC_URL": "https://studio.example"}.items():
        monkeypatch.setenv(k, v)
    from web.site import app
    s = Site(app, web)
    s.post("/auth/setup", {"code": CODE, "email": OWNER, "password": PW})
    yield s
    srv.shutdown()


class Site:
    def __init__(self, app, pages):
        self.app, self.pages, self.c = app, pages, app.test_client()

    def get(self, path, code=200, c=None):
        r = (c or self.c).get(path)
        assert r.status_code == code, r.get_data(as_text=True)
        return r.get_json(silent=True) or r

    def post(self, path, body=None, code=200, c=None, headers=H):
        r = (c or self.c).post(path, json=body or {}, headers=headers)
        assert r.status_code == code, r.get_data(as_text=True)
        return r.get_json()

    def guest(self):
        link = self.post("/api/people", {"email": GUEST})["link"]
        c = self.app.test_client()
        self.post("/auth/join", {"token": link.split("#")[1], "password": PW}, c=c)
        return c, link

    def film(self, c=None, **f):
        return self.post("/api/projects", {"title": "Test film", "topic": "A bridge", "duration_minutes": "1",
                                           "central_question": "Why was it reopened?", **f}, c=c)["slug"]

    def start(self, p, role, **k):
        n = len(Claude.calls)
        self.post(f"/api/projects/{p}/agents/start", {"role": role, **k})
        return self.key(n)

    def key(self, since=0):
        return [b["auth"]["token"] for path, b in Claude.calls[since:] if path.endswith("/credentials")][-1]

    def rpc(self, key, method, params=None, code=200):
        r = self.app.test_client().post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}},
                                        headers={"Authorization": f"Bearer {key}"})
        assert r.status_code == code, r.get_data(as_text=True)
        return r.get_json()

    def tool(self, run_key, tool_name, bad=False, /, **args):
        r = self.rpc(run_key, "tools/call", {"name": tool_name, "arguments": args})["result"]
        text = r["content"][0]["text"]
        assert r["isError"] is bad, text
        try:
            return json.loads(text)
        except ValueError:
            return text

    def research(self, p, key):
        t = lambda name, **a: self.tool(key, name, **a)  # noqa: E731
        t("add_records", kind="source", records=[
            {"title": "Report", "source_type": "PRIMARY", "url": self.pages + "/report"},
            {"title": "News", "source_type": "SECONDARY", "url": self.pages + "/news"}])
        assert t("fetch_source", id="SRC-001")["access_status"] == "ACCESSIBLE"
        t("fetch_source", id="SRC-002")
        t("add_records", kind="claim", records=[
            {"claim": "The engineer closed the bridge on 4 March 1951.", "classification": "FACT",
             "verification_status": "VERIFIED", "evidence": [{"source_id": "SRC-001", "excerpt": CLOSED}]},
            {"claim": "Residents said it reopened on 9 March 1951.", "classification": "REPORTED_CLAIM",
             "evidence": [{"source_id": "SRC-002", "excerpt": REOPENED}]}])
        t("add_records", kind="event", records=[{"event": "Closed", "date": "1951-03-04", "date_precision": "EXACT",
                                                 "evidence_ids": ["CLM-001"]}])
        t("update_record", kind="question", id="QST-001", fields={"status": "PARTIALLY_ANSWERED",
          "claim_ids": ["CLM-001"], "answer_summary": "Partly."})
        for k in ("research_strategy", "research_brief", "alternative_explanations"):
            t("put_document", key=k, content="# Notes\n\nClosed on 4 March [CLM-001].")
        t("add_records", kind="angle", records=[{"title": "Five days", "premise": "It reopened too soon.",
          "driving_question": "Why?", "stakes": "Safety", "audience_assumption": "It was repaired",
          "evidence_reveals": "It was not", "evidence_ids": ["CLM-001", "CLM-002"], "recommended": True}])


# ---------- accounts

def test_nothing_is_open_without_signing_in(site):
    c = site.app.test_client()
    p = site.film()
    for path in ("/api/projects", f"/api/projects/{p}", f"/api/projects/{p}/agents", "/api/people"):
        site.get(path, 401, c)
    for path in ("/api/projects", f"/api/projects/{p}/gate/RESEARCH", f"/api/projects/{p}/agents/start", "/api/people"):
        site.post(path, code=401, c=c)
    page = c.get("/")
    assert p not in page.get_data(as_text=True) and "unsafe-inline" not in page.headers["Content-Security-Policy"].split("style-src")[0]


def test_setup_needs_the_code_and_has_one_owner(site, monkeypatch):
    c = site.app.test_client()
    b = {"code": "wrong", "email": OWNER, "password": PW}
    assert "not right" in site.post("/auth/setup", b, 400, c)["error"]
    assert "another email" in site.post("/auth/setup", {**b, "code": CODE, "email": GUEST}, 400, c)["error"]
    assert "at least 10" in site.post("/auth/setup", {**b, "code": CODE, "password": "short"}, 400, c)["error"]
    site.post("/auth/setup", {**b, "code": CODE, "password": "another password"}, c=c)
    site.get("/api/projects", 401)                              # a reset signs every other device out
    monkeypatch.setenv("SETUP_CODE", "")
    assert "Set SETUP_CODE" in site.post("/auth/setup", {**b, "code": ""}, 400, site.app.test_client())["error"]


def test_guessing_is_slowed_down(site):
    c = site.app.test_client()
    for _ in range(12):                                         # signing in often is not guessing
        site.post("/auth/login", {"email": OWNER, "password": PW}, c=c)
    said = [site.post("/auth/login", {"email": OWNER, "password": f"wrong {n}"}, 400, c)["error"] for n in range(11)]
    assert "do not match" in said[0] and "Too many" in said[-1]
    assert "Too many" in site.post("/auth/login", {"email": OWNER, "password": PW}, 400, c)["error"]


def test_invitation_works_once_and_films_are_private(site):
    c, link = site.guest()
    site.post("/auth/join", {"token": link.split("#")[1], "password": PW}, 400, site.app.test_client())
    site.get("/api/people", 403, c)
    site.post("/api/people", {"email": "x@example.com"}, 403, c)
    mine, theirs = site.film(), site.film(c)
    assert [f["slug"] for f in site.get("/api/projects", c=c)] == [theirs]
    assert {f["slug"] for f in site.get("/api/projects")} == {mine, theirs}
    site.get(f"/api/projects/{mine}", 404, c)
    for act in ("gate/RESEARCH", "agents/start", "agents/limit", "download", "brief", "record/claim"):
        site.post(f"/api/projects/{mine}/{act}", {"limit": 5}, 404, c)
    assert "Only the site's owner" in site.post(f"/api/projects/{theirs}/agents/limit", {"limit": 26}, 403, c)["error"]
    site.post("/api/projects", {"title": "x", "topic": "y", "limit": "900"}, 403, c)
    site.post(f"/api/projects/{theirs}/agents/limit", {"limit": 26})
    uid = next(u["id"] for u in site.get("/api/people") if u["email"] == GUEST)
    site.post(f"/api/people/{uid}/remove")
    site.get("/api/projects", 401, c)
    site.get(f"/api/projects/{theirs}")                         # the film is kept


def test_other_sites_cannot_act_for_the_user(site):
    p = site.film()
    site.post(f"/api/projects/{p}/brief", {"topic": "x"}, 403, headers={})
    site.post(f"/api/projects/{p}/brief", {"topic": "x"}, 403, headers={**H, "Origin": "https://evil.example"})
    site.post("/auth/login", {"email": OWNER, "password": PW}, 403, headers={})
    site.post(f"/api/projects/{p}/brief", {"topic": "x"}, headers={**H, "Origin": "http://localhost"})


def test_secrets_are_not_stored_readable(site):
    from web.store import WebStudio
    key = site.start(site.film(), RD)
    st = WebStudio()
    dump = json.dumps({t: st.q(f"SELECT * FROM {t}") for t in ("users", "logins", "links", "runs", "settings")}, default=str)
    st.close()
    cookie = site.c.get_cookie("studio_login").value
    assert key not in dump and PW not in dump and cookie not in dump


def test_two_films_may_share_a_title_and_routes_do_not_reach_the_disk(site):
    a, b = site.film(), site.film()
    assert a != b
    site.post(f"/api/projects/{a}/export", {}, 404)
    site.get(f"/api/projects/{a}/original/SRC-001", 404)
    assert site.film(slug=a) != a


# ---------- files

def test_large_files_travel_in_parts(site):
    c, _ = site.guest()
    p = site.film()
    site.post(f"/api/projects/{p}/record/source", {"title": "Scan", "source_type": "PRIMARY"})
    body = ("The toll was abolished in 1949. " * 200_000).encode()
    up = "upload-1234"
    for n in range(2):
        r = site.c.post(f"/api/projects/{p}/part/{up}/{n}", data=body[n * 3_500_000:(n + 1) * 3_500_000], headers=H)
        assert r.status_code == 200
    path = f"/api/projects/{p}/source/SRC-001/upload?name=toll.txt"
    assert "interrupted" in site.post(path, {"upload": up, "parts": 3}, 400)["error"]
    assert site.post(path, {"upload": up, "parts": 2})["access_status"] == "ACCESSIBLE"
    d = site.post(f"/api/projects/{p}/download", {"source": "SRC-001"})
    got = b"".join(site.c.get(f"/api/projects/{p}/part/{d['id']}/{n}").get_data() for n in range(d["parts"]))
    assert d["parts"] == 2 and got == body
    q = site.film(c)
    site.get(f"/api/projects/{q}/part/{d['id']}/0", 404, c)      # another person's download
    assert "no script yet" in site.post(f"/api/projects/{p}/download", {"paper": "narration"}, 400)["error"]
    d = site.post(f"/api/projects/{p}/download")
    raw = b"".join(site.c.get(f"/api/projects/{p}/part/{d['id']}/{n}").get_data() for n in range(d["parts"]))
    names = zipfile.ZipFile(io.BytesIO(raw)).namelist()
    assert f"{p}/project_bundle.json" in names and any("original_documents/SRC-001" in n for n in names)


# ---------- the agents' endpoint

def test_endpoint_needs_a_live_key(site):
    key = site.start(site.film(), RD)
    r = site.rpc(key, "initialize", {"protocolVersion": "2025-06-18"})["result"]
    assert r["protocolVersion"] == "2025-06-18" and r["capabilities"] == {"tools": {}}
    for bad in ("", "x", key[:-1], key + " "+ "x"):
        site.rpc(bad, "tools/list", code=401)
    assert site.app.test_client().post("/mcp", json={}).status_code == 401
    assert site.rpc(key, "nope")["error"]["code"] == -32601


def test_key_fixes_film_and_role(site):
    mine, other = site.film(), site.film()
    key = site.start(mine, RD)
    names = {t["name"] for t in site.rpc(key, "tools/list")["result"]["tools"]}
    assert "fetch_source" in names and not names & {"put_script", "audit_sentences", "decide_gate"}
    for name in ("put_script", "decide_gate", "audit_sentences", "route", "__class__"):
        assert "no tool" in site.tool(key, name, True)
    assert "unknown field" in site.tool(key, "film", True, project=other)
    assert "unknown field" in site.tool(key, "add_records", True, kind="question", records=[{"question": "x"}], role="user")
    assert site.tool(key, "film")["slug"] == mine
    assert "Refused" in site.tool(key, "add_records", True, kind="loop", records=[{"opening_question": "x"}])
    assert "Refused" in site.tool(key, "add_records", True, kind="claim", records=[{"claim": "x", "approved": 1}])
    assert "Refused" in site.tool(key, "read_source", True, id="SRC-009")
    assert "must be of type" in site.tool(key, "read_source", True, id=5)
    site.tool(key, "add_records", kind="question", records=[{"question": "What\0 now?"}])


def test_agent_cannot_pass_an_invented_quote_or_decide_for_the_user(site):
    p = site.film()
    key = site.start(p, RD)
    site.research(p, key)
    r = site.tool(key, "add_records", kind="claim", records=[
        {"claim": "Invented.", "classification": "HYPOTHESIS", "evidence": [{"source_id": "SRC-001", "excerpt": "words that are not there"}]}])
    assert r[0]["evidence"][0]["match_status"] == "NOT_FOUND"
    assert "Refused" in site.tool(key, "update_record", True, kind="claim", id=r[0]["id"],
                                  fields={"classification": "FACT", "verification_status": "VERIFIED"}, reason="x")
    out = site.tool(key, "read_source", id="SRC-001", find="rivets")
    assert "14 cracked" in out
    assert site.tool(key, "check_quote", id="SRC-001", passage=CLOSED)["found"] is True


def test_a_film_from_topic_to_delivery(site):
    p = site.film()
    key = site.start(p, RD, note="Look at the council minutes")
    first = [b for path, b in Claude.calls if path == "sessions"][0]
    assert "council minutes" in json.dumps(first) and first["budget"]["max_list_cost"] == {"amount": "2500", "currency": "USD"}
    site.research(p, key)
    assert "user decides" in site.tool(key, "finish", report="Found two accounts.")
    site.rpc(key, "tools/list", code=401)                       # the key dies with the run
    assert len(Claude.sessions) == 1                            # research never leads to writing by itself
    assert "Approve the research" in site.post(f"/api/projects/{p}/agents/start", {"role": SA}, 400)["error"]
    v = site.get(f"/api/projects/{p}")
    assert v["blockers"]["RESEARCH"]["hard"] == [], v["blockers"]
    site.post(f"/api/projects/{p}/gate/RESEARCH", {"decision": "APPROVED", "limitations": "Thin but enough"})
    site.post(f"/api/projects/{p}/gate/ANGLE", {"decision": "APPROVED", "angle": "ANG-001", "limitations": "Fine"})

    key = site.start(p, SA)
    site.tool(key, "add_records", kind="loop", records=[{"opening_question": "Why?", "stakes": "Safety",
              "expected_explanation": "Repairs", "revelation": "None", "evidence_ids": ["CLM-002"], "status": "CLOSED",
              "resolution": "It was never repaired first."}])
    site.tool(key, "add_records", kind="asset", records=[{"description": "Calendar graphic", "media_type": "GRAPHIC",
              "nature": "ILLUSTRATIVE", "on_screen_label": "Illustration"}])
    site.tool(key, "put_document", key="story_outline", content="# Outline\n\nCold open [CLM-001], loop [LOOP-001].")
    site.tool(key, "put_script", body=SCRIPT, note="first")
    assert "Refused" in site.tool(key, "decide_gate", True, gate="FACT_CHECK", decision="APPROVED")
    from studio.schema import SELF_AUDIT_SCORES
    site.tool(key, "decide_gate", gate="SELF_AUDIT", decision="APPROVED", limitations="Short",
              scores={k: {"score": 7, "evidence": "Cold open"} for k in SELF_AUDIT_SCORES})
    assert "Fact-Checker" in site.tool(key, "finish", report="Version 1.")

    key = site.key()                                            # the checker started by itself, with a key of its own
    assert "no tool" in site.tool(key, "put_script", True, body="x", note="x")
    rows = site.tool(key, "get_script", view="sentences")
    items = [{"sentence_id": s["id"], "verdict": "SUPPORTED", "passages": [
        {"source_id": "SRC-001" if "CLM-001" in s["claim_ids"] else "SRC-002",
         "passage": CLOSED if "CLM-001" in s["claim_ids"] else REOPENED}]} if s.get("claim_ids") else
        {"sentence_id": s["id"], "verdict": "NOT_FACTUAL"} for s in rows]
    site.tool(key, "audit_sentences", items=items)
    site.tool(key, "decide_gate", gate="FACT_CHECK", decision="REJECTED", notes="Try again")
    assert "Story Architect" in site.tool(key, "finish", report="Rejected.")
    assert [r["name"] for r in site.get(f"/api/projects/{p}/agents")["runs"]] == [
        "Story Architect", "Fact-Checker", "Story Architect", "Research Director"]
    assert site.get(f"/api/projects/{p}")["project"]["stage"] == "SELF_AUDIT"

    key = site.key()                                            # the writer has it again
    site.tool(key, "decide_gate", gate="SELF_AUDIT", decision="APPROVED",
              scores={k: {"score": 7, "evidence": "Cold open"} for k in SELF_AUDIT_SCORES})
    site.tool(key, "finish", report="Checked again.")
    key = site.key()
    site.tool(key, "audit_sentences", items=items)
    site.tool(key, "decide_gate", gate="FACT_CHECK", decision="APPROVED")
    site.tool(key, "update_record", kind="asset", id="VIS-001", fields={
        "license": "OWN_WORK", "creator": "The studio", "rights_owner": "The studio", "commercial_use": "YES",
        "attribution_required": "NO", "verification_status": "CLEARED"})
    site.tool(key, "decide_gate", gate="RIGHTS", decision="APPROVED")
    assert "user decides" in site.tool(key, "finish", report="Passed.")
    assert "Choose which agent" in site.post(f"/api/projects/{p}/agents/start", {"role": "user"}, 400)["error"]
    site.post(f"/api/projects/{p}/gate/DELIVERY", {"decision": "APPROVED", "limitations": "Accepted"})
    assert site.get(f"/api/projects/{p}")["project"]["stage"] == "DELIVERED"


def test_handoffs_stop_after_three_checks(site):
    from web import runner
    from web.store import WebStudio
    p = site.film()
    site.start(p, RD)
    st = WebStudio()
    st.con.execute("UPDATE gates SET status='APPROVED' WHERE project=? AND gate IN ('RESEARCH','ANGLE','SELF_AUDIT')", (p,))
    st.con.execute("UPDATE gates SET status='REJECTED' WHERE project=? AND gate='FACT_CHECK'", (p,))
    st.con.execute("UPDATE runs SET role='fact_checker', auto=? WHERE project=?", (runner.MAX_AUTO, p))
    run = runner.runs(st, p)[0]
    assert "three rounds" in runner.finish(st, run, "Rejected again.")
    st.close()
    assert len(Claude.sessions) == 1


# ---------- running and paying

def test_one_agent_at_a_time_and_stop_cuts_access(site):
    p = site.film()
    key = site.start(p, RD)
    assert "already working" in site.post(f"/api/projects/{p}/agents/start", {"role": RD}, 400)["error"]
    site.post(f"/api/projects/{p}/agents/stop")
    site.rpc(key, "tools/list", code=401)
    assert ("sessions/sesn_1/events", {"events": [{"type": "user.interrupt"}]}) in Claude.calls


def test_spending_limit(site):
    p = site.film(limit="3")
    site.start(p, RD)
    Claude.sessions["sesn_1"] |= {"status": "idle", "usage": {"list_cost": {"amount": "300", "currency": "USD"}}}
    Claude.events = [{"id": "e", "type": "session.status_idle", "processed_at": "2026-01-01T00:00:00Z",
                      "stop_reason": {"type": "budget_reached"}}]
    a = site.get(f"/api/projects/{p}/agents")
    assert a["spent"] == 300 and a["runs"][0]["status"] == "PAUSED"
    assert "already used" in site.post(f"/api/projects/{p}/agents/limit", {"limit": 2}, 400)["error"]
    for bad in ("", "abc", "nan", "inf", -5, 0, 5000):
        site.post(f"/api/projects/{p}/agents/limit", {"limit": bad}, 400)
    site.post(f"/api/projects/{p}/agents/limit", {"limit": 10})
    assert Claude.calls[-1] == ("sessions/sesn_1", {"budget": {"type": "limit", "max_list_cost": {"amount": "1000", "currency": "USD"}}})
    from web.store import WebStudio
    st = WebStudio()
    st.con.execute("UPDATE runs SET status='PAUSED',synced_at=NULL")
    st.close()
    Claude.sessions["sesn_1"]["status"] = "running"
    assert site.get(f"/api/projects/{p}/agents")["runs"][0]["status"] == "RUNNING"
    site.post(f"/api/projects/{p}/agents/stop")
    Claude.sessions["sesn_1"]["usage"]["list_cost"]["amount"] = "980"
    assert "spending limit" in site.post(f"/api/projects/{p}/agents/start", {"role": RD}, 400)["error"]


def test_failures_are_told_plainly(site, monkeypatch):
    p = site.film()
    Claude.fail = ("sessions", 401)
    assert "refused the API key" in site.post(f"/api/projects/{p}/agents/start", {"role": RD}, 400)["error"]
    assert site.get(f"/api/projects/{p}/agents")["runs"][0]["status"] == "FAILED"
    Claude.fail = None
    site.start(p, RD)                                           # a failed start does not block the next one
    Claude.sessions["sesn_1"]["status"] = "idle"
    Claude.events = [{"id": "e", "type": "session.status_idle", "processed_at": "2026-01-01T00:00:00Z",
                      "stop_reason": {"type": "end_turn"}},
                     {"id": "m", "type": "agent.message", "processed_at": "2026-01-01T00:00:00Z",
                      "content": [{"type": "text", "text": "I stopped here."}]}]
    r = site.get(f"/api/projects/{p}/agents")["runs"][0]
    assert r["status"] == "STOPPED" and "without handing over" in r["note"] and r["report"] == "I stopped here."
    monkeypatch.delenv("ANTHROPIC_API_KEY")
    assert "ANTHROPIC_API_KEY" in site.post(f"/api/projects/{p}/agents/start", {"role": RD}, 400)["error"]


def test_agents_are_made_once_with_only_the_tools_they_need(site):
    site.start(site.film(), RD)
    site.start(site.film(), RD)
    made = [b for path, b in Claude.calls if path == "agents"]
    assert len(made) == 1 and len([1 for path, _ in Claude.calls if path == "environments"]) == 1
    tools = {t["type"]: t for t in made[0]["tools"]}
    assert tools["agent_toolset_20260401"]["default_config"] == {"enabled": False}
    assert [c["name"] for c in tools["agent_toolset_20260401"]["configs"]] == ["web_search"]
    assert "**claim**" in made[0]["system"] and "**loop**" not in made[0]["system"]


def test_pooler_address_is_moved_to_a_session():
    from studio.pg import session_url
    assert ":5432/" in session_url("postgres://u:p@aws-0-x.pooler.supabase.com:6543/postgres?pgbouncer=true")
    assert session_url("postgres://u:p@h.neon.tech/db?sslmode=require") == "postgres://u:p@h.neon.tech/db?sslmode=require"
    assert "pgbouncer" not in session_url("postgres://u:p@h:5432/db?pgbouncer=true")


# ---------- working from the user's own Claude account

BACK = "https://claude.ai/api/mcp/auth_callback"
VERIFIER = "v" * 50


def challenge(v=VERIFIER):
    return base64.urlsafe_b64encode(hashlib.sha256(v.encode()).digest()).decode().rstrip("=")


class Link:
    """Claude, connected by one user."""
    def __init__(self, site, c=None, uri=BACK):
        self.site, self.c = site, c
        self.client = site.post("/register", {"redirect_uris": [uri]}, 201, headers={})["client_id"]
        self.request = {"client_id": self.client, "redirect_uri": uri, "response_type": "code", "state": "s1",
                        "code_challenge": challenge(), "code_challenge_method": "S256"}
        self.code = self.allow()
        self.t = self.token(self.code)

    def allow(self, **k):
        to = self.site.post("/authorize", {"allow": True, "request": {**self.request, **k}}, c=self.c)["to"]
        q = parse_qs(urlsplit(to).query)
        assert q["state"] == ["s1"]
        return q["code"][0]

    def token(self, code, status=200, **k):
        f = {"grant_type": "authorization_code", "code": code, "client_id": self.client, "code_verifier": VERIFIER,
             "redirect_uri": self.request["redirect_uri"], **k}
        r = self.site.app.test_client().post("/token", data=f)
        assert r.status_code == status, r.get_data(as_text=True)
        return r.get_json()

    def call(self, name, /, bad=False, **a):
        r = self.site.rpc(self.t["access_token"], "tools/call", {"name": name, "arguments": a})["result"]
        assert r["isError"] == bad, r
        return r["content"][0]["text"]

    def begin(self, p, **k):
        return re.search(r"^job: (\S+)$", self.call("begin_work", film=p, **k), re.M)[1]


@pytest.fixture
def plan(site, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY")
    return site


def test_claude_finds_the_sign_in(plan):
    r = plan.app.test_client().post("/mcp", json={})
    assert r.status_code == 401
    where = re.search(r'resource_metadata="([^"]+)"', r.headers["WWW-Authenticate"])[1]
    meta = plan.get(urlsplit(where).path)
    assert meta["resource"].endswith("/mcp")
    server = plan.get("/.well-known/oauth-authorization-server")
    assert server["issuer"] == meta["authorization_servers"][0] and server["code_challenge_methods_supported"] == ["S256"]


@pytest.mark.parametrize("uri", ["https://evil.example/cb", "https://claude.ai.evil.example/cb", "http://claude.ai/cb",
                                 "https://claude.ai@evil.example/cb", "http://localhost@evil.example/cb", "javascript:alert(1)",
                                 "https://claude.ai:444/cb", "http://localhost.evil.example/cb", "https://evil.example/#claude.ai"])
def test_only_claude_receives_a_sign_in(plan, uri):
    plan.post("/register", {"redirect_uris": [uri]}, 400)
    l = Link(plan)
    plan.post("/authorize", {"allow": True, "request": {**l.request, "redirect_uri": uri}}, 400)


def test_sign_in_cannot_be_forged_or_reused(plan):
    l = Link(plan)
    body, sig = l.client.split(".")
    for k in ({"client_id": body + "." + "0" * 40}, {"client_id": ""}, {"code_challenge_method": "plain"}, {"code_challenge": "x"},
              {"redirect_uri": "https://claude.ai/other"}):
        plan.post("/authorize", {"allow": True, "request": {**l.request, **k}}, 400)
    plan.post("/authorize", {"allow": True, "request": l.request}, 401, c=plan.app.test_client())
    plan.post("/authorize", {"allow": True, "request": l.request}, 403, headers={})
    assert "error=access_denied" in plan.post("/authorize", {"allow": False, "request": l.request})["to"]
    l.token(l.code, 400)                                                # a code works once
    for k in ({"code_verifier": "w" * 50}, {"client_id": "x"}, {"redirect_uri": "https://claude.ai/other"}):
        l.token(l.allow(), 400, **k)
    l.token(l.t["access_token"], 400)                                   # one kind of key is not another
    plan.rpc(l.t["refresh_token"], "tools/list", code=401)
    new = l.token("", grant_type="refresh_token", refresh_token=l.t["refresh_token"])
    plan.rpc(new["access_token"], "tools/list")
    import psycopg
    with psycopg.connect(os.environ["DATABASE_URL"]) as con:
        con.execute("UPDATE studio.oauth SET expires=now() - interval '1 second'")
    plan.rpc(new["access_token"], "tools/list", code=401)
    l.token("", 400, grant_type="refresh_token", refresh_token=new["refresh_token"])


def test_claude_code_may_use_another_port(plan):
    l = Link(plan, uri="http://localhost:5000/callback")
    code = l.allow(redirect_uri="http://localhost:6111/callback")
    l.token(code, redirect_uri="http://localhost:6111/callback")


def test_disconnecting_and_a_new_password_close_the_door(plan):
    p = plan.film()
    l = Link(plan)
    job = l.begin(p)
    assert plan.get("/api/connection")["connected"]
    plan.post("/api/connection")
    assert not plan.get("/api/connection")["connected"]
    plan.rpc(l.t["access_token"], "tools/list", code=401)
    assert plan.get(f"/api/projects/{p}/agents")["runs"][0]["status"] == "STOPPED"
    l = Link(plan)
    assert "Refused" in l.call("film", bad=True, job=job)
    plan.post("/auth/setup", {"code": CODE, "email": OWNER, "password": "another password"})
    plan.rpc(l.t["access_token"], "tools/list", code=401)


def test_a_connection_reaches_only_its_own_films(plan):
    mine = plan.film()
    c, _ = plan.guest()
    owner, guest = Link(plan), Link(plan, c)
    job = owner.begin(mine)
    assert "No films yet" in guest.call("list_films")
    guest.call("begin_work", bad=True, film=mine)
    guest.call("film", bad=True, job=job)
    guest.call("finish_work", bad=True, job=job, report="x")
    plan.rpc(job, "tools/list", code=401)                               # a job is no sign-in
    owner.call("film", job=job)


def test_a_film_with_the_users_own_claude(plan):
    l = Link(plan)
    names = {t["name"] for t in plan.rpc(l.t["access_token"], "tools/list")["result"]["tools"]}
    assert {"list_films", "create_film", "begin_work", "finish_work", "add_records"} <= names and "finish" not in names
    p = json.loads(l.call("create_film", title="Bridge", topic="A bridge", duration_minutes="1",
                          central_question="Why was it reopened?"))["film"]
    l.call("begin_work", bad=True, film=p, role=SA)                     # research is not approved
    job = l.begin(p)
    assert "Research Director" in l.call("begin_work", film="bridge")   # a new conversation takes over
    l.call("film", bad=True, job=job)
    job = l.begin(p)
    l.call("finish", bad=True, report="x")
    l.call("add_records", bad=True, records=[])                         # no job, no work
    site = plan

    def tool(k, n, bad=False, /, **a):
        text = l.call(n, bad=bad, job=k, **a)
        try:
            return json.loads(text)
        except ValueError:
            return text
    site.tool = tool
    site.research(p, job)
    l.call("put_script", bad=True, job=job, body="x", note="x")         # the role still limits the tools
    l.call("decide_gate", bad=True, job=job, gate="RESEARCH", decision="APPROVED")
    assert "waits for the user's decision: RESEARCH" in l.call("finish_work", job=job, report="Found two accounts.")
    l.call("film", bad=True, job=job)
    assert "cannot decide it" in l.call("begin_work", film=p)
    site.post(f"/api/projects/{p}/gate/RESEARCH", {"decision": "APPROVED", "limitations": "Thin but enough"})
    site.post(f"/api/projects/{p}/gate/ANGLE", {"decision": "APPROVED", "angle": "ANG-001", "limitations": "Fine"})

    from studio.schema import SELF_AUDIT_SCORES
    scores = {k: {"score": 7, "evidence": "Cold open"} for k in SELF_AUDIT_SCORES}
    job = l.begin(p)
    tool(job, "add_records", kind="loop", records=[{"opening_question": "Why?", "stakes": "Safety", "evidence_ids": ["CLM-002"],
         "expected_explanation": "Repairs", "revelation": "None", "status": "CLOSED", "resolution": "Never repaired first."}])
    tool(job, "add_records", kind="asset", records=[{"description": "Calendar graphic", "media_type": "GRAPHIC",
         "nature": "ILLUSTRATIVE", "on_screen_label": "Illustration"}])
    tool(job, "put_document", key="story_outline", content="# Outline\n\nCold open [CLM-001], loop [LOOP-001].")
    tool(job, "put_script", body=SCRIPT, note="first")
    tool(job, "decide_gate", gate="SELF_AUDIT", decision="APPROVED", limitations="Short", scores=scores)
    out = l.call("finish_work", job=job, report="Version 1.")
    assert "must not share a memory" in out and FC in out

    items = None
    for n in range(3):                                                  # three checks, then the user has to look
        job = l.begin(p)
        items = items or [{"sentence_id": s["id"], "verdict": "SUPPORTED", "passages": [
            {"source_id": "SRC-001" if "CLM-001" in s["claim_ids"] else "SRC-002",
             "passage": CLOSED if "CLM-001" in s["claim_ids"] else REOPENED}]} if s.get("claim_ids") else
            {"sentence_id": s["id"], "verdict": "NOT_FACTUAL"} for s in tool(job, "get_script", view="sentences")]
        tool(job, "audit_sentences", items=items)
        tool(job, "decide_gate", gate="FACT_CHECK", decision="REJECTED", notes="Again")
        out = l.call("finish_work", job=job, report="Rejected.")
        if n < 2:
            assert SA in out
            job = l.begin(p)
            tool(job, "decide_gate", gate="SELF_AUDIT", decision="APPROVED", scores=scores)
            l.call("finish_work", job=job, report="Checked again.")
    assert "Three fact-checks" in out

    tool(l.begin(p), "decide_gate", gate="SELF_AUDIT", decision="APPROVED", scores=scores)
    site.post(f"/api/projects/{p}/agents/stop")                         # stopping needs no API key
    job = l.begin(p)
    tool(job, "audit_sentences", items=items)
    tool(job, "decide_gate", gate="FACT_CHECK", decision="APPROVED")
    assert json.loads(l.call("list_films"))[0]["next"] == "Fact-Checker"
    tool(job, "decide_gate", gate="RIGHTS", decision="REJECTED", notes="No licence for VIS-001")
    assert "the rights of some pictures" in l.call("finish_work", job=job, report="Rights are open.")
    assert json.loads(l.call("list_films"))[0]["next"] == "waits for the user"      # a second check would change nothing
    assert "the rights of some pictures" in l.call("begin_work", film=p)
    site.post(f"/api/projects/{p}/record/asset/VIS-001", {"fields": {"creator": "The studio"}})
    assert json.loads(l.call("list_films"))[0]["next"] == "Fact-Checker"
    job = l.begin(p)
    tool(job, "decide_gate", gate="RIGHTS", decision="REJECTED", notes="Still no licence")
    site.post(f"/api/projects/{p}/record/asset", {"description": "Map", "media_type": "MAP", "nature": "ORIGINAL",
                                                  "in_use": False})
    assert json.loads(l.call("list_films"))[0]["next"] == "Fact-Checker"            # a new asset has to be looked at
    tool(job, "update_record", kind="asset", id="VIS-001", fields={
        "license": "OWN_WORK", "creator": "The studio", "rights_owner": "The studio", "commercial_use": "YES",
        "attribution_required": "NO", "verification_status": "CLEARED"})
    tool(job, "decide_gate", gate="RIGHTS", decision="APPROVED")
    assert "waits for the user's decision: DELIVERY" in l.call("finish_work", job=job, report="Passed.")
    site.post(f"/api/projects/{p}/gate/DELIVERY", {"decision": "APPROVED", "limitations": "Accepted"})
    assert "delivered" in l.call("begin_work", film=p)
    assert not Claude.calls                                             # nothing went to the paid service


def test_the_page_may_load_one_script_file_and_no_other(site):
    visitor = site.app.test_client()
    script = visitor.get("/recorder.js")
    assert script.status_code == 200 and script.content_type.startswith("text/javascript")
    rule = site.get("/").headers["Content-Security-Policy"].split("script-src ")[1].split(";")[0].split()
    assert rule[0].startswith("'nonce-") and rule[1:] == ["localhost/recorder.js"]
    assert "recorder.js" not in visitor.get("/").headers["Content-Security-Policy"]                  # the sign-in page needs none


def test_pages_bring_their_own_typefaces(site):
    r = site.app.test_client().get("/")
    names = set(re.findall(r"/fonts/([a-z-]+)\.woff2", r.get_data(as_text=True)))
    assert names and "font-src 'self'" in r.headers["Content-Security-Policy"]
    for n in names:
        f = site.app.test_client().get(f"/fonts/{n}.woff2")
        assert f.status_code == 200 and f.data[:4] == b"wOF2" and "max-age" in f.headers["Cache-Control"]
    for bad in ("nothing", "..%2F..%2Fui", "OFL-Literata.txt"):
        assert site.app.test_client().get(f"/fonts/{bad}.woff2").status_code == 404


def test_a_film_can_be_renamed(site):
    p = site.film()
    url = f"/api/projects/{p}/brief"
    site.post(url, {"title": "  The  Seat \n"})
    film = next(f for f in site.get("/api/projects") if f["slug"] == p)   # the address of the film does not change
    assert film["title"] == "The Seat"
    for bad in ("", "   ", "x" * 201):
        assert "title" in site.post(url, {"title": bad}, 400)["error"]
    from web.store import WebStudio
    st = WebStudio()
    log = [r["action"] for r in st.q("SELECT action FROM log WHERE project=?", p)]
    st.close()
    assert log.count("project.rename") == 1 and "project.update" not in log
    assert next(f for f in site.get("/api/projects") if f["slug"] == p)["title"] == "The Seat"



def test_an_unknown_protocol_version_is_refused(site):
    p = site.film()
    key = site.start(p, RD)
    c = site.app.test_client()
    body = {"jsonrpc": "2.0", "id": 1, "method": "ping"}
    r = c.post("/mcp", json=body, headers={"Authorization": f"Bearer {key}", "MCP-Protocol-Version": "1999-01-01"})
    assert r.status_code == 400 and "1999-01-01" in r.get_json()["error"]["message"]
    r = c.post("/mcp", json=body, headers={"Authorization": f"Bearer {key}", "MCP-Protocol-Version": "2025-06-18"})
    assert r.status_code == 200
    listed = site.rpc(key, "tools/list")["result"]["tools"]
    assert all(t["title"] and "readOnlyHint" in t["annotations"] for t in listed)
