"""Write the project folder: portable JSON, CSV and Markdown generated from the database."""
import base64
import csv
import io
import json
import zipfile
from pathlib import Path

from . import coverage, lint, papers
from .schema import DOCS, GATES, KINDS, PASSED

HIDE = ("project", "created_by", "created_at", "updated_at", "approved", "withdrawn", "canonical_url", "retrieval_id")
IDNAME = {"source": "source_id", "claim": "claim_id", "connection": "connection_id", "event": "event_id",
          "hypothesis": "hypothesis_id", "loop": "loop_id", "asset": "asset_id", "evidence": "evidence_id",
          "question": "question_id", "contradiction": "contradiction_id", "angle": "angle_id", "search": "search_id"}


def _pub(kind, r):
    return {IDNAME[kind]: r["id"], **{k: v for k, v in r.items() if k not in HIDE and k != "id"}}


def _cell(v):
    if isinstance(v, list):
        v = "; ".join(v)
    return str(v if v is not None else "").replace("|", "\\|").replace("\n", " ")


def _table(head, rows):
    if not rows:
        return "_None recorded._\n"
    return "\n".join(["| " + " | ".join(head) + " |", "|" + "---|" * len(head),
                      *("| " + " | ".join(_cell(c) for c in r) + " |" for r in rows)]) + "\n"


def _csv(rows, fields):
    f = io.StringIO()
    w = csv.writer(f)
    w.writerow(fields)
    for r in rows:
        cells = ["; ".join(v) if isinstance(v := r[x], list) else v for x in fields]
        # keep spreadsheets from running text as a formula
        w.writerow(["'" + c if isinstance(c, str) and c[:1] in "=+-@" else c for c in cells])
    return f.getvalue()


def source_line(s, d=None):
    bits = [s["author"] or s["institution"], f"\"{s['title']}\"",
            s["institution"] if s["author"] else None, s["publication_date"] or s["document_date"]]
    out = ", ".join(b for b in bits if b) + "."
    if s["url"]:
        out += f" {s['url']}"
    if d:
        out += f" (retrieved {d['retrieved_at'][:10]})"
    return out


def clean_narration(body):
    """The script as it is read aloud: no citations, cues or IDs."""
    p, out, sec = lint.parse_script(body), [], None
    for s in p["sentences"]:
        if s["section"] != sec:
            sec = s["section"]
            out.append(f"\n## {sec}\n")
        out.append(s["text"])
    return "\n".join(out).strip() + "\n"


def story_map(st, p):
    """Every question, turn, plant and payoff in running order, with its estimated time."""
    s = st.script(p)
    if not s:
        return "_No script yet._\n"
    c = lint.cut(lint.parse_script(s["body"]), float(st.project(p)["words_per_minute"]))
    asks = {l["id"]: l["opening_question"] for l in st.list(p, "loop", True)}
    rows = [(l[k], n, f"Question {k}", f"{l['id']}: {asks.get(l['id'], '')}") for l in c["loops"]
            for n, k in ((0, "opens"), (3, "closes")) if l[k] is not None]
    does = {"advances": "Question advances", "turn": "Turn", "plants": "Plant", "pays": "Payoff"}
    rows += [(m["time"], 1, does[m["mark"]], f"{m['value']}: {asks.get(m['value'], '')}" if m["mark"] == "advances"
              else m["value"]) for m in c["marks"]]
    return _table(["Time", "Beat", "What"], [[lint.clock(t), k, v] for t, _, k, v in sorted(rows)]) if rows else (
        "_The script marks no story beats yet._\n")


def visual_plan(st, p):
    s = st.script(p)
    if not s:
        return "_No script yet._\n"
    parsed, wpm = lint.parse_script(s["body"]), float(st.project(p)["words_per_minute"])
    out, words = [], 0
    for sec in parsed["sections"]:
        at = words / wpm * 60
        n = sum(len(x["text"].split()) for x in parsed["sentences"] if x["section"] == sec)
        words += n
        out.append(f"## {sec}\n\nStarts near {int(at // 60)}:{int(at % 60):02d}, runs about {round(n / wpm * 60)} s "
                   "(estimated from word count).\n")
        cues = [c for c in parsed["cues"] if c["section"] == sec]
        out.append(_table(["Cue", "Direction"], [[c["cue"], c["value"]] for c in cues]))
    return "\n".join(out)


