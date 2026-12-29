"""Exercise the actual shared publisher against a simulated existing EN wiki."""
from pathlib import Path
import copy

import pytest

import wikidebia_occurrence_adoption as adoption
import wikidebia_occurrence_publication as publication
import wikidebia_occurrence_packet as packet
from wikidebia_corpus_build import write_json
from wikidebia_publish import GenericPublisher, PublicationError, RevisionConflict
from wikidebia_translation_relevance import RelevanceError, _digest, _read
from test_occurrence_packet import sealed


class Adapter:
    def __init__(self, client):
        self.client = client
        self.language = None
        self.writes = []
        self.revisions = {}

    def open_language(self, language, user):
        assert language == "en"
        self.language = language

    def close_language(self):
        self.language = None

    def assert_identity(self, user):
        assert user == "ChatGPT"

    def user_rights(self):
        return {"edit"}

    def available_change_tags(self):
        return {"chatgpt"}

    def read_page(self, title):
        row = self.client.data[self.language][title]
        return True, row["revision_id"], row["text"]

    def read_pages(self, titles):
        return {title: self.read_page(title) for title in titles}

    def read_revision(self, title, revision):
        return self.revisions.get((title, revision))

    def write_page(self, **kwargs):
        self.writes.append(kwargs)
        title = kwargs["title"]
        exists, revision, _ = self.read_page(title)
        assert exists and kwargs["create_only"] is False
        assert kwargs["base_revision_id"] == revision
        new = revision + 1
        self.client.add("en", title, kwargs["text"], new)
        self.revisions[(title, new)] = {
            "parent_id": revision, "text": kwargs["text"], "user": kwargs["expected_user"],
            "summary": kwargs["summary"], "tags": kwargs["tags"],
        }
        return new


@pytest.fixture
def setup(tmp_path, monkeypatch):
    inputs, normalization, client, receipt = sealed()
    preview = receipt["preview"]["preview_sha256"]

    def html(language, title):
        assert language == "en" and title == "English B"

    monkeypatch.setattr(client, "html", html, raising=False)
    workspace = tmp_path / ".state/editorial-workspaces/test/WORK-TEST"
    packet_root = workspace / "occurrence-insertion-packets" / preview
    packet_root.mkdir(parents=True)
    artifact = packet._materialize(packet_root, receipt, inputs, normalization)
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "validator/src"))
    from wikidebia_validator.occurrence_packet import validate_packet

    def verify(root, target, expected):
        assert validate_packet(target)["packet_sha256"] == expected

    monkeypatch.setattr(publication, "_verify_packet", verify)
    monkeypatch.setattr(adoption, "_validated_inputs",
                        lambda *args: (workspace, {}, inputs, normalization))
    # The shared publisher's immediate-before-write check uses the ordinary
    # fresh verifier; inject the same public fixture without weakening it.
    real_fresh = adoption.verify_fresh_insertion

    def fresh(root, proof, **kwargs):
        return real_fresh(root, proof, client=client)

    monkeypatch.setattr(adoption, "verify_fresh_insertion", fresh)
    monkeypatch.setattr(publication, "verify_fresh_insertion", fresh)
    (tmp_path / "validator").mkdir()
    (tmp_path / "validator/version.txt").write_text("fixture")
    write_json(tmp_path / "config/wikidebia.local.json", {
        "verification_attempts": 1, "verification_delay_seconds": 0, "write_delay_seconds": 0,
    })
    prior = {
        "state_version": "wikidebia-published-state-1.0", "debate_id": "test", "language": "en",
        "corpus_version": "published-version", "source_manifest_sha256": "1" * 64, "plan_sha256": "2" * 64,
        "pages": [
            {"page_id": "B", "page_type": "argument", "canonical_title": "English B",
             "revision_id": 42, "content_sha256": artifact["page"]["observed_sha256"], "status": "published"},
            {"page_id": "unrelated", "page_type": "argument", "canonical_title": "Unrelated published argument",
             "revision_id": 91, "content_sha256": "3" * 64, "status": "published", "extra_provenance": "keep"},
        ],
    }
    prior["state_sha256"] = _digest(prior)
    latest = tmp_path / ".state/published/test/en/latest.json"
    write_json(latest, prior)
    french = tmp_path / ".state/published/test/fr/latest.json"
    write_json(french, {"historical": "untouched"})
    directory = tmp_path / ".state/occurrence-publication/test/WORK-TEST" / preview
    adapter = Adapter(client)

    def run(confirm=None):
        return publication.run_publication(tmp_path, "test", "WORK-TEST", preview,
                                           confirm_preflight_sha256=confirm, adapter=adapter, client=client)

    return tmp_path, packet_root, directory, artifact, prior, latest, french, client, adapter, run


