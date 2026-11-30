from __future__ import annotations

import json
from pathlib import Path

import pytest

import wikidebia_translation_memory as memory


def _fixture(tmp_path: Path, monkeypatch):
    project = tmp_path / "project"
    workspace = project / ".state/editorial-workspaces/debat_test/EDIT-TEST-001"
    source = workspace / "content-reviewed-copy"
    (workspace / "reviews/en").mkdir(parents=True)
    source.mkdir()
    metadata = {"arguments": [
        {
            "entity_id": "A1",
            "canonical_title": "  Argument   partagé  ",
            "source_import_sha256": "a" * 64,
        },
        {
            "entity_id": "A2",
            "canonical_title": "Argument unique",
            "source_import_sha256": "b" * 64,
        },
    ]}
    content = {"arguments": [
        {"id": "A1", "summary": "Source un", "import_sha256": "a" * 64},
        {"id": "A2", "summary": "Source deux", "import_sha256": "b" * 64},
    ]}
    review = {
        "schema": memory.TRANSLATION_REVIEW_SCHEMA,
        "debate_id": "debat_test",
        "work_id": "EDIT-TEST-001",
        "status": "approved",
        "finalized_at": "2026-11-05T10:00:00+00:00",
        "arguments": [
            {"id": "A1", "translation": {
                "status": "approved",
                "canonical_title": "Shared argument",
                "summary": "Translated one",
                "citations": [{
                    "id": "A1-C001",
                    "source": {"id": "A1-C001", "citation": "Texte cité"},
                    "translated_citation": "Quoted text",
                }],
                "french": {"content": content["arguments"][0]},
                "existing_english_update": {"observed_revision_id": 12},
            }},
            {"id": "A2", "translation": {
                "status": "approved",
                "canonical_title": "Unique argument",
                "summary": "Translated two",
                "french": {"content": content["arguments"][1]},
            }},
        ],
        "review_sha256": None,
    }
    review["review_sha256"] = memory.translation_review_sha256(review)
    review_path = workspace / "reviews/en/translation_review.json"
    review_path.write_text(json.dumps(review), encoding="utf-8")
    monkeypatch.setattr(memory, "_load_workspace", lambda *args: (
        workspace, {"content_reviewed_copy": {"tree_sha256": "tree"}},
    ))
    monkeypatch.setattr(memory, "_assert_content_copy", lambda *args: source)
    monkeypatch.setattr(memory, "_source_snapshot", lambda *args: (
        {}, metadata, content, {},
    ))
    return project, workspace, review_path, metadata, content


def test_export_builds_signed_content_addressed_memory(tmp_path: Path, monkeypatch):
    project, _workspace, _review_path, _metadata, _content = _fixture(tmp_path, monkeypatch)

    result = memory.export_review(project, "debat_test", "EDIT-TEST-001", Path("translation-memory"))
    verified = memory.verify_memory(project, Path("translation-memory"))

    assert result["entries_added"] == 2
    assert result["entries_reused"] == 0
    assert verified["entries"] == 2
    assert verified["field_entries"] == 5
    index = json.loads((project / "translation-memory/index.json").read_text())
    assert memory._signed(index, "index_sha256")
    assert [row["memory_key"] for row in index["entries"]] == sorted(
        row["memory_key"] for row in index["entries"]
    )
    first = json.loads((project / "translation-memory" / index["entries"][0]["object_path"]).read_text())
    assert memory._signed(first, "entry_sha256")
    assert "french" not in first["translation"]
    assert "existing_english_update" not in first["translation"]
    assert result["remote_write_performed"] is False
    field_index = json.loads((project / "translation-memory/fields/index.json").read_text())
    assert memory._signed(field_index, "index_sha256")
    assert {row["field_kind"] for row in field_index["entries"]} == {
        "canonical_title", "summary", "citation",
    }


