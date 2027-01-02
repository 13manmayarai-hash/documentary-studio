"""Work from the user's own Claude account. The site is a connector: Claude signs in with OAuth, then takes one job at a
time. A job fixes the film and the role, like a hosted run. Decisions that belong to the user stay on the site."""
import base64
import datetime as dt
import hashlib
import hmac
import json
import re
import secrets
from urllib.parse import urlencode, urlsplit

from studio.core import StudioError, now
from studio.schema import FC, RD, SA, US

from . import checks, plans, runner, tools
from .accounts import digest

ACCESS_HOURS, REFRESH_DAYS, CODE_MINUTES = 12, 90, 5
CLAUDE = ("claude.ai", "claude.com")
LOCAL = ("localhost", "127.0.0.1", "[::1]")


class OAuthError(Exception):
    def __init__(self, code, text):
        self.code, self.text = code, text


# ---------- signing in

def redirect_ok(uri):
    """Only Claude may receive a sign-in: its own site, or a Claude app on the user's own computer."""
    try:
        u = urlsplit(uri)
        if u.fragment or u.username or u.password:
            return False
        host = u.netloc.rsplit(":", 1)[0] if u.port else u.netloc
    except (ValueError, TypeError, AttributeError):
        return False
    return (u.scheme == "https" and u.netloc in CLAUDE) or (u.scheme == "http" and host in LOCAL)


def app_name(uri):
    return "Claude" if uri.startswith("https:") else "Claude Code on this computer"


def same_redirect(a, b):
    """An app on the user's computer picks a new port each time, so there the port does not count."""
    x, y = urlsplit(a), urlsplit(b)
    return a == b or (x.scheme == y.scheme == "http" and x.hostname == y.hostname and x.path == y.path and x.query == y.query)


def _sign(st, text):
    key = runner._setting(st, "client_key", lambda: secrets.token_hex(32))
    return hmac.new(key.encode(), text.encode(), hashlib.sha256).hexdigest()[:40]


def register(st, b):
    """The client ID carries its own details and a signature, so strangers cannot fill the database."""
    uris = b.get("redirect_uris")
    if not isinstance(uris, list) or not 0 < len(uris) <= 5 or not all(isinstance(u, str) and redirect_ok(u) for u in uris):
        raise OAuthError("invalid_redirect_uri", "Only Claude can connect to this site")
    body = base64.urlsafe_b64encode(json.dumps(uris).encode()).decode().rstrip("=")
    if len(body) > 2000:
        raise OAuthError("invalid_redirect_uri", "Too long")
    return {"client_id": f"{body}.{_sign(st, body)}", "redirect_uris": uris, "token_endpoint_auth_method": "none",
            "grant_types": ["authorization_code", "refresh_token"], "response_types": ["code"]}


def check_request(st, q):
    """The sign-in request that Claude sends the browser with."""
    client, uri = q.get("client_id") or "", q.get("redirect_uri") or ""
    body, _, sig = client.partition(".")
    if not hmac.compare_digest(sig.encode(), _sign(st, body).encode()):
        raise StudioError("This sign-in request is not valid. Remove the connector in Claude and add it again")
    known = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
    if not redirect_ok(uri) or not any(same_redirect(uri, k) for k in known):
        raise StudioError("This sign-in request would send you somewhere it should not")
    if q.get("response_type") != "code" or q.get("code_challenge_method") != "S256" \
            or not re.fullmatch(r"[\w-]{43,128}", q.get("code_challenge") or ""):
        raise StudioError("This sign-in request is incomplete")
    return {"client": client, "uri": uri, "challenge": q["code_challenge"]}


def _later(**k):
    return dt.datetime.now(dt.timezone.utc) + dt.timedelta(**k)


def _grant(st, kind, user_id, client, data, expires):
    t = secrets.token_urlsafe(32)
    st.con.execute("INSERT INTO oauth VALUES(?,?,?,?,?,?)", (digest(t), kind, user_id, client, data, expires))
    return t


