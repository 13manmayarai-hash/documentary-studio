"""Command line. Agents and people use the same commands and meet the same rules."""
import argparse
import json
import os
import sys
from pathlib import Path

from . import coverage, export, textmatch
from .core import PROJECT_FIELDS, Studio, StudioError
from .schema import DECISIONS, DOCS, GATES, KINDS, ROLES


def _data(a):
    raw = a.json if a.json else sys.stdin.read() if a.file == "-" else Path(a.file).read_text(encoding="utf-8") \
        if a.file else None
    if not raw:
        raise StudioError("Give the data with --json '{...}' or --file path.json (or --file - for stdin)")
    try:
        return json.loads(raw)
    except ValueError as e:
        raise StudioError(f"That is not valid JSON: {e}") from None


def parser():
    ap = argparse.ArgumentParser(prog="studio", allow_abbrev=False, description="Investigative Documentary Studio")
    sub = ap.add_subparsers(dest="cmd", required=True)

    def cmd(name, help, project=True, role=True, data=False):
        c = sub.add_parser(name, help=help, allow_abbrev=False)
        if project:
            c.add_argument("-p", "--project", required=True)
        if role:
            c.add_argument("--as", dest="role", choices=ROLES, required=True)
        if data:
            c.add_argument("--json")
            c.add_argument("--file")
        return c

    c = cmd("project", "create, edit, list or show projects", project=False, role=False)
    c.add_argument("action", choices=("new", "edit", "list", "show"))
    c.add_argument("-p", "--project")
    c.add_argument("--as", dest="role", choices=ROLES, default="orchestrator")
    for f in PROJECT_FIELDS:
        c.add_argument("--" + f.replace("_", "-"))
    c = cmd("add", "add one record, or a JSON list of them (all or none)", data=True)
    c.add_argument("kind", choices=KINDS)
    c = cmd("update", "edit a record", data=True)
    c.add_argument("kind", choices=KINDS)
    c.add_argument("id")
    c.add_argument("--reason")
    c = cmd("withdraw", "retire a record without deleting it")
    c.add_argument("kind", choices=KINDS)
    c.add_argument("id")
    c.add_argument("--reason", required=True)
    c = cmd("list", "list records", role=False)
    c.add_argument("kind", choices=KINDS)
    c.add_argument("--all", action="store_true", help="include withdrawn records")
    c = cmd("get", "show a record", role=False)
    c.add_argument("kind", choices=KINDS)
    c.add_argument("id")
    c = cmd("fields", "show the fields and allowed values of a record type", project=False, role=False)
    c.add_argument("kinds", nargs="+", choices=KINDS, metavar="kind")
    c = cmd("fetch", "retrieve a source's URL and keep the original")
    c.add_argument("id")
    c.add_argument("--archive", action="store_true", help="use the Internet Archive copy")
    c = cmd("import", "attach a file to a source (user only)")
    c.add_argument("id")
    c.add_argument("path")
    c = cmd("attest", "vouch for a passage in an unreadable document (user only)")
    c.add_argument("id")
    c.add_argument("--reason", required=True)
    c = cmd("text", "read the retrieved text of a source", role=False)
    c.add_argument("id")
    c.add_argument("--find", help="show the lines around a word or phrase")
    c.add_argument("--page", type=int, help="one page of a PDF")
    c.add_argument("--offset", type=int, default=0)
    c.add_argument("--limit", type=int, default=12000, help="characters to print")
    c = cmd("quote", "check that a passage is in a source, without saving", role=False)
    c.add_argument("id")
    c.add_argument("passage")
    c = cmd("doc", "write or read a prose document", role=False)
    c.add_argument("action", choices=("put", "get"))
    c.add_argument("key", choices=DOCS)
    c.add_argument("--as", dest="role", choices=ROLES)
    c.add_argument("--file")
    c = cmd("script", "write, read or check the script", role=False)
    c.add_argument("action", choices=("put", "get", "check", "sentences"))
    c.add_argument("--as", dest="role", choices=ROLES)
    c.add_argument("--file")
    c.add_argument("--note")
    c.add_argument("--version", type=int)
    cmd("audit", "record sentence verdicts from a JSON list (fact_checker only)", data=True)
    c = cmd("gate", "show gates, or decide one", role=False)
    c.add_argument("action", choices=("status", "decide"))
    c.add_argument("gate", nargs="?", choices=GATES)
    c.add_argument("decision", nargs="?", choices=DECISIONS)
    c.add_argument("--as", dest="role", choices=ROLES)
    c.add_argument("--notes")
    c.add_argument("--limitations")
    c.add_argument("--angle")
    c.add_argument("--scores", help="JSON file with the writer's self-audit")
    c = cmd("change", "list or decide changes to approved research", role=False)
    c.add_argument("action", choices=("list", "approve", "reject"))
    c.add_argument("id", nargs="?")
    c.add_argument("--as", dest="role", choices=ROLES)
    c.add_argument("--note")
    cmd("coverage", "Research Coverage Monitor", role=False)
    cmd("export", "write the project folder", role=False)
    c = cmd("restore", "rebuild a project from project_bundle.json", project=False)
    c.add_argument("path")
    c = cmd("serve", "open the web interface", project=False, role=False)
    c.add_argument("--port", type=int, default=8787)
    return ap


