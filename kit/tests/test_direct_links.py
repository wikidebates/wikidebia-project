"""Direct link review cannot retarget, create pages, or change French content."""
from copy import deepcopy
import json

import pytest

import wikidebia_direct_links as links
import wikidebia_translation_request as request
from wikidebia_direct_page_evidence import DirectPageError, _digest
from wikidebia_update import french_interlanguage_value
from test_translation_request import fixture, linked


def setup():
    client = fixture()
    client.add("en", "English B", "{{Argument|summary=B}}")
    client.html_calls = []
    client.html = lambda language, title: client.html_calls.append((language, title))
    saved = request.prepare_request("links", ["French A", "French B"],
                                    [("French A", "English A"), ("French B", "English B")],
                                    client=client)
    review = links.prepare_review(saved)
    review["reviewer"] = "Editor"
    review["reviewed_all"] = True
    for pair in review["pairs"]:
        pair["equivalent"] = True
        pair["reason"] = "Same proposition and reasoning in both published pages"
    return client, saved, review


def test_link_preview_is_grouped_and_never_writes_english():
    client, saved, review = setup()
    before = deepcopy(client.data)
    assert links.prepare_review(saved)["reviewed_all"] is False
    plan = links.preview_links(saved, review, client=client)
    assert plan["status"] == "candidate"
    assert plan["counts"] == {"french_link_additions": 1, "already_present": 1, "english_writes": 0}
    assert [row["operation"] for row in plan["pages"]] == ["already_present", "add_link"]
    row = plan["pages"][1]
    assert row["before_text"] == before["fr"]["French B"]["text"]
    assert row["after_text"].replace("\n|interlangue=" + french_interlanguage_value("English B") + "\n", "", 1) == row["before_text"]
    assert client.html_calls == [("en", "English A"), ("en", "English B")]
    assert not plan["publication_authorized"] and plan["remote_writes"] == 0
    assert client.data == before
    assert links.verify_preview(saved, plan, client=client) == plan


@pytest.mark.parametrize("before", [
    "{{Argument|résumé=A}}",
    "{{Argument\n|résumé=A\n}}\n\n",
    "<!-- keep {{comment}} -->\n{{Argument|résumé=A<!-- keep -->}}\n",
    "{{Argument|résumé=A|interlangue=  \n|justifications=}}\n",
])
def test_link_delta_preserves_exact_source_bytes(before):
    delta = links.link_delta(before, "argument", "English A")
    assert delta["operation"] == "add_link"
    fragment = french_interlanguage_value("English A")
    after = delta["text"]
    options = [fragment, "|interlangue=" + fragment + "\n", "\n|interlangue=" + fragment + "\n"]
    assert any(after.replace(part, "", 1) == before for part in options)
    assert links.link_delta(after, "argument", "English A") == {"operation": "already_present", "text": after}


def test_debate_link_preserves_all_other_parameters():
    before = "{{Débat|sujet=FR|arguments-pour={{Argument pour|page=A}}|custom=value}}"
    delta = links.link_delta(before, "debate", "English debate")
    assert delta["text"].replace("\n|interlangue=" + french_interlanguage_value("English debate") + "\n", "", 1) == before


def test_refuse_retargeting_and_comment_loss():
    before = "{{Argument|résumé=A|interlangue=" + linked("English A") + "}}"
    with pytest.raises(DirectPageError, match="never retarget"):
        links.link_delta(before, "argument", "Different English")
    with pytest.raises(DirectPageError, match="byte-preserving"):
        links.link_delta("{{Argument|résumé=A|interlangue=<!-- preserve -->}}",
                         "argument", "English A")


@pytest.mark.parametrize("change", ["incomplete", "target", "revision", "remove", "no_reason"])
def test_explicit_equivalence_review_is_bound_to_each_pair(change):
    client, saved, review = setup()
    if change == "incomplete":
        review["reviewed_all"] = False
    elif change == "target":
        review["pairs"][0]["title_en"] = "English B"
    elif change == "revision":
        review["pairs"][0]["english_revision_id"] += 1
    elif change == "remove":
        review["pairs"].pop()
    else:
        review["pairs"][0]["reason"] = ""
    with pytest.raises(DirectPageError):
        links.preview_links(saved, review, client=client)
    assert not client.html_calls


@pytest.mark.parametrize("language,title", [("fr", "French B"), ("en", "English B")])
def test_revision_drift_blocks_even_with_same_text(language, title):
    client, saved, review = setup()
    client.data[language][title]["revision_id"] += 1
    with pytest.raises(DirectPageError, match="request changed"):
        links.preview_links(saved, review, client=client)
    assert not client.html_calls


def test_target_html_unavailable_blocks_plan():
    client, saved, review = setup()
    def unavailable(*a):
        raise DirectPageError("Public HTML unavailable")
    client.html = unavailable
    with pytest.raises(DirectPageError, match="HTML unavailable"):
        links.preview_links(saved, review, client=client)


def test_rehashed_forged_plan_not_executable():
    client, saved, review = setup()
    plan = links.preview_links(saved, review, client=client)
    plan["pages"][1]["after_text"] += "unrelated edit"
    plan["preview_sha256"] = _digest({k:v for k,v in plan.items() if k != "preview_sha256"})
    with pytest.raises(DirectPageError, match="preview changed"):
        links.verify_preview(saved, plan, client=client)


def test_existing_link_only_is_noop():
    client, _, _ = setup()
    saved = request.prepare_request("links", ["French A"], [("French A", "English A")], client=client)
    review = links.prepare_review(saved)
    review.update(reviewer="Editor", reviewed_all=True)
    review["pairs"][0].update(equivalent=True, reason="Identical argument")
    plan = links.preview_links(saved, review, client=client)
    assert plan["status"] == "already_present"
    assert not plan["owner_approval_required"]
    assert not plan["publication_authorized"]


def test_management_cli_prepares_and_verifies_without_work(tmp_path, monkeypatch, capsys):
    import wikidebia_manage as manage
    client, saved, review = setup()
    request_file, review_file = tmp_path / "request.json", tmp_path / "review.json"
    request_file.write_text(json.dumps(saved), encoding="utf-8")
    review_file.write_text(json.dumps(review), encoding="utf-8")
    real = links.run
    monkeypatch.setattr(links, "run", lambda args: real(args, client=client))
    base = ["--root", str(tmp_path), "translation-link-review", "--request", str(request_file)]
    assert manage.main(base) == 0
    assert json.loads(capsys.readouterr().out) == links.prepare_review(saved)
    assert manage.main(base + ["--review", str(review_file)]) == 0
    plan = json.loads(capsys.readouterr().out)
    path = tmp_path / "preview.json"
    path.write_text(json.dumps(plan), encoding="utf-8")
    assert manage.main(base + ["--verify-preview", str(path)]) == 0
    assert json.loads(capsys.readouterr().out) == plan