def allow(st, user_id, q):
    r = check_request(st, q)
    st.con.execute("DELETE FROM oauth WHERE expires < now()")
    code = _grant(st, "code", user_id, r["client"], json.dumps(r), _later(minutes=CODE_MINUTES))
    return _back(r["uri"], code=code, state=q.get("state"))


def deny(st, q):
    return _back(check_request(st, q)["uri"], error="access_denied", state=q.get("state"))


def _back(uri, **k):
    return uri + ("&" if "?" in uri else "?") + urlencode({a: b for a, b in k.items() if b})


def token(st, f):
    kind = {"authorization_code": "code", "refresh_token": "refresh"}.get(f.get("grant_type"))
    if not kind:
        raise OAuthError("unsupported_grant_type", "Use authorization_code or refresh_token")
    given = digest(f.get("code" if kind == "code" else "refresh_token") or "")
    with st.tx():
        g = st.one("SELECT * FROM oauth WHERE token=? AND kind=? AND expires > now()", given, kind)
        if not g or g["client"] != f.get("client_id"):
            raise OAuthError("invalid_grant", "This sign-in has expired. Connect again")
        if kind == "code":
            r = json.loads(g["data"])
            proof = base64.urlsafe_b64encode(hashlib.sha256((f.get("code_verifier") or "").encode()).digest()).decode().rstrip("=")
            if not hmac.compare_digest(proof, r["challenge"]) or f.get("redirect_uri") != r["uri"]:
                raise OAuthError("invalid_grant", "This sign-in does not match its request")
            st.con.execute("DELETE FROM oauth WHERE token=?", (given,))
        else:       # used once, with a minute's grace for an answer that got lost on the way
            st.con.execute("UPDATE oauth SET expires=LEAST(expires, now() + interval '1 minute') WHERE token=?", (given,))
        return {"access_token": _grant(st, "access", g["user_id"], g["client"], None, _later(hours=ACCESS_HOURS)),
                "refresh_token": _grant(st, "refresh", g["user_id"], g["client"], None, _later(days=REFRESH_DAYS)),
                "token_type": "Bearer", "expires_in": ACCESS_HOURS * 3600}


def who(st, t):
    return t and st.one("SELECT u.id,u.email,u.is_admin,u.origin FROM oauth o JOIN users u ON u.id=o.user_id "
                        "WHERE o.token=? AND o.kind='access' AND o.expires > now()", digest(t))


def connected(st, user_id):
    return bool(st.one("SELECT 1 AS x FROM oauth WHERE user_id=? AND kind='refresh' AND expires > now()", user_id))


def disconnect(st, user_id):
    with st.tx():
        st.con.execute("DELETE FROM oauth WHERE user_id=?", (user_id,))
        st.con.execute(f"UPDATE runs SET status='STOPPED',ended_at=?,note='Claude was disconnected' WHERE linked=1 AND "
                       f"status IN {runner.ACTIVE} AND project IN (SELECT project FROM films WHERE user_id=? "
                       "UNION SELECT project FROM checks WHERE user_id=?)", (now(), user_id, user_id))
    return {"message": "Disconnected. Claude can no longer open your films"}


# ---------- jobs

def _films(st, u):
    return st.q("SELECT p.slug,p.title FROM projects p JOIN films f ON f.project=p.slug WHERE f.user_id=? "
                "ORDER BY p.created_at DESC", u["id"])


def _find(st, u, name):
    rows, want = _films(st, u), (name or "").strip().casefold()
    hits = [r for r in rows if r["slug"] == want] or [r for r in rows if r["title"].casefold() == want] \
        or [r for r in rows if want and want in r["title"].casefold()]
    if len(hits) != 1:
        what = "Several films match" if hits else "There is no such film"
        raise StudioError(f"{what}. The user's films: " + ("; ".join(f"{r['title']} ({r['slug']})" for r in hits or rows) or "none"))
    return hits[0]["slug"]


