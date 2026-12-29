"""Exercise detached insertion review and shared revision-bound publication."""
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
import json

import pytest

import wikidebia_direct_insertion as insertion
import wikidebia_direct_insertion_publication as publication
import wikidebia_translation_request as request
from wikidebia_corpus_build import write_json
from wikidebia_publish import GenericPublisher, PublicationError
from wikidebia_direct_page_evidence import DirectPageError as RelevanceError, _digest, _read
from detached_fake_adapter import Adapter
from test_translation_request import fixture, linked


def scenario(*, argument_parent=True, already_present=False):
    client = fixture()
    parent_fr, parent_en = ("French A", "English A") if argument_parent else ("Parent FR", "Parent EN")
    if argument_parent:
        client.add("fr", parent_fr, "{{Argument|résumé=A|interlangue=" + linked(parent_en)
                   + "|objections={{Objection|page=French B|titre-affiché=Opposition}}}}")
        client.add("en", parent_en, "{{Argument|summary=A|custom=Preserve me}}")
        client.add("en", "Other EN", "{{Debate|topic=Other|pro-arguments="
                   "{{Pro argument|page=English A|displayed-title=A in another debate}}}}")
        client.backlink_titles[parent_en] = ["Other EN"]
    client.add("en", "English B", "{{Argument|summary=B|justifications="
               "{{Justification|page=English D|displayed-title=Reason}}}}")
    client.add("en", "English D", "{{Argument|summary=Further reason}}")
    client.html_calls = []
    client.html = lambda lang, title: client.html_calls.append((lang, title)) or SimpleNamespace(links=[])
    if already_present:
        parameter = "objections" if argument_parent else "con-arguments"
        kind = "argument" if argument_parent else "debate"
        text = client.data["en"][parent_en]["text"]
        patch = insertion.additive_splice(text, kind, parameter, "English B", "Opposition")
        client.add("en", parent_en, patch["text"])
    saved = request.prepare_request("insertion", [parent_fr, "French B"],
                                    [("French B", "English B")], client=client)
    return client, saved


def reviewed(client, saved):
    review = insertion.prepare_review(saved, client=client)
    assert not review["reviewed_all"]
    review.update(translated_label="Opposition", same_argumentative_function=True,
                  page_wide_impact_reviewed=True, reviewed_all=True, reviewer="Editor",
                  reason="Same opposition in the published French and English contexts")
    for decision in review["equivalences"]:
        decision.update(equivalent=True, reason="Identical proposition and reasoning")
    return review


@pytest.mark.parametrize("argument_parent", [True, False])
def test_review_exact_delta_and_population(argument_parent):
    client, saved = scenario(argument_parent=argument_parent)
    review = reviewed(client, saved)
    context = review["context"]
    assert context["relation"]["relation"] == ("objection" if argument_parent else "con")
    assert [row["title"] for row in context["descendants"]] == ["English B", "English D"]
    if argument_parent:
        assert context["parent_backlinks"][0]["direct_argumentative_uses"] == [
            {"parameter": "pro-arguments", "label": "A in another debate"}]
    before = deepcopy(client.data)
    preview = insertion.preview_insertion(saved, review, client=client)
    row = preview["pages"][0]
    assert preview["counts"] == {"english_relation_additions": 1, "already_present": 0, "french_writes": 0}
    assert row["before_text"] == before["en"][row["title_en"]]["text"]
    assert row["after_text"].replace(
        "\n|" + context["english_parameter"] + "={{"
        + ("Objection" if argument_parent else "Con argument")
        + "\n|page=English B\n|displayed-title=Opposition\n}}\n", "", 1) == row["before_text"]
    assert not preview["publication_authorized"] and preview["remote_writes"] == 0
    assert insertion.verify_preview(saved, preview, client=client) == preview
    assert insertion.verify_archived_preview(saved, preview) == preview
    assert client.data == before


@pytest.mark.parametrize("field", ["equivalent", "reviewed_all", "same_argumentative_function",
                                     "page_wide_impact_reviewed", "source"])
def test_review_cannot_skip_editorial_decisions(field):
    client, saved = scenario()
    review = reviewed(client, saved)
    if field == "equivalent":
        review["equivalences"][1]["equivalent"] = False
    elif field == "source":
        review["context"]["pairs"][1]["english"]["revision_id"] += 1
    else:
        review[field] = False
    with pytest.raises(RelevanceError):
        insertion.preview_insertion(saved, review, client=client)


def test_child_not_yet_translated_requires_separate_translation():
    client = fixture()
    saved = request.prepare_request("insertion", ["Parent FR", "French B"], client=client)
    with pytest.raises(RelevanceError, match="Child translation not yet publicly available"):
        insertion.prepare_review(saved, client=client)


