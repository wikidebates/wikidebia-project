"""Selected publication uses the existing paired plans and public reader."""
from __future__ import annotations

import copy
from pathlib import Path

import pytest

import wikidebia_selected_publication as selected
import wikidebia_public_visibility as visibility
from wikidebia_corpus_build import full_tree_sha256, sha256_file, write_json
from wikidebia_publish import sha_object, sha_text
from wikidebia_translation_scope import publication_binding
from test_public_visibility_gate import AnonymousFake, EN_DEBATE, EN_ARGUMENT, FR_DEBATE, FR_ARGUMENT


def signed(value, field="plan_sha256"):
    value.pop(field, None)
    value[field] = sha_object(value)
    return value


def fixture(tmp_path, monkeypatch, *, standalone=False):
    debate_id, work_id = "demo", "EDIT-20261121-001"
    primary_id = "A0002" if standalone else debate_id
    primary_type = "argument" if standalone else "debate"
    primary_en = EN_ARGUMENT.replace("The substantive argument.", "A second substantive argument.") if standalone else EN_DEBATE
    primary_fr = FR_DEBATE.replace("{{Débat\n|sujet=", "{{Argument\n|résumé=") if standalone else FR_DEBATE
    root = tmp_path / ".state/editorial-workspaces" / debate_id / work_id / "release-copy"
    state = tmp_path / ".state/final-publication" / debate_id / work_id
    pop = {"scope_receipt_sha256": "1"*64, "target_graph_sha256": "2"*64,
           "selected_render_sha256": "3"*64, "work_id": work_id,
           "publication_ids": {"fr": {primary_id, "A0001"}, "en": {primary_id}},
           "reused_ids": {"A0001"}, "omitted_ids": {"E"},
           "reused_page_obligations": {"A0001": {"title": "An actual argument", "required_relations": []}}}
    monkeypatch.setattr(selected, "publication_population", lambda *_: pop)
    import wikidebia_translation_scope
    monkeypatch.setattr(wikidebia_translation_scope, "publication_population", lambda *_: pop)
    pages = []
    norm = []
    for lang, pid, typ, title, raw in (
        ("en", primary_id, primary_type, "Should we agree?", primary_en),
        ("fr", primary_id, primary_type, "Faut-il être d'accord ?", primary_fr),
        ("fr", "A0001", "argument", "Un argument réel", FR_ARGUMENT),
        ("fr", "E", "argument", "Un argument exclu", "{{Argument|résumé=Local}}"),
    ):
        file = f"output/{lang}/{pid}.wiki"
        p = root / file
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(raw, encoding="utf-8")
        pages.append({"language": lang, "page_id": pid, "page_type": typ,
                      "canonical_title": title, "file_path": file})
        if lang == "fr":
            norm.append({"page_id": "debate" if typ == "debate" else pid,
                         "revision_id": 41, "content_sha256": sha_text(raw)})
    write_json(root / "manifest.json", {"debate_id": debate_id, "pages": pages})
    write_json(root / "reviews/fr/translation_normalization_receipt.json", {"pages": norm})
    write_json(root / "data/registre_debat.json", {"graph": {"nodes": [
        {"id": "A0001", "fr": {"canonical_title": "Un argument réel"},
         "en": {"canonical_title": "An actual argument"},
         "pages": {"en": {"wiki": {"remote_title": "An actual argument",
                                   "remote_revision_id": 5, "remote_sha256": sha_text(EN_ARGUMENT),
                                   "check_status": "equivalent_existing", "decision": "reuse_existing"}}}},
    ]}})
    reuse = {"language": "en", "page_id": "A0001", "title": "An actual argument",
             "action": "reuse_unchanged", "reason": "required_relations_verified",
             "missing_relations": [], "extra_relations_preserved": [],
             "observation": {"status": "present", "revision_id": 5,
                             "content_sha256": sha_text(EN_ARGUMENT)}}
    en = signed({"debate_id": debate_id, "actions": [
        {"language": "en", "page_id": primary_id, "page_type": primary_type,
         "title": "Should we agree?", "operation": "create", "desired_sha256": sha_text(primary_en)}]})
    fr_ops = {k: [] for k in ("create", "update", "move", "redirect", "delete", "skip", "manual_review", "blocked")}
    for p, baseline in zip(pages[1:3], norm[:2]):
        fr_ops["skip"].append({"language": "fr", "page_id": p["page_id"], "page_type": p["page_type"],
                               "title": p["canonical_title"], "new_sha256": baseline["content_sha256"],
                               "observed_revision_id": 41, "remote_sha256": baseline["content_sha256"]})
    safety_ops = copy.deepcopy(fr_ops)
    safety_ops["create"].append({"language": "en", "page_id": primary_id, "page_type": primary_type,
                                  "title": "Should we agree?", "new_sha256": sha_text(primary_en)})
    configs = {k: {"corpus_root": str(root), "debate_id": debate_id} for k in ("safety", "en", "fr")}
    names = {"en": "english-publication", "fr": "french-update", "safety": "safety-update"}
    for k, cfg in configs.items():
        write_json(state / (names[k] + "-config.json"), cfg)
    def update_plan(lang, ops, observed):
        return signed({"debate_id": debate_id, "languages": ["fr"] if lang == "fr" else ["fr", "en"],
                       "operations": ops, "state_source": {"translation_scope": publication_binding(pop),
                            "selected_reuse_observations": observed},
                       "new_manifest_sha256": sha256_file(root / "manifest.json"),
                       "config_sha256": sha256_file(state / (names[lang] + "-config.json"))})
    fr = update_plan("fr", fr_ops, [])
    safety = update_plan("safety", safety_ops, [reuse])
    plans = {"fr": fr, "en": en, "safety": safety}
    for k, value in plans.items():
        write_json(state / (names[k] + "-plan.json"), value)
    baseline = signed({"debate_id": debate_id, "work_id": work_id,
                       "release": {"release_copy_tree_sha256": full_tree_sha256(root)}}, "baseline_sha256")
    snapshots = [{"language": "en", "page_id": primary_id, "title": "Should we agree?", "operation": "create",
                  "exists": False, "revision_id": None, "remote_sha256": None}]
    snapshots += [{"language": "fr", "page_id": r["page_id"], "title": r["title"], "operation": "skip",
                   "exists": True, "revision_id": r["observed_revision_id"], "remote_sha256": r["remote_sha256"]}
                  for r in fr_ops["skip"]]
    preflight = signed({"status": "ready", "remote_write_authorized": False, "remote_write_performed": False,
                        "translation_scope": publication_binding(pop), "remote_snapshots": snapshots,
                        "selected_reuse_snapshots": [{"language": "en", "page_id": "A0001",
                            "title": "An actual argument", "operation": "reuse_existing", "exists": True,
                            "revision_id": 5, "remote_sha256": sha_text(EN_ARGUMENT)}],
                        "english_plan_sha256": en["plan_sha256"], "french_plan_sha256": fr["plan_sha256"],
                        "safety_plan_sha256": safety["plan_sha256"]}, "preflight_sha256")
    preparation = signed({"debate_id": debate_id, "work_id": work_id, "status": "publication_prepared",
                          "remote_write_authorized": False, "remote_write_performed": False,
                          "baseline_sha256": baseline["baseline_sha256"], "preflight_sha256": preflight["preflight_sha256"],
                          "release_copy_tree_sha256": full_tree_sha256(root),
                          **{k + "_plan_sha256": p["plan_sha256"] for k, p in plans.items()}}, "preparation_sha256")
    authorization = signed({"status": "authorized", "remote_write_authorized": True, "execution_started": True,
                            "baseline_sha256": baseline["baseline_sha256"], "preflight_sha256": preflight["preflight_sha256"]},
                           "authorization_sha256")
    for name, value in (("baseline", baseline), ("preflight", preflight),
                        ("publication-preparation", preparation), ("authorization", authorization)):
        write_json(state / (name + ".json"), value)
    return root, state, pop, plans, configs


