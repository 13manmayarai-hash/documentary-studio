"""Research Coverage Monitor and gate checks. It reports what is missing, never a source count as success."""
from . import lint

ROUTES = ("DIRECT", "DOCUMENT", "RELATIONSHIP", "CONTEXT", "CONTRADICTION", "LOCAL", "REFERENCE_CHAIN")


def coverage(st, p):
    ids = lambda rows: [r["id"] for r in rows]
    qs, src = st.list(p, "question"), st.list(p, "source")
    claims, con = st.list(p, "claim"), st.list(p, "connection")
    ev, assets = st.list(p, "evidence"), [a for a in st.list(p, "asset") if a["in_use"]]
    facts = [c for c in claims if c["classification"] in ("FACT", "REPORTED_CLAIM")]
    origins = {c["id"]: len(st.origins(p, c["id"])) for c in facts}
    types = {s["id"]: s["source_type"] for s in src}
    routes = {r["route"] for r in st.list(p, "search")}
    has_ev = {e["claim_id"] for e in ev}
    return {
        "questions": {s: ids(q for q in qs if q["status"] == s) for s in
                      ("UNINVESTIGATED", "INVESTIGATING", "PARTIALLY_ANSWERED", "ANSWERED", "UNANSWERABLE")},
        "primary_sources_accessed": ids(s for s in src if s["source_type"] == "PRIMARY"
                                        and s["access_status"] == "ACCESSIBLE"),
        "sources_not_inspected": ids(s for s in src if s["access_status"] != "ACCESSIBLE"),
        "broken_links": ids(s for s in src if s["link_status"] == "BROKEN"),
        "duplicate_sources": ids(s for s in src if s["duplicate_of"]),
        "claims_by_class": {k: sum(c["classification"] == k for c in claims) for k in
                            ("FACT", "REPORTED_CLAIM", "DISPUTED", "INFERENCE", "HYPOTHESIS", "UNKNOWN")},
        "independently_corroborated": [c for c, n in origins.items() if n >= 2],
        "single_origin": [c for c, n in origins.items() if n == 1],
        "facts_on_tertiary_only": [c["id"] for c in claims if c["classification"] == "FACT" and all(
            types.get(e["source_id"]) == "TERTIARY" for e in st.support(p, c["id"]))],
        "claims_without_evidence": ids(c for c in claims if c["id"] not in has_ev
                                       and c["classification"] not in ("INFERENCE", "HYPOTHESIS", "UNKNOWN")),
        "quotes_not_found": ids(e for e in ev if e["match_status"] == "NOT_FOUND"),
        "quotes_unchecked": ids(e for e in ev if e["match_status"] == "NO_TEXT"),
        "open_contradictions": ids(c for c in st.list(p, "contradiction") if c["status"] == "OPEN"),
        "connections_under_review": ids(c for c in con if c["status"] == "UNDER_REVIEW"),
        "hypotheses_under_test": ids(h for h in st.list(p, "hypothesis") if h["status"] == "UNDER_TEST"),
        "unused_search_routes": [r for r in ROUTES if r not in routes],
        "timeline_issues": lint.lint_timeline(st, p),
        "assets_unresolved": ids(a for a in assets if a["verification_status"] in ("HOLD", "REJECTED")),
        "broken_records": st.broken(p),
        "pending_changes": ids(st.changes(p, "PENDING")),
    }


