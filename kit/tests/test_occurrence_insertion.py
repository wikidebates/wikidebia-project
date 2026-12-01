"""Independent insertion prepares one exact addition, never a wiki write."""
from contextlib import nullcontext
from copy import deepcopy
from pathlib import Path

import pytest

import wikidebia_occurrence_insertion as insertion
from wikidebia_publish import sha_text
from wikidebia_translation_relevance import RelevanceError
from test_translation_relevance import _scope_fixture


class PublicReader:
    def __init__(self):
        self.data = {"fr": {}, "en": {}}
        self.calls = []
        self.backlink_titles = {"English B": ["Debate EN"]}

    def backlinks(self, language, title, *, max_pages):
        assert language == "en"
        return list(self.backlink_titles.get(title, []))

    def add(self, language, title, text, revision=42):
        self.data[language][title] = {"exists": True, "redirect": False,
                                      "canonical_title": title, "revision_id": revision, "text": text}

    def pages(self, language, titles):
        self.calls.append((language, tuple(titles)))
        return {title: deepcopy(self.data[language].get(title, {"exists": False})) for title in titles}


def fixture():
    inputs, normalization, _ = _scope_fixture()
    registry = inputs[0]
    client = PublicReader()
    client.add("fr", "Debate FR", "{{Débat|arguments-pour={{Argument pour|page=French A|titre-affiché=Premier argument}}}}")
    client.add("en", "Debate EN", "{{Debate|topic=Topic|con-arguments={{Con argument|page=English B|displayed-title=Existing opposition}}}}")
    for node in registry["graph"]["nodes"]:
        nid = node["id"]
        fr, en = node["fr"]["canonical_title"], "English " + nid
        client.add("fr", fr, "{{Argument|résumé=Français}}")
        client.add("en", en, "{{Argument|summary=English}}")
        node["en"] = {"canonical_title": en, "title_status": "locked"}
        node["pages"] = {"en": {"wiki": {"check_status": "equivalent_existing",
                                           "decision": "reuse_existing",
                                           "remote_title": en, "remote_revision_id": 42}}}
    registry["debate"]["pages"]["en"] = {
        "canonical_title": "Debate EN", "title_status": "locked",
        "wiki": {"check_status": "equivalent_existing", "decision": "reuse_existing",
                 "remote_title": "Debate EN", "remote_revision_id": 42}}
    client.add("fr", "French B", "{{Argument|résumé=Français|objections={{Objection|page=French C|titre-affiché=Dans ce contexte}}}}")
    client.add("en", "English B", "{{Argument\n|summary=Existing {{Citation|citation=Keep me}}\n|objections={{Objection|page=Other argument|displayed-title=Other objection}}\n|custom=Preserve me\n}}")
    client.add("en", "English C", "{{Argument|summary=Existing child|justifications={{Justification|page=English D|displayed-title=Further reason}}}}")
    normalization["pages"] = [
        {"page_id": pid, "title": title, "revision_id": 42,
         "content_sha256": sha_text(client.data["fr"][title]["text"])}
        for pid, title in [("debate", "Debate FR")] + [(nid, "French " + nid) for nid in "ABCDE"]
    ]
    return inputs, normalization, client


def reviewed(inputs, normalization, client, oid="O4"):
    draft = insertion.prepare_review(inputs, normalization, oid, client)
    assert draft["status"] == "review_required" and not draft["publication_authorized"]
    result = draft["review"]
    result.update(translated_label="Contextual label", same_argumentative_function=True,
                  page_wide_impact_reviewed=True, reviewer="Editor",
                  reason="Retain the same argumentative function in English", reviewed_all=True)
    return result


@pytest.mark.parametrize("old", [
    "{{Argument\n|summary=Old\n|objections={{Objection|page=Existing|displayed-title=Keep me}}\n|custom=Value\n}}\n",
    "<!-- keep this comment | {{ }} -->\n{{Argument|summary=Old|custom=Value}}\n",
    "{{Argument|summary=Old|objections={{Objection|page=Existing|displayed-title=Keep me}}<!-- unchanged -->\n}}\n",
])
def test_additive_splice_preserves_all_original_bytes(old):
    result = insertion.additive_splice(old, "argument", "objections", "New page", "New label")
    assert result["operation"] == "add_relation"
    added = "{{Objection\n|page=New page\n|displayed-title=New label\n}}"
    text = result["text"]
    # A missing parameter adds a header; all other source bytes are untouched.
    assert text.replace("\n|objections=" + added + "\n", "", 1) == old or text.replace(added, "", 1) == old
    assert insertion.additive_splice(text, "argument", "objections", "New page", "New label") == {
        "operation": "already_present", "text": text}


