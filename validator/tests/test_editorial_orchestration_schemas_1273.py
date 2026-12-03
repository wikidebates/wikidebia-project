from __future__ import annotations

import json
from pathlib import Path

from jsonschema import Draft202012Validator

ROOT = Path(__file__).resolve().parents[1]
SCHEMAS = ROOT / "src" / "wikidebia_validator" / "schemas"


def schema(name: str):
    value = json.loads((SCHEMAS / name).read_text(encoding="utf-8"))
    Draft202012Validator.check_schema(value)
    return Draft202012Validator(value)


def test_review_package_schema_accepts_minimal_signed_manifest_shape():
    validator = schema("chatgpt_review_package.schema.json")
    value = {
        "schema": "wikidebia-chatgpt-review-package-1.0", "schema_version": "1.0",
        "package_id": "123e4567-e89b-12d3-a456-426614174000", "review_type": "graph_review",
        "debate_id": "revenu_de_base", "work_id": None,
        "normative_revision": "1.2.73", "validator_version": "0.4.76", "kit_version": "2.16.0",
        "prepared_at": "2026-08-11T14:00:00+02:00", "source_anchor_sha256": "a" * 64,
        "editable_files": [{"package_path": "editable/reviews/graph_build_review.json", "target_path": "reviews/graph_build_review.json", "sha256_at_prepare": "b" * 64}],
        "context_files": [{"package_path": "context/manifest.json", "target_path": "manifest.json", "sha256": "c" * 64}],
        "counts": {"placements": 191}, "instructions_sha256": "d" * 64, "manifest_sha256": "e" * 64,
    }
    assert list(validator.iter_errors(value)) == []


def test_review_package_schema_rejects_unsafe_target_path():
    validator = schema("chatgpt_review_package.schema.json")
    value = {
        "schema": "wikidebia-chatgpt-review-package-1.0", "schema_version": "1.0",
        "package_id": "123e4567-e89b-12d3-a456-426614174000", "review_type": "graph_review",
        "debate_id": "revenu_de_base", "work_id": None,
        "normative_revision": "1.2.73", "validator_version": "0.4.76", "kit_version": "2.16.0",
        "prepared_at": "2026-08-11", "source_anchor_sha256": None,
        "editable_files": [{"package_path": "editable/x", "target_path": "../private/secret", "sha256_at_prepare": "b" * 64}],
        "context_files": [], "counts": {}, "instructions_sha256": "d" * 64, "manifest_sha256": "e" * 64,
    }
    assert list(validator.iter_errors(value))


def test_workflow_state_and_semantic_response_schemas():
    workflow = schema("editorial_orchestration_state.schema.json")
    state = {
        "schema": "wikidebia-editorial-orchestration-1.0", "schema_version": "1.0",
        "normative_revision": "1.2.73", "validator_version": "0.4.76", "kit_version": "2.16.0",
        "debate_id": "revenu_de_base", "debate_title": "Un revenu de base doit-il être instauré ?",
        "phase": "graph_review", "status": "awaiting_review", "work_id": None,
        "pending_review": {"review_type": "graph_review"}, "created_at": "2026-08-11", "updated_at": "2026-08-11",
    }
    assert list(workflow.iter_errors(state)) == []

    semantic = schema("semantic_review_response.schema.json")
    response = {
        "schema": "wikidebia-semantic-review-response-1.0", "schema_version": "1.0", "pass_number": 1,
        "method_family": "proposition_by_proposition", "method": "Comparaison proposition par proposition",
        "reviewer": "Relecteur A", "note": "Relecture indépendante", "new_certain_errors": 0, "findings": [],
    }
    assert list(semantic.iter_errors(response)) == []
    response["method_family"] = "same_method_twice"
    assert list(semantic.iter_errors(response))


def test_schema_catalog_and_capabilities_publish_orchestration_contracts():
    catalog = json.loads((SCHEMAS / "schema_catalog.json").read_text(encoding="utf-8"))
    paths = {row["path"] for row in catalog["schemas"]}
    assert {"chatgpt_review_package.schema.json", "editorial_orchestration_state.schema.json", "semantic_review_response.schema.json", "workflow_diagnostic_package.schema.json"} <= paths
    assert catalog["schema_count"] == len(catalog["schemas"])
    caps = json.loads((ROOT / "CAPABILITIES.json").read_text(encoding="utf-8"))
    assert caps["release"] == json.loads((ROOT / "VERSIONS.json").read_text(encoding="utf-8"))
    assert caps["accepts"]["chatgpt_review_package"][0]["schema"] == "wikidebia-chatgpt-review-package-1.0"


