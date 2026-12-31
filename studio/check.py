"""Script Check: a script that somebody else wrote, taken apart line by line, with the source or the problem behind each
line. The rules here decide what a finding may say. A finding never claims more than what was done to reach it.

A check is a project without a film: it uses the same sources, saved copies and quote matching."""
import datetime as dt
import io
import json
import re
import unicodedata
import zipfile
from xml.etree import ElementTree

from . import lint, papers, textmatch
from .core import StudioError, now
from .export import source_line
from .schema import FC, US

DDL = """
    CREATE TABLE IF NOT EXISTS checks (project TEXT PRIMARY KEY REFERENCES projects(slug), user_id TEXT NOT NULL,
        created_at TEXT NOT NULL, started_at TEXT);
    CREATE INDEX IF NOT EXISTS checks_user ON checks(user_id);
    CREATE TABLE IF NOT EXISTS check_scripts (project TEXT NOT NULL, version INTEGER NOT NULL, body TEXT NOT NULL,
        created_at TEXT NOT NULL, PRIMARY KEY (project, version));
    CREATE TABLE IF NOT EXISTS check_lines (project TEXT NOT NULL, version INTEGER NOT NULL, id TEXT NOT NULL,
        position INTEGER NOT NULL, section TEXT NOT NULL, paragraph INTEGER NOT NULL, text TEXT NOT NULL,
        PRIMARY KEY (project, version, id));
    CREATE TABLE IF NOT EXISTS check_findings (id INTEGER PRIMARY KEY, project TEXT NOT NULL, version INTEGER NOT NULL,
        line_id TEXT NOT NULL, finding TEXT NOT NULL, passages TEXT NOT NULL, search_ids TEXT NOT NULL, correction TEXT,
        notes TEXT, legal TEXT, created_at TEXT NOT NULL, stale INTEGER NOT NULL DEFAULT 0);
    CREATE INDEX IF NOT EXISTS check_findings_project ON check_findings(project, version);
    CREATE TABLE IF NOT EXISTS check_replies (project TEXT NOT NULL, line_id TEXT NOT NULL, reply TEXT NOT NULL,
        created_at TEXT NOT NULL, PRIMARY KEY (project, line_id));
"""
MAX_WORDS = 15_000
FINDINGS = {        # in the order a reader should deal with them: code -> (label, what it means)
    "CONTRADICTED": ("Contradicted", "A saved source says something else."),
    "NO_SOURCE": ("No source found", "The searches listed beside the line found nothing that supports it. It may still be true."),
    "DISPUTED": ("Disputed", "Saved sources disagree with each other."),
    "NEEDS_CAVEAT": ("Needs a caveat", "The source supports part of the line, or supports it less firmly than the line says."),
    "SOURCE_FOUND": ("Source found", "The quoted passage is in a saved copy of the source, and Claude judged that it supports "
                     "the line."),
    "NOTHING_TO_CHECK": ("Nothing to check", "The line states no fact about the world."),
}
PENDING = ("Not checked yet", "Nobody has looked at this line. Do not rely on it.")
PROBLEMS = ("CONTRADICTED", "NO_SOURCE", "DISPUTED", "NEEDS_CAVEAT")


# ---------- taking a script apart

_ABBR = set("mr mrs ms dr prof st sgt capt lt col gen gov sen rep rev hon jr sr vs inc ltd co corp dept est approx fig "
            "ave blvd rd jan feb mar apr jun jul aug sept sep oct nov dec".split())
_END = re.compile(r"[.!?\u2026\u0964]+[\"'\u201d\u2019)\]]*(?=\s)|[\u3002\uff01\uff1f]+[\u300d\u300f\uff09\u201d]*")


def _sentences(text):
    out, at = [], 0
    for m in _END.finditer(text):
        rest = text[m.end():].lstrip()
        if not rest:
            break
        word = re.search(r"(\S*)$", text[at:m.start()]).group(1).lstrip("\"'\u201c\u2018([").casefold()
        if m.group(0) == ".":
            if word in _ABBR or re.fullmatch(r"\w|(?:\w\.)+\w", word) and not word.isdigit() \
                    or word in ("no", "nos", "p", "pp") and rest[0].isdigit():
                continue
        if rest[0].islower() or not re.search(r"\w", text[at:m.start()]):
            continue
        out.append(text[at:m.end()].strip())
        at = m.end()
    return [*out, text[at:].strip()]


