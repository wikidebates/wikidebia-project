"""Receipt-first routing; no model calls or remote wiki writes in these tests."""
import json
from pathlib import Path

import pytest

import wikidebia_quote_auto as auto
from test_wikidebia_quote_bridge import item, envelope, row_for
from test_wikidebia_published_quote_review import fixture, LOCK
from test_wikidebia_quote_prepare import setup, fake_resolver


@pytest.mark.parametrize("mode", ["integrated", "prepared"])
def test_receipt_first_only_searches_true_misses(tmp_path, monkeypatch, mode):
    hit, hit_row = fixture()
    ids = ["A0002-C001", "A0003-C001", "A0004-C001", "A0005-C001"]
    missing, retry, conflict, ai = [item(cid) for cid in ids]
    values = [hit, missing, retry, conflict, ai]
    workspace = tmp_path / "work"
    workspace.mkdir()
    owners = {v["id"]: v["id"].split("-C")[0] for v in values}
    monkeypatch.setattr(auto.bridge, "snapshot", lambda *a: (workspace, LOCK, values, owners))
    first_rows = [hit_row,
                  {**row_for(missing, "insufficient_evidence"), "evidence": {"reason": "prepared_receipt_not_found_search_not_run"}},
                  {**row_for(retry, "retry_documentary"), "evidence": {"reason": "stored_passage_not_revalidated"}},
                  {**row_for(conflict, "insufficient_evidence"), "evidence": {"reason": "conflicting_reviewed_passages"}},
                  row_for(ai, "ai_translation_required")]
    calls = []

    def fake(*args, **kwargs):
        calls.append(kwargs)
        lookup = kwargs["mode"] == "prepared"
        selected = values if lookup else [missing]
        rows = first_rows if lookup else [row_for(missing, "insufficient_evidence")]
        request = {"schema": auto.bridge.REQUEST, "source_lock_sha256": LOCK, "items": selected}
        handoff = envelope(request, rows)
        req, out = tmp_path / (kwargs["mode"] + "-req.json"), tmp_path / (kwargs["mode"] + "-out.json")
        req.write_text(json.dumps(request)); out.write_text(json.dumps(handoff))
        return {"source_lock_sha256": LOCK, "fresh_audit_requests": 2,
                "retrieval_requests": 0 if lookup else 1,
                "batches": [{"request_path": str(req), "handoff_path": str(out),
                             "handoff_sha256": auto.bridge.digest(handoff)}]}

    monkeypatch.setattr(auto.runner, "prepare", fake)
    env = {"WIKIDEBIA_QUOTE_RESOLVER_ROOT": str(tmp_path / "resolver"),
           "WIKIDEBIA_QUOTE_RESOLVER_STATE": str(tmp_path / "state"),
           "WIKIDEBIA_QUOTE_RESOLVER_MODE": mode}
    result = auto.prepare_configured(tmp_path, "debate", "work", environ=env, audit_budget=9)
    assert calls[0]["mode"] == "prepared"
    if mode == "integrated":
        assert len(calls) == 2 and calls[1]["citation_ids"] == {missing["id"]}
        assert calls[1]["audit_budget"] == 7 and result["retrieval_requests"] == 1
    else:
        assert len(calls) == 1 and result["retrieval_requests"] == 0
    assert result["candidates"] == 1 and result["states"]["retry_documentary"] == 1
    report = json.loads(Path(result["report_path"]).read_text())
    assert report["occurrence_states"][hit["id"]] == auto.bridge.REVIEWED
    assert report["rights"] == "unreviewed" and report["translation_mutated"] is False
    assert Path(report["candidates"][0]["review_template_path"]).stat().st_mode & 0o077 == 0
    assert result["publication_authorized"] is False


def test_exact_citation_subset_real_workspace(tmp_path, monkeypatch):
    project, _, work, resolver, state = setup(tmp_path)
    _, _, items, _ = auto.bridge.snapshot(project, "debat_test", work)
    calls = fake_resolver(monkeypatch, state)
    result = auto.runner.prepare(project, "debat_test", work, resolver_root=resolver,
                                 state=state, mode="integrated", citation_ids={items[0]["id"]})
    assert len(calls) == 2 and result["occurrences"] == 1
    with pytest.raises(auto.bridge.QuoteBridgeError, match="unknown_citation_selection"):
        auto.runner.prepare(project, "debat_test", work, resolver_root=resolver,
                            state=state, mode="integrated", citation_ids={"missing"})


def test_no_configuration_and_partial_configuration(tmp_path):
    assert auto.prepare_configured(tmp_path, "debate", "work", environ={}) is None
    with pytest.raises(auto.bridge.QuoteBridgeError, match="incomplete_private_quote_configuration"):
        auto.prepare_configured(tmp_path, "debate", "work", environ={"WIKIDEBIA_QUOTE_RECEIPTS_SHA256": "a"*64})


def test_bundle_requires_private_file_and_pinned_import(tmp_path, monkeypatch):
    project, resolver, state = [tmp_path / name for name in ("project", "resolver", "state")]
    for path in (project, resolver, state):
        path.mkdir(mode=0o700)
    bundle = tmp_path / "receipts.json"
    bundle.write_text("{}")
    bundle.chmod(0o644)
    with pytest.raises(auto.bridge.QuoteBridgeError, match="invalid_private_receipt_bundle"):
        auto.import_bundle(project, resolver, state, bundle, "a"*64)
    bundle.chmod(0o600)
    calls = []
    monkeypatch.setattr(auto.runner.pinned, "materialize", lambda r, t, **kw: calls.append(kw) or t/"registry_transfer.py")
    monkeypatch.setattr(auto.runner, "_invoke", lambda s, t, a, timeout: calls.append(a) or {
        "bundle_sha256": "a"*64, "rights": "unreviewed", "auto_publish": False,
        "fresh_documentary_verification": False})
    auto.import_bundle(project, resolver, state, bundle, "a"*64)
    assert calls[0] == {"entrypoint": "registry_transfer.py"}
    assert calls[1] == ["--state", str(state), "import", "--bundle", str(bundle), "--sha256", "a"*64]
    tracked = project / "receipts.json"
    tracked.write_text("{}"); tracked.chmod(0o600)
    with pytest.raises(auto.bridge.QuoteBridgeError, match="receipt_bundle_overlaps_repository"):
        auto.import_bundle(project, resolver, state, tracked, "a"*64)