@pytest.mark.parametrize("parameter,label", [("justifications", "Label"), ("objections", "Different")])
def test_no_implicit_polarity_or_label_change(parameter, label):
    text = "{{Argument|summary=Old|objections={{Objection|page=New page|displayed-title=Label}}}}"
    with pytest.raises(RelevanceError, match="different polarity"):
        insertion.additive_splice(text, "argument", parameter, "New page", label)


@pytest.mark.parametrize("text", [
    "{{Argument|summary=Old|summary=Another}}",
    "{{Argument|summary=<nowiki>{{x}}</nowiki>}}",
    "{{Argument|summary=Old|dedicated-debate={{Dedicated debate|page=Another debate}}}}",
])
def test_ambiguous_page_not_rewritten(text):
    with pytest.raises(ValueError):
        insertion.additive_splice(text, "argument", "objections", "Child", "Label")


def test_secondary_occurrence_does_not_translate_other_placements():
    inputs, normalization, client = fixture()
    before = deepcopy(inputs)
    review = reviewed(inputs, normalization, client)
    assert review["context"]["occurrence_id"] == "O4"
    assert review["context"]["parent_page_id"] == "B"
    assert review["context"]["child_page_id"] == "C"
    assert review["source_label"] == "Dans ce contexte"
    assert review["context"]["parent_backlinks"][0]["title"] == "Debate EN"
    assert review["context"]["parent_backlinks"][0]["direct_argumentative_uses"] == [
        {"parameter": "con-arguments", "label": "Existing opposition"}]
    plan = insertion.preview_review(inputs, normalization, review, client)
    assert plan["operation"] == "add_relation"
    assert plan["review"]["context"]["relation"] == "objection"
    assert plan["before_text"] == client.data["en"]["English B"]["text"]
    assert plan["after_text"].replace("{{Objection\n|page=English C\n|displayed-title=Contextual label\n}}", "") == plan["before_text"]
    assert [row["title"] for row in plan["descendant_observations"]] == ["English C", "English D"]
    assert {title for lang, batch in client.calls if lang == "en" for title in batch} == {"Debate EN", "English B", "English C", "English D"}
    assert inputs == before
    assert not plan["publication_authorized"] and plan["remote_writes"] == 0


def test_root_occurrence_preserves_other_orientation():
    inputs, normalization, client = fixture()
    review = reviewed(inputs, normalization, client, "O1")
    review["page_wide_impact_reviewed"] = False
    plan = insertion.preview_review(inputs, normalization, review, client)
    assert review["context"]["parent_page_type"] == "debate"
    assert "|pro-arguments={{Pro argument\n|page=English A\n|displayed-title=Contextual label\n}}" in plan["after_text"]
    assert "{{Con argument|page=English B|displayed-title=Existing opposition}}" in plan["after_text"]
    assert not plan["publication_authorized"]


def test_shared_parent_impact_requires_explicit_review():
    inputs, normalization, client = fixture()
    review = reviewed(inputs, normalization, client)
    review["page_wide_impact_reviewed"] = False
    with pytest.raises(RelevanceError, match="page-wide impact"):
        insertion.preview_review(inputs, normalization, review, client)


@pytest.mark.parametrize("language,title", [("fr", "French B"), ("en", "English B"), ("en", "English C")])
def test_stale_reviewed_revision_is_blocking(language, title):
    inputs, normalization, client = fixture()
    review = reviewed(inputs, normalization, client)
    client.data[language][title]["revision_id"] += 1
    with pytest.raises(RelevanceError, match="changed"):
        insertion.preview_review(inputs, normalization, review, client)


@pytest.mark.parametrize("text,pattern", [
    ("{{Argument|summary=Child|objections={{Objection|page=English B|displayed-title=Parent}}}}", "cycle"),
    ("{{Argument|summary=Child|justifications={{Justification|page=Missing|displayed-title=Unknown}}}}", "Unverified public page"),
    ("{{Argument|summary=Child|dedicated-debate={{Dedicated debate|page=Elsewhere}}}}", "Dedicated debate"),
])
def test_descendant_graph_must_be_verified(text, pattern):
    inputs, normalization, client = fixture()
    review = reviewed(inputs, normalization, client)
    client.data["en"]["English D"]["text"] = text
    with pytest.raises(RelevanceError, match=pattern):
        insertion.preview_review(inputs, normalization, review, client)


