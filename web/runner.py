"""Start the agents on Anthropic's hosted agent service, follow them, and hand the film from one to the next.

The agent loop runs at Anthropic, so nothing here has to stay open while an agent works. The agents have two things:
web search, and this site's own tools (tools.py). They have no shell, no files and no other access."""
import hashlib
import json
import os
import secrets
from pathlib import Path

import anthropic

from studio.core import ROOT, StudioError, now
from studio.schema import FC, KINDS, RD, SA

NAMES = {RD: "Research Director", SA: "Story Architect", FC: "Fact-Checker"}
SPEC = {RD: ["RESEARCH_DIRECTOR"], SA: ["STORY_ARCHITECT", "STORYTELLING_MODULE", "NARRATION_STYLE"], FC: ["FACT_CHECKER"]}
ACTIVE = ("STARTING", "RUNNING", "PAUSED")
MAX_AUTO = 5            # script, check, fix, check, fix, check: after three checks a person looks at it
MIN_CENTS = 50
STANDARD = 25           # dollars for one film, unless the owner changes it


def client():
    if not os.environ.get("ANTHROPIC_API_KEY"):
        raise StudioError("The agents need a Claude API key. Set ANTHROPIC_API_KEY in the site's environment variables")
    return anthropic.Anthropic(timeout=60, max_retries=2)


def site_url():
    url = os.environ.get("PUBLIC_URL") or os.environ.get("VERCEL_PROJECT_PRODUCTION_URL")
    if not url:
        raise StudioError("Set PUBLIC_URL to this site's address, so that the agents can reach it")
    return (url if "://" in url else f"https://{url}").rstrip("/")


# ---------- what each agent is told

def reference(role, only=None):
    """The record types this role writes. Built from the schema, so it cannot fall behind it."""
    out = []
    for name, k in KINDS.items():
        if role not in k.add | k.update or (only and name not in only):
            continue
        verb = " and ".join(v for v, who in (("add", k.add), ("update", k.update)) if role in who)
        out.append(f"\n**{name}** ({k.prefix}-001; you may {verb})")
        for n, f in k.fields.items():
            if f.computed or (f.only and role not in f.only):
                continue
            kind = " | ".join(f.enum) if f.enum else {"bool": "true or false", "list": "list"}.get(f.type, "text")
            ref = f" of {f.ref} IDs" if f.ref and f.type == "list" else f", a {f.ref} ID" if f.ref else ""
            out.append(f"- {n}{' (required)' if f.required else ''}: {kind}{ref}")
    return "\n".join(out)


def system(role):
    here = Path(__file__).parent / "prompts"
    parts = [(here / "common.md").read_text("utf-8"), (here / f"{role}.md").read_text("utf-8"),
             "## Record types\n" + reference(role),
             *((ROOT / "SYSTEM" / f"{s}.md").read_text("utf-8") for s in SPEC[role])]
    return "\n\n---\n\n".join(x.strip() for x in parts)


def agent_config(role):
    allow = {"type": "always_allow"}        # every rule is enforced by this site, not by asking a person mid-run
    tools = [{"type": "mcp_toolset", "mcp_server_name": "studio",
              "default_config": {"enabled": True, "permission_policy": allow}}]
    if role != SA:
        tools.append({"type": "agent_toolset_20260401", "default_config": {"enabled": False},
                      "configs": [{"name": "web_search", "enabled": True, "permission_policy": allow}]})
    return {"name": f"Documentary Studio: {NAMES[role]}",
            "model": {"id": os.environ.get("STUDIO_MODEL") or "claude-opus-5-6",
                      "effort": os.environ.get("STUDIO_EFFORT") or "medium"},
            "system": system(role), "tools": tools,
            "mcp_servers": [{"type": "url", "name": "studio", "url": site_url() + "/mcp"}]}