def test_export_is_idempotent(tmp_path: Path, monkeypatch):
    project, _workspace, _review_path, _metadata, _content = _fixture(tmp_path, monkeypatch)
    first = memory.export_review(project, "debat_test", "EDIT-TEST-001", Path("translation-memory"))

    second = memory.export_review(project, "debat_test", "EDIT-TEST-001", Path("translation-memory"))

    assert second["entries_added"] == 0
    assert second["entries_reused"] == 2
    assert second["index_sha256"] == first["index_sha256"]


def test_export_refuses_divergent_translation_for_same_source(tmp_path: Path, monkeypatch):
    project, _workspace, review_path, _metadata, _content = _fixture(tmp_path, monkeypatch)
    memory.export_review(project, "debat_test", "EDIT-TEST-001", Path("translation-memory"))
    review = json.loads(review_path.read_text())
    review["arguments"][0]["translation"]["summary"] = "A conflicting translation"
    review["review_sha256"] = memory.translation_review_sha256(review)
    review_path.write_text(json.dumps(review), encoding="utf-8")

    with pytest.raises(memory.TranslationMemoryError, match="divergentes"):
        memory.export_review(project, "debat_test", "EDIT-TEST-001", Path("translation-memory"))


def test_verify_rejects_tampered_object(tmp_path: Path, monkeypatch):
    project, _workspace, _review_path, _metadata, _content = _fixture(tmp_path, monkeypatch)
    memory.export_review(project, "debat_test", "EDIT-TEST-001", Path("translation-memory"))
    index = json.loads((project / "translation-memory/index.json").read_text())
    path = project / "translation-memory" / index["entries"][0]["object_path"]
    entry = json.loads(path.read_text())
    entry["translation"]["summary"] = "Tampered"
    path.write_text(json.dumps(entry), encoding="utf-8")

    with pytest.raises(memory.TranslationMemoryError, match="invalide"):
        memory.verify_memory(project, Path("translation-memory"))


def test_reuse_applies_exact_entry_remaps_ids_and_rejects_stale(tmp_path: Path, monkeypatch):
    project, workspace, review_path, metadata, content = _fixture(tmp_path, monkeypatch)
    memory.export_review(project, "debat_test", "EDIT-TEST-001", Path("translation-memory"))
    review = json.loads(review_path.read_text())
    review["status"] = "draft"
    review["review_sha256"] = None
    review["arguments"][0]["id"] = "B9"
    review["arguments"][0]["translation"] = {
        "status": "pending",
        "canonical_title": "",
        "page_origin": "new",
        "existing_english_update": {"observed_revision_id": 99},
        "french": {"content": {"id": "B9", "summary": "Current French"}},
    }
    review["arguments"][1]["translation"] = {
        "status": "pending", "canonical_title": "", "french": {"content": {}},
    }
    review_path.write_text(json.dumps(review), encoding="utf-8")
    metadata["arguments"][0]["entity_id"] = "B9"
    content["arguments"][0]["id"] = "B9"
    metadata["arguments"][1]["source_import_sha256"] = "c" * 64
    content["arguments"][1]["import_sha256"] = "c" * 64

    result = memory.reuse_review(
        project, "debat_test", "EDIT-TEST-001", Path("translation-memory"),
    )

    updated = json.loads(review_path.read_text())
    first = updated["arguments"][0]["translation"]
    assert result["matched"] == 1
    assert result["stale_rejected"] == 1
    assert first["canonical_title"] == "Shared argument"
    assert first["citations"][0]["id"] == "B9-C001"
    assert first["french"]["content"]["summary"] == "Current French"
    assert first["page_origin"] == "new"
    assert first["existing_english_update"]["observed_revision_id"] == 99
    assert updated["arguments"][1]["translation"]["status"] == "pending"
    receipt = json.loads((workspace / "audits/translation-memory/reuse.json").read_text())
    assert memory._signed(receipt, "receipt_sha256")
    review_by_id = {row["id"]: row for row in updated["arguments"]}
    reused, stale = memory.verified_reuse_coverage(
        workspace,
        review_by_id,
        {row["entity_id"]: row for row in metadata["arguments"]},
        {row["id"]: row for row in content["arguments"]},
    )
    assert [row["page_id"] for row in reused] == ["B9"]
    assert [row["page_id"] for row in stale] == ["A2"]