def split(body):
    """[(section, paragraph, sentence)]. Nothing is dropped: whatever is not a heading becomes a line."""
    paras, before = [], ""
    for raw in body.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        line = raw.strip()
        # A line that was wrapped by hand, for example copied from a PDF, belongs to the one before it.
        if line and before and not before.startswith("#") and (before[-1].isalnum() or before[-1] in ",;-\u2013\u2014") \
                and (line[0].islower() or len(before) > 60) and not line.startswith("#"):
            paras[-1] += " " + line
        else:
            paras.append(line)
        before = line
    out, section, n = [], "", 0
    for x in paras:
        if x.startswith("#") and x.strip("# "):
            section = x.strip("# ")
        elif re.search(r"\w", x):
            n += 1
            out += [(section, n, s) for s in _sentences(x) if s]
    return out


def read_docx(raw):
    """The text of a Word file, with its headings. Deleted text in tracked changes is left out."""
    W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as z:
            if z.getinfo("word/document.xml").file_size > 20_000_000:
                raise StudioError("This Word file is too large. Paste the text instead")
            xml = z.read("word/document.xml")
        if b"<!DOCTYPE" in xml or b"<!ENTITY" in xml:
            raise ValueError
        root = ElementTree.fromstring(xml)
    except (zipfile.BadZipFile, KeyError, ValueError, ElementTree.ParseError, RuntimeError, NotImplementedError):
        raise StudioError("This is not a Word file that can be read. Save it as .docx, or paste the text") from None
    out = []
    for p in root.iter(W + "p"):
        text = "".join(x.text or "" if x.tag == W + "t" else " " if x.tag in (W + "tab", W + "br") else "" for x in p.iter())
        style = p.find(f"{W}pPr/{W}pStyle")
        head = style is not None and re.match(r"(?i)heading|title", style.get(W + "val") or "")
        out.append(("# " if head and text.strip() else "") + text.strip())
    return "\n\n".join(x for x in out if x)


def _vocabulary(text):
    return {w for w in re.findall(r"\w{5,}", text.casefold())}


# ---------- scripts

def get(st, p):
    c = st.one("SELECT * FROM checks WHERE project=?", p)
    if not c:
        raise StudioError("There is no such check")
    return c


def _parse(body):
    if not isinstance(body, str) or not body.strip():
        raise StudioError("Paste the script first")
    words = len(body.split())
    if words > MAX_WORDS or len(body) > MAX_WORDS * 12:
        raise StudioError(f"A script can have up to {MAX_WORDS:,} words. This one has {words:,}. Check it in parts")
    lines = split(body)
    if not lines:
        raise StudioError("There is no narration in this text")
    return lines


def create(st, slug, user_id, title, body):
    title = str(title or "").strip()[:200]
    if not title:
        raise StudioError("Give the script a title")
    lines = _parse(body)
    with st.tx():
        st.create_project(US, slug=slug, title=title, topic="Script Check")
        st.con.execute("INSERT INTO checks VALUES(?,?,?,?)", (slug, user_id, now(), None))
        _save(st, slug, 1, body, lines, [])
    return slug


def revise(st, p, body):
    """A corrected script. A finding stays only where the line, its paragraph and the paragraph before it are unchanged:
    "He died there" means something else when the line above it changes."""
    lines = _parse(body)
    with st.tx():
        c, prev = get(st, p), script(st, p)
        if prev["body"] == body:
            raise StudioError("Nothing changed since the last version")
        new = _vocabulary(body)
        if c["started_at"] and len(new) >= 20 and len(new & _vocabulary(prev["body"])) < .4 * len(new):
            raise StudioError("This looks like a different script. Start a new check for it")
        _save(st, p, prev["version"] + 1, body, lines, lines_of(st, p))
    return {"version": prev["version"] + 1, "lines": len(lines)}


