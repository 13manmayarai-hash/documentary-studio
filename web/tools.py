"""The agents' only way in: a Model Context Protocol endpoint. The key in each request belongs to one run, and that
run fixes the film and the role, so an agent cannot act as anyone else or reach another film."""
import json

from studio import __version__, coverage, textmatch
from studio.core import StudioError
from studio.schema import DOCS, FC, GATES, KINDS, RD, SA

from . import runner

VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26")
MAX_OUT = 60_000        # longer results would be moved to a file that these agents cannot open
DROP = ("project", "created_at", "updated_at", "canonical_url", "retrieval_id", "withdrawn")


def slim(r):
    """Leave out empty fields: the agent pays for every word it reads."""
    return {k: slim(v) if isinstance(v, dict) else v for k, v in r.items()
            if k not in DROP and v not in (None, "", [], {}) and not (k == "approved" and v)}


def _records(st, p, role, a):
    kind, rows = a["kind"], a["records"]
    with st.tx():
        out = [st.add(p, kind, r, role) for r in rows]
        if kind == "claim":
            mine = {c["id"]: c for c in out}
            for e in st.list(p, "evidence"):
                if e["claim_id"] in mine:
                    mine[e["claim_id"]].setdefault("evidence", []).append(
                        {k: e[k] for k in ("id", "source_id", "match_status")})
    keep = ("id", "match_status", "evidence")
    return [{k: r[k] for k in keep if k in r} for r in out]


def _list(st, p, role, a):
    rows, ids, fields = st.list(p, a["kind"]), a.get("ids"), a.get("fields")
    if ids:
        missing = set(ids) - {r["id"] for r in rows}
        if missing:
            raise StudioError(f"Not found: {', '.join(sorted(missing))}")
        rows = [r for r in rows if r["id"] in ids]
    if a["kind"] == "claim" and not fields:
        ev = st.list(p, "evidence")
        for r in rows:
            r["evidence"] = [{k: e[k] for k in ("id", "source_id", "stance", "match_status", "excerpt")}
                             for e in ev if e["claim_id"] == r["id"]]
    if fields:
        rows = [{"id": r["id"], **{f: r.get(f) for f in fields}} for r in rows]
    return [slim(r) for r in rows]


def _read(st, p, role, a):
    d = st.document(p, st.get(p, "source", a["id"])["id"])
    if not d or not d["text"]:
        raise StudioError(f"{a['id']} has no readable text. Fetch it first, or report that the user must import a file")
    t = d["text"]
    if a.get("page"):
        pages = t.split("\f")
        if not 1 <= a["page"] <= len(pages):
            raise StudioError(f"{a['id']} has {len(pages)} pages")
        t = pages[a["page"] - 1]
    if a.get("find"):
        lines = t.replace("\f", "\n").split("\n")
        hits = ["\n".join(lines[max(0, n - 2):n + 3])[:3000] for n, line in enumerate(lines)
                if a["find"].casefold() in line.casefold()]
        return "\n---\n".join(hits[:15]) or f"'{a['find']}' does not appear in {a['id']}"
    at = max(0, a.get("offset") or 0)
    left = len(t) - at - 15_000
    return t[at:at + 15_000] + (f"\n[{left} more characters. Continue with offset {at + 15_000}]" if left > 0 else "")


def _fetch(st, p, role, a):
    r = st.fetch_source(p, a["id"], role, bool(a.get("archive")))
    return {k: r[k] for k in ("id", "access_status", "duplicate_of", "characters", "metadata", "error") if r.get(k)}


def _doc(st, p, role, a):
    d = st.doc(p, a["key"])
    if not d:
        raise StudioError(f"{a['key']} has not been written")
    return d["content"]


def _script(st, p, role, a):
    s = st.script(p)
    if not s:
        raise StudioError("There is no script yet")
    if a["view"] == "text":
        return s["body"]
    if a["view"] == "sentences":
        return [slim(x) for x in st.sentences(p)]
    return {**st.length(p), "issues": [slim(i) for i in st.lint(p)]}


def _status(st, p, role, a):
    m = st.mirror(p)
    stage = m.stage(p)
    return {"stage": stage, "decided_by": GATES.get(stage), "open": m.blockers(p, stage) if stage in GATES else None,
            "gates": [slim({k: g[k] for k in ("gate", "status", "decided_by", "notes", "limitations")})
                      for g in m.gates(p)]}


S, I, B = {"type": "string"}, {"type": "integer"}, {"type": "boolean"}
KIND = {"type": "string", "enum": list(KINDS)}


def obj(required=(), **props):
    return {"type": "object", "properties": props, "required": list(required), "additionalProperties": False}


def arr(items):
    return {"type": "array", "items": items}