def build(st, p):
    """Return {relative path: text} for every generated file."""
    pr, F = st.project(p), {}
    R = {k: st.list(p, k) for k in KINDS}
    js = lambda x: json.dumps(x, indent=2, ensure_ascii=False) + "\n"
    head = f"# {pr['title']}\n\n"
    stage = pr["stage"]
    cov, gates = coverage.coverage(st, p), st.gates(p)

    F["00_PROJECT_BRIEF/project.json"] = js(pr)
    for key, (path, _) in DOCS.items():
        d = st.doc(p, key)
        if d:
            F[path] = d["content"].rstrip() + "\n"

    F["01_RESEARCH/search_log.md"] = head + "## Search log\n\n" + _table(
        ["ID", "Date", "Route", "Query", "Engine", "Result", "Sources"],
        [[r["id"], r["created_at"][:10], r["route"], r["query"], r["engine"], r["result_summary"], r["source_ids"]]
         for r in R["search"]])
    F["01_RESEARCH/unresolved_questions.md"] = head + "## Unresolved questions\n\n" + _table(
        ["ID", "Priority", "Question", "Status", "What is missing"],
        [[q["id"], q["priority"], q["question"], q["status"], q["notes"]] for q in R["question"]
         if q["status"] != "ANSWERED"])

    src = []
    for s in R["source"]:
        d = st.document(p, s["id"])
        src.append({**_pub("source", s), "retrieved_at": d and d["retrieved_at"], "retrieval_method": d and d["method"],
                    "file": d and d["file"], "sha256": d and d["sha256"],
                    "failures": [{"at": r["retrieved_at"], "error": r["error"]} for r in
                                 st.q("SELECT * FROM retrievals WHERE project=? AND source_id=? AND ok=0", p, s["id"])]})
        if s["reliability_notes"] or s["bias_notes"] or s["relevant_sections"] or s["limitations"]:
            F[f"02_SOURCES/source_notes/{s['id']}.md"] = (
                f"# {s['id']}: {s['title']}\n\n{source_line(s, d)}\n\n- Type: {s['source_type']}\n"
                f"- Access: {s['access_status']}\n- Reliability: {s['reliability_notes'] or 'not assessed'}\n"
                f"- Possible bias: {s['bias_notes'] or 'not assessed'}\n"
                f"- Relevant sections: {_cell(s['relevant_sections']) or 'none noted'}\n"
                f"- Limitations: {_cell(s['limitations']) or 'none noted'}\n")
    F["02_SOURCES/source_register.json"] = js(src)

    db = []
    for c in R["claim"]:
        ev = [_pub("evidence", e) for e in R["evidence"] if e["claim_id"] == c["id"]]
        db.append({**_pub("claim", c), "approved": c["approved"],
                   "source_ids": sorted({e["source_id"] for e in ev if e["stance"] == "SUPPORTS"}),
                   "independent_origins": len(st.origins(p, c["id"])), "evidence": ev,
                   "contradictions": [x["id"] for x in R["contradiction"] if c["id"] in x["claim_ids"]]})
    F["03_EVIDENCE/evidence_database.json"] = js(db)
    out = [head + "## Claims\n"]
    for c in db:
        out.append(f"### {c['claim_id']} · {c['classification']} · {c['verification_status']}\n\n{c['claim']}\n")
        for e in c["evidence"]:
            out.append(f"- {e['stance']} · {e['source_id']}"
                       f"{', ' + e['page_or_timestamp'] if e['page_or_timestamp'] else ''} · {e['match_status']}: "
                       f"\"{_cell(e['excerpt'])}\"")
        if c["reasoning"]:
            out.append(f"- Reasoning from {_cell(c['basis_claim_ids'])}: {c['reasoning']}")
        if c["limitations"]:
            out.append(f"- Limitations: {_cell(c['limitations'])}")
        out.append("")
    F["03_EVIDENCE/claims.md"] = "\n".join(out)
    F["03_EVIDENCE/contradictions.md"] = head + "## Contradictions\n\n" + _table(
        ["ID", "Claims", "Summary", "Status", "Resolution"],
        [[r["id"], r["claim_ids"], r["summary"], r["status"], r["resolution"]] for r in R["contradiction"]])

    F["04_CONNECTIONS/connection_map.json"] = js([_pub("connection", r) for r in R["connection"]])
    F["04_CONNECTIONS/hypotheses.json"] = js([_pub("hypothesis", r) for r in R["hypothesis"]])
    ev = sorted(R["event"], key=lambda e: lint.date_key(e["date"]) if e["date"] else (99999, 0, 0))
    F["05_TIMELINE/master_timeline.json"] = js([_pub("event", r) for r in ev])

    F["06_STORY/narrative_angles.md"] = head + "## Narrative angles\n\n" + "\n".join(
        f"### {a['id']}: {a['title']}{' (recommended)' if a['recommended'] else ''}\n\n{a['premise']}\n\n"
        f"- Driving question: {a['driving_question']}\n- The audience assumes: {a['audience_assumption'] or '-'}\n"
        f"- The evidence shows: {a['evidence_reveals'] or '-'}\n- Stakes: {a['stakes'] or '-'}\n"
        f"- Evidence: {_cell(a['evidence_ids'])}\n- Risks: {_cell(a['risks']) or '-'}\n" for a in R["angle"])
    if st.passed(p, "ANGLE") and pr["approved_angle"]:
        a, g = st.get(p, "angle", pr["approved_angle"]), gates[1]
        F["06_STORY/approved_angle.md"] = (f"# {a['id']}: {a['title']}\n\n{a['premise']}\n\n"
                                           f"Driving question: {a['driving_question']}\n\n"
                                           f"Approved by the user on {g['decided_at'][:10]}. {g['notes'] or ''}\n")
    F["06_STORY/story_loops.json"] = js([_pub("loop", r) for r in R["loop"]])
    F["06_STORY/story_map.md"] = head + "## Story map\n\nTimes are estimated from the word count.\n\n" + story_map(st, p)

    for s in st.q("SELECT * FROM scripts WHERE project=? ORDER BY version", p):
        F[f"07_SCRIPT/draft_{s['version']:03d}.md"] = s["body"].rstrip() + "\n"
    sents, script = st.sentences(p), st.script(p)
    if script and st.passed(p, "FACT_CHECK"):
        F["07_SCRIPT/final_script.md"] = script["body"].rstrip() + "\n"
        F["07_SCRIPT/final_narration.md"] = head + clean_narration(script["body"])
        F["07_SCRIPT/final_narration.docx"] = papers.paper(st, p, "narration")[1]
        F["07_SCRIPT/shooting_script.docx"] = papers.paper(st, p, "shooting")[1]
    F["07_SCRIPT/script_claims.json"] = js([
        {"sentence_id": s["id"], "script_section": s["section"], "script_text": s["text"], "claim_ids": s["claim_ids"],
         "verification_status": s["audit"]["verdict"] if s["audit"] else "PENDING",
         "correction_notes": (s["audit"] or {}).get("correction") or (s["audit"] or {}).get("qualification") or ""}
        for s in sents])

    F["08_FACT_CHECK/sentence_audit.json"] = js([
        {"sentence_id": s["id"], "script_text": s["text"], "claim_ids": s["claim_ids"],
         **{k: (s["audit"] or {}).get(k) for k in ("verdict", "passages", "qualification", "correction", "notes",
                                                    "auditor", "created_at")}} for s in sents])
    fc = gates[3]
    rows = lambda v: _table(["Sentence", "Text", "Claims", "Correction or qualification"],
                            [[s["id"], s["text"], s["claim_ids"], s["audit"]["correction"] or s["audit"]["qualification"]]
                             for s in sents if s["audit"] and s["audit"]["verdict"] == v])
    summ = st.audit_summary(p)
    F["08_FACT_CHECK/fact_check_report.md"] = (
        head + f"## Fact-check report\n\nDecision: **{fc['status']}**\n\n{fc['notes'] or ''}\n\n"
        + _table(["Verdict", "Sentences"], list(summ.items()))
        + "".join(f"\n### {t}\n\n{rows(v)}" for t, v in (
            ("Incorrect", "INCORRECT"), ("Unsupported", "UNSUPPORTED"), ("Disputed", "DISPUTED"),
            ("Needs qualification", "NEEDS_QUALIFICATION"), ("Verified", "SUPPORTED")))
        + "\n### Automatic script checks\n\n" + _table(["Level", "Check", "Sentence", "Detail"],
                                                      [[i["level"], i["code"], i["sentence_id"], i["message"]]
                                                       for i in st.lint(p)]))
    F["08_FACT_CHECK/approval_status.json"] = js(gates)

    A = R["asset"]
    F["09_VISUAL_ASSETS/asset_register.json"] = js([_pub("asset", a) for a in A])
    cols = ["id", "script_section", "description", "media_type", "nature", "creator", "rights_owner",
            "original_source_url", "asset_url", "license", "commercial_use", "attribution_text", "verification_status"]
    F["09_VISUAL_ASSETS/footage_log.csv"] = _csv([a for a in A if a["media_type"] == "FOOTAGE"], cols)
    F["09_VISUAL_ASSETS/image_log.csv"] = _csv([a for a in A if a["media_type"] in
                                                ("IMAGE", "GRAPHIC", "MAP", "DOCUMENT")], cols)
    F["09_VISUAL_ASSETS/visual_plan.md"] = head + visual_plan(st, p)
    F["09_VISUAL_ASSETS/rights_report.md"] = head + "## Rights and attribution\n\n" + _table(
        ["ID", "Asset", "Owner", "Licence", "Commercial use", "Status", "Restrictions"],
        [[a["id"], a["description"], a["rights_owner"], a["license"], a["commercial_use"], a["verification_status"],
          a["usage_restrictions"]] for a in A])

    used = {c for s in sents for c in s["claim_ids"]}
    used |= {b for c in R["claim"] if c["id"] in used for b in c["basis_claim_ids"]}
    cited = {e["source_id"] for e in R["evidence"] if e["claim_id"] in used}
    F["10_CREDITS/sources.md"] = "# Sources\n\n" + ("\n".join(
        f"- {source_line(s, st.document(p, s['id']))}" for s in R["source"] if s["id"] in cited)
        or "_No sources are cited by the script yet._") + "\n"

    def credits(types):
        ok = [a for a in A if a["in_use"] and a["media_type"] in types]
        done = [a for a in ok if a["verification_status"] in ("CLEARED", "USER_ACCEPTED_RISK")]
        lines = [f"- {a['attribution_text'] or a['description'] + ' (' + a['license'].replace('_', ' ') + ')'}"
                 for a in done]
        hold = [a["id"] for a in ok if a not in done]
        if hold:
            lines.append(f"\n**Not cleared, do not publish:** {', '.join(hold)}")
        return "\n".join(lines) or "_None._"
    parts = {"footage": ("Footage", ("FOOTAGE",)), "image": ("Images and graphics", ("IMAGE", "GRAPHIC", "MAP", "DOCUMENT")),
             "music": ("Music and sound", ("MUSIC", "SOUND"))}
    for k, (t, ty) in parts.items():
        F[f"10_CREDITS/{k}_credits.md"] = f"# {t}\n\n{credits(ty)}\n"
    F["10_CREDITS/final_credits.md"] = head + "\n".join(f"## {t}\n\n{credits(ty)}\n" for t, ty in parts.values()) \
        + "\n" + F["10_CREDITS/sources.md"].replace("# Sources", "## Sources")

    sc = coverage.scores(st, p)
    ln = st.length(p) if script else None
    F["11_DELIVERY/quality_report.md"] = (
        head + f"## Quality report\n\nCurrent stage: **{stage}**\n\n### Gates\n\n" + _table(
            ["Gate", "Status", "Decided by", "Date", "Accepted limitations"],
            [[g["gate"], g["status"], g["decided_by"], (g["decided_at"] or "")[:10], g["limitations"]] for g in gates])
        + "\n### Research integrity (counted from the audit)\n\n" + _table(["Measure", "Count"],
                                                                         list(sc["integrity"].items()))
        + f"\n### Storytelling\n\n{sc['storytelling']['scored_by'] or 'Not scored yet'}\n\n"
        + _table(["Dimension", "Score out of 10"], list(sc["storytelling"]["scores"].items()))
        + (f"\n### Length\n\n{ln['words']} words, about {ln['estimated_minutes']} minutes "
           f"(target {ln['target_minutes']:g}).\n" if ln else "")
        + "\n### Coverage\n\n" + _table(["Item", "Records"], [
            [k.replace("_", " "), ", ".join(f"{a}: {', '.join(b) if isinstance(b, list) else b}" for a, b in v.items()
                                           if b) if isinstance(v, dict) else
             [x["message"] if isinstance(x, dict) else x for x in v]] for k, v in cov.items()]))
    ready = stage == "DELIVERED"
    F["11_DELIVERY/final_documentary_package.md"] = (
        head + ("Status: **approved for delivery**\n" if ready else
                f"Status: **not final**. Waiting at gate {stage}.\n")
        + "\n## Contents\n\n" + "\n".join(f"- {n}: `{f}`" + ("" if f in F else " (not produced yet)") for n, f in (
            ("Research brief", "01_RESEARCH/research_brief.md"), ("Search log", "01_RESEARCH/search_log.md"),
            ("Source register", "02_SOURCES/source_register.json"),
            ("Evidence database", "03_EVIDENCE/evidence_database.json"),
            ("Master timeline", "05_TIMELINE/master_timeline.json"),
            ("Connection map", "04_CONNECTIONS/connection_map.json"),
            ("Hypotheses", "04_CONNECTIONS/hypotheses.json"),
            ("Alternative explanations", "04_CONNECTIONS/alternative_explanations.md"),
            ("Documentary outline", "06_STORY/story_outline.md"),
            ("Final script with evidence IDs", "07_SCRIPT/final_script.md"),
            ("Narration for recording", "07_SCRIPT/final_narration.docx"),
            ("Shooting script, picture beside narration", "07_SCRIPT/shooting_script.docx"),
            ("Fact-check report", "08_FACT_CHECK/fact_check_report.md"),
            ("Visual asset register", "09_VISUAL_ASSETS/asset_register.json"),
            ("Visual plan", "09_VISUAL_ASSETS/visual_plan.md"),
            ("Rights and attribution", "09_VISUAL_ASSETS/rights_report.md"),
            ("Final credits", "10_CREDITS/final_credits.md"),
            ("Unresolved questions", "01_RESEARCH/unresolved_questions.md"),
            ("Quality report", "11_DELIVERY/quality_report.md"))) + "\n")
    F["12_CHANGELOG/project_history.md"] = head + "## Changes to records\n\n" + _table(
        ["ID", "Date", "Agent", "Record", "Change", "Before", "After", "Reason", "Status"],
        [[c["id"], c["date"][:16], c["agent"], c["record_id"], c["op"], json.dumps(c["previous_value"], ensure_ascii=False)
          if c["previous_value"] else "", json.dumps(c["new_value"], ensure_ascii=False) if c["new_value"] else "",
          c["reason"], c["approval_status"]] for c in st.changes(p)]) + "\n## Activity\n\n" + _table(
        ["Time", "Actor", "Action", "Target"], [[r["at"][:16], r["actor"], r["action"], r["target"]]
                                                for r in st.q("SELECT * FROM log WHERE project=? ORDER BY id", p)])
    F["project_bundle.json"] = js(st.bundle(p))
    return F