def test_selected_pair_rejects_resealed_omitted_candidate_and_reuse_drift(tmp_path, monkeypatch):
    root, _, pop, plans, _ = fixture(tmp_path, monkeypatch)
    reuse = selected.verify_selected_pair(root, pop, plans["safety"], plans["en"], plans["fr"])
    assert reuse["A0001"]["english_revision_id"] == 5
    wrong = copy.deepcopy(plans["fr"])
    wrong["operations"]["skip"].pop()
    signed(wrong)
    with pytest.raises(selected.SelectedPublicationError, match="exact selected pages"):
        selected.verify_selected_pair(root, pop, plans["safety"], plans["en"], wrong)
    wrong = copy.deepcopy(plans["safety"])
    wrong["state_source"]["selected_reuse_observations"][0]["observation"]["revision_id"] = 6
    signed(wrong)
    with pytest.raises(selected.SelectedPublicationError, match="Unverified reused English"):
        selected.verify_selected_pair(root, pop, wrong, plans["en"], plans["fr"])


def test_paired_authorization_requires_english_receipt_and_fresh_public_read(tmp_path, monkeypatch):
    root, state, pop, plans, configs = fixture(tmp_path, monkeypatch)
    assert selected.verify_selected_transaction(tmp_path, root, state / "english-publication-config.json",
                                                configs["en"], plans["en"], language="en")
    with pytest.raises(selected.SelectedPublicationError, match="english-publication-receipt"):
        selected.verify_selected_transaction(tmp_path, root, state / "french-update-config.json",
                                             configs["fr"], plans["fr"], language="fr")
    write_json(state / "english-publication-receipt.json",
               signed({"status": "published", "plan_sha256": plans["en"]["plan_sha256"]}, "receipt_sha256"))
    tx = selected.verify_selected_transaction(tmp_path, root, state / "french-update-config.json",
                                               configs["fr"], plans["fr"], language="fr")
    client = AnonymousFake()
    report = selected.verify_public_english_before_french(tx, client=client)
    assert report["status"] == visibility.ENGLISH_VERIFIED
    assert report["english_pages_verified"] == 2 and report["french_links_checked"] == 0
    assert all(call[1] == "en" for call in client.calls)
    assert not report["bilingual_publication_verified"]
    assert (state / "public-english-before-french.json").is_file()
    class Changed(AnonymousFake):
        def pages(self, language, titles):
            result = super().pages(language, titles)
            if "An actual argument" in result:
                result["An actual argument"]["revision_id"] = 6
            return result
    with pytest.raises(selected.SelectedPublicationError, match="English public verification incomplete"):
        selected.verify_public_english_before_french(tx, client=Changed())
    with pytest.raises(selected.SelectedPublicationError, match="paired final configuration"):
        selected.verify_selected_transaction(tmp_path, root, tmp_path / "direct-config.json",
                                             configs["fr"], plans["fr"], language="fr")


