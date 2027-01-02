"""Script Check for signed-in customers: their own Claude does the work over the connector. A job key fixes the script,
as it does for a film, and gives only the tools that a check needs."""
import json
import re
import secrets
from pathlib import Path

from studio import check
from studio.core import StudioError, now
from studio.schema import FC

from . import accounts, plans, runner, tools
from .accounts import digest

KINDS = ("source", "search")
PAGE = 40


def mine(st, u, p):
    """A customer's script is unpublished work. Only they can open it, not even the site's owner."""
    return bool(st.one("SELECT 1 AS x FROM checks WHERE project=? AND user_id=?", p, u["id"]))


def listing(st, u):
    out = []
    for r in st.q("SELECT p.slug,p.title,c.created_at FROM checks c JOIN projects p ON p.slug=c.project WHERE c.user_id=? "
                  "ORDER BY c.created_at DESC, p.slug", u["id"]):
        lines = check.lines_of(st, r["slug"])
        done, words = check.status(lines)
        out.append({"id": r["slug"], "title": r["title"], "created_at": r["created_at"], "lines": len(lines), "done": done,
                    "status": words})
    return out


def create(st, u, title, body):
    name = re.sub(r"[^a-z0-9]+", "_", str(title or "").lower()).strip("_")[:40] or "script"
    plans.room(st, u["id"], len(str(body or "").encode()))
    return check.create(st, f"check_{name}_{secrets.token_hex(3)}", u["id"], title, body)


def delete(st, p, title):
    """For good, with the saved sources and the history. The check that was paid for stays used."""
    if str(title or "").strip().casefold() != st.project(p)["title"].strip().casefold():
        raise StudioError("Type the script's title exactly as it is shown")
    accounts.erase_project(st, p)
    return {"message": "Deleted"}


def view(st, p):
    run = st.one("SELECT status,started_at,ended_at,report,note FROM runs WHERE project=? ORDER BY id DESC LIMIT 1", p)
    return {**check.view(st, p), "run": run, "labels": {k: v[0] for k, v in check.FINDINGS.items()}}


# ---------- from Claude, before a job

def _find(st, u, name):
    rows, want = listing(st, u), str(name or "").strip().casefold()
    hits = [r for r in rows if r["id"] == want] or [r for r in rows if want and want in r["title"].casefold()]
    if len(hits) != 1:
        raise StudioError(("Several scripts match" if hits else "There is no such script") + ". The user's scripts: "
                          + ("; ".join(f"{r['title']} ({r['id']})" for r in hits or rows) or "none"))
    return hits[0]["id"]


def _list(st, u, a, site):
    return [{k: r[k] for k in ("id", "title", "status")} for r in listing(st, u)] or "No scripts yet. Use create_script_check."


def _create(st, u, a, site):
    p = create(st, u, a["title"], a["script"])
    return {"check": p, "lines": len(check.lines_of(st, p)), "next": "Call begin_script_check with this check."}


def _begin(st, u, a, site):
    p, job = _find(st, u, a["check"]), secrets.token_urlsafe(24)
    with st.tx():
        lines = check.lines_of(st, p)
        if not check.tally(lines)["PENDING"]:
            raise StudioError(f"Every line of this version has a finding. The user can read the report on {site}/checks#{p}, or "
                              "paste a corrected version there")
        plans.take_check(st, u["id"], p)        # once per script: corrected versions are part of the same check
        st.con.execute("UPDATE checks SET started_at=coalesce(started_at,?) WHERE project=?", (now(), p))
        st.con.execute(f"UPDATE runs SET status='STOPPED',ended_at=?,note='Taken over by a new conversation' WHERE project=? "
                       f"AND status IN {runner.ACTIVE}", (now(), p))
        st.con.execute("INSERT INTO runs(project,role,task,auto,status,token,started_at,settled,linked) "
                       "VALUES(?,?,'Check this script',0,'RUNNING',?,?,1,1)", (p, FC, digest(job), now()))
        st.log(p, "orchestrator", "run.start", "Script Check", {"from": "Claude"})
    n = check.tally(lines)["PENDING"]
    return (f"You are now checking the script '{st.project(p)['title']}'. {n} of its {len(lines)} lines have no finding yet.\n\n"
            f"job: {job}\n\nPass this job in every tool call. It ends when you call finish_work. Keep it out of your replies. "
            "Follow the instructions below to the end in this conversation. Use the web search you have here. If you have none, "
            "tell the user to switch it on, and stop: without it you cannot check anything.\n\n---\n\n"
            + (Path(__file__).parent / "prompts" / "script_check.md").read_text("utf-8")
            + "\n\n## Record types\n" + runner.reference(FC, KINDS))


