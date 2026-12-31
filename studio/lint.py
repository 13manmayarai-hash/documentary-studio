"""Script parsing and the checks a machine can do reliably. Judgement stays with the fact-checker."""
import re

from . import textmatch

# Cues a line may carry: "> shot: slow aerial push-in"
CUES = ("visual", "shot", "camera", "text", "graphic", "map", "archival", "asset", "transition", "duration", "opens",
        "closes")
_TAG = re.compile(r"\s*\[((?:CLM-\d+)(?:\s*,\s*CLM-\d+)*)\]\s*$")
_HEDGE = re.compile(r"\b(may|might|could|perhaps|possibl[ey]|probabl[ey]|likely|unlikely|appears?|appeared|seems?|"
                    r"seemed|suggests?|suggested|indicates?|reported|reportedly|reports?|according to|allege[ds]?|"
                    r"allegedly|claim(?:s|ed)?|said|says|testified|wrote|recalled|believed?|disputed?|contested|"
                    r"unclear|unknown|uncertain|unproven|no record|never established|don't know|do not know|"
                    r"cannot (?:say|know|prove)|one (?:theory|explanation|account)|"
                    r"(?:some|several|other) (?:accounts|historians|witnesses|researchers))\b", re.I)
_CLICHES = ("little did they know", "little did he know", "little did she know", "in a world where", "buckle up",
            "but here's the thing", "what happened next will", "you won't believe", "changed everything",
            "changed the world forever", "let that sink in", "tapestry", "delve into", "shocked the world",
            "the rest is history")
ASSET = re.compile(r"VIS-\d+")
BREATH = 30         # more words than this in one sentence are hard to say in one go
QUIET = 60          # seconds of film that may pass with no question open
_NUM = re.compile(r"\d[\d,]*(?:\.\d+)?")
_QUOTE = re.compile(r"[\"\u201c]([^\"\u201c\u201d]{12,})[\"\u201d]")


def date_key(d, end=False):
    neg, parts = d.startswith("-"), [int(x) for x in d.lstrip("-").split("-")]
    pad = [parts[0], 12, 31] if end else [parts[0], 1, 1]
    pad[:len(parts)] = parts
    return (-pad[0] if neg else pad[0], pad[1], pad[2])


def parse_script(body):
    """One sentence per line under '## Section'. '[CLM-001]' at the end cites claims; '> key: value' is a cue."""
    section, sents, cues, loops, order, bad = "Opening", [], [], [], [], []
    for raw in body.splitlines():
        line = raw.strip()
        if not line or line.startswith("<!--") or re.match(r"# ", line):
            continue
        if line.startswith("## "):
            section = line[3:].strip()
            if section not in order:
                order.append(section)
            continue
        if section not in order:
            order.append(section)
        m = re.match(r">\s*([a-z]+)\s*:\s*(.+)", line, re.I)
        if m and m.group(1).lower() in CUES:
            k, v = m.group(1).lower(), m.group(2).strip()
            if k in ("opens", "closes"):
                loops += [{"loop_id": x, "action": k, "section": section, "at": len(sents)}
                          for x in re.findall(r"LOOP-\d+", v)]
            else:
                cues.append({"section": section, "after": len(sents), "cue": k, "value": v})
            continue
        if line.startswith(">"):
            bad.append(line[:80])
            continue
        t = _TAG.search(line)
        text = _TAG.sub("", line).strip()
        if text:
            sents.append({"section": section, "text": text,
                          "claim_ids": re.findall(r"CLM-\d+", t.group(1)) if t else []})
    return {"sections": order, "sentences": sents, "cues": cues, "loops": loops, "bad": bad}


