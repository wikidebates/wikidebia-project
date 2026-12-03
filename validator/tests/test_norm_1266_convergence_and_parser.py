from __future__ import annotations
import hashlib
import json
from pathlib import Path

from wikidebia_validator.editorial import _validate_semantic_convergence
from wikidebia_validator.package import PackageContext
from wikidebia_validator.report import Report
from wikidebia_validator.wikicode import parse_template


def _canon_sha(obj: dict, omitted: str) -> str:
    data = dict(obj); data.pop(omitted, None)
    return hashlib.sha256(json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def test_multiline_summary_and_quote_are_parsed_as_complete_values():
    text = '''{{Argument
|summary=First line of the summary.
Second line with {{Wikipedia link|article=Evidence}} and a | character inside [https://example.org label].
Third line completes the reasoning.
|quotes={{Quote
|quote=First line of the quotation.
Second line of the quotation.
|authors=Author
|date=2020
}}
|sections=Philosophy
|keywords=evidence, reasoning
|creation-date=2026-08-10
}}'''
    tmpl = parse_template(text)
    assert "Second line with" in (tmpl.one("summary") or "")
    assert "Third line completes" in (tmpl.one("summary") or "")
    assert "Second line of the quotation" in (tmpl.one("quotes") or "")


def test_semantic_convergence_validator_accepts_two_distinct_clean_passes(tmp_path: Path):
    review = {
        "schema": "wikidebia-en-translation-review-1.1", "schema_version": "1.1",
        "status": "approved", "semantic_content_sha256": "a" * 64, "final_values": {},
        "review_sha256": None,
    }
    review["review_sha256"] = _canon_sha(review, "review_sha256")
    receipt = {
        "schema": "wikidebia-semantic-convergence-review-1.1", "schema_version": "1.1",
        "translation_review_sha256": review["review_sha256"], "semantic_content_sha256": review["semantic_content_sha256"],
        "status": "converged", "passes": [
            {"method_family":"proposition_by_proposition","method":"proposition comparison", "new_certain_errors":0, "translation_review_sha256":review["review_sha256"], "semantic_content_sha256":review["semantic_content_sha256"]},
            {"method_family":"risk_marker_review","method":"risk-marker reread", "new_certain_errors":0, "translation_review_sha256":review["review_sha256"], "semantic_content_sha256":review["semantic_content_sha256"]},
        ], "receipt_sha256": None,
    }
    receipt["receipt_sha256"] = _canon_sha(receipt, "receipt_sha256")
    (tmp_path / "reviews/en").mkdir(parents=True)
    (tmp_path / "reviews/en/translation_review.json").write_text(json.dumps(review), encoding="utf-8")
    (tmp_path / "reviews/en/semantic_convergence_review.json").write_text(json.dumps(receipt), encoding="utf-8")
    manifest={"editorial_controls":{"translation_semantic_review_schema_version":"1.3","semantic_convergence_review_path":"reviews/en/semantic_convergence_review.json","semantic_convergence_review_schema_version":"1.1"},"translation_status":{"en":"ready"}}
    ctx=PackageContext(tmp_path, Report("0.4.73", str(tmp_path), ["editorial"]), cache={"manifest.json":manifest})
    metrics=_validate_semantic_convergence(ctx, manifest["editorial_controls"], False)
    assert metrics["status"] == "converged"
    assert not [f for f in ctx.report.findings if f.code == "WDV-BIL-009" and f.level == "ERROR"]


def test_semantic_convergence_validator_rejects_same_method(tmp_path: Path):
    review={"schema":"wikidebia-en-translation-review-1.1","schema_version":"1.1","status":"approved","semantic_content_sha256":"b"*64,"review_sha256":None}
    review["review_sha256"]=_canon_sha(review,"review_sha256")
    row={"method_family":"risk_marker_review","method":"same method repeated","new_certain_errors":0,"translation_review_sha256":review["review_sha256"],"semantic_content_sha256":review["semantic_content_sha256"]}
    receipt={"schema":"wikidebia-semantic-convergence-review-1.1","schema_version":"1.1","translation_review_sha256":review["review_sha256"],"semantic_content_sha256":review["semantic_content_sha256"],"status":"converged","passes":[dict(row),dict(row)],"receipt_sha256":None}
    receipt["receipt_sha256"]=_canon_sha(receipt,"receipt_sha256")
    (tmp_path/"reviews/en").mkdir(parents=True)
    (tmp_path/"reviews/en/translation_review.json").write_text(json.dumps(review),encoding="utf-8")
    (tmp_path/"reviews/en/semantic_convergence_review.json").write_text(json.dumps(receipt),encoding="utf-8")
    manifest={"editorial_controls":{"translation_semantic_review_schema_version":"1.3","semantic_convergence_review_path":"reviews/en/semantic_convergence_review.json","semantic_convergence_review_schema_version":"1.1"},"translation_status":{"en":"ready"}}
    ctx=PackageContext(tmp_path, Report("0.4.73", str(tmp_path), ["editorial"]), cache={"manifest.json":manifest})
    _validate_semantic_convergence(ctx, manifest["editorial_controls"], False)
    assert any(f.code == "WDV-BIL-009" and f.level == "ERROR" for f in ctx.report.findings)


def test_semantic_convergence_validator_rejects_distinct_methods_from_same_family(tmp_path: Path):
    review={"schema":"wikidebia-en-translation-review-1.1","schema_version":"1.1","status":"approved","semantic_content_sha256":"c"*64,"review_sha256":None}
    review["review_sha256"]=_canon_sha(review,"review_sha256")
    first={"method_family":"risk_marker_review","method":"risk marker checklist alpha","new_certain_errors":0,"translation_review_sha256":review["review_sha256"],"semantic_content_sha256":review["semantic_content_sha256"]}
    second={"method_family":"risk_marker_review","method":"risk marker checklist beta","new_certain_errors":0,"translation_review_sha256":review["review_sha256"],"semantic_content_sha256":review["semantic_content_sha256"]}
    receipt={"schema":"wikidebia-semantic-convergence-review-1.1","schema_version":"1.1","translation_review_sha256":review["review_sha256"],"semantic_content_sha256":review["semantic_content_sha256"],"status":"converged","passes":[first,second],"receipt_sha256":None}
    receipt["receipt_sha256"]=_canon_sha(receipt,"receipt_sha256")
    (tmp_path/"reviews/en").mkdir(parents=True)
    (tmp_path/"reviews/en/translation_review.json").write_text(json.dumps(review),encoding="utf-8")
    (tmp_path/"reviews/en/semantic_convergence_review.json").write_text(json.dumps(receipt),encoding="utf-8")
    manifest={"editorial_controls":{"translation_semantic_review_schema_version":"1.4","semantic_convergence_review_path":"reviews/en/semantic_convergence_review.json","semantic_convergence_review_schema_version":"1.1"},"translation_status":{"en":"ready"}}
    ctx=PackageContext(tmp_path, Report("0.4.73", str(tmp_path), ["editorial"]), cache={"manifest.json":manifest})
    _validate_semantic_convergence(ctx, manifest["editorial_controls"], False)
    errors=[f for f in ctx.report.findings if f.code == "WDV-BIL-009" and f.level == "ERROR"]
    assert errors
    assert any("final_method_families_not_distinct" in str(getattr(f, "details", "")) for f in errors)


def test_semantic_validator_reuses_unchanged_payload_not_declared_hash(tmp_path):
    import copy
    from wikidebia_validator.editorial import _semantic_content_sha256

    review = {"schema": "wikidebia-en-translation-review-1.1", "schema_version": "1.1",
              "status": "approved", "debate_id": "debat_test", "work_id": "EDIT-TEST",
              "debate": {"french": {"metadata": {}, "content": {}}},
              "arguments": [{"id": "A1", "translation": {"french": {"metadata": {}, "content": {"summary": "Argument"}}}}],
              "final_values": {"debate": {}, "arguments": [{"id": "A1", "summary": "Argument"}], "sources": []}}
    review["semantic_content_sha256"] = _semantic_content_sha256(review)
    review["review_sha256"] = _canon_sha(review, "review_sha256")
    old_sha = review["review_sha256"]
    receipt = {"schema": "wikidebia-semantic-convergence-review-1.1", "schema_version": "1.1",
               "debate_id": review["debate_id"], "work_id": review["work_id"],
               "translation_review_sha256": old_sha, "semantic_content_sha256": review["semantic_content_sha256"],
               "status": "converged", "passes": [
                   {"method_family": family, "method": method, "new_certain_errors": 0,
                    "translation_review_sha256": old_sha, "semantic_content_sha256": review["semantic_content_sha256"]}
                   for family, method in [("proposition_by_proposition", "proposition comparison"),
                                          ("risk_marker_review", "independent risk reread")]]}
    receipt["receipt_sha256"] = _canon_sha(receipt, "receipt_sha256")
    review["final_values"]["sources"] = [{"id": "S10001", "metadata": {"date": "2020"}}]
    review["review_sha256"] = _canon_sha(review, "review_sha256")
    assert review["review_sha256"] != old_sha
    controls = {"translation_semantic_review_schema_version": "1.4",
                "semantic_convergence_review_path": "reviews/en/semantic_convergence_review.json",
                "semantic_convergence_review_schema_version": "1.1"}
    directory = tmp_path / "reviews/en"
    directory.mkdir(parents=True)
    for change in ("none", "text", "work", "binding", "forged_semantic_hash", "same_family"):
        candidate, proof = copy.deepcopy(review), copy.deepcopy(receipt)
        if change == "text":
            candidate["final_values"]["arguments"][0]["summary"] += " changed"
        elif change == "work":
            candidate["work_id"] = "OTHER"
        elif change == "binding":
            proof["passes"][0]["translation_review_sha256"] = candidate["review_sha256"]
        elif change == "forged_semantic_hash":
            candidate["semantic_content_sha256"] = "f" * 64
            proof["semantic_content_sha256"] = "f" * 64
            for row in proof["passes"]:
                row["semantic_content_sha256"] = "f" * 64
        elif change == "same_family":
            proof["passes"][1]["method_family"] = proof["passes"][0]["method_family"]
        candidate["review_sha256"] = _canon_sha(candidate, "review_sha256")
        proof["receipt_sha256"] = _canon_sha(proof, "receipt_sha256")
        (directory / "translation_review.json").write_text(json.dumps(candidate), encoding="utf-8")
        (directory / "semantic_convergence_review.json").write_text(json.dumps(proof), encoding="utf-8")
        ctx = PackageContext(tmp_path, Report("0.4.113", str(tmp_path), ["editorial"]),
                             cache={"manifest.json": {"editorial_controls": controls}})
        metrics = _validate_semantic_convergence(ctx, controls, False)
        assert bool(metrics["issues"]) == (change != "none"), change


def test_scoped_convergence_validator_requires_two_independent_passes_per_exact_page(tmp_path):
    import copy
    from wikidebia_validator.editorial import _semantic_content_sha256, _semantic_page_hashes

    review = {"schema": "wikidebia-en-translation-review-1.1", "schema_version": "1.1",
              "status": "approved", "debate_id": "debat_test", "work_id": "EDIT-TEST",
              "prepared_content_reviewed_copy_sha256": "a" * 64,
              "debate": {"french": {"metadata": {}, "content": {}}},
              "arguments": [{"id": pid, "translation": {"french": {"metadata": {}, "content": {"summary": pid}}}} for pid in ("A1", "A2")],
              "final_values": {"debate": {}, "arguments": [{"id": pid, "summary": pid} for pid in ("A1", "A2")]}}
    review["semantic_content_sha256"] = _semantic_content_sha256(review)
    review["review_sha256"] = _canon_sha(review, "review_sha256")
    old_sha = review["review_sha256"]
    original = _semantic_page_hashes(review)

    def row(number, family, scope, failed=(), current=review):
        return {"pass_id": f"P{number:03d}", "method_family": family,
                "method": "Method " + family, "reviewer": "Independent reviewer",
                "reviewed_at": "2026-12-01T10:00:00Z",
                "note": "The specified exact pages have been independently compared.",
                "new_certain_errors": len(failed), "failed_page_ids": list(failed),
                "page_sha256": scope, "translation_review_sha256": current["review_sha256"],
                "semantic_content_sha256": current["semantic_content_sha256"]}

    first = row(1, "proposition_by_proposition", original)
    second = row(2, "risk_marker_review", original, ["A1"])
    current = copy.deepcopy(review)
    current["final_values"]["arguments"][0]["summary"] = "Corrected A1"
    current["semantic_content_sha256"] = _semantic_content_sha256(current)
    current["review_sha256"] = _canon_sha(current, "review_sha256")
    corrected_hash = {"A1": _semantic_page_hashes(current)["A1"]}
    receipt = {"schema": "wikidebia-semantic-convergence-review-1.2", "schema_version": "1.2",
               "debate_id": current["debate_id"], "work_id": current["work_id"],
               "translation_review_sha256": current["review_sha256"],
               "semantic_content_sha256": current["semantic_content_sha256"], "status": "converged",
               "passes": [first, second,
                          row(3, "proposition_by_proposition", corrected_hash, current=current),
                          row(4, "risk_marker_review", corrected_hash, current=current)]}
    controls = {"translation_semantic_review_schema_version": "1.4",
                "semantic_convergence_review_path": "reviews/en/semantic_convergence_review.json",
                "semantic_convergence_review_schema_version": "1.2"}
    directory = tmp_path / "reviews/en"
    directory.mkdir(parents=True)
    for change in ("none", "missing_pass", "same_family", "mutated_page", "failed_again", "wrong_work"):
        candidate, proof = copy.deepcopy(current), copy.deepcopy(receipt)
        if change == "missing_pass":
            proof["passes"].pop()
        elif change == "same_family":
            proof["passes"][-1]["method_family"] = proof["passes"][-2]["method_family"]
        elif change == "mutated_page":
            candidate["final_values"]["arguments"][1]["summary"] += " changed"
        elif change == "failed_again":
            proof["passes"][-1]["failed_page_ids"] = ["A1"]
            proof["passes"][-1]["new_certain_errors"] = 1
        elif change == "wrong_work":
            candidate["work_id"] = "OTHER-WORK"
        candidate["semantic_content_sha256"] = _semantic_content_sha256(candidate)
        candidate["review_sha256"] = _canon_sha(candidate, "review_sha256")
        proof["translation_review_sha256"] = candidate["review_sha256"]
        proof["semantic_content_sha256"] = candidate["semantic_content_sha256"]
        proof["receipt_sha256"] = _canon_sha(proof, "receipt_sha256")
        (directory / "translation_review.json").write_text(json.dumps(candidate), encoding="utf-8")
        (directory / "semantic_convergence_review.json").write_text(json.dumps(proof), encoding="utf-8")
        ctx = PackageContext(tmp_path, Report("0.4.113", str(tmp_path), ["editorial"]),
                             cache={"manifest.json": {"editorial_controls": controls}})
        metrics = _validate_semantic_convergence(ctx, controls, False)
        assert bool(metrics["issues"]) == (change != "none"), change


def test_integrated_editorial_review_does_not_require_separate_audit(tmp_path):
    ctx = PackageContext(tmp_path, Report("0.4.113", str(tmp_path), ["editorial"]), cache={})
    result = _validate_semantic_convergence(ctx, {"translation_semantic_review_schema_version": "1.4"}, False)
    assert result == {"required": False, "status": "absent"}
    assert not [f for f in ctx.report.findings if f.code == "WDV-BIL-009" and f.level == "ERROR"]
