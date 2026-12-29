"""Bind direct requests to the real standalone scope and resume after translation."""
from copy import deepcopy
from pathlib import Path
import json

import pytest

import wikidebia_translation_continuation as continuation
import wikidebia_translation_request as request
import wikidebia_translation_scope as scope
import wikidebia_translation_review as translation
import wikidebia_quote_auto as quote_auto
from wikidebia_corpus_build import write_json
from wikidebia_direct_links import link_delta
from wikidebia_publish import sha_text
from wikidebia_translation_relevance import RelevanceError, _digest, _read
from test_translation_relevance import _scope_fixture
from test_translation_request import fixture, linked


@pytest.fixture
def work(tmp_path, monkeypatch):
    client = fixture()
    inputs, normalization, _ = _scope_fixture()
    normalization["pages"] = [
        {"page_id": pid, "title": title, "revision_id": 42,
         "content_sha256": sha_text(client.data["fr"][title]["text"])}
        for pid, title in [("A", "French A"), ("B", "French B")]
    ]
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    meta = {"status": "fr_content_applied", "debate_id": "test", "work_id": "WORK-TEST"}
    monkeypatch.setattr(scope, "_validated_inputs", lambda *a: (workspace, meta, inputs, normalization))
    monkeypatch.setattr(translation, "_source_snapshot", lambda *a: (*inputs, {}))
    calls = []

    def prepare(root, debate_id, work_id):
        receipt = scope.verify_scope(root, workspace, meta, workspace / "content-reviewed-copy", normalization)
        calls.append(("canonical_translation", tuple(receipt["execution_plan"]["argument_translation_ids"])))
        meta["status"] = "en_translation_review_ready"
        return {"status": "en_translation_review_ready", "arguments": len(receipt["execution_plan"]["argument_translation_ids"])}

    def quotes(root, debate_id, work_id):
        receipt = scope.verify_scope(root, workspace, meta, workspace / "content-reviewed-copy", normalization)
        calls.append(("configured_quotes", tuple(receipt["execution_plan"]["documentary_candidate_page_ids"])))
        return {"status": "prepared"}

    monkeypatch.setattr(translation, "prepare_review", prepare)
    monkeypatch.setattr(quote_auto, "prepare_configured", quotes)
    return tmp_path, workspace, meta, inputs, normalization, client, calls


def invoke(work, saved, confirm=None):
    root, _, _, _, _, client, _ = work
    return continuation.run_handoff(root, saved, "test", "WORK-TEST",
                                    confirm_handoff_sha256=confirm, client=client)


def test_insertion_handoff_prepares_only_child_using_existing_engine(work):
    _, workspace, meta, _, _, client, calls = work
    saved = request.prepare_request("insertion", ["Parent FR", "French B"], client=client)
    handoff = invoke(work, saved)
    assert handoff["translation_page_ids"] == ["B"]
    assert handoff["preview"]["standalone_page_ids"] == ["B"]
    assert handoff["preview"]["selected_occurrence_ids"] == []
    assert not handoff["publication_authorized"] and handoff["documentary_requests"] == 0
    assert calls == [] and not (workspace / scope.SCOPE_PATH).exists()
    with pytest.raises(RelevanceError, match="Confirm the exact"):
        invoke(work, saved, "0" * 64)
    assert calls == [] and not (workspace / scope.SCOPE_PATH).exists()
    result = invoke(work, saved, handoff["handoff_sha256"])
    assert result["status"] == "en_translation_review_ready"
    assert result["scope_receipt_sha256"] == handoff["expected_scope_receipt_sha256"]
    assert calls == [("canonical_translation", ("B",)), ("configured_quotes", ("B",))]
    assert not result["publication_authorized"] and result["remote_writes"] == 0
    assert _read(workspace / scope.SCOPE_PATH)["execution_plan"]["debate_selected"] is False
    assert meta["status"] == "en_translation_review_ready"
    assert invoke(work, saved, handoff["handoff_sha256"]) == result
    assert calls == [("canonical_translation", ("B",)), ("configured_quotes", ("B",))] * 2


def test_mixed_request_never_retranslates_present_candidate(work):
    _, _, _, _, _, client, calls = work
    saved = request.prepare_request("standalone", ["French A", "French B"], client=client)
    handoff = invoke(work, saved)
    assert handoff["translation_page_ids"] == ["B"]
    assert handoff["existing_titles_requiring_equivalence_review"] == ["French A"]
    invoke(work, saved, handoff["handoff_sha256"])
    assert calls == [("canonical_translation", ("B",)), ("configured_quotes", ("B",))]