# Files that stop being true when a gate reopens
CONDITIONAL = ("06_STORY/approved_angle.md", "07_SCRIPT/final_script.md", "07_SCRIPT/final_narration.md",
               "07_SCRIPT/final_narration.docx", "07_SCRIPT/shooting_script.docx")


def export(st, p):
    root, files = st.projects_dir / p, build(st, p)
    for path in CONDITIONAL:
        if path not in files:
            (root / path).unlink(missing_ok=True)
    for path, text in files.items():
        f = root / path
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(text if isinstance(text, bytes) else text.encode())
    snap = root / "11_DELIVERY" / "dashboard_snapshot.html"
    snap.write_text(snapshot(st, p), encoding="utf-8")
    return {"folder": str(root), "files": len(files) + 1, "stage": st.stage(p)}


def package(st, p):
    """The same folder as one zip file, with the original documents."""
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for path, text in build(st, p).items():
            z.writestr(f"{p}/{path}", text)
        z.writestr(f"{p}/11_DELIVERY/dashboard_snapshot.html", snapshot(st, p))
        for path in sorted({r["file"] for r in st.q("SELECT file FROM retrievals WHERE project=? AND ok=1", p)}):
            z.writestr(f"{p}/{path}", st.read_file(p, path))
    return out.getvalue()


