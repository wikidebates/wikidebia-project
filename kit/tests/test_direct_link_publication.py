"""Exercise detached link-only publication through the real shared publisher."""
from copy import deepcopy
from types import SimpleNamespace
from urllib.parse import quote

import pytest

import wikidebia_direct_link_publication as publication
import wikidebia_direct_links as links
from wikidebia_corpus_build import write_json
from wikidebia_publish import GenericPublisher, PublicationError
from wikidebia_direct_page_evidence import DirectPageError as RelevanceError, _digest, _read
from wikidebia_translation_request import _declared_target, _page_type
from test_direct_links import setup as review_setup
from detached_fake_adapter import Adapter as EnglishAdapter


class Adapter(EnglishAdapter):
    def open_language(self, language, user):
        assert language == "fr"
        self.language = language

    def write_page(self, **kwargs):
        self.writes.append(kwargs)
        title = kwargs["title"]
        exists, revision, _ = self.read_page(title)
        assert exists and kwargs["create_only"] is False
        assert kwargs["base_revision_id"] == revision and self.language == "fr"
        new = revision + 1
        self.client.add("fr", title, kwargs["text"], new)
        self.revisions[(title, new)] = {
            "parent_id": revision, "text": kwargs["text"], "user": kwargs["expected_user"],
            "summary": kwargs["summary"], "tags": kwargs["tags"],
        }
        return new


@pytest.fixture
def setup(tmp_path):
    client, saved, review = review_setup()

    def html(language, title):
        if language == "en":
            return SimpleNamespace(links=[])
        target = _declared_target(_page_type(client.data["fr"][title]["text"], "fr")[1])
        return SimpleNamespace(links=["https://en.wikidebates.org/wiki/" + quote(target.replace(" ", "_"))]
                               if target else [])

    client.html = html
    preview = links.preview_links(saved, review, client=client)
    adapter = Adapter(client)
    (tmp_path / "validator").mkdir()
    (tmp_path / "validator/version.txt").write_text("fixture")
    write_json(tmp_path / "config/wikidebia.local.json", {
        "verification_attempts": 1, "verification_delay_seconds": 0, "write_delay_seconds": 0,
    })
    inventory = tmp_path / ".state/published/other-debate/fr/latest.json"
    write_json(inventory, {"historical": "untouched"})
    directory = tmp_path / ".state/direct-link-publication" / preview["preview_sha256"]

    def run(confirm=None):
        return publication.run_publication(tmp_path, saved, preview,
                                           confirm_preflight_sha256=confirm, adapter=adapter, client=client)

    return tmp_path, client, saved, preview, adapter, directory, inventory, run


def test_link_only_publication_and_replay(setup):
    root, client, _, preview, adapter, directory, inventory, run = setup
    before_en = deepcopy(client.data["en"])
    before_inventory = inventory.read_bytes()
    preflight = run()
    assert preflight["counts"]["french_link_additions"] == 1
    assert not preflight["remote_write_authorized"] and adapter.writes == []
    assert run() == preflight
    with pytest.raises(PublicationError, match="Confirm the exact"):
        run("0" * 64)
    assert not (directory / "authorization.json").exists()
    result = run(preflight["preflight_sha256"])
    assert result["public_verified"] and result["french_link_additions"] == 1
    assert result["english_writes"] == 0 and not result["complete_corpus"]
    assert len(adapter.writes) == 1
    write = adapter.writes[0]
    assert write["title"] == "French B" and write["base_revision_id"] == 42
    assert write["text"] == preview["pages"][1]["after_text"]
    assert write["summary"] == publication.SUMMARY and write["tags"] == ["chatgpt"]
    assert client.data["en"] == before_en and inventory.read_bytes() == before_inventory
    assert list((root / ".state/published").iterdir()) == [inventory.parents[1]]
    assert run(preflight["preflight_sha256"]) == result and len(adapter.writes) == 1
    assert _read(directory / "final-receipt.json") == result


@pytest.mark.parametrize("language,title", [("en", "English B"), ("fr", "French B")])
def test_revision_drift_before_authorization_blocks(setup, language, title):
    _, client, _, _, adapter, directory, _, run = setup
    preflight = run()
    client.data[language][title]["revision_id"] += 1
    with pytest.raises(RelevanceError, match="request changed"):
        run(preflight["preflight_sha256"])
    assert adapter.writes == [] and not (directory / "authorization.json").exists()