def test_existing_cycle_and_graph_budget_block_preview(monkeypatch):
    inputs, normalization, client = fixture()
    review = reviewed(inputs, normalization, client)
    client.data["en"]["English D"]["text"] = "{{Argument|summary=Cycle|justifications={{Justification|page=English C|displayed-title=Child}}}}"
    with pytest.raises(RelevanceError, match="cyclic"):
        insertion.preview_review(inputs, normalization, review, client)
    client.data["en"]["English D"]["text"] = "{{Argument|summary=Leaf}}"
    monkeypatch.setattr(insertion, "MAX_DESCENDANTS", 1)
    with pytest.raises(RelevanceError, match="budget"):
        insertion.preview_review(inputs, normalization, review, client)


def test_missing_equivalence_does_not_become_a_creation_request():
    inputs, normalization, client = fixture()
    inputs[0]["graph"]["nodes"][2]["pages"]["en"]["wiki"]["decision"] = "create"
    with pytest.raises(RelevanceError, match="equivalence must be attested"):
        reviewed(inputs, normalization, client)


def test_exact_confirmed_receipt_and_descendant_drift(tmp_path, monkeypatch):
    inputs, normalization, client = fixture()
    review = reviewed(inputs, normalization, client)
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    monkeypatch.setattr(insertion, "_validated_inputs", lambda *args: (workspace, {}, inputs, normalization))
    monkeypatch.setattr(insertion, "exclusive_lock", lambda *args: nullcontext())

    def run(confirm=None):
        return insertion.run_insertion(tmp_path, "test", "WORK-TEST", review=review,
                                       confirm_preview_sha256=confirm, client=client)
    plan = run()
    assert not list(workspace.iterdir())
    with pytest.raises(RelevanceError, match="preview changed"):
        run("0" * 64)
    receipt = run(plan["preview_sha256"])
    assert run(plan["preview_sha256"]) == receipt
    path = tmp_path / receipt["receipt_path"]
    old = path.read_bytes()
    client.data["en"]["English D"]["revision_id"] += 1
    with pytest.raises(RelevanceError, match="preview changed"):
        run(plan["preview_sha256"])
    assert path.read_bytes() == old
    assert not receipt["publication_authorized"]
    assert not (workspace / "translated-copy").exists()


def test_management_dispatch(tmp_path, monkeypatch):
    import wikidebia_manage as manage
    calls = []

    def dispatch(root, debate_id, **kwargs):
        calls.append((root, debate_id, kwargs))
        return 0

    monkeypatch.setattr(manage, "corpus_workspace_occurrence_insertion", dispatch)
    assert manage.main(["--root", str(tmp_path), "corpus-workspace-occurrence-insertion",
                        "test", "--work-id", "WORK-TEST", "--occurrence-id", "O4"]) == 0
    assert calls[0][2]["occurrence_id"] == "O4"


def test_shared_parent_backlink_revision_change_requires_new_context():
    inputs, normalization, client = fixture()
    review = reviewed(inputs, normalization, client)
    client.data["en"]["Debate EN"]["revision_id"] += 1
    with pytest.raises(RelevanceError, match="Stale occurrence review"):
        insertion.preview_review(inputs, normalization, review, client)


def test_backlink_inventory_growth_requires_new_context():
    inputs, normalization, client = fixture()
    review = reviewed(inputs, normalization, client)
    client.backlink_titles["English B"].append("English E")
    with pytest.raises(RelevanceError, match="Stale occurrence review"):
        insertion.preview_review(inputs, normalization, review, client)


def test_anonymous_backlinks_follow_continuation_and_refuse_partial_results(monkeypatch):
    import json
    from urllib.parse import parse_qs, urlsplit
    from wikidebia_public_visibility import AnonymousMediaWiki, PublicUnavailable
    reader = AnonymousMediaWiki()
    requests = []

    def read(language, url):
        params = parse_qs(urlsplit(url).query)
        requests.append(params)
        if "blcontinue" not in params:
            data = {"query": {"backlinks": [{"pageid": 1, "ns": 0, "title": "First"}]},
                    "continue": {"continue": "-||", "blcontinue": "0|2"}}
        else:
            assert params["blcontinue"] == ["0|2"]
            data = {"query": {"backlinks": [{"pageid": 2, "ns": 0, "title": "Second"}]}}
        return json.dumps(data).encode()

    monkeypatch.setattr(reader, "_read", read)
    assert reader.backlinks("en", "Parent") == ["First", "Second"]
    assert len(requests) == 2 and requests[0]["bltitle"] == ["Parent"]
    with pytest.raises(PublicUnavailable, match="oversized"):
        reader.backlinks("en", "Parent", max_pages=1)
    monkeypatch.setattr(reader, "_read", lambda *args: b'{"query":{}}')
    with pytest.raises(PublicUnavailable, match="Incomplete"):
        reader.backlinks("en", "Parent")