def cut(parsed, wpm):
    """The script in running order with times: sections made of beats, where a beat is what is on screen and what is
    said over it. Times come from the word count at the narrator's pace, so they are estimates."""
    at, starts = 0.0, []
    for s in parsed["sentences"]:
        starts.append(at)
        at += len(s["text"].split()) * 60 / wpm
    starts.append(at)
    out, n = [], 0
    for sec in parsed["sections"]:
        beats, last = [], None
        items = [(c["after"], 0, c) for c in parsed["cues"] if c["section"] == sec] + [
            (i, 1, i) for i, s in enumerate(parsed["sentences"]) if s["section"] == sec]
        for _, kind, x in sorted(items, key=lambda i: i[:2]):
            if not beats or (kind == 0 and last == 1):
                beats.append({"start": None, "cues": [], "sentences": []})
            b, last = beats[-1], kind
            if kind:
                b["sentences"].append(x)
                b["start"] = starts[x] if b["start"] is None else b["start"]
                n = x + 1
            else:
                b["cues"].append({"cue": x["cue"], "value": x["value"]})
        said = [i for b in beats for i in b["sentences"]]
        out.append({"title": sec, "start": starts[said[0]] if said else starts[n],
                    "end": starts[said[-1] + 1] if said else starts[n], "beats": beats})
    loops = {}
    for l in parsed["loops"]:
        x = loops.setdefault(l["loop_id"], {"id": l["loop_id"], "opens": None, "closes": None})
        if x[l["action"]] is None:
            x[l["action"]] = starts[l["at"]]
    return {"seconds": at, "sections": out, "loops": list(loops.values())}


def quiet_stretches(c):
    """(from, to) in seconds wherever the film runs on with no question open."""
    out, at = [], 0.0
    spans = sorted((l["opens"], l["closes"]) for l in c["loops"]
                   if l["opens"] is not None and l["closes"] is not None and l["closes"] > l["opens"])
    for a, b in [*spans, (c["seconds"], c["seconds"])]:
        if a - at > QUIET:
            out.append((at, a))
        at = max(at, b)
    return out


def clock(seconds):
    return f"{int(seconds // 60)}:{int(seconds % 60):02d}"


def _numbers(s):
    return {n.replace(",", "").rstrip(".") for n in _NUM.findall(s)}