@pytest.mark.parametrize("title", ["English D", "Other EN"])
def test_review_rejects_changed_descendant_or_backlink(title):
    client, saved = scenario()
    review = reviewed(client, saved)
    client.data["en"][title]["revision_id"] += 1
    with pytest.raises(RelevanceError, match="dependencies changed"):
        insertion.preview_insertion(saved, review, client=client)


def test_cycle_is_refused_before_review():
    client, saved = scenario()
    client.add("en", "English D", "{{Argument|summary=D|objections="
               "{{Objection|page=English A|displayed-title=Back to parent}}}}")
    with pytest.raises(RelevanceError, match="cycle"):
        insertion.prepare_review(saved, client=client)


def test_archived_forged_delta_refused():
    client, saved = scenario()
    preview = insertion.preview_insertion(saved, reviewed(client, saved), client=client)
    preview["pages"][0]["after_text"] += "unrelated edit"
    preview["preview_sha256"] = _digest({k:v for k,v in preview.items() if k != "preview_sha256"})
    with pytest.raises(RelevanceError, match="deterministic delta"):
        insertion.verify_archived_preview(saved, preview)


def test_independent_delta_validator_runs_in_isolated_process():
    client, saved = scenario()
    preview = insertion.preview_insertion(saved, reviewed(client, saved), client=client)
    root = Path(__file__).resolve().parents[2]
    publication._independent_delta(root, preview)
    preview["pages"][0]["after_text"] += "unrelated edit"
    with pytest.raises(PublicationError, match="Independent occurrence delta validation failed"):
        publication._independent_delta(root, preview)


@pytest.fixture
def setup(tmp_path, monkeypatch):
    client, saved = scenario()
    preview = insertion.preview_insertion(saved, reviewed(client, saved), client=client)
    adapter = Adapter(client)
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "validator/src"))
    from wikidebia_validator.occurrence_packet import verify_delta

    def independent(root, value):
        row = value["pages"][0]
        verify_delta(row["before_text"], row["after_text"], row["page_type"],
                     value["review"]["context"]["relation"]["relation"],
                     row["child_title_en"], value["review"]["translated_label"])

    monkeypatch.setattr(publication, "_independent_delta", independent)
    (tmp_path / "validator").mkdir()
    (tmp_path / "validator/version.txt").write_text("fixture")
    write_json(tmp_path / "config/wikidebia.local.json", {
        "verification_attempts": 1, "verification_delay_seconds": 0, "write_delay_seconds": 0,
    })
    inventory = tmp_path / ".state/published/other-debate/en/latest.json"
    write_json(inventory, {"historical": "untouched"})
    directory = tmp_path / ".state/direct-insertion-publication" / preview["preview_sha256"]

    def run(confirm=None):
        return publication.run_publication(tmp_path, saved, preview,
                                           confirm_preflight_sha256=confirm, adapter=adapter, client=client)

    return tmp_path, client, saved, preview, adapter, directory, inventory, run


def test_detached_insertion_publication_and_replay(setup):
    root, client, _, preview, adapter, directory, inventory, run = setup
    before_fr = deepcopy(client.data["fr"])
    before_en = deepcopy(client.data["en"])
    before_inventory = inventory.read_bytes()
    preflight = run()
    assert preflight["counts"]["english_relation_additions"] == 1
    assert not preflight["remote_write_authorized"] and adapter.writes == []
    assert run() == preflight
    with pytest.raises(PublicationError, match="Confirm the exact"):
        run("0" * 64)
    assert not (directory / "authorization.json").exists()
    result = run(preflight["preflight_sha256"])
    assert result["public_verified"] and result["english_relation_additions"] == 1
    assert result["french_writes"] == 0 and not result["complete_corpus"]
    assert len(adapter.writes) == 1
    write = adapter.writes[0]
    assert write["title"] == "English A" and write["base_revision_id"] == 42
    assert write["summary"] == "Addition of objection: Opposition" and write["tags"] == ["chatgpt"]
    assert write["text"] == preview["pages"][0]["after_text"]
    assert client.data["fr"] == before_fr
    assert {k:v for k,v in client.data["en"].items() if k != "English A"} == {
        k:v for k,v in before_en.items() if k != "English A"}
    assert inventory.read_bytes() == before_inventory
    assert list((root / ".state/published").iterdir()) == [inventory.parents[1]]
    assert run(preflight["preflight_sha256"]) == result and len(adapter.writes) == 1


@pytest.mark.parametrize("language,title", [("fr", "French B"), ("en", "English B"), ("en", "English A")])
def test_page_drift_before_authorization_blocks(setup, language, title):
    _, client, _, _, adapter, directory, _, run = setup
    preflight = run()
    client.data[language][title]["revision_id"] += 1
    with pytest.raises(RelevanceError, match="request changed"):
        run(preflight["preflight_sha256"])
    assert adapter.writes == [] and not (directory / "authorization.json").exists()


