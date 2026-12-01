"""Read-only comparison of selected pages; no live wiki in tests."""
from __future__ import annotations

import hashlib

import pytest

from wikidebia_corpus_build import write_json
from wikidebia_publish import sha_text
from wikidebia_selected_remote_compare import (
    classify_english, classify_french, classify_reused, compare_pages, _read_pages,
)
from wikidebia_translation_scope import APPLICATION_PATH, SCOPE_PATH


def observed(title, text, revision=41):
    return {"exists": True, "redirect": False, "canonical_title": title,
            "revision_id": revision, "text": text}


def existing(title, revision=41):
    return {"check_status": "equivalent_existing", "decision": "reuse_existing",
            "remote_title": title, "remote_revision_id": revision}


OBLIGATION = {"page_id": "C", "title": "Shared parent",
              "required_relations": [{"relation": "justification", "target_title": "Child",
                                      "displayed_title": "Contextual label", "edge_id": "E3"}]}
SHARED = """{{Argument
|summary=Historical content.
|justifications={{Justification|page=Child|displayed-title=Contextual label}}
{{Justification|page=Other debate child|displayed-title=Other context}}
|objections={{Objection|page=Other objection|displayed-title=External objection}}
}}
"""


def test_reused_parent_verifies_required_subset_and_preserves_every_extra():
    result = classify_reused(OBLIGATION, existing("Shared parent"), observed("Shared parent", SHARED))
    assert result["action"] == "reuse_unchanged"
    assert result["reason"] == "required_relations_verified"
    assert result["missing_relations"] == []
    assert [r["target_title"] for r in result["extra_relations_preserved"]] == [
        "Other debate child", "Other objection"]
    assert result["observation"]["revision_id"] == 41


@pytest.mark.parametrize("text,reason", [
    (SHARED.replace("Contextual label", "Changed label"), "required_relation_missing_or_ambiguous"),
    (SHARED.replace("page=Child", "page=Different child"), "required_relation_missing_or_ambiguous"),
    (SHARED.replace("|objections=", "|dedicated-debate={{Dedicated debate|page=Dedicated}}\n|objections="),
     "relations_hidden_by_dedicated_debate"),
    (SHARED.replace("|summary=", "|summary=Other\n|summary="), "ambiguous_existing_argument_structure"),
    (SHARED.replace("|page=Child|", "|page=Other|page=Child|"), "ambiguous_existing_argument_structure"),
    (SHARED.replace("{{Justification|page=Child|displayed-title=Contextual label}}",
                    "{{Justification|page=Child|displayed-title=Contextual label}}\n"
                    "{{Justification|page=Child|displayed-title=Contextual label}}"),
     "required_relation_missing_or_ambiguous"),
])
def test_reused_parent_cannot_hide_or_silently_change_required_relations(text, reason):
    result = classify_reused(OBLIGATION, existing("Shared parent"), observed("Shared parent", text))
    assert result["action"] == "manual_review"
    assert result["reason"] == reason


def test_reused_identity_change_blocks_even_if_relations_are_identical():
    wiki = existing("Shared parent")
    assert classify_reused(OBLIGATION, wiki, observed("Shared parent", SHARED, 42))["reason"] == "reused_revision_changed"
    assert classify_reused(OBLIGATION, wiki, observed("Other title", SHARED))["reason"] == "identity_conflict"
    assert classify_reused(OBLIGATION, wiki, {"exists": False})["action"] == "manual_review"
    assert classify_reused(OBLIGATION, {}, observed("Shared parent", SHARED))["reason"] == "missing_locked_reuse_identity"


def test_generated_target_absence_exact_match_and_collision():
    row = {"page_id": "A", "title": "New title"}
    desired = sha_text("{{Argument|summary=New text}}")
    assert classify_english(row, {}, desired, {"exists": False})["action"] == "candidate_create"
    assert classify_english(row, existing("New title"), desired, {"exists": False})["action"] == "manual_review"
    assert classify_english(row, {}, desired, observed("New title", "{{Argument|summary=New text}}"))["action"] == "reuse_unchanged"
    assert classify_english(row, {}, desired, observed("New title", "{{Argument|summary=Different}}"))["reason"] == "existing_content_differs"