def test_full_shared_publisher_transaction_and_idempotent_resume(setup):
    root, _, directory, artifact, prior, latest, french, client, adapter, run = setup
    fr_bytes = french.read_bytes()
    preflight = run()
    assert preflight["status"] == "ready" and not preflight["remote_write_authorized"]
    assert run() == preflight
    assert _read(latest) == prior and adapter.writes == []
    assert not (directory / "authorization.json").exists()
    with pytest.raises(PublicationError, match="Confirm the exact"):
        run("0" * 64)
    assert not (directory / "authorization.json").exists()
    result = run(preflight["preflight_sha256"])
    assert result["status"] == "published" and result["public_verified"]
    assert len(adapter.writes) == 1
    assert adapter.writes[0]["title"] == artifact["page"]["title"]
    assert adapter.writes[0]["base_revision_id"] == 42
    assert adapter.writes[0]["tags"] == ["chatgpt"]
    assert adapter.writes[0]["summary"] == "Addition of objection: Contextual label"
    state = _read(latest)
    assert state["previous_state_sha256"] == prior["state_sha256"]
    assert state["source_manifest_sha256"] == prior["source_manifest_sha256"]
    assert state["freshly_verified_page_ids"] == ["B"]
    assert state["pages"][1] == prior["pages"][1]
    assert state["pages"][0]["revision_id"] == 43
    assert state["pages"][0]["content_sha256"] == artifact["page"]["proposed_sha256"]
    assert french.read_bytes() == fr_bytes
    assert run(preflight["preflight_sha256"]) == result
    assert len(adapter.writes) == 1
    assert _read(latest) == state


def test_state_drift_blocks_before_authorization(setup):
    _, _, directory, _, prior, latest, _, _, adapter, run = setup
    preflight = run()
    changed = copy.deepcopy(prior)
    changed["pages"][1]["revision_id"] += 1
    changed["state_sha256"] = _digest({k:v for k,v in changed.items() if k != "state_sha256"})
    write_json(latest, changed)
    with pytest.raises(PublicationError, match="state changed"):
        run(preflight["preflight_sha256"])
    assert adapter.writes == [] and not (directory / "authorization.json").exists()


def test_dependency_drift_blocks_after_preflight(setup):
    _, _, directory, _, prior, latest, _, client, adapter, run = setup
    preflight = run()
    client.data["en"]["English D"]["revision_id"] += 1
    with pytest.raises(RelevanceError, match="changed after review"):
        run(preflight["preflight_sha256"])
    assert _read(latest) == prior and adapter.writes == []
    assert not (directory / "authorization.json").exists()


def test_public_verification_interruption_resumes_without_second_write(setup, monkeypatch):
    _, _, directory, _, prior, latest, _, client, adapter, run = setup
    preflight = run()
    read = publication._read_pages

    def unavailable(*args):
        raise PublicationError("Simulated public verification unavailable")

    monkeypatch.setattr(publication, "_read_pages", unavailable)
    with pytest.raises(PublicationError, match="public verification unavailable"):
        run(preflight["preflight_sha256"])
    assert len(adapter.writes) == 1 and _read(latest) == prior
    assert (directory / "authorization.json").is_file()
    assert not (directory / "final-receipt.json").exists()
    monkeypatch.setattr(publication, "_read_pages", read)
    result = run(preflight["preflight_sha256"])
    assert result["public_verified"] and len(adapter.writes) == 1


def test_unrelated_equivalent_edit_is_not_adopted_on_resume(setup, monkeypatch):
    _, _, directory, _, prior, latest, _, client, adapter, run = setup
    preflight = run()
    monkeypatch.setattr(publication, "_read_pages",
                        lambda *args: (_ for _ in ()).throw(PublicationError("Interrupted")))
    with pytest.raises(PublicationError, match="Interrupted"):
        run(preflight["preflight_sha256"])
    adapter.revisions[("English B", 43)]["user"] = "Another editor"
    with pytest.raises(RevisionConflict, match="Reprise d'insertion non attestée"):
        run(preflight["preflight_sha256"])
    assert _read(latest) == prior and len(adapter.writes) == 1


def test_requires_existing_attested_parent_and_no_generic_profile_bypass(setup):
    root, _, directory, _, prior, latest, _, _, adapter, run = setup
    preflight = run()
    config_path = directory / "english-publication-config.json"
    with pytest.raises(PublicationError):
        GenericPublisher(_read(config_path), adapter, config_path)
    assert adapter.writes == []
    latest.unlink()
    with pytest.raises(RelevanceError, match="Missing insertion evidence"):
        run(preflight["preflight_sha256"])


