import json
from dataclasses import asdict
from pathlib import Path

from wikidebia_final_publication import _english_config
from wikidebia_publish import GenericPublisher


class DummyAdapter:
    pass


def _write_json(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def test_final_publication_english_config_carries_validator_fingerprint_path(tmp_path: Path, monkeypatch):
    project = tmp_path
    debate_id = "debat_test"
    corpus = project / "corpus" / debate_id
    source = corpus / "output/en/debate/debate.wiki"
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_text("{{Debate|topic=Test|wikipedia-articles={{Wikipedia article|page=Test}}|pro-arguments=|con-arguments=|sections=Society|keywords=test}}\n", encoding="utf-8")
    _write_json(corpus / "manifest.json", {
        "debate_id": debate_id,
        "translation_status": {"en": "ready"},
        "pages": [{
            "language": "fr",
            "page_id": "D0000",
            "page_type": "debate",
            "canonical_title": "Débat test",
            "file_path": "output/fr/debate/debate.wiki",
            "page_origin": "preexisting",
        }, {
            "language": "en",
            "page_id": "D0000",
            "page_type": "debate",
            "canonical_title": "Test debate",
            "file_path": "output/en/debate/debate.wiki",
            "page_origin": "new",
        }],
    })
    validator = project / "validator"
    validator.mkdir()
    (validator / "fingerprint.txt").write_text("validator\n", encoding="utf-8")
    run_dir = project / ".state/final-publication" / debate_id / "EDIT-1"
    run_dir.mkdir(parents=True)

    config_path, config = _english_config(project, debate_id, corpus, run_dir)
    assert config["validator"]["fingerprint_path"] == str(validator)
    assert config["validator"]["max_warnings"] == 0

    publisher = GenericPublisher(config, DummyAdapter(), config_path)
    fingerprints = publisher._package_fingerprints()
    assert len(fingerprints["validator_fingerprint"]) == 64

    # A producer-only upgrade must retain the original ordinary plan and
    # consent, rather than rebuilding the whole bilingual preflight.
    import importlib
    from wikidebia_publish import sha_object
    from wikidebia_release_info import PUBLICATION_PLAN_SCHEMA, PUBLICATION_PLAN_SCHEMA_VERSION
    final = importlib.import_module("wikidebia_final_publication")
    action = asdict(publisher._plan_row(publisher._selected_pages()[0], remote_snapshot=(False, None, "")))
    plan = {
        "schema": PUBLICATION_PLAN_SCHEMA, "schema_version": PUBLICATION_PLAN_SCHEMA_VERSION,
        "publication_profile": publisher.publication_profile,
        "debate_id": debate_id, "operation_id": publisher.operation["id"],
        "operation_kind": "full_page",
        "package_fingerprints": fingerprints, "actions": [action], "blockers": [],
        "change_tags": publisher.tags, "translation_change_tag": publisher.translation_tag,
        "edit_summaries": publisher.operation["edit_summaries"],
    }
    plan["plan_sha256"] = sha_object(plan)
    (validator / "fingerprint.txt").write_text("new validator\n", encoding="utf-8")
    upgraded = publisher._package_fingerprints()
    assert upgraded != fingerprints
    assert publisher._can_reuse_final_plan_after_upgrade(plan, upgraded)
    assert not publisher._can_reuse_final_plan_after_upgrade(
        plan, {**upgraded, "config_sha256": "0" * 64})
    changed = {**plan, "actions": [{**action, "desired_sha256": "0" * 64}]}
    changed["plan_sha256"] = sha_object({k: v for k, v in changed.items() if k != "plan_sha256"})
    assert not publisher._can_reuse_final_plan_after_upgrade(changed, upgraded)
    plans = {"en_plan": plan, "en_config": config, "en_config_path": config_path}
    preflight, authorization = {"preflight_sha256": "a" * 64}, {"authorization_sha256": "b" * 64}
    monkeypatch.setattr(final, "build_adapter", lambda *args: DummyAdapter())
    monkeypatch.setattr(final, "GenericPublisher", lambda *args: publisher)
    def unexpected(*args, **kwargs):
        raise AssertionError("an implementation-only upgrade must not rebuild the plan or preflight")
    monkeypatch.setattr(final, "_plan_migration", unexpected)
    assert final._migrate_english_plan_after_kit_change(
        project, debate_id, corpus, run_dir, {}, plans, preflight, authorization
    ) == (plans, preflight, authorization)
    # Check that the actual writer accepts the retained plan, while still
    # reaching the independent paired-authorization check.
    checked = []
    monkeypatch.setattr(publisher, "_assert_paired_translation_authorization", lambda value: checked.append(value))
    publisher._verify_plan(plan, plan["plan_sha256"])
    assert checked == [plan]
