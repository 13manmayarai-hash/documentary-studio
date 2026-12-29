# DOCUMENTARY STUDIO — DATA SCHEMAS

As built: the program keeps these fields and adds a few, such as `nature` on connections, `disproof_attempt` on hypotheses and one evidence record per quotation. `python3 -m studio fields KIND` shows the exact fields it accepts.

## 1. SOURCE REGISTER

```json
```json
```json
```json
{
        "source_id": "SRC-001",
        "title": "",
        "author": "",
        "institution": "",
        "url": "",
        "publication_date": null,
        "document_date": null,
        "source_type": "PRIMARY",
        "access_status": "ACCESSIBLE",
        "reliability_notes": "",
        "relevant_sections": [],
        "limitations": []
}
```
```
```
```

## 2. EVIDENCE RECORD

```json
```json
```json
```json
{
        "claim_id": "CLM-001",
        "claim": "",
        "classification": "FACT",
        "source_ids": ["SRC-001"],
        "evidence_excerpt": "",
        "page_or_timestamp": "",
        "verification_status": "VERIFIED",
        "contradictions": [],
        "limitations": [],
        "notes": ""
}
```
```
```
```

## 3. CONNECTION RECORD

```json
```json
```json
```json
{
        "connection_id": "CON-001",
        "entity_a": "",
        "entity_b": "",
        "relationship": "",
        "mechanism": "",
        "evidence_ids": ["CLM-001"],
        "relationship_type": "INDIRECT",
        "alternative_explanations": [],
        "confidence": "MODERATE",
        "status": "UNDER_REVIEW"
}
```
```
```
```

## 4. TIMELINE RECORD

```json
```json
```json
```json
{
        "event_id": "EVT-001",
        "date": "",
        "date_precision": "EXACT",
        "location": "",
        "event": "",
        "people": [],
        "organizations": [],
        "evidence_ids": [],
        "certainty": "VERIFIED",
        "notes": ""
}
```
```
```
```

## 5. HYPOTHESIS RECORD

```json
```json
```json
```json
{
        "hypothesis_id": "HYP-001",
        "hypothesis": "",
        "supporting_evidence": [],
        "contradictory_evidence": [],
        "alternative_explanations": [],
        "missing_evidence": [],
        "status": "UNDER_TEST"
}
```
```
```
```

## 6. STORY LOOP RECORD

```json
```json
```json
```json
{
        "loop_id": "LOOP-001",
        "opening_question": "",
        "stakes": "",
        "expected_explanation": "",
        "evidence_ids": [],
        "revelation": "",
        "rehook": "",
        "resolution": "",
        "status": "OPEN"
}
```
```
```
```

## 7. SCRIPT CLAIM RECORD

```json
```json
```json
```json
{
        "sentence_id": "SENT-001",
        "script_section": "",
        "script_text": "",
        "claim_ids": [],
        "verification_status": "PENDING",
        "correction_notes": ""
}
```
```
```
```

## 8. MEDIA ASSET RECORD

```json
```json
```json
```json
{
        "asset_id": "VIS-001",
        "script_section": "",
        "description": "",
        "creator": "UNKNOWN",
        "rights_owner": "UNKNOWN",
        "original_source_url": "",
        "asset_url": "",
        "license": "UNKNOWN",
        "license_version": "",
        "commercial_use": "NOT_VERIFIED",
        "attribution_required": "UNKNOWN",
        "modifications": "",
        "usage_restrictions": [],
        "verification_status": "HOLD"
}
```
```
```
```

## 9. RESEARCH CHANGE RECORD

```json
```json
```json
```json
{
        "change_id": "CHG-001",
        "date": "",
        "agent": "",
        "record_id": "",
        "previous_value": "",
        "new_value": "",
        "reason": "",
        "approval_status": ""
}
```
```
```
```