def view(st, p):
    """Everything the interface shows for one project."""
    sources = st.list(p, "source", True)
    for s in sources:
        d = st.document(p, s["id"])
        s["document"] = {k: d[k] for k in ("retrieved_at", "method", "content_type", "bytes", "sha256", "file")} | {
            "characters": len(d["text"] or "")} if d else None
        s["failures"] = st.q("SELECT retrieved_at,error FROM retrievals WHERE project=? AND source_id=? AND ok=0",
                             p, s["id"])
    claims = st.list(p, "claim", True)
    for c in claims:
        c["origins"] = len(st.origins(p, c["id"]))
    s = st.script(p)
    return {
        "project": st.project(p), "gates": st.gates(p),
        "blockers": {g: st.blockers(p, g) for g in GATES},
        "coverage": coverage.coverage(st, p), "scores": coverage.scores(st, p),
        "records": {**{k: st.list(p, k, True) for k in KINDS}, "source": sources, "claim": claims},
        "script": s and {**s, **st.length(p), "cut": lint.cut(lint.parse_script(s["body"]), float(st.project(p)["words_per_minute"]))},
        "versions": st.q("SELECT version,note,author,created_at FROM scripts WHERE project=? ORDER BY version DESC", p),
        "sentences": st.sentences(p), "lint": st.lint(p), "audit": st.audit_summary(p),
        "docs": {k: st.doc(p, k) for k in DOCS}, "changes": st.changes(p),
        "log": st.q("SELECT * FROM log WHERE project=? ORDER BY id DESC LIMIT 300", p),
    }