S, I = tools.S, tools.I
OWN = {
    "list_script_checks": ("The user's own scripts that are being checked against sources.", tools.obj(), _list),
    "create_script_check": ("Bring in a finished script to check line by line. Pass the user's text exactly as it is: never "
                            "shorten or correct it. For a long script, ask the user to paste it on the site instead.",
                            tools.obj(["title", "script"], title=S, script=S), _create),
    "begin_script_check": ("Start or continue checking a script. Returns your instructions and a job key that the other tools "
                           "need.", tools.obj(["check"], check=S), _begin),
}


# ---------- from Claude, during a job

def _lines(st, p, role, a):
    rows = check.lines_of(st, p)
    first = a.get("from") or next((x["number"] for x in rows if not x["finding"]), 1)
    if not 1 <= first <= len(rows):
        raise StudioError(f"The script has {len(rows)} lines")
    out = [{"line_id": x["id"], "number": x["number"], "text": x["text"],
            **({"section": x["section"]} if x["section"] else {}),
            **({"finding": x["finding"]["finding"]} if x["finding"] else {})} for x in rows[first - 1:first - 1 + PAGE]]
    return {"lines": out, "total": len(rows), "without_finding": check.tally(rows)["PENDING"],
            **({"next": f"from {first + PAGE}"} if first + PAGE <= len(rows) else {})}


TOOLS = {
    "get_lines": (f"Read the script that is being checked: {PAGE} numbered lines, from the first one without a finding or from "
                  "the number you give.", tools.obj(**{"from": I}), _lines),
    "record_findings": ("Save what stands behind one or more lines of the script. All are saved, or none.",
                        tools.obj(["items"], items={**tools.arr(tools.obj(
                            ["line_id", "finding"], line_id=S, finding={"type": "string", "enum": list(check.FINDINGS)},
                            passages=tools.arr(tools.obj(["source_id", "passage"], source_id=S, passage=S, stance={
                                "type": "string", "enum": ["SUPPORTS", "CONTRADICTS"]})),
                            search_ids=tools.arr(S), correction=S, notes=S, legal=S)), "minItems": 1}),
                        lambda st, p, role, a: check.record(st, p, a["items"], role)),
}
SHARED = ("list_records", "add_records", "update_record", "withdraw_record", "fetch_source", "read_source", "check_quote")


def catalogue():
    return [tools.annotate({"name": n, "description": d + " (Script checks only.)",
             "inputSchema": {**s, "properties": {"job": S, **s["properties"]}, "required": ["job", *s["required"]]}})
            for n, (d, s, _) in TOOLS.items()]


def call(st, u, run, name, args, site):
    """Run one tool of a check's job. Returns (text, is_error)."""
    p = run["project"]
    if name == "finish_work":
        if e := tools.problem(tools.TOOLS["finish"][2], args):
            return f"Refused: {e}", True
        try:
            runner.end(st, run, args["report"])
        except StudioError as e:
            return f"Refused: {e}", True
        return (f"Saved. {check.status(check.lines_of(st, p))[1]}. Give the user your report and this link, where they can "
                f"read every line and download the Word report: {site}/checks#{p}", False)
    if name in SHARED:
        if "kind" in tools.TOOLS[name][2]["properties"] and args.get("kind") not in KINDS:
            return "Refused: a script check uses only the kinds " + " and ".join(KINDS), True
        try:
            if name in ("add_records", "fetch_source"):
                plans.room(st, u["id"])
        except StudioError as e:
            return f"Refused: {e}", True
        return tools.call(st, run, name, args)
    if name not in TOOLS:
        return f"A script check has no tool called {name}", True
    _, schema, fn = TOOLS[name]
    if e := tools.problem(schema, args):
        return f"Refused: {e}", True
    try:
        return json.dumps(fn(st, p, run["role"], args), ensure_ascii=False), False
    except StudioError as e:
        return f"Refused: {e}", True