def _blocks(rows):
    """{paragraph: (its text, the text of the paragraph before it)}"""
    text = {}
    for para, line in rows:
        text.setdefault(para, []).append(line)
    keys = list(text)
    return {k: (tuple(text[k]), tuple(text[keys[n - 1]]) if n else ()) for n, k in enumerate(keys)}


def _save(st, p, v, body, lines, old):
    st.con.execute("INSERT INTO check_scripts VALUES(?,?,?,?)", (p, v, body, now()))
    before, after = _blocks([(o["paragraph"], o["text"]) for o in old]), _blocks([(n, t) for _, n, t in lines])
    same = {}
    for o in old:
        same.setdefault((before[o["paragraph"]], o["text"]), []).append(o)
    top = max([int(r["id"].split("-")[1]) for r in st.q("SELECT DISTINCT id FROM check_lines WHERE project=?", p)] or [0])
    for n, (section, para, text) in enumerate(lines):
        kept = same.get((after[para], text))
        o = kept.pop(0) if kept else None
        if not o:
            top += 1
        lid = o["id"] if o else f"L-{top:03d}"
        st.con.execute("INSERT INTO check_lines VALUES(?,?,?,?,?,?,?)", (p, v, lid, n, section, para, text))
        if o and o["finding"]:
            st.con.execute("INSERT INTO check_findings(project,version,line_id,finding,passages,search_ids,correction,notes,"
                           "legal,created_at) SELECT project,?,line_id,finding,passages,search_ids,correction,notes,legal,"
                           "created_at FROM check_findings WHERE id=?", (v, o["finding"]["id"]))
    st.log(p, US, "check.script", f"v{v}", {"lines": len(lines)})


def script(st, p):
    return st.one("SELECT * FROM check_scripts WHERE project=? ORDER BY version DESC LIMIT 1", p)


def lines_of(st, p):
    """The current lines in order, each with its finding. A finding whose source was withdrawn no longer counts."""
    v = script(st, p)["version"]
    gone = {s["id"] for s in st.list(p, "source", True) if s["withdrawn"]}
    found = {}
    for f in st.q("SELECT * FROM check_findings WHERE project=? AND version=? AND stale=0 ORDER BY id", p, v):
        f["passages"], f["search_ids"] = json.loads(f["passages"]), json.loads(f["search_ids"])
        found[f["line_id"]] = None if any(x["source_id"] in gone for x in f["passages"]) else f
    replies = {r["line_id"]: r["reply"] for r in st.q("SELECT * FROM check_replies WHERE project=?", p)}
    return [{"id": r["id"], "number": r["position"] + 1, "section": r["section"], "paragraph": r["paragraph"],
             "text": r["text"], "finding": found.get(r["id"]), "reply": replies.get(r["id"])}
            for r in st.q("SELECT * FROM check_lines WHERE project=? AND version=? ORDER BY position", p, v)]


def tally(lines):
    out = {k: 0 for k in (*FINDINGS, "PENDING")}
    for x in lines:
        out[x["finding"]["finding"] if x["finding"] else "PENDING"] += 1
    return out


def reply(st, p, line_id, text):
    """What the script's owner answers. It stands beside the finding and never changes it."""
    text = str(text or "").strip()[:2000]
    with st.tx():
        if line_id not in {x["id"] for x in lines_of(st, p)}:
            raise StudioError("That line is not in the current version")
        st.con.execute("DELETE FROM check_replies WHERE project=? AND line_id=?", (p, line_id))
        if text:
            st.con.execute("INSERT INTO check_replies VALUES(?,?,?,?)", (p, line_id, text, now()))


# ---------- findings

FIELDS = {"line_id", "finding", "passages", "search_ids", "correction", "notes", "legal"}


def _looks_factual(text):
    return bool(re.search(r"\d", text) or lint._QUOTE.search(text)
                or re.search(r"\b(?!I\b|I'|God\b)[A-Z][a-z]+", re.sub(r"^\W*\w+", "", text)))