ALL = (RD, SA, FC)
TOOLS = {
    "film": (ALL, "The film's brief, and the user's settings for it.", obj(),
             lambda st, p, role, a: slim(st.project(p))),
    "status": (ALL, "The current gate, who decides it, and what still blocks it. 'hard' must be fixed. 'soft' is for "
               "the user to accept or not.", obj(), _status),
    "coverage": (ALL, "What the research covers and what is missing.", obj(),
                 lambda st, p, role, a: slim(coverage.coverage(st.mirror(p), p))),
    "list_records": (ALL, "Read records of one kind. Give ids to read only those, and fields to read only those "
                     "fields. Claims come with their evidence.",
                     obj(["kind"], kind=KIND, ids=arr(S), fields=arr(S)), _list),
    "add_records": (ALL, "Add one or more records of one kind. All are saved, or none.",
                    obj(["kind", "records"], kind=KIND, records={**arr({"type": "object"}), "minItems": 1}), _records),
    "update_record": (ALL, "Change fields of one record. Rewording or strengthening a claim needs a reason. After the "
                      "user approved the research, a change waits for their decision.",
                      obj(["kind", "id", "fields"], kind=KIND, id=S, fields={"type": "object"}, reason=S),
                      lambda st, p, role, a: slim(st.update(p, a["kind"], a["id"], a["fields"], role, a.get("reason")))),
    "withdraw_record": (ALL, "Retire a record with a reason. It stays in the history.",
                        obj(["kind", "id", "reason"], kind=KIND, id=S, reason=S),
                        lambda st, p, role, a: slim(st.withdraw(p, a["kind"], a["id"], role, a["reason"]))),
    "fetch_source": ((RD, FC), "Retrieve a registered source's document and keep a copy. Only this makes a source "
                     "inspected. If it fails, try once more with archive set to true.",
                     obj(["id"], id=S, archive=B), _fetch),
    "read_source": (ALL, "Read a retrieved document: around a phrase (find), one PDF page (page), or 15,000 "
                    "characters from an offset.", obj(["id"], id=S, find=S, page=I, offset=I), _read),
    "check_quote": (ALL, "Is this exact passage in the retrieved document?", obj(["id", "passage"], id=S, passage=S),
                    lambda st, p, role, a: dict(zip(("found", "page"), textmatch.find(
                        a["passage"], (st.document(p, st.get(p, "source", a["id"])["id"]) or {}).get("text") or "")))),
    "get_document": (ALL, "Read a written document.", obj(["key"], key={"type": "string", "enum": list(DOCS)}), _doc),
    "put_document": (ALL, "Write a document in Markdown. It may cite only records that exist.",
                     obj(["key", "content"], key={"type": "string", "enum": list(DOCS)}, content=S),
                     lambda st, p, role, a: st.put_doc(p, a["key"], a["content"], role)),
    "get_script": ((SA, FC), "Read the script: its text, its numbered sentences with claims and verdicts, or the "
                   "automatic check.", obj(["view"], view={"type": "string", "enum": ["text", "sentences", "check"]}),
                   _script),
    "put_script": ((SA,), "Save a new version of the whole script. Returns the automatic check.",
                   obj(["body", "note"], body=S, note=S),
                   lambda st, p, role, a: st.put_script(p, a["body"], role, a["note"])),
    "audit_sentences": ((FC,), "Record a verdict for one or more sentences. All are saved, or none.",
                        obj(["items"], items={**arr(obj(
                            ["sentence_id", "verdict"], sentence_id=S,
                            verdict={"type": "string", "enum": ["SUPPORTED", "NEEDS_QUALIFICATION", "UNSUPPORTED",
                                                                "INCORRECT", "DISPUTED", "NOT_FACTUAL"]},
                            passages=arr(obj(["source_id", "passage"], source_id=S, passage=S)),
                            qualification=S, correction=S, notes=S)), "minItems": 1}),
                        lambda st, p, role, a: st.audit(p, a["items"], role)),
    "decide_gate": ((SA, FC), "Decide a gate that is yours. SELF_AUDIT needs scores.",
                    obj(["gate", "decision"], gate={"type": "string", "enum": ["SELF_AUDIT", "FACT_CHECK", "RIGHTS"]},
                        decision={"type": "string", "enum": ["APPROVED", "APPROVED_WITH_QUALIFICATIONS", "REJECTED"]},
                        notes=S, limitations=S, scores={"type": "object"}),
                    lambda st, p, role, a: slim(st.decide_gate(p, a["gate"], a["decision"], role, a.get("notes"),
                                                               a.get("limitations"), None, a.get("scores")))),
    "finish": (ALL, "End your work and hand over. Call it once, last. The report goes to the user, in plain words.",
               obj(["report"], report=S), None),
}