def _setting(st, key, make):
    r = st.one("SELECT value FROM settings WHERE key=?", key)
    if r:
        return r["value"]
    value = make()
    st.con.execute("INSERT INTO settings VALUES(?,?) ON CONFLICT (key) DO UPDATE SET value=excluded.value", (key, value))
    return value


def prepare(st, api, role):
    """The agent and its environment are made once and reused. A changed prompt updates the same agent."""
    account = hashlib.sha256(os.environ.get("ANTHROPIC_API_KEY", "").encode()).hexdigest()[:12]
    # Web search needs open networking. Nothing else in the environment is switched on that could use it.
    env = _setting(st, f"environment:{account}", lambda: api.beta.environments.create(
        name="documentary-studio", config={"type": "cloud", "networking": {"type": "unrestricted"}}).id)
    cfg = agent_config(role)
    version = hashlib.sha256(json.dumps(cfg, sort_keys=True).encode()).hexdigest()[:16]
    key = f"agent:{account}:{role}"
    have = st.one("SELECT value FROM settings WHERE key=?", key)
    if have and have["value"].endswith(version):
        return env, have["value"].split()[0]
    if have:
        aid = have["value"].split()[0]
        api.beta.agents.update(aid, version=api.beta.agents.retrieve(aid).version, **cfg)
    else:
        aid = api.beta.agents.create(**cfg).id
    st.con.execute("INSERT INTO settings VALUES(?,?) ON CONFLICT (key) DO UPDATE SET value=excluded.value",
                   (key, f"{aid} {version}"))
    return env, aid


# ---------- runs

def runs(st, p):
    return st.q("SELECT * FROM runs WHERE project=? ORDER BY id", p)


def film(st, p):
    return st.one("SELECT * FROM films WHERE project=?", p)


def by_token(st, token):
    return token and st.one("SELECT * FROM runs WHERE token=? AND status IN ('STARTING','RUNNING','PAUSED')",
                            hashlib.sha256(token.encode()).hexdigest())


def _set(st, run_id, **f):
    st.con.execute(f"UPDATE runs SET {','.join(k + '=?' for k in f)} WHERE id=?", [*f.values(), run_id])


def explain(e):
    """An API problem in words the owner can act on. Never the key or the request."""
    if isinstance(e, anthropic.AuthenticationError):
        return "Claude refused the API key. Check ANTHROPIC_API_KEY in the site's settings"
    if isinstance(e, anthropic.PermissionDeniedError):
        return "This API key may not use hosted agents. Check the key's workspace in the Claude Console"
    if isinstance(e, anthropic.RateLimitError):
        return "The Claude account is at its rate limit. Wait a few minutes and continue"
    if isinstance(e, anthropic.APIStatusError):
        return f"Claude returned an error ({e.status_code}): {str(getattr(e, 'message', ''))[:300]}"
    return "Claude could not be reached. Try again in a minute"


def default_task(st, p, role):
    if role == RD:
        rejected = next(g for g in st.gates(p) if g["gate"] == "RESEARCH")
        if rejected["status"] == "REJECTED":
            return f"The user sent the research back. Their notes: {rejected['notes']}\nDeal with them, then finish."
        if st.passed(p, "RESEARCH"):
            return "Look into the open research gaps. The research is approved, so your changes wait for the user."
        if st.list(p, "claim"):
            return "Continue the research from where it stands. Read status and coverage first."
        return "Research this film from the start, up to a recommendation of angles."
    if role == SA:
        return ("Revise the script. The fact-checker or the automatic check found problems: read the sentences and "
                "their verdicts, correct them, and pass the self-audit again." if st.script(p) else
                "Write this film: outline, loops, planned assets, full script, then the self-audit.")
    if st.passed(p, "FACT_CHECK"):
        return "The fact-check has passed. Go through the rights of every asset and decide RIGHTS."
    return ("Fact-check every sentence of the current script and decide FACT_CHECK. A sentence that already has a "
            "verdict needs no second check, unless something it rests on has changed. If it passes, go through the "
            "rights of every asset and decide RIGHTS.")