def test_reuse_refuses_divergent_already_approved_translation(tmp_path: Path, monkeypatch):
    project, _workspace, review_path, _metadata, _content = _fixture(tmp_path, monkeypatch)
    memory.export_review(project, "debat_test", "EDIT-TEST-001", Path("translation-memory"))
    review = json.loads(review_path.read_text())
    review["status"] = "draft"
    review["review_sha256"] = None
    review["arguments"][0]["translation"]["summary"] = "Manual divergent approval"
    review_path.write_text(json.dumps(review), encoding="utf-8")

    with pytest.raises(memory.TranslationMemoryError, match="approuvée divergente"):
        memory.reuse_review(project, "debat_test", "EDIT-TEST-001", Path("translation-memory"))


def test_field_memory_reuses_unchanged_fields_after_page_revision(tmp_path: Path, monkeypatch):
    project, workspace, review_path, metadata, content = _fixture(tmp_path, monkeypatch)
    memory.export_review(project, "debat_test", "EDIT-TEST-001", Path("translation-memory"))
    review = json.loads(review_path.read_text())
    review["status"] = "draft"
    review["review_sha256"] = None
    translation = review["arguments"][0]["translation"]
    french = translation["french"]
    translation.update({
        "status": "pending", "canonical_title": "", "summary": "", "french": french,
    })
    translation["citations"][0]["status"] = "pending"
    translation["citations"][0]["translated_citation"] = ""
    metadata["arguments"][0]["source_import_sha256"] = "c" * 64
    content["arguments"][0]["import_sha256"] = "c" * 64
    review_path.write_text(json.dumps(review), encoding="utf-8")

    result = memory.reuse_review(
        project, "debat_test", "EDIT-TEST-001", Path("translation-memory"),
    )

    updated = json.loads(review_path.read_text())
    translated = updated["arguments"][0]["translation"]
    assert result["stale_rejected"] == 1
    assert result["field_changed"] >= 3
    assert translated["status"] == "pending"
    assert translated["canonical_title"] == "Shared argument"
    assert translated["summary"] == "Translated one"
    assert translated["citations"][0]["translated_citation"] == "Quoted text"
    assert translated["french"] == french
    reused = memory.verified_field_reuse_coverage(
        workspace,
        {row["id"]: row for row in updated["arguments"]},
        {row["entity_id"]: row for row in metadata["arguments"]},
        {row["id"]: row for row in content["arguments"]},
    )
    assert {row["field_kind"] for row in reused if row["page_id"] == "A1"} == {
        "canonical_title", "summary", "citation",
    }


def test_field_memory_does_not_reuse_changed_source_field(tmp_path: Path, monkeypatch):
    project, _workspace, review_path, metadata, content = _fixture(tmp_path, monkeypatch)
    memory.export_review(project, "debat_test", "EDIT-TEST-001", Path("translation-memory"))
    review = json.loads(review_path.read_text())
    review["status"] = "draft"
    review["review_sha256"] = None
    review["arguments"][0]["translation"]["status"] = "pending"
    review["arguments"][0]["translation"]["summary"] = ""
    metadata["arguments"][0]["source_import_sha256"] = "c" * 64
    content["arguments"][0].update({"import_sha256": "c" * 64, "summary": "Source modifiée"})
    review_path.write_text(json.dumps(review), encoding="utf-8")

    memory.reuse_review(project, "debat_test", "EDIT-TEST-001", Path("translation-memory"))

    updated = json.loads(review_path.read_text())
    assert updated["arguments"][0]["translation"]["summary"] == ""


