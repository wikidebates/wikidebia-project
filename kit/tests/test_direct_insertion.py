"""Exercise detached insertion review and revision-bound candidate deltas."""
from copy import deepcopy
from types import SimpleNamespace
import json

import pytest

import wikidebia_direct_insertion as insertion
import wikidebia_translation_request as request
from wikidebia_direct_page_evidence import DirectPageError, _digest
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
    with pytest.raises(DirectPageError):
        insertion.preview_insertion(saved, review, client=client)


def test_child_not_yet_translated_requires_separate_translation():
    client = fixture()
    saved = request.prepare_request("insertion", ["Parent FR", "French B"], client=client)
    with pytest.raises(DirectPageError, match="Child translation not yet publicly available"):
        insertion.prepare_review(saved, client=client)


@pytest.mark.parametrize("title", ["English D", "Other EN"])
def test_review_rejects_changed_descendant_or_backlink(title):
    client, saved = scenario()
    review = reviewed(client, saved)
    client.data["en"][title]["revision_id"] += 1
    with pytest.raises(DirectPageError, match="dependencies changed"):
        insertion.preview_insertion(saved, review, client=client)


def test_cycle_is_refused_before_review():
    client, saved = scenario()
    client.add("en", "English D", "{{Argument|summary=D|objections="
               "{{Objection|page=English A|displayed-title=Back to parent}}}}")
    with pytest.raises(DirectPageError, match="cycle"):
        insertion.prepare_review(saved, client=client)


def test_archived_forged_delta_refused():
    client, saved = scenario()
    preview = insertion.preview_insertion(saved, reviewed(client, saved), client=client)
    preview["pages"][0]["after_text"] += "unrelated edit"
    preview["preview_sha256"] = _digest({k:v for k,v in preview.items() if k != "preview_sha256"})
    with pytest.raises(DirectPageError, match="deterministic delta"):
        insertion.verify_archived_preview(saved, preview)


def test_review_commands_dispatch_without_work(tmp_path, monkeypatch, capsys):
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


def test_existing_relation_is_noop():
    client, saved = scenario(already_present=True)
    preview = insertion.preview_insertion(saved, reviewed(client, saved), client=client)
    assert preview["status"] == "already_present"
    assert preview["pages"][0]["before_text"] == preview["pages"][0]["after_text"]
    assert preview["owner_approval_required"] is False


def test_missing_descendant_fails_closed():
    client, saved = scenario()
    del client.data["en"]["English D"]
    with pytest.raises(DirectPageError, match="Unverified public page"):
        insertion.prepare_review(saved, client=client)