def test_interrupted_public_verification_resumes_without_second_write(setup, monkeypatch):
    _, client, _, _, adapter, directory, _, run = setup
    preflight = run()
    html = client.html

    def unavailable(language, title):
        if language == "fr":
            raise PublicationError("French HTML temporarily unavailable")
        return html(language, title)

    monkeypatch.setattr(client, "html", unavailable)
    with pytest.raises(PublicationError, match="HTML temporarily unavailable"):
        run(preflight["preflight_sha256"])
    assert len(adapter.writes) == 1 and (directory / "authorization.json").exists()
    assert not (directory / "final-receipt.json").exists()
    monkeypatch.setattr(client, "html", html)
    assert run(preflight["preflight_sha256"])["public_verified"]
    assert len(adapter.writes) == 1


def test_equivalent_edit_by_other_user_is_not_adopted(setup, monkeypatch):
    _, _, _, _, adapter, directory, _, run = setup
    preflight = run()
    save = publication.DirectLinkPublisher._save_published_state
    monkeypatch.setattr(publication.DirectLinkPublisher, "_save_published_state",
                        lambda *a: (_ for _ in ()).throw(PublicationError("Interrupted")))
    with pytest.raises(PublicationError, match="Interrupted"):
        run(preflight["preflight_sha256"])
    adapter.revisions[("French B", 43)]["user"] = "Other editor"
    monkeypatch.setattr(publication.DirectLinkPublisher, "_save_published_state", save)
    with pytest.raises(PublicationError, match="not the attested"):
        run(preflight["preflight_sha256"])
    assert len(adapter.writes) == 1 and not (directory / "final-receipt.json").exists()


def test_english_change_after_authorization_blocks_before_write(setup, monkeypatch):
    _, client, _, _, adapter, directory, _, run = setup
    preflight = run()
    real = publication._authorization

    def change(*args):
        receipt = real(*args)
        client.data["en"]["English B"]["revision_id"] += 1
        return receipt

    monkeypatch.setattr(publication, "_authorization", change)
    with pytest.raises(PublicationError, match="English target revision changed"):
        run(preflight["preflight_sha256"])
    assert adapter.writes == [] and (directory / "authorization.json").exists()


def test_generic_profile_cannot_execute_and_wrong_approval_refused(setup):
    _, _, _, _, adapter, directory, _, run = setup
    with pytest.raises(PublicationError, match="Prepare the exact"):
        run("0" * 64)
    run()
    path = directory / "publication-config.json"
    with pytest.raises(PublicationError):
        GenericPublisher(_read(path), adapter, path)
    assert adapter.writes == []


def test_rehashed_forged_action_cannot_expand_scope(setup):
    _, _, _, _, adapter, directory, _, run = setup
    preflight = run()
    plan_path = directory / "publication-plan.json"
    plan = _read(plan_path)
    plan["actions"][0]["language"] = "en"
    plan["plan_sha256"] = _digest({k:v for k,v in plan.items() if k != "plan_sha256"})
    write_json(plan_path, plan)
    with pytest.raises(PublicationError):
        run(preflight["preflight_sha256"])
    assert adapter.writes == []


def test_archived_link_preview_can_be_revalidated_after_successful_edit(setup):
    _, _, saved, preview, adapter, _, _, run = setup
    preflight = run()
    run(preflight["preflight_sha256"])
    assert links.verify_archived_preview(saved, preview) == preview
    forged = deepcopy(preview)
    forged["pages"][0]["after_text"] += "unexpected text"
    forged["preview_sha256"] = _digest({k:v for k,v in forged.items() if k != "preview_sha256"})
    with pytest.raises(RelevanceError, match="deterministic delta"):
        links.verify_archived_preview(saved, forged)
    assert len(adapter.writes) == 1


def test_all_existing_links_need_no_adapter_or_authorization(tmp_path):
    from wikidebia_translation_request import prepare_request
    client, _, _ = review_setup()
    client.html = lambda lang, title: SimpleNamespace(links=["https://en.wikidebates.org/wiki/English_A"])
    saved = prepare_request("links", ["French A"], [("French A", "English A")], client=client)
    review = links.prepare_review(saved)
    review.update(reviewer="Editor", reviewed_all=True)
    review["pairs"][0].update(equivalent=True, reason="Equivalent pages")
    preview = links.preview_links(saved, review, client=client)
    result = publication.run_publication(tmp_path, saved, preview, client=client)
    assert result["status"] == "already_present" and result["public_verified"]
    assert result["remote_writes"] == 0 and not (tmp_path / ".state").exists()