def record(st, p, items, role):
    """Save a finding per line. All are saved, or none."""
    if role != FC:
        raise StudioError("Only the fact_checker records findings")
    with st.tx():
        v, lines = script(st, p)["version"], {x["id"]: x for x in lines_of(st, p)}
        for it in items:
            lid = it.get("line_id")

            def need(ok, msg):
                if not ok:
                    raise StudioError(f"{lid}: {msg}")
            need(lid in lines, "not in the current script. Read the lines again with get_lines")
            text, kind = lines[lid]["text"], it.get("finding")
            need(kind in FINDINGS, f"finding must be one of {', '.join(FINDINGS)}")
            need(not set(it) - FIELDS, f"unknown fields {', '.join(sorted(set(it) - FIELDS))}")
            say = {k: str(it.get(k) or "").strip() or None for k in ("correction", "notes", "legal")}
            passages, docs = [], []
            for x in it.get("passages") or []:
                s = st.get(p, "source", x.get("source_id") or "")
                need(not s["withdrawn"], f"{s['id']} has been withdrawn")
                d = st.document(p, s["id"])
                need(d and d["text"], f"{s['id']} has no saved text. Fetch it first")
                ok, page = textmatch.find(x.get("passage") or "", d["text"])
                need(ok, f"that passage is not in the saved copy of {s['id']}. Copy at least {textmatch.MIN_CHARS} "
                     "characters exactly")
                stance = x.get("stance") or "SUPPORTS"
                need(stance in ("SUPPORTS", "CONTRADICTS"), "stance must be SUPPORTS or CONTRADICTS")
                passages.append({"source_id": s["id"], "passage": x["passage"].strip(), "stance": stance, "page": page,
                                 "retrieval_id": d["id"], "retrieved_at": d["retrieved_at"], "method": d["method"]})
                docs.append((s, stance, d["text"]))
            for_, against = [d for d in docs if d[1] == "SUPPORTS"], [d for d in docs if d[1] == "CONTRADICTS"]
            searches = it.get("search_ids") or []
            for x in searches:
                need(not st.get(p, "search", x)["withdrawn"], f"{x} has been withdrawn")
            if kind == "SOURCE_FOUND":
                need(for_, "quote the passage that supports the line")
                need(not against, "a source contradicts it. Use DISPUTED, NEEDS_CAVEAT or CONTRADICTED")
                need(any(s["source_type"] != "TERTIARY" for s, *_ in for_), "an encyclopedia or summary does not settle a "
                     "fact. Find the original, or use NEEDS_CAVEAT")
                quoted = " ".join(x["passage"] for x in passages)
                missing = sorted(lint._numbers(text) - lint._numbers(quoted))
                need(not missing or say["notes"], f"{', '.join(missing)} is not in the passages you quoted. Quote the passage "
                     "that has it, or explain in notes how you worked it out")
                for q in lint._QUOTE.findall(text):
                    need(any(textmatch.squash(q).rstrip(".,!?") in textmatch.squash(t) for *_, t in for_),
                         f"the quoted words \"{q}\" are not in the sources you cite")
            elif kind == "NEEDS_CAVEAT":
                need(passages, "quote the passage that shows what is missing. If there is none, use NO_SOURCE")
            elif kind == "DISPUTED":
                need(for_ and against, "quote a passage on each side, with stance SUPPORTS and CONTRADICTS")
            elif kind == "CONTRADICTED":
                need(against, "quote the passage that contradicts it, with stance CONTRADICTS")
            elif kind == "NO_SOURCE":
                need(not for_, "a passage supports it, so a source was found")
                need(searches, "list the searches you made in search_ids. Without a search, leave the line unchecked")
            else:
                need(not passages, "you quote a source, so there was something to check")
                need(say["notes"] or not _looks_factual(text), "it has a name, a number or a quote. Say in notes why there is "
                     "nothing to check")
            if kind in PROBLEMS:
                need(say["correction"], "give the wording you suggest, or say that the line should go")
            st.con.execute("UPDATE check_findings SET stale=1 WHERE project=? AND version=? AND line_id=?", (p, v, lid))
            st.con.execute("INSERT INTO check_findings(project,version,line_id,finding,passages,search_ids,correction,notes,"
                           "legal,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                           (p, v, lid, kind, json.dumps(passages, ensure_ascii=False), json.dumps(searches),
                            say["correction"], say["notes"], say["legal"], now()))
        st.log(p, role, "check.findings", f"v{v}", {"lines": [it.get("line_id") for it in items]})
        return tally(lines_of(st, p))