def lint_script(st, p):
    """Return issues: {level: HARD|WARN, code, message, sentence_id?}. HARD blocks approval."""
    s = st.script(p)
    if not s:
        return []
    out, parsed = [], parse_script(s["body"])

    def flag(level, code, msg, sid=None):
        out.append({"level": level, "code": code, "message": msg, "sentence_id": sid})

    claims = {c["id"]: c for c in st.list(p, "claim", True)}
    ev = {}
    for e in st.list(p, "evidence"):
        ev.setdefault(e["claim_id"], []).append(e)
    texts = [textmatch.squash(r["text"]) for r in
             st.q("SELECT text FROM retrievals WHERE project=? AND ok=1", p) if r["text"]]
    attested = [textmatch.squash(e["excerpt"]) for x in ev.values() for e in x
                if e["match_status"] == "HUMAN_ATTESTED"]
    seen = {}
    for x in st.sentences(p):
        sid, text, cs = x["id"], x["text"], [claims[c] for c in x["claim_ids"]]
        for q in _QUOTE.findall(text):
            if not any(textmatch.squash(q).rstrip(".,!?") in t for t in texts + attested):
                flag("HARD", "QUOTE_NOT_IN_SOURCE", f"Quoted words are not in any retrieved source: \"{q}\"", sid)
        if not cs:
            inner = re.sub(r"^\W*\w+", "", text)
            if re.search(r"\d", text) or _QUOTE.search(text) or re.search(r"\b(?!I\b|I'|God\b)[A-Z][a-z]+", inner):
                flag("WARN", "LOOKS_FACTUAL", "Has a name, number or quote but cites no claim", sid)
        else:
            for c in cs:
                if c["withdrawn"]:
                    flag("HARD", "WITHDRAWN_CLAIM", f"Cites {c['id']}, which was withdrawn", sid)
                if not c["approved"]:
                    flag("HARD", "UNAPPROVED_CLAIM", f"Cites {c['id']}, added after research approval and not yet "
                         "accepted by the user", sid)
                if c["verification_status"] == "REFUTED":
                    flag("HARD", "REFUTED_CLAIM", f"Cites {c['id']}, which was refuted", sid)
            weak = [c["id"] for c in cs if c["classification"] != "FACT"]
            if weak and not _HEDGE.search(text):
                flag("WARN", "NEEDS_HEDGE", f"{', '.join(weak)} is not an established fact, but the sentence states "
                     "it as one", sid)
            known = set()
            for c in cs:
                for t in [c["claim"], c["reasoning"] or "", *(e["excerpt"] for e in ev.get(c["id"], []))]:
                    known |= _numbers(t)
            for n in sorted(_numbers(text) - known):
                flag("WARN", "NUMBER_NOT_IN_EVIDENCE", f"{n} does not appear in the cited claims or excerpts", sid)
        low = text.casefold()
        for c in _CLICHES:
            if c in low:
                flag("WARN", "CLICHE", f"Stock phrase: \"{c}\"", sid)
        if len(text.split()) > BREATH:
            flag("WARN", "LONG_SENTENCE", f"{len(text.split())} words. Hard to say in one breath, so split it", sid)
        if low in seen:
            flag("WARN", "REPEATED", f"Same sentence as {seen[low]}", sid)
        seen.setdefault(low, sid)

    loops = {l["id"]: l for l in st.list(p, "loop")}
    opened, closed = {}, {}
    for l in parsed["loops"]:
        (opened if l["action"] == "opens" else closed).setdefault(l["loop_id"], l["at"])
    for id, l in loops.items():
        if id not in opened:
            flag("HARD", "LOOP_NOT_IN_SCRIPT", f"{id} is registered but no '> opens: {id}' marks it in the script")
        elif id not in closed:
            flag("HARD", "LOOP_NEVER_CLOSED", f"{id} opens but nothing marks where it is answered or left open")
        elif closed[id] <= opened[id]:
            flag("HARD", "LOOP_ORDER", f"{id} closes before it opens")
        if l["status"] == "OPEN":
            flag("HARD", "LOOP_UNRESOLVED", f"{id} is still OPEN in the loop register")
    assets = {a["id"] for a in st.list(p, "asset")}
    for c in parsed["cues"]:
        for a in re.findall(r"VIS-\d+", c["value"]):
            if a not in assets:
                flag("HARD", "UNKNOWN_ASSET", f"{c['section']} refers to {a}, which is not in the asset register")
    for sec in parsed["sections"]:
        if not any(c["section"] == sec and c["cue"] in ("visual", "graphic", "map", "archival", "asset")
                   for c in parsed["cues"]):
            flag("WARN", "NO_VISUAL", f"Section '{sec}' has no visual direction")
    pr = st.project(p)
    c = cut(parsed, float(pr["words_per_minute"]))
    if loops and set(loops) <= set(opened) & set(closed):
        for a, b in quiet_stretches(c):
            flag("WARN", "NO_OPEN_QUESTION", f"From {clock(a)} to {clock(b)} no question is open. Let the next one open "
                 "before the last one closes")
    target = float(pr["duration_minutes"]) * 60
    if abs(c["seconds"] - target) > target * .15:
        flag("WARN", "OFF_LENGTH", f"Runs about {clock(c['seconds'])}, and the brief asks for {clock(target)}")
    return out


def lint_timeline(st, p):
    """Chronology problems in the event register."""
    out, events = [], {e["id"]: e for e in st.list(p, "event")}
    src = {s["id"]: s for s in st.list(p, "source", True)}
    ev = {}
    for e in st.list(p, "evidence"):
        if e["stance"] == "SUPPORTS":
            ev.setdefault(e["claim_id"], []).append(e)
    for e in events.values():
        for a in e["after_event_ids"]:
            b = events.get(a)
            if b and b["date"] and e["date"] and date_key(e["end_date"] or e["date"], True) < date_key(b["date"]):
                out.append({"code": "CHRONOLOGY", "event_id": e["id"],
                            "message": f"{e['id']} ({e['date']}) is recorded as after {a} ({b['date']})"})
        if not e["evidence_ids"]:
            out.append({"code": "EVENT_WITHOUT_EVIDENCE", "event_id": e["id"],
                        "message": f"{e['id']} cites no claims"})
        if e["date"]:
            dates = [src[x["source_id"]]["document_date"] or src[x["source_id"]]["publication_date"]
                     for c in e["evidence_ids"] for x in ev.get(c, [])]
            dates = [d for d in dates if d and re.fullmatch(r"-?\d{4}(-\d\d){0,2}", d)]
            if dates and all(date_key(d, True) < date_key(e["date"]) for d in dates):
                out.append({"code": "SOURCE_PREDATES_EVENT", "event_id": e["id"],
                            "message": f"Every source for {e['id']} is older than the event itself"})
    return out