def test_untracked_reused_parent_adopts_only_one_inventory_row(setup):
    _, _, directory, artifact, prior, latest, french, client, adapter, run = setup
    prior["pages"] = [prior["pages"][1]]
    prior["state_sha256"] = _digest({k:v for k,v in prior.items() if k != "state_sha256"})
    write_json(latest, prior)
    before_fr = french.read_bytes()
    preflight = run()
    assert preflight["parent_adoption"]["page_id"] == "B"
    assert preflight["parent_adoption"]["revision_id"] == 42
    assert preflight["parent_adoption"]["attestation_origin"] == "reviewed_public_equivalence"
    assert _read(latest) == prior and adapter.writes == []
    result = run(preflight["preflight_sha256"])
    assert result["public_verified"] and len(adapter.writes) == 1
    state = _read(latest)
    assert state["pages"][1:] == prior["pages"]
    assert state["pages"][0]["revision_id"] == 43
    assert state["pages"][0]["content_sha256"] == artifact["page"]["proposed_sha256"]
    assert state["freshly_verified_page_ids"] == ["B"]
    assert french.read_bytes() == before_fr
    assert run(preflight["preflight_sha256"]) == result
    assert len(adapter.writes) == 1


@pytest.mark.parametrize("collision", ["different_id", "stale_revision"])
def test_parent_adoption_never_overrides_conflicting_inventory(setup, collision):
    _, _, directory, _, prior, latest, _, _, adapter, run = setup
    if collision == "different_id":
        prior["pages"][0]["page_id"] = "other-identity"
    else:
        prior["pages"][0]["revision_id"] -= 1
    prior["state_sha256"] = _digest({k:v for k,v in prior.items() if k != "state_sha256"})
    write_json(latest, prior)
    with pytest.raises(PublicationError, match="another published page|differs from sealed"):
        run()
    assert _read(latest) == prior and adapter.writes == []
    assert not (directory / "authorization.json").exists()


def test_resume_after_kit_upgrade_preserves_exact_approved_plan(setup, monkeypatch):
    root, _, directory, _, prior, latest, _, _, adapter, run = setup
    preflight = run()
    # Interrupt after the remote mutation, before recording the new state.
    read = publication._read_pages
    monkeypatch.setattr(publication, "_read_pages",
                        lambda *args: (_ for _ in ()).throw(PublicationError("Interrupted")))
    with pytest.raises(PublicationError, match="Interrupted"):
        run(preflight["preflight_sha256"])
    assert len(adapter.writes) == 1 and _read(latest) == prior
    filenames = ("authorization.json", "baseline.json", "english-publication-config.json",
                 "english-publication-plan.json", "preflight.json")
    saved = {name: (directory / name).read_bytes() for name in filenames}
    monkeypatch.setattr(publication, "_read_pages", read)
    # Simulate both a producer version change and implementation fingerprint
    # changes, while keeping the same stable operation and packet.
    (root / "validator/version.txt").write_text("new validator")
    make_config = publication._config

    def upgraded(*args):
        return {**make_config(*args), "kit_version": "999.0.0"}

    monkeypatch.setattr(publication, "_config", upgraded)
    fingerprint = publication.ExistingInsertionPublisher._package_fingerprints

    def upgraded_fingerprints(self):
        return {**fingerprint(self), "kit_script_sha256": "9" * 64,
                "occurrence_publication_sha256": "8" * 64}

    monkeypatch.setattr(publication.ExistingInsertionPublisher, "_package_fingerprints", upgraded_fingerprints)
    result = run(preflight["preflight_sha256"])
    assert result["public_verified"] and len(adapter.writes) == 1
    assert {name: (directory / name).read_bytes() for name in filenames} == saved


def test_new_implementation_cannot_reinterpret_historical_action(setup, monkeypatch):
    _, _, directory, _, prior, latest, _, _, adapter, run = setup
    preflight = run()
    original = publication.ExistingInsertionPublisher._plan_row

    def changed(self, *args, **kwargs):
        from dataclasses import replace
        return replace(original(self, *args, **kwargs), classification="different_semantics")

    monkeypatch.setattr(publication.ExistingInsertionPublisher, "_plan_row", changed)
    with pytest.raises(PublicationError, match="no longer matches"):
        run(preflight["preflight_sha256"])
    assert _read(latest) == prior and adapter.writes == []
    assert not (directory / "authorization.json").exists()