# ---------- what the owner sees and hands on

def status(lines):
    """(finished, sentence). The first thing anybody reads, on the page and on every page of the report."""
    n = tally(lines)
    if n["PENDING"]:
        return False, f"Unfinished: {n['PENDING']} of {len(lines)} lines have not been checked"
    open_ = sum(n[k] for k in PROBLEMS)
    return True, "Every line has been looked at. " + (
        "No line needs a change" if not open_ else f"{open_} {'line needs' if open_ == 1 else 'lines need'} attention")


def view(st, p):
    lines, s = lines_of(st, p), script(st, p)
    done, words = status(lines)
    sources = {}
    for r in st.list(p, "source"):
        d = st.document(p, r["id"])
        sources[r["id"]] = {k: r[k] for k in ("id", "title", "author", "institution", "url", "publication_date", "document_date",
                                              "source_type", "access_status")} | {
            "saved": d and d["retrieved_at"], "supplied": bool(d and d["method"] == "IMPORT")}
    return {"id": p, "title": st.project(p)["title"], "version": s["version"], "words": len(s["body"].split()), "body": s["body"],
            "lines": lines, "tally": tally(lines), "done": done, "status": words, "sources": sources,
            "searches": {r["id"]: r["query"] for r in st.list(p, "search")}, "started": bool(get(st, p)["started_at"])}


GREY, RED, AMBER = "62625D", "B3261E", "7A5000"
TONE = {"CONTRADICTED": RED, "NO_SOURCE": RED, "DISPUTED": AMBER, "NEEDS_CAVEAT": AMBER, "PENDING": RED}
KIND = {"PRIMARY": "Original document", "SECONDARY": "Report or article", "SPECIALIST": "Specialist work",
        "TERTIARY": "Encyclopedia or summary"}
HOW = ("Each line was compared with sources by Claude, an AI model, working for the script's owner. For every passage quoted "
       "here, a program confirmed that the words are in a saved copy of the source, ignoring case, spacing and quote style. "
       "Whether a passage proves the line is Claude's judgement. Nobody at Script Check has reviewed it.",
       "\u201cSource found\u201d does not mean that the source is right. \u201cNo source found\u201d does not mean that the line is "
       "false. Pictures, music, headings and rights were not checked. This report is not legal advice, and it is not a "
       "clearance for insurance.")


def _day(iso):
    d = dt.date.fromisoformat(iso[:10])
    return f"{d.day} {d:%B %Y}"