def test_field_reuse_receipt_detects_modified_target(tmp_path: Path, monkeypatch):
    project, workspace, review_path, metadata, content = _fixture(tmp_path, monkeypatch)
    memory.export_review(project, "debat_test", "EDIT-TEST-001", Path("translation-memory"))
    review = json.loads(review_path.read_text())
    review["status"] = "draft"
    review["review_sha256"] = None
    review_path.write_text(json.dumps(review), encoding="utf-8")
    memory.reuse_review(project, "debat_test", "EDIT-TEST-001", Path("translation-memory"))
    updated = json.loads(review_path.read_text())
    updated["arguments"][0]["translation"]["summary"] = "Modified after reuse"

    with pytest.raises(memory.TranslationMemoryError, match="devenue obsolète"):
        memory.verified_field_reuse_coverage(
            workspace,
            {row["id"]: row for row in updated["arguments"]},
            {row["entity_id"]: row for row in metadata["arguments"]},
            {row["id"]: row for row in content["arguments"]},
        )


def test_field_export_refuses_divergent_target_after_unrelated_revision(tmp_path: Path, monkeypatch):
    project, _workspace, review_path, metadata, content = _fixture(tmp_path, monkeypatch)
    memory.export_review(project, "debat_test", "EDIT-TEST-001", Path("translation-memory"))
    review = json.loads(review_path.read_text())
    review["arguments"][0]["translation"]["summary"] = "Conflicting field translation"
    metadata["arguments"][0]["source_import_sha256"] = "c" * 64
    content["arguments"][0]["import_sha256"] = "c" * 64
    review["review_sha256"] = memory.translation_review_sha256(review)
    review_path.write_text(json.dumps(review), encoding="utf-8")

    with pytest.raises(memory.TranslationMemoryError, match="Traductions de champ divergentes"):
        memory.export_review(project, "debat_test", "EDIT-TEST-001", Path("translation-memory"))


def _mark_published(citation):
    # Synthetic provenance; this test exercises transport policy, not rights.
    citation.update(translation_origin="published_translation",
                    translated_citation="Published edition, exact passage.",
                    published_quote_evidence={"synthetic_occurrence_proof": True})


def test_published_quote_never_exported_as_portable_text(tmp_path, monkeypatch):
    project, _, path, _, _ = _fixture(tmp_path, monkeypatch)
    review = json.loads(path.read_text())
    translation = review["arguments"][0]["translation"]
    _mark_published(translation["citations"][0])
    review["review_sha256"] = memory.translation_review_sha256(review)
    path.write_text(json.dumps(review), encoding="utf-8")
    result = memory.export_review(project, "debat_test", "EDIT-TEST-001", Path("translation-memory"))
    assert result["pages_excluded_from_full_memory"] == 1
    assert result["entries"] == 1
    assert result["field_entries"] == 4
    for obj in (project / "translation-memory").rglob("*.json"):
        assert "Published edition, exact passage." not in obj.read_text()
        assert "synthetic_occurrence_proof" not in obj.read_text()
    assert memory.verify_memory(project, Path("translation-memory"))["status"] == "valid"


def test_existing_ai_memory_cannot_overwrite_selected_published_quote(tmp_path, monkeypatch):
    project, workspace, path, _, _ = _fixture(tmp_path, monkeypatch)
    memory.export_review(project, "debat_test", "EDIT-TEST-001", Path("translation-memory"))
    review = json.loads(path.read_text())
    review.update(status="draft", review_sha256=None)
    translation = review["arguments"][0]["translation"]
    translation.update(status="pending", summary="")
    citation = translation["citations"][0]
    _mark_published(citation)
    citation["status"] = "pending"
    expected = dict(citation)
    path.write_text(json.dumps(review), encoding="utf-8")
    result = memory.reuse_review(project, "debat_test", "EDIT-TEST-001", Path("translation-memory"))
    updated = json.loads(path.read_text())["arguments"][0]["translation"]
    assert result["pages_protected_by_citation_evidence"] == 1
    assert updated["status"] == "pending"
    assert updated["citations"][0] == expected
    assert updated["summary"] == "Translated one"
    receipt = json.loads((workspace / "audits/translation-memory/field-reuse.json").read_text())
    assert not any(row["page_id"] == "A1" and row["field_kind"] == "citation"
                   for row in receipt["reused"])