def _need_role(a):
    if not a.role:
        raise StudioError("Say who is acting with --as")
    return a.role


def _fields(kind):
    k = KINDS[kind]
    return {"may_add": sorted(k.add), "may_edit": sorted(k.update), "fields": {
        n: " ".join(filter(None, [f.type if not f.enum else "one of " + ", ".join(f.enum),
                                  f"({f.ref} IDs)" if f.ref else "", "required" if f.required else ""]))
        for n, f in k.fields.items() if not f.computed} | ({"evidence": "list of {source_id, excerpt, "
        "page_or_timestamp, stance}, when adding"} if kind == "claim" else {})}


def run(st, a):
    p = getattr(a, "project", None)
    if a.cmd == "project":
        f = {k: getattr(a, k) for k in PROJECT_FIELDS if getattr(a, k) is not None}
        if a.action == "new":
            return st.create_project(a.role, p, **f)
        if a.action == "list":
            return st.projects()
        if not p:
            raise StudioError("Name the project with -p")
        return st.update_project(p, f, a.role) if a.action == "edit" else st.project(p)
    if a.cmd == "restore":
        return st.restore(json.loads(Path(a.path).read_text(encoding="utf-8")), a.role)
    if a.cmd == "fields":
        return {x: _fields(x) for x in a.kinds}
    if a.cmd == "serve":
        from .server import serve
        return serve(st.db_path, st.projects_dir, a.port)
    st.project(p)
    if a.cmd == "add":
        d = _data(a)
        with st.tx():
            out = [st.add(p, a.kind, x, a.role) for x in (d if isinstance(d, list) else [d])]
            if a.kind == "claim":
                for c in out:
                    c["evidence"] = [{k: e[k] for k in ("id", "source_id", "match_status", "page_or_timestamp")}
                                     for e in st.list(p, "evidence") if e["claim_id"] == c["id"]]
        return out if isinstance(d, list) else out[0]
    if a.cmd == "update":
        return st.update(p, a.kind, a.id, _data(a), a.role, a.reason)
    if a.cmd == "withdraw":
        return st.withdraw(p, a.kind, a.id, a.role, a.reason)
    if a.cmd == "list":
        return st.list(p, a.kind, a.all)
    if a.cmd == "get":
        r = st.get(p, a.kind, a.id)
        if a.kind == "claim":
            r["evidence"] = [e for e in st.list(p, "evidence") if e["claim_id"] == a.id]
            r["independent_origins"] = len(st.origins(p, a.id))
        r["cited_by"] = st.cited_by(p, a.kind, a.id)
        return r
    if a.cmd == "fetch":
        return st.fetch_source(p, a.id, a.role, a.archive)
    if a.cmd == "import":
        return st.import_source(p, a.id, a.path, a.role)
    if a.cmd == "attest":
        return st.attest(p, a.id, a.role, a.reason)
    if a.cmd in ("text", "quote"):
        st.get(p, "source", a.id)
        d = st.document(p, a.id)
        if not d or not d["text"]:
            raise StudioError(f"{a.id} has no readable text. Fetch it first, or ask the user for a file")
        if a.cmd == "quote":
            ok, page = textmatch.find(a.passage, d["text"])
            return {"found": ok, "page": page}
        t = d["text"]
        if a.page:
            pages = t.split("\f")
            if not 1 <= a.page <= len(pages):
                raise StudioError(f"{a.id} has {len(pages)} pages")
            t = pages[a.page - 1]
        if a.find:
            lines, hits = t.replace("\f", "\n").split("\n"), []
            for n, l in enumerate(lines):
                if a.find.casefold() in l.casefold():
                    hits.append("\n".join(lines[max(0, n - 2):n + 3]))
            return "\n---\n".join(hits[:25]) or f"'{a.find}' does not appear in {a.id}"
        more = len(t) - a.offset - a.limit
        return t[a.offset:a.offset + a.limit] + (f"\n[{more} more characters: --offset {a.offset + a.limit}]"
                                                 if more > 0 else "")
    if a.cmd == "doc":
        if a.action == "get":
            d = st.doc(p, a.key)
            if not d:
                raise StudioError(f"{a.key} has not been written")
            return d["content"]
        if not a.file:
            raise StudioError("Give the document with --file")
        return st.put_doc(p, a.key, sys.stdin.read() if a.file == "-" else Path(a.file).read_text("utf-8"), _need_role(a))
    if a.cmd == "script":
        if a.action == "put":
            if not a.file:
                raise StudioError("Give the script with --file")
            return st.put_script(p, sys.stdin.read() if a.file == "-" else Path(a.file).read_text("utf-8"),
                                 _need_role(a), a.note)
        s = st.script(p, a.version)
        if not s:
            raise StudioError("There is no script yet")
        if a.action == "sentences":
            return st.sentences(p, a.version)
        return s["body"] if a.action == "get" else {**st.length(p), "issues": st.lint(p)}
    if a.cmd == "audit":
        return st.audit(p, _data(a), a.role)
    if a.cmd == "gate":
        if a.action == "status":
            return {"stage": st.stage(p), "gates": [
                {k: g[k] for k in ("gate", "status", "decided_by", "decided_at", "notes", "limitations")}
                | {"decider": GATES[g["gate"]], "open": st.blockers(p, g["gate"])
                   if g["gate"] == st.stage(p) else None} for g in st.gates(p)]}
        if not (a.gate and a.decision):
            raise StudioError("Usage: gate decide GATE DECISION --as ROLE")
        scores = json.loads(Path(a.scores).read_text("utf-8")) if a.scores else None
        return st.decide_gate(p, a.gate, a.decision, _need_role(a), a.notes, a.limitations, a.angle, scores)
    if a.cmd == "change":
        if a.action == "list":
            return st.changes(p)
        if not a.id:
            raise StudioError("Name the change, for example CHG-001")
        return st.decide_change(p, a.id, a.action == "approve", _need_role(a), a.note)
    if a.cmd == "coverage":
        return coverage.coverage(st, p)
    if a.cmd == "export":
        return export.export(st, p)


def main(argv=None):
    a = parser().parse_args(argv)
    st = Studio(os.environ.get("STUDIO_DB"))
    try:
        out = run(st, a)
    except (StudioError, OSError, ValueError) as e:
        print(f"Refused: {e}" if isinstance(e, StudioError) else f"Error: {e}", file=sys.stderr)
        return 2
    finally:
        st.close()
    if out is not None:
        print(out if isinstance(out, str) else json.dumps(out, indent=1, ensure_ascii=False))
    return 1 if isinstance(out, dict) and out.get("error") else 0
