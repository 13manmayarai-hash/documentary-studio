"""Record definitions: one place that says what each record holds and who may write it."""

ROLES = ("orchestrator", "research_director", "story_architect", "fact_checker", "user")
RD, SA, FC, OR, US = "research_director", "story_architect", "fact_checker", "orchestrator", "user"

CLASSIFICATIONS = ("FACT", "REPORTED_CLAIM", "DISPUTED", "INFERENCE", "HYPOTHESIS", "UNKNOWN")
# Higher is stronger. Moving up is a promotion and always needs a reason.
CLASS_RANK = {"UNKNOWN": 0, "HYPOTHESIS": 1, "DISPUTED": 2, "INFERENCE": 3, "REPORTED_CLAIM": 3, "FACT": 5}

OPEN_LICENSES = ("PUBLIC_DOMAIN", "CC0", "CC_BY", "CC_BY_SA", "CC_BY_ND")
LICENSES = OPEN_LICENSES + ("CC_BY_NC", "CC_BY_NC_SA", "CC_BY_NC_ND", "LICENSED_STOCK", "DIRECT_PERMISSION",
                            "OWN_WORK", "FAIR_USE_ASSESSMENT", "UNKNOWN")


class Field:
    def __init__(self, type="text", required=False, enum=None, ref=None, default=None, computed=False, only=None):
        self.type, self.required, self.enum, self.ref = type, required, enum, ref
        self.default, self.computed, self.only = default, computed, only


def T(**k): return Field("text", **k)
def L(**k): return Field("list", **k)          # list of strings, or of record IDs when ref is set
def E(*v, **k): return Field("enum", enum=v, **k)


class Kind:
    def __init__(self, prefix, table, fields, add, update=None, research=False):
        self.prefix, self.table, self.fields = prefix, table, fields
        self.add, self.update, self.research = set(add) | {US}, set(update or add) | {US}, research