def test_required_marker_allows_exact_standalone_seal(work):
    _, workspace, meta, _, _, client, calls = work
    saved = request.prepare_request("standalone", ["French B"], client=client)
    handoff = invoke(work, saved)
    meta[scope.REQUIRED_MARKER] = handoff["preview"]["source_sha256"]
    assert invoke(work, saved) == handoff
    assert invoke(work, saved, handoff["handoff_sha256"])["scope_receipt_sha256"] == handoff["expected_scope_receipt_sha256"]
    assert (workspace / scope.SCOPE_PATH).exists() and len(calls) == 2


def test_interrupted_seal_replay_preserves_exact_receipt(work):
    _, workspace, meta, inputs, normalization, client, _ = work
    saved = request.prepare_request("standalone", ["French B"], client=client)
    handoff = invoke(work, saved)
    receipt = scope.build_receipt(inputs, normalization, "WORK-TEST", handoff["review"], handoff["preview"]["preview_sha256"])
    write_json(workspace / scope.SCOPE_PATH, receipt)
    assert scope.SCOPE_MARKER not in meta
    assert invoke(work, saved) == handoff
    result = invoke(work, saved, handoff["handoff_sha256"])
    assert result["scope_receipt_sha256"] == receipt["receipt_sha256"] == meta[scope.SCOPE_MARKER]


def test_work_revision_and_live_drift_block_before_documentary_calls(work):
    _, workspace, _, _, normalization, client, calls = work
    saved = request.prepare_request("standalone", ["French B"], client=client)
    normalization["pages"][1]["revision_id"] += 1
    with pytest.raises(RelevanceError, match="Work French revision differs"):
        invoke(work, saved)
    normalization["pages"][1]["revision_id"] -= 1
    client.data["fr"]["French B"]["revision_id"] += 1
    with pytest.raises(RelevanceError, match="request changed"):
        invoke(work, saved)
    assert calls == [] and not (workspace / scope.SCOPE_PATH).exists()


def test_handoff_confirmation_binds_complete_normalization_not_only_source_graph(work):
    _, workspace, _, _, normalization, client, calls = work
    saved = request.prepare_request("standalone", ["French B"], client=client)
    handoff = invoke(work, saved)
    normalization["receipt_sha256"] = "c" * 64
    with pytest.raises(RelevanceError, match="Confirm the exact"):
        invoke(work, saved, handoff["handoff_sha256"])
    assert calls == [] and not (workspace / scope.SCOPE_PATH).exists()


def test_canonical_seal_checks_expected_complete_receipt_inside_lock(work):
    root, workspace, _, _, normalization, client, calls = work
    saved = request.prepare_request("standalone", ["French B"], client=client)
    handoff = invoke(work, saved)
    normalization["receipt_sha256"] = "c" * 64
    with pytest.raises(RelevanceError, match="complete French Work binding"):
        scope.seal_scope(root, "test", "WORK-TEST", handoff["review"], handoff["preview"]["preview_sha256"],
                         expected_receipt_sha256=handoff["expected_scope_receipt_sha256"])
    assert calls == [] and not (workspace / scope.SCOPE_PATH).exists()


def test_existing_equivalence_in_work_requires_refresh_instead_of_duplicate(work):
    _, workspace, _, inputs, _, client, calls = work
    saved = request.prepare_request("standalone", ["French B"], client=client)
    node = inputs[0]["graph"]["nodes"][1]
    node["en"] = {"canonical_title": "Known English B", "title_status": "locked"}
    node["pages"] = {"en": {"wiki": {"check_status": "equivalent_existing", "decision": "reuse_existing",
                                    "remote_title": "Known English B", "remote_revision_id": 42}}}
    with pytest.raises(RelevanceError, match="existing English equivalent"):
        invoke(work, saved)
    assert calls == [] and not (workspace / scope.SCOPE_PATH).exists()


def test_other_sealed_scope_not_overwritten(work):
    root, workspace, _, inputs, _, client, calls = work
    saved = request.prepare_request("standalone", ["French B"], client=client)
    other = continuation.standalone_review(*inputs, ["C"])
    other["reviewed_all"] = True
    preview = continuation.preview(*inputs, other)
    receipt = scope.seal_scope(root, "test", "WORK-TEST", other, preview["preview_sha256"])
    with pytest.raises(RelevanceError, match="different scope"):
        invoke(work, saved)
    assert _read(workspace / scope.SCOPE_PATH) == receipt and calls == []


def pending_insertion(*, candidate=False, empty_link=False):
    client = fixture()
    if empty_link:
        client.add("fr", "French B", "{{Argument|résumé=Source B|interlangue=  \n}}")
    saved = request.prepare_request("insertion", ["Parent FR", "French B"],
                                    [("French B", "English B")] if candidate else (), client=client)
    client.html_calls = []
    client.html = lambda lang, title: client.html_calls.append((lang, title))
    return client, saved


