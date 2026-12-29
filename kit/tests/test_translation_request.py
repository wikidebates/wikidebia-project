"""Direct intake is selective, revision-bound and independent of a Work."""
import json
from copy import deepcopy

import pytest

import wikidebia_translation_request as request
from wikidebia_direct_page_evidence import DirectPageError, _digest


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

def linked(target):
    return "{{Lien interlangue|langue=en|page=" + target + "}}"


def fixture():
    client = PublicReader()
    client.add("fr", "French A", "{{Argument|résumé=Source A|interlangue=" + linked("English A") + "}}")
    client.add("fr", "French B", "{{Argument|résumé=Source B|justifications={{Justification|page=Never read|titre-affiché=Other}}}}")
    client.add("en", "English A", "{{Argument|summary=Target A}}")
    client.add("fr", "Parent FR", "{{Débat|sujet=Parent|interlangue=" + linked("Parent EN")
               + "|arguments-contre={{Argument contre|page=French B|titre-affiché=Opposition}}}}")
    client.add("en", "Parent EN", "{{Debate|topic=Parent}}")
    return client


def test_standalone_read_population_and_no_authority():
    client = fixture()
    before = deepcopy(client.data)
    result = request.prepare_request("standalone", ["French_A", "French B"], client=client)
    assert result["status"] == "review_required"
    assert client.calls == [("fr", ("French A", "French B")), ("en", ("English A",))]
    assert [row["next_action"] for row in result["pages"]] == [
        "equivalence_review_required", "target_discovery_required"]
    assert result["pages"][0]["english"]["revision_id"] == 42
    assert result["pages"][0]["english"]["text"] == before["en"]["English A"]["text"]
    assert not result["pages"][0]["equivalence_attested"]
    assert not result["translation_authorized"] and not result["publication_authorized"]
    assert not result["work_created"] and not result["complete_corpus"]
    assert result["documentary_requests"] == result["remote_writes"] == 0
    assert client.data == before


def test_insertion_can_prepare_child_without_translation():
    client = fixture()
    result = request.prepare_request("insertion", ["Parent FR", "French B"], client=client)
    assert result["status"] == "review_required"
    assert result["relation"]["relation"] == "con"
    assert result["relation"]["label_fr"] == "Opposition"
    assert result["relation"]["page_wide_impact_review_required"]
    assert result["pages"][1]["next_action"] == "target_discovery_required"
    assert client.calls == [("fr", ("Parent FR", "French B")), ("en", ("Parent EN",))]


def test_argument_parent_keeps_exact_relation():
    client = fixture()
    client.add("fr", "French A", "{{Argument|résumé=A|interlangue=" + linked("English A")
               + "|objections={{Objection|page=French B|titre-affiché=Local objection}}}}")
    result = request.prepare_request("insertion", ["French A", "French B"], client=client)
    assert result["relation"]["relation"] == "objection"
    assert result["relation"]["parent_page_type"] == "argument"
    assert result["relation"]["label_fr"] == "Local objection"


@pytest.mark.parametrize("parent", ["French B", "Parent FR"])
def test_missing_or_ambiguous_relation_refused(parent):
    client = fixture()
    if parent == "Parent FR":
        text = client.data["fr"][parent]["text"]
        client.add("fr", parent, text.replace("|arguments-contre=", "|arguments-pour={{Argument pour|page=French B|titre-affiché=Pro}}|arguments-contre="))
    child = "French A" if parent == "French B" else "French B"
    with pytest.raises(DirectPageError, match="Missing or ambiguous direct French relation"):
        request.prepare_request("insertion", [parent, child], client=client)


def test_parent_without_english_target_blocks_insertion():
    client = fixture()
    client.add("fr", "Parent FR", "{{Débat|arguments-contre={{Argument contre|page=French B|titre-affiché=Label}}}}")
    result = request.prepare_request("insertion", ["Parent FR", "French B"], client=client)
    assert result["status"] == "blocked"
    assert result["blocking_issues"] == [{"code": "existing_english_parent_required", "title_fr": "Parent FR"}]


def test_explicit_missing_title_does_not_authorize_creation():
    client = fixture()
    result = request.prepare_request("standalone", ["French B"], [("French B", "Proposed EN")], client=client)
    assert result["pages"][0]["next_action"] == "candidate_title_absent_discovery_required"
    assert not result["translation_authorized"]
    result = request.prepare_request("links", ["French B"], [("French B", "Proposed EN")], client=client)
    assert result["status"] == "blocked"


def test_declared_missing_target_not_replaced():
    client = fixture()
    del client.data["en"]["English A"]
    result = request.prepare_request("standalone", ["French A"], client=client)
    assert result["status"] == "blocked"
    assert result["pages"][0]["next_action"] == "declared_target_missing"
    with pytest.raises(DirectPageError, match="conflicts with declared"):
        request.prepare_request("standalone", ["French A"], [("French A", "Other EN")], client=client)