@pytest.mark.parametrize("marker", [
    {"translation_origin": "future_unknown_origin"},
    {"translation_origin": "ai_translation", "published_quote_evidence": {}},
])
def test_unknown_or_conflicting_quote_origin_is_nonportable(marker):
    citation = {"id": "A1-C001", "source": {"citation": "Texte cité"},
                "translated_citation": "Quoted text", **marker}
    translation = {"citations": [citation]}
    assert memory._field_candidates({}, {}, translation) == []
    with pytest.raises(memory.TranslationMemoryError, match="non portable"):
        memory._portable_translation(translation)
    assert memory._apply_field_candidate(translation, "citation", "Texte cité", "Replacement") is None
    assert citation["translated_citation"] == "Quoted text"



def test_reuse_reads_only_matching_memory_objects(tmp_path, monkeypatch):
    project, _workspace, review_path, metadata, content = _fixture(tmp_path, monkeypatch)
    memory_root = project / "translation-memory"
    memory.export_review(project, "debat_test", "EDIT-TEST-001", memory_root)
    page_index = json.loads((memory_root / "index.json").read_text())
    field_index = json.loads((memory_root / "fields/index.json").read_text())
    wanted = {memory_root / row["object_path"] for row in page_index["entries"] + field_index["entries"]
              if row["canonical_title"] == "Argument partagé"}
    unused = {memory_root / row["object_path"] for row in page_index["entries"] + field_index["entries"]} - wanted
    assert wanted and unused
    for path in unused:
        path.write_text("{}", encoding="utf-8")
    review = json.loads(review_path.read_text())
    review.update(status="draft", review_sha256=None)
    review["arguments"] = review["arguments"][:1]
    metadata["arguments"] = metadata["arguments"][:1]
    content["arguments"] = content["arguments"][:1]
    review_path.write_text(json.dumps(review), encoding="utf-8")
    loaded = []
    original = memory.load_json

    def tracked(path, *args, **kwargs):
        if path.parent.name == "objects" and path.is_relative_to(memory_root):
            loaded.append(path)
        return original(path, *args, **kwargs)

    monkeypatch.setattr(memory, "load_json", tracked)
    assert memory.reuse_review(project, "debat_test", "EDIT-TEST-001", memory_root)["matched"] == 1
    assert set(loaded) == wanted
    assert len(loaded) == len(wanted)
    with pytest.raises(memory.TranslationMemoryError, match="invalide"):
        memory.verify_memory(project, memory_root)


@pytest.mark.parametrize("index_name", ["index.json", "fields/index.json"])
def test_reuse_rejects_selected_tampered_memory_object(tmp_path, monkeypatch, index_name):
    project, _workspace, review_path, _metadata, _content = _fixture(tmp_path, monkeypatch)
    memory_root = project / "translation-memory"
    memory.export_review(project, "debat_test", "EDIT-TEST-001", memory_root)
    index = json.loads((memory_root / index_name).read_text())
    selected = next(row for row in index["entries"] if row["canonical_title"] == "Argument partagé")
    (memory_root / selected["object_path"]).write_text("{}", encoding="utf-8")
    review = json.loads(review_path.read_text())
    review.update(status="draft", review_sha256=None)
    review_path.write_text(json.dumps(review), encoding="utf-8")
    before = review_path.read_bytes()
    with pytest.raises(memory.TranslationMemoryError, match="invalide"):
        memory.reuse_review(project, "debat_test", "EDIT-TEST-001", memory_root)
    assert review_path.read_bytes() == before