KINDS = {
    "question": Kind("QST", "questions", {
        "question": T(required=True),
        "priority": E("CENTRAL", "MAJOR", "MINOR", default="MAJOR"),
        "status": E("UNINVESTIGATED", "INVESTIGATING", "PARTIALLY_ANSWERED", "ANSWERED", "UNANSWERABLE",
                    default="UNINVESTIGATED"),
        "claim_ids": L(ref="claim"),
        "answer_summary": T(), "notes": T(),
    }, (RD, OR), research=True),

    "search": Kind("SCH", "searches", {
        "query": T(required=True),
        "route": E("DIRECT", "DOCUMENT", "RELATIONSHIP", "CONTEXT", "CONTRADICTION", "LOCAL", "REFERENCE_CHAIN",
                   required=True),
        "engine": T(), "question_ids": L(ref="question"),
        "result_summary": T(required=True), "source_ids": L(ref="source"),
    }, (RD, FC)),

    "source": Kind("SRC", "sources", {
        "title": T(required=True), "author": T(), "institution": T(), "url": T(),
        "publication_date": T(), "document_date": T(), "language": T(),
        "source_type": E("PRIMARY", "SECONDARY", "SPECIALIST", "TERTIARY", required=True),
        "document_kind": T(),
        "origin_source_id": Field("text", ref="source"),   # set when this source repeats another one
        "origin_note": T(),                                # or repeats an outside origin, e.g. "Reuters wire"
        "reliability_notes": T(), "bias_notes": T(), "relevant_sections": L(), "limitations": L(),
        "access_status": E("NOT_RETRIEVED", "ACCESSIBLE", "PARTIAL", "INACCESSIBLE",
                           default="NOT_RETRIEVED", computed=True),
        "link_status": E("UNCHECKED", "OK", "BROKEN", default="UNCHECKED", computed=True),
        "canonical_url": T(computed=True), "duplicate_of": T(computed=True),
    }, (RD, FC), research=True),

    "claim": Kind("CLM", "claims", {
        "claim": T(required=True),
        "classification": E(*CLASSIFICATIONS, required=True),
        "verification_status": E("UNVERIFIED", "PARTIAL", "VERIFIED", "REFUTED", default="UNVERIFIED"),
        "basis_claim_ids": L(ref="claim"), "reasoning": T(),
        "limitations": L(), "notes": T(),
    }, (RD,), (RD, FC), research=True),

    "evidence": Kind("EVD", "evidence", {
        "claim_id": Field("text", ref="claim", required=True),
        "source_id": Field("text", ref="source", required=True),
        "stance": E("SUPPORTS", "CONTRADICTS", default="SUPPORTS"),
        "excerpt": T(required=True), "page_or_timestamp": T(), "notes": T(),
        "match_status": E("MATCHED", "NOT_FOUND", "NO_TEXT", "HUMAN_ATTESTED", default="NO_TEXT", computed=True),
        "retrieval_id": Field("int", computed=True),
    }, (RD, FC), research=True),

    "contradiction": Kind("CTR", "contradictions", {
        "summary": T(required=True), "claim_ids": L(ref="claim", required=True),
        "status": E("OPEN", "RESOLVED", "UNRESOLVABLE", default="OPEN"),
        "resolution": T(),
    }, (RD, FC), research=True),

    "connection": Kind("CON", "connections", {
        "entity_a": T(required=True), "entity_b": T(required=True), "relationship": T(required=True),
        "nature": E("DOCUMENTED_LINK", "CORRELATION", "CAUSAL", "CONTEXT", required=True),
        "mechanism": T(), "evidence_ids": L(ref="claim", required=True),
        "relationship_type": E("DIRECT", "INDIRECT", default="INDIRECT"),
        "alternative_explanations": L(),
        "confidence": E("LOW", "MODERATE", "HIGH", default="LOW"),
        "status": E("UNDER_REVIEW", "SUPPORTED", "REJECTED", default="UNDER_REVIEW"),
        "limitations": L(),
    }, (RD,), research=True),

    "event": Kind("EVT", "events", {
        "date": T(), "end_date": T(),
        "date_precision": E("EXACT", "MONTH", "YEAR", "APPROXIMATE", "RANGE", "UNKNOWN", required=True),
        "location": T(), "event": T(required=True), "people": L(), "organizations": L(),
        "evidence_ids": L(ref="claim"), "after_event_ids": L(ref="event"),
        "certainty": E("VERIFIED", "REPORTED", "DISPUTED", "UNCERTAIN", default="UNCERTAIN"), "notes": T(),
    }, (RD,), research=True),

    "hypothesis": Kind("HYP", "hypotheses", {
        "hypothesis": T(required=True),
        "supporting_evidence": L(ref="claim"), "contradictory_evidence": L(ref="claim"),
        "alternative_explanations": L(), "missing_evidence": L(), "disproof_attempt": T(),
        "status": E("UNDER_TEST", "SUPPORTED", "WEAKENED", "REJECTED", "UNTESTABLE", default="UNDER_TEST"),
    }, (RD,), research=True),

    "angle": Kind("ANG", "angles", {
        "title": T(required=True), "premise": T(required=True), "driving_question": T(required=True),
        "audience_assumption": T(), "evidence_reveals": T(), "stakes": T(),
        "evidence_ids": L(ref="claim", required=True), "risks": L(),
        "recommended": Field("bool", default=False),
    }, (RD, SA)),

    "loop": Kind("LOOP", "loops", {
        "opening_question": T(required=True), "stakes": T(required=True),
        "expected_explanation": T(), "evidence_ids": L(ref="claim"),
        "revelation": T(), "rehook": T(), "resolution": T(),
        "status": E("OPEN", "CLOSED", "LEFT_UNRESOLVED", default="OPEN"),
    }, (SA,)),

    "asset": Kind("VIS", "assets", {
        "script_section": T(), "description": T(required=True),
        "media_type": E("FOOTAGE", "IMAGE", "MUSIC", "SOUND", "GRAPHIC", "MAP", "DOCUMENT", required=True),
        "nature": E("ARCHIVAL", "ILLUSTRATIVE", "RECONSTRUCTION", "AI_GENERATED", "STOCK", "ORIGINAL", required=True),
        "on_screen_label": T(),
        "creator": T(default="UNKNOWN"), "rights_owner": T(default="UNKNOWN"),
        "original_source_url": T(), "asset_url": T(), "asset_date": T(),
        "license": E(*LICENSES, default="UNKNOWN"), "license_version": T(), "license_evidence_url": T(),
        "commercial_use": E("YES", "NO", "NOT_VERIFIED", default="NOT_VERIFIED"),
        "attribution_required": E("YES", "NO", "UNKNOWN", default="UNKNOWN"), "attribution_text": T(),
        "modifications": T(), "usage_restrictions": L(), "rights_notes": T(),
        "in_use": Field("bool", default=True),
        "verification_status": E("HOLD", "CLEARED", "REJECTED", "USER_ACCEPTED_RISK", default="HOLD",
                                 only=(FC, US)),
    }, (RD, SA, FC)),
}

# Prose documents: key -> (export path, roles that may write it)
DOCS = {
    "creative_brief": ("00_PROJECT_BRIEF/creative_brief.md", (OR,)),
    "research_strategy": ("01_RESEARCH/research_strategy.md", (RD,)),
    "research_brief": ("01_RESEARCH/research_brief.md", (RD,)),
    "contextual_research": ("04_CONNECTIONS/contextual_research.md", (RD,)),
    "alternative_explanations": ("04_CONNECTIONS/alternative_explanations.md", (RD,)),
    "timeline_notes": ("05_TIMELINE/timeline_notes.md", (RD,)),
    "story_outline": ("06_STORY/story_outline.md", (SA,)),
    "narrative_arcs": ("06_STORY/narrative_arcs.md", (SA,)),
    "fact_check_summary": ("08_FACT_CHECK/fact_checker_summary.md", (FC,)),
}

# In order. The project's stage is the first gate that has not passed.
GATES = {"RESEARCH": US, "ANGLE": US, "SELF_AUDIT": SA, "FACT_CHECK": FC, "RIGHTS": FC, "DELIVERY": US}
PASSED = ("APPROVED", "APPROVED_WITH_QUALIFICATIONS")
DECISIONS = PASSED + ("REJECTED",)

VERDICTS = ("SUPPORTED", "NEEDS_QUALIFICATION", "UNSUPPORTED", "INCORRECT", "DISPUTED", "NOT_FACTUAL")
SELF_AUDIT_SCORES = ("factual_fidelity", "hook", "stakes", "curiosity_loops", "head_fakes", "rehooks",
                     "narrative_arcs", "clarity", "pacing", "originality", "conclusion")