def test_explicit_link_pair_is_not_equivalence_attestation():
    client = fixture()
    result = request.prepare_request("links", ["French B"], [("French B", "English A")], client=client)
    row = result["pages"][0]
    assert row["declared_english_title"] is None
    assert row["candidate_origin"] == "explicit"
    assert row["next_action"] == "equivalence_review_required"
    assert row["english"]["status"] == "present"
    assert not row["equivalence_attested"]


def test_no_aliases_or_duplicate_candidates():
    client = fixture()
    with pytest.raises(DirectPageError, match="Duplicate French"):
        request.prepare_request("standalone", ["French A", "French_A"], client=client)
    with pytest.raises(DirectPageError, match="target collision"):
        request.prepare_request("standalone", ["French A", "French B"], [("French B", "English A")], client=client)
    with pytest.raises(DirectPageError, match="Unknown or duplicate"):
        request.prepare_request("standalone", ["French A"], [("French B", "English A")], client=client)


@pytest.mark.parametrize("text", [
    "{{Argument|résumé=A|interlangue={{Lien interlangue|langue=en|page=English A}}{{Lien interlangue|langue=en|page=Other}}}}",
    "{{Argument|résumé=A|interlanguage={{Lien interlangue|langue=en|page=English A}}}}",
    "{{Argument|résumé=A|interlangue={{Lien interlangue|langue=de|page=English A}}}}",
    "{{Argument|résumé=A|interlangue={{Lien interlangue|langue=en|page=English A#section}}}}",
])
def test_ambiguous_or_malformed_declared_link_refused(text):
    client = fixture()
    client.add("fr", "French A", text)
    with pytest.raises(ValueError):
        request.prepare_request("standalone", ["French A"], client=client)


def test_direct_target_redirect_and_type_mismatch():
    client = fixture()
    client.data["en"]["English A"]["redirect"] = True
    result = request.prepare_request("standalone", ["French A"], client=client)
    assert result["status"] == "blocked" and result["pages"][0]["next_action"] == "target_identity_unverified"
    client.add("en", "English A", "{{Debate|topic=Wrong type}}")
    with pytest.raises(DirectPageError, match="page types differ"):
        request.prepare_request("standalone", ["French A"], client=client)


def test_exact_reverification_blocks_revision_and_rehashed_tampering():
    client = fixture()
    saved = request.prepare_request("standalone", ["French A"], client=client)
    assert request.verify_request(saved, client=client) == saved
    forged = deepcopy(saved)
    forged["publication_authorized"] = True
    forged["request_sha256"] = _digest({k:v for k,v in forged.items() if k != "request_sha256"})
    with pytest.raises(DirectPageError, match="request changed"):
        request.verify_request(forged, client=client)
    client.data["fr"]["French A"]["revision_id"] += 1
    with pytest.raises(DirectPageError, match="request changed"):
        request.verify_request(saved, client=client)


def test_cli_and_management_dispatch_without_local_work(monkeypatch, tmp_path, capsys):
    import wikidebia_manage as manage
    client = fixture()
    real = request.run
    monkeypatch.setattr(request, "run", lambda args: real(args, client=client))
    assert manage.main(["--root", str(tmp_path), "translation-request", "--page-titles", "French A"]) == 0
    saved = json.loads(capsys.readouterr().out)
    path = tmp_path / "request.json"
    path.write_text(json.dumps(saved), encoding="utf-8")
    assert manage.main(["--root", str(tmp_path), "translation-request", "--verify-request", str(path)]) == 0
    assert json.loads(capsys.readouterr().out) == saved
    assert set(p.name for p in tmp_path.iterdir()) == {"request.json"}


def test_grouped_link_only_pairs():
    client = fixture()
    client.add("en", "English B", "{{Argument|summary=B}}")
    result = request.prepare_request("links", ["French A", "French B"],
                                     [("French A", "English A"), ("French B", "English B")], client=client)
    assert result["status"] == "review_required"
    assert client.calls == [("fr", ("French A", "French B")), ("en", ("English A", "English B"))]


def test_output_artifact_is_complete_and_never_overwrites(monkeypatch, tmp_path, capsys):
    import wikidebia_manage as manage
    client = fixture()
    real = request.run
    monkeypatch.setattr(request, "run", lambda args: real(args, client=client))
    output = tmp_path / "intake.json"
    argv = ["--root", str(tmp_path), "translation-request", "--page-titles", "French A",
            "--output", str(output)]
    assert manage.main(argv) == 0
    report = json.loads(capsys.readouterr().out)
    saved = json.loads(output.read_text(encoding="utf-8"))
    assert report["output"] == str(output)
    assert report["publication_authorized"] is False
    assert request.verify_request(saved, client=client) == saved
    assert manage.main(argv) == 2
    assert json.loads(output.read_text(encoding="utf-8")) == saved