def test_upgrade_does_not_allow_operational_config_or_source_change(setup, monkeypatch):
    root, _, directory, _, prior, latest, _, _, adapter, run = setup
    preflight = run()
    settings = root / "config/wikidebia.local.json"
    changed = _read(settings)
    changed["expected_users"] = {"en": "OtherUser"}
    write_json(settings, changed)
    with pytest.raises(PublicationError, match="Unexpected occurrence publication configuration"):
        run(preflight["preflight_sha256"])
    assert _read(latest) == prior and adapter.writes == []
    assert not (directory / "authorization.json").exists()


def test_management_publication_dispatch(tmp_path, monkeypatch):
    import wikidebia_manage as manage
    calls = []

    def dispatch(root, debate_id, **kwargs):
        calls.append(kwargs)
        return 0

    monkeypatch.setattr(manage, "corpus_workspace_occurrence_insertion", dispatch)
    assert manage.main(["--root", str(tmp_path), "corpus-workspace-occurrence-insertion",
                        "test", "--work-id", "WORK-TEST", "--publication-from-preview-sha256", "a" * 64,
                        "--confirm-preflight-sha256", "b" * 64]) == 0
    assert calls[0]["publication_from_preview_sha256"] == "a" * 64
    assert calls[0]["confirm_preflight_sha256"] == "b" * 64

def test_without_any_inventory_keeps_only_scoped_attestation(setup):
    _, _, directory, artifact, _, latest, french, client, adapter, run = setup
    latest.unlink()
    latest.parent.rmdir()
    before_fr = french.read_bytes()
    preflight = run()
    assert preflight["inventory_mode"] == publication.SCOPED_MODE
    assert preflight["complete_inventory"] is False
    assert preflight["parent_adoption"]["revision_id"] == 42
    assert _read(directory / "baseline.json")["published_state"] is None
    assert run() == preflight
    assert not latest.exists() and adapter.writes == []
    result = run(preflight["preflight_sha256"])
    assert result["public_verified"] and result["complete_inventory"] is False
    assert len(adapter.writes) == 1
    assert not latest.exists() and french.read_bytes() == before_fr
    state = _read(directory / publication.SCOPED_STATE_NAME)
    receipt = _read(directory / "publication-receipt.json")
    assert state["state_version"] == publication.SCOPED_STATE
    assert state["complete_inventory"] is False and state["previous_state_sha256"] is None
    assert state["state_sha256"] == result["published_state_sha256"]
    assert state["receipt_sha256"] == receipt["receipt_sha256"]
    assert len(state["pages"]) == 1
    assert state["pages"][0]["page_id"] == "B" and state["pages"][0]["revision_id"] == 43
    assert state["pages"][0]["content_sha256"] == artifact["page"]["proposed_sha256"]
    assert run(preflight["preflight_sha256"]) == result
    assert len(adapter.writes) == 1


def test_new_inventory_after_absence_preflight_blocks(setup):
    _, _, directory, _, prior, latest, _, _, adapter, run = setup
    latest.unlink()
    preflight = run()
    write_json(latest, prior)
    with pytest.raises(PublicationError, match="inventory appeared"):
        run(preflight["preflight_sha256"])
    assert adapter.writes == [] and _read(latest) == prior
    assert not (directory / "authorization.json").exists()


def test_missing_latest_with_history_is_not_an_empty_inventory(setup):
    _, _, _, _, prior, latest, _, _, adapter, run = setup
    latest.unlink()
    write_json(latest.parent / "historical.json", prior)
    with pytest.raises(PublicationError, match="pointer missing but history exists"):
        run()
    assert adapter.writes == []


def test_missing_latest_symlink_is_not_absence(setup):
    _, _, _, _, _, latest, _, _, adapter, run = setup
    latest.unlink()
    latest.symlink_to(latest.parent / "missing.json")
    with pytest.raises(PublicationError, match="Unsafe English inventory pointer"):
        run()
    assert adapter.writes == []


def test_no_inventory_resume_after_public_verification_interruption(setup, monkeypatch):
    _, _, directory, _, _, latest, _, _, adapter, run = setup
    latest.unlink()
    preflight = run()
    read = publication._read_pages
    monkeypatch.setattr(publication, "_read_pages",
                        lambda *args: (_ for _ in ()).throw(PublicationError("Interrupted")))
    with pytest.raises(PublicationError, match="Interrupted"):
        run(preflight["preflight_sha256"])
    assert len(adapter.writes) == 1 and not latest.exists()
    assert not (directory / publication.SCOPED_STATE_NAME).exists()
    monkeypatch.setattr(publication, "_read_pages", read)
    result = run(preflight["preflight_sha256"])
    assert result["public_verified"] and len(adapter.writes) == 1 and not latest.exists()