def next_role(st, p):
    """Who can work now. None when the film is waiting for the user."""
    stage = st.stage(p)
    if stage == "RESEARCH" and not st.blockers(p, "RESEARCH")["hard"]:
        return None
    # Sent back and no asset has changed since (a change reopens the gate): another check would end the same way.
    if stage == "RIGHTS" and st.blockers(p, "RIGHTS")["hard"] and \
            next(g for g in st.gates(p) if g["gate"] == "RIGHTS")["status"] == "REJECTED":
        return None
    return {"RESEARCH": RD, "SELF_AUDIT": SA, "FACT_CHECK": FC, "RIGHTS": FC}.get(stage)


def may_start(st, p, role):
    if role not in NAMES:
        raise StudioError("Choose which agent should work")
    if role == SA and not st.passed(p, "ANGLE"):
        raise StudioError("Approve the research and choose an angle first")
    if role == FC and not st.passed(p, "SELF_AUDIT"):
        raise StudioError("The writer has to pass the self-audit first")


def start(st, p, role, task=None, auto=0):
    api = client()
    may_start(st, p, role)
    for r in runs(st, p):
        if not r["settled"]:
            sync(st, r, api, force=True)
    left = film(st, p)["limit_cents"] - spent(st, p)
    if left < MIN_CENTS:
        raise StudioError("This film has reached its spending limit. Raise the limit to go on")
    task = (task or "").strip()[:4000]
    text = default_task(st, p, role) + (f"\n\nThe user adds: {task}" if task else "")
    token = secrets.token_urlsafe(32)
    with st.tx():
        if st.one(f"SELECT 1 AS x FROM runs WHERE project=? AND status IN {ACTIVE}", p):
            raise StudioError("An agent is already working on this film")
        rid = st.con.execute("INSERT INTO runs(project,role,task,auto,status,token,started_at) VALUES(?,?,?,?,?,?,?) "
                             "RETURNING id", (p, role, text, auto, "STARTING",
                                              hashlib.sha256(token.encode()).hexdigest(), now())).fetchone()["id"]
        st.log(p, "orchestrator", "run.start", NAMES[role], {"auto": bool(auto)})
    try:
        env, agent = prepare(st, api, role)
        vault = api.beta.vaults.create(display_name=f"Documentary Studio run {rid}")
        api.beta.vaults.credentials.create(vault.id, auth={
            "type": "static_bearer", "mcp_server_url": site_url() + "/mcp", "token": token})
        s = api.beta.sessions.create(
            agent=agent, environment_id=env, vault_ids=[vault.id], title=f"{NAMES[role]}, run {rid}",
            async_tools={"type": "enabled"},
            budget={"type": "limit", "max_list_cost": {"amount": str(left), "currency": "USD"}},
            initial_events=[{"type": "user.message", "content": [{"type": "text", "text": text}]}])
    except (anthropic.APIError, StudioError) as e:
        why = str(e) if isinstance(e, StudioError) else explain(e)
        _set(st, rid, status="FAILED", ended_at=now(), settled=1, note=why)
        raise StudioError(why) from None
    state = st.con.execute("UPDATE runs SET session_id=?, status=CASE WHEN status='STARTING' THEN 'RUNNING' ELSE status "
                           "END WHERE id=? RETURNING status", (s.id, rid)).fetchone()["status"]
    if state == "STOPPED":              # the user pressed stop while it was starting
        try:
            interrupt(api, s.id)
        except anthropic.APIError as e:
            _set(st, rid, note=f"Stopped by you, but Claude did not confirm it. {explain(e)}")
    return {"run": rid}


def spent(st, p):
    return st.one("SELECT coalesce(sum(cents),0) AS n FROM runs WHERE project=?", p)["n"]