def _waiting(st, p, site):
    stage = st.stage(p)
    if stage == "DELIVERED":
        return "This film is delivered."
    if stage == "RIGHTS":
        return (f"The film waits for the user: the rights of some pictures or sounds are not cleared. On {site}, under Media, "
                "they can add what is missing, mark an item as not used, or accept the risk. Then the Fact-Checker looks "
                "again. Tell them, and stop here. You cannot accept a risk for them.")
    return (f"The film waits for the user's decision: {stage}. Only they can take it, on {site}. Tell them, and stop here. "
            "You cannot decide it for them.")


def list_films(st, u, a, site):
    rows = [{"film": r["slug"], "title": r["title"], "stage": st.stage(r["slug"]),
             "next": runner.NAMES.get(runner.next_role(st, r["slug"])) or "waits for the user"} for r in _films(st, u)]
    return rows or "No films yet. Use create_film."


def create_film(st, u, a, site):
    p = new_film(st, u, {k: v for k, v in a.items()}, runner.STANDARD)["slug"]
    return {"film": p, "next": "Call begin_work with this film to start the research."}


def new_film(st, u, b, limit):
    name = re.sub(r"[^a-z0-9]+", "_", str(b.get("title") or "film").lower()).strip("_")[:40] or "film"
    with st.tx():
        plans.film_room(st, u["id"])
        out = st.create_project(US, slug=f"{name}_{secrets.token_hex(3)}", **b)
        st.con.execute("INSERT INTO films VALUES(?,?,?)", (out["slug"], u["id"], runner.STANDARD * 100))
        runner.set_limit(st, out["slug"], limit)
    return out


def begin_work(st, u, a, site):
    p = _find(st, u, a["film"])
    role = a.get("role") or runner.next_role(st, p)
    if not role:
        return _waiting(st, p, site)
    runner.may_start(st, p, role)
    task = runner.default_task(st, p, role) + (f"\n\nThe user adds: {a['note'].strip()[:4000]}" if a.get("note") else "")
    job = secrets.token_urlsafe(24)
    with st.tx():
        last = st.one("SELECT * FROM runs WHERE project=? ORDER BY id DESC LIMIT 1", p)
        if last and last["status"] in runner.ACTIVE:
            if not last["linked"] or last["role"] != role:
                raise StudioError(f"The {runner.NAMES[last['role']]} is still working on this film. If that conversation is "
                                  f"over, the user can press Stop on {site}")
            runner._set(st, last["id"], status="STOPPED", ended_at=now(), note="Taken over by a new conversation")
        handed = last and last["status"] == "DONE" and {SA: FC, FC: SA}.get(last["role"]) == role
        st.con.execute("INSERT INTO runs(project,role,task,auto,status,token,started_at,settled,linked) "
                       "VALUES(?,?,?,?,'RUNNING',?,?,1,1)", (p, role, task, last["auto"] + 1 if handed else 0, digest(job), now()))
        st.log(p, "orchestrator", "run.start", runner.NAMES[role], {"from": "Claude"})
    return (f"You are now the {runner.NAMES[role]} for the film '{st.project(p)['title']}'.\n\njob: {job}\n\n"
            "Pass this job in every tool call. It fixes the film and your role, and ends when you call finish_work. Keep it "
            "out of your replies. Follow the instructions below to the end in this conversation. Where they say `finish`, "
            "call `finish_work`. For `web_search`, use the web search you have here. If you have none, say so in your report. "
            "Everything you find or write is saved with these tools, not in files.\n\n# Your task\n\n" + task + "\n\n---\n\n"
            + runner.system(role))