def publish_child(client, *, add_link=True, target="English B"):
    client.add("en", target, "{{Argument|summary=B}}", 101)
    if add_link:
        old = client.data["fr"]["French B"]
        text = link_delta(old["text"], "argument", target)["text"]
        client.add("fr", "French B", text, old["revision_id"] + 1)


@pytest.mark.parametrize("candidate,empty_link", [(False, False), (True, False), (False, True)])
def test_resume_after_translation_only_reads_selected_pages(candidate, empty_link):
    client, saved = pending_insertion(candidate=candidate, empty_link=empty_link)
    publish_child(client)
    before = deepcopy(client.data)
    client.calls.clear()
    fresh = continuation.resume_insertion(saved, client=client)
    assert fresh["pages"][0] == saved["pages"][0]
    assert fresh["relation"] == saved["relation"]
    assert fresh["pages"][1]["candidate_english_title"] == "English B"
    assert fresh["pages"][1]["next_action"] == "equivalence_review_required"
    assert not fresh["pages"][1]["equivalence_attested"] and not fresh["publication_authorized"]
    assert client.calls == [("fr", ("Parent FR", "French B")), ("en", ("Parent EN", "English B"))]
    assert client.html_calls == [("en", "Parent EN"), ("en", "English B")]
    assert client.data == before
    assert request.verify_request(fresh, client=client) == fresh


def test_resume_with_explicit_existing_child_and_no_french_write():
    client, saved = pending_insertion()
    publish_child(client, add_link=False)
    fresh = continuation.resume_insertion(saved, translated_child="English B", client=client)
    assert fresh["pages"][1]["french"] == saved["pages"][1]["french"]
    assert fresh["pages"][1]["declared_english_title"] is None
    assert fresh["pages"][1]["candidate_english_title"] == "English B"


@pytest.mark.parametrize("language,title", [("fr", "Parent FR"), ("en", "Parent EN")])
def test_parent_revision_drift_requires_new_request(language, title):
    client, saved = pending_insertion()
    publish_child(client)
    client.data[language][title]["revision_id"] += 1
    with pytest.raises(RelevanceError, match="Original parent"):
        continuation.resume_insertion(saved, client=client)


def test_child_summary_change_or_revision_only_change_blocked():
    client, saved = pending_insertion()
    publish_child(client)
    row = client.data["fr"]["French B"]
    row["text"] = row["text"].replace("Source B", "Different reasoning")
    with pytest.raises(RelevanceError, match="French child changed"):
        continuation.resume_insertion(saved, client=client)
    client, saved = pending_insertion(candidate=True)
    publish_child(client, add_link=False)
    client.data["fr"]["French B"]["revision_id"] += 1
    with pytest.raises(RelevanceError, match="French child changed"):
        continuation.resume_insertion(saved, client=client)


def test_conflicting_explicit_child_not_silently_retargeted():
    client, saved = pending_insertion(candidate=True)
    publish_child(client, target="Different child")
    with pytest.raises(RelevanceError, match="conflicts"):
        continuation.resume_insertion(saved, translated_child="Different child", client=client)


def test_still_missing_child_and_forged_archive_blocked():
    client, saved = pending_insertion(candidate=True)
    with pytest.raises(RelevanceError, match="not yet"):
        continuation.resume_insertion(saved, client=client)
    forged = deepcopy(saved)
    forged["relation"]["label_fr"] = "Different label"
    forged["request_sha256"] = _digest({k:v for k,v in forged.items() if k != "request_sha256"})
    with pytest.raises(RelevanceError, match="request changed"):
        continuation.resume_insertion(forged, client=client)


def test_cli_dispatches_both_continuation_modes(tmp_path, monkeypatch, capsys):
    import wikidebia_manage as manage
    client, saved = pending_insertion()
    path = tmp_path / "request.json"
    write_json(path, saved)
    publish_child(client)
    real = continuation.resume_insertion
    monkeypatch.setattr(continuation, "resume_insertion", lambda value, **kw: real(value, **kw, client=client))
    prefix = ["--root", str(tmp_path), "translation-continue", "--request", str(path)]
    assert manage.main(prefix + ["--resume-insertion"]) == 0
    assert json.loads(capsys.readouterr().out)["pages"][1]["candidate_english_title"] == "English B"
    calls = []
    monkeypatch.setattr(continuation, "run_handoff", lambda root, value, *args, **kw:
                        calls.append((root, value, args, kw)) or {"status": "scope_confirmation_required"})
    assert manage.main(prefix + ["--work", "test", "WORK-TEST"]) == 0
    assert calls == [(tmp_path, saved, ("test", "WORK-TEST"), {"confirm_handoff_sha256": None})]