def sync(st, run, api, force=False):
    """Bring one run up to date with the hosted session."""
    if run["status"] == "STARTING" and not run["session_id"]:
        st.con.execute("UPDATE runs SET status='FAILED',settled=1,ended_at=?,note='The start was interrupted. Try again' "
                       "WHERE id=? AND status='STARTING' AND session_id IS NULL AND "
                       "started_at::timestamptz < now() - interval '10 minutes'", (now(), run["id"]))
        return
    if not run["session_id"]:
        return
    due = st.con.execute("UPDATE runs SET synced_at=now() WHERE id=? AND (?=1 OR synced_at IS NULL OR "
                         "synced_at < now() - interval '4 seconds') RETURNING status", (run["id"], int(force))).fetchone()
    if not due:
        return
    try:
        s = api.beta.sessions.retrieve(run["session_id"])
        cost = s.usage.list_cost
        if cost:
            _set(st, run["id"], cents=int(round(float(cost.amount))))
        if s.status in ("running", "rescheduling"):
            st.con.execute("UPDATE runs SET status='RUNNING',note=NULL WHERE id=? AND status='PAUSED'", (run["id"],))
            return
        idle = error = None
        if s.status == "idle":
            for e in api.beta.sessions.events.list(run["session_id"], order="desc", limit=20,
                                                   types=["session.status_idle", "session.error"]).data:
                idle = idle or (e if e.type == "session.status_idle" else None)
                error = error or (e if e.type == "session.error" else None)
            if not idle:
                return              # the event list can lag a moment behind the status
        why = idle.stop_reason.type if idle else "terminated"
        if why == "budget_reached" and due["status"] in ACTIVE:
            st.con.execute("UPDATE runs SET status='PAUSED',note='Paused at the spending limit' WHERE id=? AND status IN "
                           "('STARTING','RUNNING')", (run["id"],))
            return
        words = {"end_turn": "The agent stopped without handing over. Read the status, then continue",
                 "refusal": "Claude declined to go on with this task. Change the brief or add a note, then continue",
                 "requires_action": "The agent asked for a permission this site does not give"}
        detail = getattr(getattr(error, "error", None), "message", None)
        note = words.get(why) or f"The run ended early{': ' + detail[:300] if detail else ''}"
        last = None
        if why == "end_turn" and due["status"] in ACTIVE:
            said = api.beta.sessions.events.list(run["session_id"], order="desc", limit=1, types=["agent.message"]).data
            last = "\n".join(b.text for b in said[0].content if b.type == "text") if said else None
        st.con.execute(f"UPDATE runs SET status='STOPPED',ended_at=?,note=?,report=coalesce(report,?) WHERE id=? AND "
                       f"status IN {ACTIVE}", (now(), note, last, run["id"]))
        _set(st, run["id"], settled=1)
    except anthropic.NotFoundError:
        st.con.execute(f"UPDATE runs SET status='STOPPED',ended_at=?,note='The hosted session no longer exists' "
                       f"WHERE id=? AND status IN {ACTIVE}", (now(), run["id"]))
        _set(st, run["id"], settled=1)
    except anthropic.APIError:
        pass                        # the next look tries again


def end(st, run, report):
    """Close a run with its report. Its key stops working at once."""
    if not report.strip():
        raise StudioError("Write a report for the user")
    done = st.con.execute(f"UPDATE runs SET status='DONE',ended_at=?,report=? WHERE id=? AND status IN {ACTIVE} "
                          "RETURNING id", (now(), report[:20000], run["id"])).fetchone()
    if not done:
        raise StudioError("This run has already ended")
    st.log(run["project"], run["role"], "run.finish", NAMES[run["role"]])


def hands_over(st, p, role):
    """Can the writer or the checker take the script from the other one now?"""
    gate = {g["gate"]: g["status"] for g in st.gates(p)}
    return (role == FC and st.stage(p) == "FACT_CHECK") or (role == SA and gate["FACT_CHECK"] == "REJECTED")