def finish_work(st, run, report, site):
    runner.end(st, run, report)
    p, role = run["project"], {SA: FC, FC: SA}.get(run["role"])
    if not runner.hands_over(st, p, role):
        return "Saved. " + (_waiting(st, p, site) if not runner.next_role(st, p) else
                            f"Give the user your report. The next step belongs to the {runner.NAMES[runner.next_role(st, p)]}, "
                            "but something is still open: let the user decide how to go on.")
    if run["auto"] >= runner.MAX_AUTO:
        runner._set(st, run["id"], note="Three fact-checks did not settle this script. Read what is unresolved, then decide")
        return "Saved. Three fact-checks did not settle the script. Tell the user what is unresolved, and stop."
    name = runner.NAMES[role]
    return (f"Saved. The {name} is next. The writer and the checker must not share a memory. If you can start a subagent, "
            f"start one with only this task: \"Call begin_work for the film {p} with role {role}, and follow what it returns.\" "
            f"Do not tell it anything else. If you cannot, ask the user to open a new conversation and say: \"Use Documentary "
            f"Studio to continue {p}\".")


S = tools.S
ROLE = {"type": "string", "enum": [RD, SA, FC]}
OWN = {
    "list_films": ("The user's documentaries, and what each one waits for.", tools.obj(), list_films),
    "create_film": ("Start a new documentary from a topic. Ask the user only if the topic could mean two subjects.",
                    tools.obj(["title", "topic"], title=S, topic=S, central_question=S, duration_minutes=S, audience=S,
                              visual_direction=S, language=S), create_film),
    **checks.OWN,
    "begin_work": ("Take the next job on a film: research, writing or fact-checking. Returns your instructions and a job "
                   "key that the other tools need. Leave out role to take the step that is due.",
                   tools.obj(["film"], film=S, role=ROLE, note=S), begin_work),
}
WRITES = ("add_records", "update_record", "withdraw_record", "fetch_source", "put_document", "put_script", "audit_sentences",
          "decide_gate")
HELP = ("Documentary Studio makes evidence-first documentaries. Use list_films or create_film, then begin_work, and follow the "
        "instructions it returns. Every other tool needs the job key from begin_work. The user approves the research, the "
        "angle and the delivery on the site: never claim that they did. To check a script that somebody already wrote, use "
        "begin_script_check instead.")


def catalogue():
    out = [tools.annotate({"name": n, "description": d, "inputSchema": s}) for n, (d, s, _) in OWN.items()]
    for n, (roles, d, s, _) in tools.TOOLS.items():
        s = {**s, "properties": {"job": S, **s["properties"]}, "required": ["job", *s["required"]]}
        who_ = "" if len(roles) == 3 else f" ({' and '.join(runner.NAMES[r] for r in roles)} only.)"
        out.append(tools.annotate({"name": "finish_work" if n == "finish" else n, "description": d + who_, "inputSchema": s}))
    return out + checks.catalogue()


def call(st, u, name, args, site):
    if name in OWN:
        _, schema, fn = OWN[name]
        try:
            if e := tools.problem(schema, args):
                raise StudioError(e)
            out = fn(st, u, args, site)
        except StudioError as e:
            return f"Refused: {e}", True
        return out if isinstance(out, str) else json.dumps(out, ensure_ascii=False), False
    if not isinstance(args, dict) or name == "finish":
        return f"There is no tool called {name}", True
    run = runner.by_token(st, args.get("job")) if isinstance(args.get("job"), str) else None
    if run and run["linked"] and checks.mine(st, u, run["project"]):
        return checks.call(st, u, run, name, {k: v for k, v in args.items() if k != "job"}, site)
    if not run or not run["linked"] or run["project"] not in [f["slug"] for f in _films(st, u)]:
        return "Refused: this job is not valid or has ended. Call begin_work to take a new one", True
    rest = {k: v for k, v in args.items() if k != "job"}
    if name == "finish_work":
        if e := tools.problem(tools.TOOLS["finish"][2], rest):
            return f"Refused: {e}", True
        try:
            return finish_work(st, run, rest["report"], site), False
        except StudioError as e:
            return f"Refused: {e}", True
    try:
        if name in WRITES:
            plans.room(st, u["id"])
    except StudioError as e:
        return f"Refused: {e}", True
    return tools.call(st, run, name, rest)