def test_prior_inventory_preserves_omitted_signed_rows_and_rejects_collisions():
    old = {"page_id": "E", "canonical_title": "Historical", "page_type": "argument",
           "revision_id": 12, "content_sha256": "a"*64, "status": "published"}
    fresh = {**old, "page_id": "A", "canonical_title": "Current", "revision_id": 15}
    prior = signed({"debate_id": "demo", "language": "fr", "pages": [old]}, "state_sha256")
    result = selected.preserve_prior_inventory(prior, [fresh], debate_id="demo", language="fr", selected_ids={"A"})
    assert result == [fresh, old] and result[1] == prior["pages"][0]
    with pytest.raises(selected.SelectedPublicationError, match="historical page title"):
        selected.preserve_prior_inventory(prior, [{**fresh, "canonical_title": "Historical"}],
                                          debate_id="demo", language="fr", selected_ids={"A"})
    with pytest.raises(selected.SelectedPublicationError, match="Incomplete fresh"):
        selected.preserve_prior_inventory(prior, [], debate_id="demo", language="fr", selected_ids={"A"})


def test_standalone_signed_pair_checks_arguments_without_a_debate(tmp_path, monkeypatch):
    root, state, pop, plans, configs = fixture(tmp_path, monkeypatch, standalone=True)
    reuse = selected.verify_selected_pair(root, pop, plans["safety"], plans["en"], plans["fr"])
    assert reuse["A0001"]["english_revision_id"] == 5
    write_json(state / "english-publication-receipt.json",
               signed({"status": "published", "plan_sha256": plans["en"]["plan_sha256"]}, "receipt_sha256"))
    tx = selected.verify_selected_transaction(tmp_path, root, state / "french-update-config.json",
                                               configs["fr"], plans["fr"], language="fr")
    client = AnonymousFake()
    client.pages_by_language["en"]["Should we agree?"] = (root / "output/en/A0002.wiki").read_text(encoding="utf-8")
    client.pages_by_language["fr"]["Faut-il être d'accord ?"] = (root / "output/fr/A0002.wiki").read_text(encoding="utf-8")
    report = selected.verify_public_english_before_french(tx, client=client)
    assert report["status"] == visibility.ENGLISH_VERIFIED
    assert report["publication_scope"] == "standalone"
    assert report["public_debate_url"] is None
    assert report["public_debate_verified"] is False
    assert report["english_pages_verified"] == 2
    assert len(report["public_argument_urls"]) == 2
    assert report["french_links_checked"] == 0
    assert all(call[1] == "en" for call in client.calls)

    class Changed(AnonymousFake):
        def pages(self, language, titles):
            result = super().pages(language, titles)
            if language == "en" and "An actual argument" in result:
                result["An actual argument"]["revision_id"] = 6
            return result

    changed = Changed()
    changed.pages_by_language["en"]["Should we agree?"] = client.pages_by_language["en"]["Should we agree?"]
    with pytest.raises(selected.SelectedPublicationError, match="English public verification incomplete"):
        selected.verify_public_english_before_french(tx, client=changed)

    wrong = copy.deepcopy(plans["fr"])
    wrong["operations"]["skip"].append({"language": "fr", "page_id": "demo", "page_type": "debate"})
    signed(wrong)
    with pytest.raises(selected.SelectedPublicationError, match="exact selected pages"):
        selected.verify_selected_pair(root, pop, plans["safety"], plans["en"], wrong)