def test_french_link_candidate_requires_exact_revision_and_baseline():
    row = {"page_id": "A", "title": "Titre", "action": "interlanguage_only"}
    before = "{{Argument|résumé=Texte}}"
    after = "{{Argument|résumé=Texte|interlangue={{Lien interlangue|langue=en|page=New title}}}}"
    baseline = {"revision_id": 41, "content_sha256": sha_text(before)}
    assert classify_french(row, baseline, sha_text(after), observed("Titre", before))["action"] == "candidate_link_after_english_verified"
    assert classify_french(row, baseline, sha_text(after), observed("Titre", before, 42))["action"] == "manual_review"
    assert classify_french(row, baseline, sha_text(after), observed("Titre", after, 42))["action"] == "manual_review"
    assert classify_french(row, baseline, sha_text(after), observed("Titre", before + "changed"))["action"] == "manual_review"


def test_compare_reads_only_selected_titles_and_never_uses_write_client(tmp_path):
    applied, preview = tmp_path / "applied", tmp_path / "preview"
    write_json(applied / APPLICATION_PATH, {"selected_page_ids": ["A", "C"]})
    write_json(applied / SCOPE_PATH, {"scope": "selective"})
    write_json(applied / "data/registre_debat.json", {
        "debate": {"pages": {"en": {"wiki": {}}}},
        "graph": {"nodes": [
            {"id": "A", "pages": {"en": {"wiki": {}}}},
            {"id": "C", "pages": {"en": {"wiki": existing("Shared parent")}}},
            {"id": "E", "pages": {"en": {"wiki": {}}}},
        ]}})
    rows = []
    norm = []
    remote = {"fr": {}, "en": {"English debate": {"exists": False},
                              "New title": {"exists": False},
                              "Shared parent": observed("Shared parent", SHARED)}}
    for lang, pid, title in [
        ("en", "debate", "English debate"), ("en", "A", "New title"),
        ("fr", "debate", "Débat"), ("fr", "A", "Argument A"),
        ("fr", "C", "Argument C"), ("fr", "E", "Excluded French page"),
    ]:
        path = f"{lang}/{pid}.wiki"
        raw = f"{{{{Argument|summary={title}}}}}\n"
        (preview / path).parent.mkdir(parents=True, exist_ok=True)
        (preview / path).write_text(raw, encoding="utf-8")
        rows.append({"language": lang, "page_id": pid, "title": title, "path": path,
                     "sha256": hashlib.sha256(raw.encode()).hexdigest(),
                     "action": "unchanged" if lang == "fr" else "render_english"})
        if lang == "fr":
            norm.append({"page_id": pid, "revision_id": 41, "content_sha256": sha_text(raw)})
            remote["fr"][title] = observed(title, raw)

    class ReadOnly:
        def __init__(self):
            self.calls = []
        def pages(self, language, titles):
            self.calls.append((language, titles))
            return {title: remote[language][title] for title in titles}

    client = ReadOnly()
    actions = compare_pages(applied, preview, {"pages": rows, "reused_page_obligations": [OBLIGATION]},
                            {"pages": norm}, client)
    assert len(actions) == 6
    assert client.calls == [
        ("en", ["English debate", "New title", "Shared parent"]),
        ("fr", ["Débat", "Argument A", "Argument C"])]
    assert not any(row["action"] == "manual_review" for row in actions)

    # A canonical rendered-copy has the same sealed plan, with output/ prefix.
    canonical = tmp_path / "rendered-copy"
    for row in rows:
        destination = canonical / "output" / row["path"]
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes((preview / row["path"]).read_bytes())
    client.calls.clear()
    canonical_actions = compare_pages(applied, canonical,
        {"pages": rows, "reused_page_obligations": [OBLIGATION], "canonical_render": True},
        {"pages": norm}, client)
    assert canonical_actions == actions
    assert client.calls == [
        ("en", ["English debate", "New title", "Shared parent"]),
        ("fr", ["Débat", "Argument A", "Argument C"])]


def test_batches_use_existing_public_limit_and_fail_closed_on_incomplete_response():
    class Reader:
        def __init__(self):
            self.sizes = []
        def pages(self, language, titles):
            self.sizes.append(len(titles))
            return {} if len(titles) == 1 else {t: {"exists": False} for t in titles}
    reader = Reader()
    rows = _read_pages(reader, "en", [str(i) for i in range(101)])
    assert reader.sizes == [50, 50, 1]
    assert rows["100"] == {"unavailable": True}