# How each tool behaves, so a client can show a readable name and knows which calls only read (and need no
# confirmation) and which change or retire work. READ: reads this studio only. WRITE: adds or changes records, with
# history kept. RETIRE: takes something out of use or decides a gate. WEB: reaches outside the studio.
READ, WRITE, RETIRE, WEB = "read", "write", "retire", "web"
HINTS = {
    "film": ("Read the film's brief", READ), "status": ("See what blocks the current step", READ),
    "coverage": ("See what the research covers", READ), "list_records": ("Read records", READ),
    "read_source": ("Read a saved source", READ), "check_quote": ("Check a quote against its source", READ),
    "get_document": ("Read a working document", READ), "get_script": ("Read the script", READ),
    "add_records": ("Add records", WRITE), "update_record": ("Change a record", WRITE),
    "withdraw_record": ("Withdraw a record", RETIRE), "fetch_source": ("Retrieve and save a source", WEB),
    "put_document": ("Write a working document", WRITE), "put_script": ("Save a new script version", WRITE),
    "audit_sentences": ("Record fact-check verdicts", WRITE), "decide_gate": ("Decide a step", RETIRE),
    "finish": ("Finish and hand over", WRITE), "finish_work": ("Finish and hand over", WRITE),
    "list_films": ("List your films", READ), "create_film": ("Start a new film", WRITE),
    "begin_work": ("Take the next job on a film", WRITE),
    "list_script_checks": ("List your script checks", READ), "create_script_check": ("Start a script check", WRITE),
    "begin_script_check": ("Take a script check job", WRITE), "get_lines": ("Read the script's lines", READ),
    "record_findings": ("Record script check findings", WRITE),
}


def annotate(tool):
    """Add the display title and behaviour hints of the Model Context Protocol to one tool entry."""
    title, kind = HINTS[tool["name"]]
    return {**tool, "title": title, "annotations": {
        "title": title, "readOnlyHint": kind == READ, "destructiveHint": kind == RETIRE,
        "idempotentHint": kind in (READ, WEB), "openWorldHint": kind == WEB}}


def catalogue(run):
    return [annotate({"name": n, "description": d, "inputSchema": s}) for n, (roles, d, s, _) in TOOLS.items()
            if run["role"] in roles]


def problem(schema, v, at=""):
    """Check arguments against the small part of JSON Schema used above."""
    t, name = schema.get("type"), at or "arguments"
    ok = {"object": dict, "array": list, "string": str, "integer": int, "boolean": bool}[t]
    if not isinstance(v, ok) or (t == "integer" and isinstance(v, bool)):
        return f"{name} must be of type {t}"
    if "enum" in schema and v not in schema["enum"]:
        return f"{name} must be one of {', '.join(schema['enum'])}"
    if t == "array":
        if len(v) < schema.get("minItems", 0):
            return f"{name} is empty"
        return next(filter(None, (problem(schema["items"], x, f"{name}[{n}]") for n, x in enumerate(v))), None)
    if t == "object" and "properties" in schema:
        for k in schema["required"]:
            if k not in v:
                return f"{name} needs '{k}'"
        for k, x in v.items():
            if k not in schema["properties"]:
                return f"{name} has an unknown field '{k}'"
            if e := problem(schema["properties"][k], x, f"{at}.{k}" if at else k):
                return e
    return None


def call(st, run, name, args):
    """Run one tool. Returns (text, is_error)."""
    roles, _, schema, fn = TOOLS.get(name, ((), "", None, None))
    if run["role"] not in roles:
        return f"There is no tool called {name}", True
    try:
        if e := problem(schema, args):
            raise StudioError(e)
        if name == "finish":
            return runner.finish(st, run, args["report"]), False
        out = fn(st, run["project"], run["role"], args)
    except StudioError as e:
        return f"Refused: {e}", True
    except (KeyError, TypeError, ValueError, AttributeError) as e:
        return f"Refused: the arguments do not have the expected shape ({type(e).__name__}: {e})", True
    text = out if isinstance(out, str) else json.dumps(out, ensure_ascii=False)
    if len(text) > MAX_OUT:
        text = text[:MAX_OUT] + f"\n[Cut: {len(text) - MAX_OUT} more characters. Ask for fewer ids or fields]"
    return text, isinstance(out, dict) and bool(out.get("error"))


def handle(msg, listed, called, guide=None):
    """One JSON-RPC message. Returns the reply, or None for a notification."""
    if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0" or not isinstance(msg.get("method"), str):
        return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid request"}}
    if "id" not in msg:
        return None
    method, params = msg["method"], msg.get("params") or {}
    if method == "initialize":
        asked = params.get("protocolVersion")
        out = {"protocolVersion": asked if asked in VERSIONS else VERSIONS[0], "capabilities": {"tools": {}},
               "serverInfo": {"name": "documentary-studio", "title": "Documentary Studio", "version": __version__}}
        if guide:
            out["instructions"] = guide
    elif method == "ping":
        out = {}
    elif method == "tools/list":
        out = {"tools": listed()}
    elif method == "tools/call":
        text, bad = called(params.get("name"), params.get("arguments") or {})
        out = {"content": [{"type": "text", "text": text}], "isError": bad}
        if not bad:                     # the same result as data, so a client need not parse the text
            try:
                data = json.loads(text)
            except (TypeError, ValueError):
                data = None
            if isinstance(data, dict):
                out["structuredContent"] = data
    else:
        return {"jsonrpc": "2.0", "id": msg["id"], "error": {"code": -32601, "message": f"Unknown method {method}"}}
    return {"jsonrpc": "2.0", "id": msg["id"], "result": out}