FONTS = Path(__file__).parent / "fonts"
RECORDER = Path(__file__).parent / "recorder.js"        # a browser only takes this part of the recorder from its own address
# The extended files hold the letters of names such as "Łódź". A browser asks for them only when a page needs them.
_EXT = "U+100-130,U+132-151,U+154-1DC,U+1E6-1FA,U+1FC-21B,U+1E00-1E9F,U+1EF2-1EF9"
_FACES = (("Libre Franklin", "franklin", "100 900", None), ("Libre Franklin", "franklin-ext", "100 900", _EXT),
          ("Literata", "literata", "200 900", None), ("Literata", "literata-ext", "200 900", _EXT),
          ("Courier Prime", "courier", "400", None))


def font_css(linked=False):
    """The page's typefaces: links on the hosted site, and inside the page where it must work as a single file."""
    out = []
    for family, name, weight, letters in _FACES:
        if letters and not linked:
            continue
        src = f"/fonts/{name}.woff2" if linked else \
            "data:font/woff2;base64," + base64.b64encode((FONTS / f"{name}.woff2").read_bytes()).decode()
        out.append(f'@font-face{{font-family:"{family}";font-weight:{weight};font-display:swap;'
                   f'src:url({src}) format("woff2"){";unicode-range:" + letters if letters else ""}}}')
    return "\n".join(out)


def page(boot, linked=False):
    html = (Path(__file__).parent / "ui.html").read_text(encoding="utf-8").replace("/*FONTS*/", font_css(linked))
    return html.replace("/*BOOT*/null", json.dumps(boot, ensure_ascii=False).replace("<", "\\u003c"))


def snapshot(st, p):
    """A read-only copy of the dashboard in one file."""
    return page({"snapshot": view(st, p)})