def blockers(st, p, gate):
    """hard: must be fixed. soft: the user may accept in writing."""
    hard, soft, c = [], [], coverage(st, p)
    lst = ", ".join

    def h(bad, msg):
        if bad:
            hard.append(msg)

    def s(bad, msg):
        if bad:
            soft.append(msg)

    docs = lambda *keys: [k for k in keys if not st.doc(p, k)]
    if gate in ("RESEARCH", "FACT_CHECK", "DELIVERY"):
        for b in c["broken_records"]:
            hard.append(b["message"])
    if gate == "RESEARCH":
        qs = st.list(p, "question")
        central = [q for q in qs if q["priority"] == "CENTRAL"]
        h(not central, "No CENTRAL question is recorded")
        for q in central:
            h(q["status"] in ("UNINVESTIGATED", "INVESTIGATING"), f"Central question {q['id']} is {q['status']}")
            s(q["status"] in ("PARTIALLY_ANSWERED", "UNANSWERABLE"), f"Central question {q['id']} is {q['status']}")
        h(not st.list(p, "claim"), "The evidence database is empty")
        h(not st.list(p, "event"), "The timeline is empty")
        m = docs("research_strategy", "research_brief", "alternative_explanations")
        h(m, f"Missing documents: {lst(m)}")
        h(c["open_contradictions"], f"Contradictions still open: {lst(c['open_contradictions'])}")
        bad = [t for t in c["timeline_issues"] if t["code"] == "CHRONOLOGY"]
        h(bad, "Chronology conflicts: " + "; ".join(t["message"] for t in bad))
        h(not st.list(p, "angle"), "No narrative angle has been recommended")
        todo = [q["id"] for q in qs if q["priority"] != "CENTRAL" and q["status"] in
                ("UNINVESTIGATED", "INVESTIGATING", "PARTIALLY_ANSWERED", "UNANSWERABLE")]
        s(todo, f"Questions not fully answered: {lst(todo)}")
        s(not c["primary_sources_accessed"], "No primary source was inspected")
        s(c["sources_not_inspected"], f"Sources registered but not inspected: {lst(c['sources_not_inspected'])}")
        s(c["single_origin"], f"Claims resting on one origin: {lst(c['single_origin'])}")
        s(c["facts_on_tertiary_only"], "Facts resting only on an encyclopedia or similar summary: "
          + lst(c["facts_on_tertiary_only"]))
        s(c["claims_without_evidence"], f"Claims without evidence: {lst(c['claims_without_evidence'])}")
        s(c["quotes_not_found"], f"Excerpts not found in their source: {lst(c['quotes_not_found'])}")
        s(c["unused_search_routes"], f"Search routes never used: {lst(c['unused_search_routes'])}")
        s(not st.list(p, "connection"), "The connection map is empty")
        s(c["connections_under_review"], f"Connections still under review: {lst(c['connections_under_review'])}")
        s(c["hypotheses_under_test"], f"Hypotheses still under test: {lst(c['hypotheses_under_test'])}")
    elif gate == "ANGLE":
        h(not st.list(p, "angle"), "No narrative angle has been recommended")
    elif gate in ("SELF_AUDIT", "FACT_CHECK"):
        if not st.script(p):
            return {"hard": ["There is no script yet"], "soft": []}
        if gate == "SELF_AUDIT":
            h(docs("story_outline"), "Missing document: story_outline")
            h(not st.list(p, "loop"), "The loop register is empty")
        for i in st.lint(p):
            h(i["level"] == "HARD", (i["sentence_id"] + ": " if i["sentence_id"] else "") + i["message"])
        if gate == "FACT_CHECK":
            a = st.audit_summary(p)
            h(a["PENDING"], f"{a['PENDING']} sentences have not been audited")
            h(a["UNSUPPORTED"], f"{a['UNSUPPORTED']} sentences are unsupported")
            h(a["INCORRECT"], f"{a['INCORRECT']} sentences are incorrect")
            h(a["DISPUTED"], f"{a['DISPUTED']} sentences state disputed points without saying so")
            h(c["pending_changes"], f"Changes waiting for the user: {lst(c['pending_changes'])}")
    elif gate == "RIGHTS":
        h(c["assets_unresolved"], f"Rights unresolved: {lst(c['assets_unresolved'])}. Clear them, set in_use to "
          "false, or ask the user to accept the risk")
    elif gate == "DELIVERY":
        fc = next(g for g in st.gates(p) if g["gate"] == "FACT_CHECK")
        n = st.audit_summary(p)["NEEDS_QUALIFICATION"]
        s(fc["status"] == "APPROVED_WITH_QUALIFICATIONS", f"The fact-check passed with qualifications "
          f"({n} sentences need one)")
        risk = [a["id"] for a in st.list(p, "asset") if a["in_use"] and a["verification_status"] == "USER_ACCEPTED_RISK"]
        s(risk, f"Assets used on an accepted rights risk: {lst(risk)}")
        s(not st.list(p, "asset"), "The asset register is empty, so no footage, image or music rights are documented")
    return {"hard": hard, "soft": soft}


def scores(st, p):
    """Two separate results. Integrity is counted from the audit; storytelling is the writer's own judgement."""
    a = st.audit_summary(p)
    factual = sum(a.values()) - a["NOT_FACTUAL"]
    sa = next(g for g in st.gates(p) if g["gate"] == "SELF_AUDIT")
    sc = (sa["details"] or {}).get("scores") or {}
    return {
        "integrity": {"factual_sentences": factual, "supported": a["SUPPORTED"],
                      "needs_qualification": a["NEEDS_QUALIFICATION"],
                      "failed": a["UNSUPPORTED"] + a["INCORRECT"] + a["DISPUTED"], "not_audited": a["PENDING"]},
        "storytelling": {"scored_by": "story_architect (self-assessment)" if sc else None,
                         "scores": {k: v["score"] for k, v in sc.items()}},
    }