def test_independent_partial_semantic_scope_checks_current_projection_and_actual_findings():
    import copy
    import pytest
    from wikidebia_validator import editorial as e

    review = {"schema": "wikidebia-en-semantic-working-projection-1.0",
              "status": "partial_semantic_ready", "publication_authorized": False,
              "debate_id": "demo", "work_id": "EDIT-001",
              "prepared_content_reviewed_copy_sha256": "a"*64,
              "argument_population": ["A0001", "A0002"],
              "arguments": [{"id": "A0001", "translation": {
                  "french": {"metadata": {}, "content": {"summary": "Une proposition."}}}}],
              "debate": None, "final_values": {"debate": None, "arguments": [
                  {"id": "A0001", "canonical_title": "A proposition",
                   "displayed_title": "A proposition", "summary": "A proposition."}]}}
    def seal(value):
        value["semantic_content_sha256"] = e._semantic_content_sha256(value)
        value["review_sha256"] = e._canonical_object_sha256(value, "review_sha256")
        return value
    seal(review)
    hashes = e._semantic_page_hashes(review)
    assert set(hashes) == {"A0001"}
    receipt = {"schema": "wikidebia-semantic-convergence-review-1.2",
               "schema_version": "1.2", "debate_id": "demo", "work_id": "EDIT-001",
               "translation_review_sha256": review["review_sha256"],
               "semantic_content_sha256": review["semantic_content_sha256"],
               "status": "in_progress", "passes": []}
    for n, family, method in ((1, "proposition_by_proposition", "Compare each proposition"),
                               (2, "risk_marker_review", "Independently examine risks")):
        receipt["passes"].append({
            "pass_id": f"P{n:03d}", "method_family": family, "method": method,
            "reviewer": "Synthetic editor", "reviewed_at": "2026-12-01",
            "note": "The original source propositions were compared independently.",
            "translation_review_sha256": review["review_sha256"],
            "semantic_content_sha256": review["semantic_content_sha256"],
            "page_sha256": {**hashes, "A0002": "b"*64},
            "new_certain_errors": 0, "failed_page_ids": []})
    def seal_receipt(value):
        value["receipt_sha256"] = e._canonical_object_sha256(value, "receipt_sha256")
        return value
    seal_receipt(receipt)
    assert e.verify_partial_semantic_scope(receipt, review, ["A0001"]) == hashes
    # A formerly reviewed but now unavailable page is not eligible.
    for scope in (["A0002"], ["debate"], ["A0001", "A0001"], []):
        with pytest.raises(ValueError):
            e.verify_partial_semantic_scope(receipt, review, scope)
    with pytest.raises(ValueError):
        e._semantic_scope_coverage(receipt, review)
    changed = copy.deepcopy(review)
    changed["final_values"]["arguments"][0]["summary"] = "Another proposition."
    seal(changed)
    # The current reviewed projection is authoritative; stale clean audit
    # rows do not attest the changed page and do not require new passes.
    changed_hashes = e._semantic_page_hashes(changed)
    assert changed_hashes != hashes
    assert e._semantic_scope_coverage(receipt, changed, allow_partial=True) == {"A0001": []}
    assert e.verify_partial_semantic_scope(receipt, changed, ["A0001"]) == changed_hashes
    assert e.verify_partial_semantic_scope(None, review, ["A0001"]) == hashes
    failed = copy.deepcopy(receipt)
    failed["passes"][-1].update(new_certain_errors=1, failed_page_ids=["A0001"])
    seal_receipt(failed)
    with pytest.raises(ValueError):
        e.verify_partial_semantic_scope(failed, review, ["A0001"])
    forged = copy.deepcopy(receipt)
    forged["passes"][-1]["page_sha256"]["A9999"] = "c"*64
    seal_receipt(forged)
    # A malformed optional audit cannot provide any proof. The separate
    # strict audit checker still refuses it; integrated readiness does not
    # depend on it.
    with pytest.raises(ValueError):
        e._semantic_scope_coverage(forged, review, allow_partial=True)
    assert e.verify_partial_semantic_scope(forged, review, ["A0001"]) == hashes
    changed["final_values"]["arguments"][0]["summary"] = "Unsealed mutation."
    with pytest.raises(ValueError):
        e.verify_partial_semantic_scope(None, changed, ["A0001"])


def test_deferred_quote_population_checks_exact_pending_occurrences():
    import copy
    import pytest
    from wikidebia_validator.editorial import verify_deferred_quote_population

    source = {"citations": [{"id": "C1", "citation": "Premier passage."},
                            {"id": "C2", "citation": "Deuxième passage."}]}
    argument = {"id": "A1", "page_origin": "new",
                "citations": [{"id": "C1", "source": source["citations"][0]}],
                "deferred_citation_ids": ["C2"]}
    draft = {"status": "approved", "citations": [
        {"id": "C1", "status": "approved", "source": source["citations"][0]},
        {"id": "C2", "status": "pending", "source": source["citations"][1]}]}
    verify_deferred_quote_population(argument, source, draft)
    for mutate in (
        lambda a: a.update(deferred_citation_ids=["C3"]),
        lambda a: a.update(deferred_citation_ids=["C1", "C2"]),
        lambda a: a.update(citations=[]),
        lambda a: a.update(page_origin="preexisting"),
        lambda a: a.update(citation_passages=[{"id": "P1"}]),
    ):
        altered = copy.deepcopy(argument)
        mutate(altered)
        with pytest.raises(ValueError):
            verify_deferred_quote_population(altered, source, draft)
    altered = copy.deepcopy(draft)
    altered["citations"][1]["status"] = "approved"
    with pytest.raises(ValueError):
        verify_deferred_quote_population(argument, source, altered)