def report(st, p):
    """(file name, bytes) of the Word report."""
    par, run, row = papers._par, papers._run, papers._row
    v = view(st, p)
    lines, src, n = v["lines"], v["sources"], v["tally"]
    label = lambda x: FINDINGS[x["finding"]["finding"]][0] if x["finding"] else PENDING[0]
    tone = lambda x: TONE.get(x["finding"]["finding"] if x["finding"] else "PENDING")
    small = lambda *t, **k: par(*(run(a, colour=GREY, size=10) for a in t), after=60, **k)

    def why(x):
        """Everything behind one finding."""
        out, f = [par(run(label(x), bold=True, colour=tone(x)), after=60, keep=True)], x["finding"]
        for q in f["passages"] if f else []:
            s = src[q["source_id"]]
            who = s["title"] + (f", {s['publication_date'] or s['document_date']}" if s["publication_date"] or s["document_date"]
                                else "") + (f", p. {q['page']}" if q["page"] else "")
            against = q["stance"] == "CONTRADICTS" and f["finding"] != "CONTRADICTED"
            out += [par(run("Against: " if against else "", bold=True), run(f"\u201c{q['passage']}\u201d"), after=20),
                    small(f"{who} [{s['id']}]" + (". File supplied by the script's owner" if q["method"] == "IMPORT" else ""))]
        if f and f["finding"] == "NO_SOURCE":
            out.append(small("Searched for: " + "; ".join(v["searches"].get(i, i) for i in f["search_ids"])))
        for k, name in (("notes", "Note: "), ("correction", "Suggested: ")):
            if f and f[k]:
                out.append(par(run(name, bold=True), run(f[k]), after=60))
        if f and f["legal"]:
            out.append(par(run("For a lawyer: ", bold=True, colour=AMBER), run(f["legal"]), after=60))
        if x["reply"]:
            out.append(par(run("The owner's answer: ", bold=True), run(x["reply"]), after=60))
        return "".join(out)

    W = (640, 4000, 5060)

    def table(rows, first="Line"):
        head = row([par(run(t, bold=True), after=40) for t in ("No.", first, "What stands behind it")], W, True)
        return papers._table([head, *(row([par(run(x["number"], colour=GREY)), par(run(x["text"])), why(x)], W) for x in rows)], W)

    out = [par(run(v["title"]), style="Title"),
           small(f"Script Check report, {_day(now())}. Version {v['version']} of the script, {v['words']:,} words, "
                 f"{len(lines)} lines."),
           par(run(v["status"] + ".", bold=True, size=13, colour=None if v["done"] else RED), after=200)]
    counts = [(k, *FINDINGS[k]) for k in FINDINGS] + ([("PENDING", *PENDING)] if n["PENDING"] else [])
    out.append(papers._table([row([par(run(n[k], bold=True), after=40), par(run(a, bold=True, colour=TONE.get(k) if n[k] else None),
                              after=40), par(run(b), after=40)], (800, 2200, 6700)) for k, a, b in counts], (800, 2200, 6700)))
    out += [par(run("How to read this report"), style="Heading1"), *(par(run(t)) for t in HOW)]
    fix = [x for k in PROBLEMS for x in lines if x["finding"] and x["finding"]["finding"] == k]
    if fix:
        out += [par(run("Lines that need attention"), style="Heading1"), table(fix)]
    legal = [x for x in lines if x["finding"] and x["finding"]["legal"]]
    if legal:
        out += [par(run("Lines a lawyer should read"), style="Heading1"),
                par(run("Claude marked these lines while checking. It is not a complete legal review.")),
                *(par(run(f"{x['number']}. ", bold=True), run(x["text"]), run(f"  {x['finding']['legal']}", colour=GREY))
                  for x in legal)]
    out.append(par(run("The whole script, line by line"), style="Heading1"))
    sections = []
    for x in lines:
        if not sections or sections[-1][0] != x["section"]:
            sections.append((x["section"], []))
        sections[-1][1].append(x)
    for title, rows in sections:
        out += [par(run(title, bold=True, size=13), after=80, keep=True) if title else "", table(rows), par()]
    used = {}
    for x in lines:
        for q in x["finding"]["passages"] if x["finding"] else []:
            used.setdefault((q["source_id"], q["retrieval_id"]), []).append(x["number"])
    out.append(par(run("Sources"), style="Heading1"))
    for (sid, rid), at in sorted(used.items()):
        s, d = src[sid], st.one("SELECT retrieved_at,method,sha256 FROM retrievals WHERE project=? AND id=?", p, rid)
        got = "Supplied by the script's owner" if d["method"] == "IMPORT" else \
            "Copy from the Internet Archive saved" if d["method"] == "ARCHIVE" else "Copy saved"
        out += [par(run(f"{sid}  ", bold=True), run(source_line(s)), after=20),
                small(f"{KIND[s['source_type']]}. {got} on {_day(d['retrieved_at'])}, fingerprint {d['sha256'][:16]}. "
                      f"Used for {'line' if len(set(at)) == 1 else 'lines'} {', '.join(map(str, sorted(set(at))))}.")]
    if not used:
        out.append(par(run("No source is quoted yet.")))
    name = re.sub(r"[^a-z0-9]+", "_", unicodedata.normalize("NFKD", v["title"]).encode("ascii", "ignore").decode().lower()).strip("_")
    return f"{name[:60] or 'script'}_check_v{v['version']}.docx", papers._docx(
        "".join(out), f"{v['title']}, version {v['version']}. {v['status']}.")