def test_descendant_drift_after_authorization_blocks(setup, monkeypatch):
    _, client, _, _, adapter, directory, _, run = setup
    preflight = run()
    real = publication._authorization

    def change(*args):
        receipt = real(*args)
        client.data["en"]["English D"]["revision_id"] += 1
        return receipt

    monkeypatch.setattr(publication, "_authorization", change)
    with pytest.raises(RelevanceError, match="dependencies changed"):
        run(preflight["preflight_sha256"])
    assert adapter.writes == [] and (directory / "authorization.json").exists()


def test_interrupted_public_verification_resumes_without_second_write(setup, monkeypatch):
    _, _, _, _, adapter, directory, _, run = setup
    preflight = run()
    save = publication.DirectInsertionPublisher._save_published_state
    monkeypatch.setattr(publication.DirectInsertionPublisher, "_save_published_state",
                        lambda *a: (_ for _ in ()).throw(PublicationError("Interrupted")))
    with pytest.raises(PublicationError, match="Interrupted"):
        run(preflight["preflight_sha256"])
    assert len(adapter.writes) == 1 and not (directory / "final-receipt.json").exists()
    monkeypatch.setattr(publication.DirectInsertionPublisher, "_save_published_state", save)
    assert run(preflight["preflight_sha256"])["public_verified"]
    assert len(adapter.writes) == 1


def test_equivalent_edit_by_other_user_is_not_adopted(setup, monkeypatch):
    _, _, _, _, adapter, directory, _, run = setup
    preflight = run()
    save = publication.DirectInsertionPublisher._save_published_state
    monkeypatch.setattr(publication.DirectInsertionPublisher, "_save_published_state",
                        lambda *a: (_ for _ in ()).throw(PublicationError("Interrupted")))
    with pytest.raises(PublicationError, match="Interrupted"):
        run(preflight["preflight_sha256"])
    adapter.revisions[("English A", 43)]["user"] = "Other editor"
    monkeypatch.setattr(publication.DirectInsertionPublisher, "_save_published_state", save)
    with pytest.raises(PublicationError, match="not the attested"):
        run(preflight["preflight_sha256"])
    assert len(adapter.writes) == 1 and not (directory / "final-receipt.json").exists()


def test_generic_profile_cannot_execute_and_wrong_approval_refused(setup):
    _, _, _, _, adapter, directory, _, run = setup
    with pytest.raises(PublicationError, match="Prepare the exact"):
        run("0" * 64)
    run()
    path = directory / "publication-config.json"
    with pytest.raises(PublicationError):
        GenericPublisher(_read(path), adapter, path)
    assert adapter.writes == []


def test_existing_relation_needs_no_write_or_adapter(tmp_path):
    client, saved = scenario(already_present=True)
    preview = insertion.preview_insertion(saved, reviewed(client, saved), client=client)
    result = publication.run_publication(tmp_path, saved, preview, client=client)
    assert result["status"] == "already_present" and result["remote_writes"] == 0
    assert not (tmp_path / ".state").exists()


def test_review_and_publication_commands_dispatch_without_work(tmp_path, monkeypatch, capsys):
    import wikidebia_manage as manage
    client, saved = scenario()
    request_file = tmp_path / "request.json"
    request_file.write_text(json.dumps(saved), encoding="utf-8")
    real = insertion.run
    monkeypatch.setattr(insertion, "run", lambda args: real(args, client=client))
    prefix = ["--root", str(tmp_path), "translation-insertion-review", "--request", str(request_file)]
    assert manage.main(prefix) == 0
    blank = json.loads(capsys.readouterr().out)
    assert not blank["reviewed_all"]
    review_file = tmp_path / "review.json"
    review_file.write_text(json.dumps(reviewed(client, saved)), encoding="utf-8")
    assert manage.main(prefix + ["--review", str(review_file)]) == 0
    preview = json.loads(capsys.readouterr().out)
    preview_file = tmp_path / "preview.json"
    preview_file.write_text(json.dumps(preview), encoding="utf-8")
    assert manage.main(prefix + ["--verify-preview", str(preview_file)]) == 0
    assert json.loads(capsys.readouterr().out) == preview
    received = []
    monkeypatch.setattr(publication, "run", lambda root, args: received.append((root, args)) or 0)
    assert manage.main(["--root", str(tmp_path), "translation-insertion-publication",
                        "--request", str(request_file), "--preview", str(preview_file)]) == 0
    assert received[0][0] == tmp_path and received[0][1].confirm_preflight_sha256 is None