def finish(st, run, report):
    """The agent hands over, and the next one starts if it can."""
    end(st, run, report)
    p, role = run["project"], {SA: FC, FC: SA}.get(run["role"])
    if not hands_over(st, p, role):
        return "Handed over. The user decides what happens next. Your work is done: stop here."
    if run["auto"] >= MAX_AUTO:
        _set(st, run["id"], note="Three fact-checks did not settle this script. Read what is unresolved, then decide")
        return "Handed over to the user, because three rounds did not settle the script. Stop here."
    try:
        start(st, p, role, auto=run["auto"] + 1)
    except StudioError as e:
        _set(st, run["id"], note=f"The next step did not start: {e}")
        return "Handed over to the user. Stop here."
    return f"Handed over to the {NAMES[role]}. Your work is done: stop here."


def interrupt(api, session_id):
    api.beta.sessions.events.send(session_id, events=[{"type": "user.interrupt"}])


def stop(st, p):
    run = st.one(f"SELECT * FROM runs WHERE project=? AND status IN {ACTIVE}", p)
    if not run:
        raise StudioError("No agent is working on this film")
    _set(st, run["id"], status="STOPPED", ended_at=now(), note="Stopped by you")
    st.log(p, "user", "run.stop", NAMES[run["role"]])
    if run["session_id"]:
        try:
            interrupt(client(), run["session_id"])
        except anthropic.APIError as e:
            return {"message": "The agent can no longer change this film, but Claude did not confirm the stop, so it may "
                               f"run on for a while and cost money. {explain(e)}"}
    return {"message": "Stopped"}


def set_limit(st, p, dollars):
    try:
        cents = round(float(dollars) * 100)
    except (TypeError, ValueError, OverflowError):
        raise StudioError("Give the limit as an amount in US dollars") from None
    if not MIN_CENTS <= cents <= 100_000:
        raise StudioError("The limit must be between $0.50 and $1,000")
    run = st.one(f"SELECT * FROM runs WHERE project=? AND status IN {ACTIVE}", p)
    if run and run["session_id"]:
        api = client()
        sync(st, run, api, force=True)
        run = st.one("SELECT * FROM runs WHERE id=?", run["id"])
        room = cents - (spent(st, p) - run["cents"])
        if room <= run["cents"] + 1:
            raise StudioError(f"This film has already used ${spent(st, p) / 100:.2f}. Set a higher limit, or stop the agent")
        try:
            api.beta.sessions.update(run["session_id"], budget={
                "type": "limit", "max_list_cost": {"amount": str(room), "currency": "USD"}})
        except anthropic.APIError as e:
            raise StudioError(f"The limit was not changed. {explain(e)}") from None
        st.con.execute("UPDATE runs SET status='RUNNING',note=NULL WHERE id=? AND status='PAUSED'", (run["id"],))
    st.con.execute("UPDATE films SET limit_cents=? WHERE project=?", (cents, p))
    st.log(p, "user", "limit.set", p, {"dollars": cents / 100})
    return {"message": f"Limit set to ${cents / 100:.2f}"}


def status(st, p):
    """What the page shows about the agents."""
    if os.environ.get("ANTHROPIC_API_KEY"):
        open_runs = [r for r in runs(st, p) if not r["settled"]]
        if open_runs:
            api = client()
            for r in open_runs:
                sync(st, r, api)
    rows = runs(st, p)
    top = st.one("SELECT max(id) AS n FROM log WHERE project=?", p)["n"]
    last = st.q("SELECT at,actor,action,target FROM log WHERE project=? AND actor IN (?,?,?) ORDER BY id DESC LIMIT 1",
                p, RD, SA, FC)
    return {"limit": film(st, p)["limit_cents"], "spent": spent(st, p), "log": top, "last": last[0] if last else None,
            "next": next_role(st, p), "stage": st.stage(p),
            "runs": [{k: r[k] for k in ("id", "role", "status", "linked", "started_at", "ended_at", "cents", "report", "note",
                                        "auto")} | {"name": NAMES[r["role"]]} for r in reversed(rows)]}
