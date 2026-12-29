"""Real detached FR sources, selected quote population and non-overwriting replay."""
from copy import deepcopy
from hashlib import sha256
import json

import pytest

import wikidebia_direct_translation_source as source
import wikidebia_quote_auto as quote_auto
import wikidebia_quote_bridge as bridge
import wikidebia_quote_prepare as runner
import wikidebia_translation_request as request
from wikidebia_corpus_build import write_json
from wikidebia_direct_page_evidence import DirectPageError as RelevanceError, _digest, _read
from test_translation_request import fixture, linked


FRENCH_CHILD = (
    "{{Argument\n|titre-affiché=Argument B\n|résumé=Un raisonnement historique.\n"
    "|citations=Avant la citation.\n{{Citation|citation=Un passage français|auteur=Auteur|"
    "lien=https://www.marxists.org/francais/auteur/ouvrage.htm}}\nAprès la citation.\n"
    "|références-bibliographiques={{Référence bibliographique|titre=Ouvrage}}\n"
    "|justifications={{Justification|page=Never read|titre-affiché=Other}}\n"
    "|rubriques=Politique, Histoire\n|mots-clés=politique, histoire\n}}\n"
)


def scenario(mode="insertion"):
    client = fixture()
    client.add("fr", "French B", FRENCH_CHILD, 73)
    client.add("fr", "French A",
               "{{Argument|résumé=Existing French equivalent|interlangue=" + linked("English A")
               + "|citations={{Citation|citation=Outside scope|lien=https://www.marxists.org/francais/other.htm}}}}")
    titles = ["Parent FR", "French B"] if mode == "insertion" else ["French A", "French B"]
    saved = request.prepare_request(mode, titles, client=client)
    return client, saved


def reviewed(client, saved):
    draft = source.prepare(saved, client=client)
    review = draft["review"]
    assert not review["reviewed_all"]
    review.update(reviewer="Editor", reviewed_all=True, standalone_scope_reviewed=True)
    for page in review["pages"]:
        page.update(source_preservation_reviewed=True, title_summary_metadata_reviewed=True,
                    citation_inventory_reviewed=True, reason="Preserve the exact reviewed historical source.")
        for row in page["relations"]:
            row["reason"] = "Only this argument was requested; the French relation is preserved."
    for row in review["vocabulary"]:
        row.update(kind="noun", capitalization_policy="lowercase_common", lexical_form_reviewed=True,
                   note="Historical common noun in the published keyword list.")
    plan = source.prepare(saved, review=review, client=client)
    return review, plan


@pytest.mark.parametrize("mode", ["insertion", "standalone"])
def test_detached_source_only_inventories_pending_pages(mode):
    client, saved = scenario(mode)
    client.calls.clear()
    result = source.prepare(saved, client=client)
    page, = result["source"]["pages"]
    assert page["metadata"]["canonical_title"] == "French B"
    assert page["metadata"]["displayed_title"] == "Argument B"
    assert page["metadata"]["rubriques"] == ["Politique", "Histoire"]
    assert page["metadata"]["keywords"] == ["politique", "histoire"]
    assert page["import"]["revision_id"] == 73
    assert page["import"]["sha256"] == sha256(FRENCH_CHILD.encode()).hexdigest()
    assert page["content"]["summary"] == "Un raisonnement historique."
    assert page["content"]["summary_provenance"] == "historical_existing"
    assert len(page["content"]["citations"]) == 1
    assert len(page["content"]["citation_passages"]) == 2
    assert page["outgoing_relations"][0]["title"] == "Never read"
    assert page["content"]["documentation_raw"]["bibliography"].startswith("{{Référence")
    assert result["source"]["complete_corpus"] is False
    assert result["source"]["french_normalization_claimed"] is False
    assert result["source"]["documentary_reverification_claimed"] is False
    assert not result["publication_authorized"] and result["documentary_requests"] == 0
    assert "Outside scope" not in json.dumps(result)
    assert all("Never read" not in titles for _, titles in client.calls)
    assert len(client.calls) == 2
    if mode == "standalone":
        assert result["source"]["existing_titles_requiring_equivalence_review"] == ["French A"]


@pytest.mark.parametrize("field", ["unreviewed", "source", "citation", "relation", "lexical", "page"])
def test_group_review_requires_exact_source_and_scope(field):
    client, saved = scenario()
    review, _ = reviewed(client, saved)
    if field == "unreviewed":
        review["reviewed_all"] = False
    elif field == "source":
        review["source_payload_sha256"] = "a" * 64
    elif field == "citation":
        review["pages"][0]["citation_inventory_reviewed"] = False
    elif field == "relation":
        review["pages"][0]["relations"][0]["reason"] = ""
    elif field == "lexical":
        review["vocabulary"][0]["kind"] = "proper_name"
    else:
        review["pages"][0]["id"] = "wrong"
    with pytest.raises(RelevanceError):
        source.prepare(saved, review=review, client=client)


def test_seal_reuses_canonical_field_draft_and_preserves_edited_draft(tmp_path, monkeypatch):
    client, saved = scenario()
    review, plan = reviewed(client, saved)
    with pytest.raises(RelevanceError, match="Confirm the exact"):
        source.seal_source(tmp_path, saved, review, "0" * 64, client=client, with_quotes=False)
    assert not (tmp_path / ".state").exists()
    seen = []

    def quotes(project, debate, work, *, snapshot_provider, lock_id):
        assert debate is None and work is None
        snapshot = snapshot_provider()
        assert snapshot_provider() == snapshot
        workspace, lock, items, owners = snapshot
        assert workspace == tmp_path / ".state/direct-translation" / saved["request_sha256"]
        assert lock_id == "direct-translation-" + saved["request_sha256"]
        assert lock == sha256((workspace / source.LOCK_PATH).read_bytes()).hexdigest()
        assert len(items) == 1 and items[0]["wiki_title"] == "French B" and items[0]["revision"] == 73
        assert items[0]["source_parameters"][0] == {"name": "citation", "value": "Un passage français"}
        assert set(owners) == {items[0]["id"]}
        seen.append(snapshot)
        return {"status": "configured_quote_preparation"}

    monkeypatch.setattr(quote_auto, "prepare_configured", quotes)
    result = source.seal_source(tmp_path, saved, review, plan["source_sha256"], client=client)
    assert result["arguments"] == 1 and result["quote_preparation"]["status"] == "configured_quote_preparation"
    assert not result["work_created"] and not result["complete_corpus"] and not result["publication_authorized"]
    workspace, original, lock = source.verify_workspace(tmp_path, saved["request_sha256"])
    assert original == saved and lock == plan["source_lock"]
    assert (workspace / lock["pages"][0]["import"]["import_path"]).read_bytes() == FRENCH_CHILD.encode()
    path = workspace / source.DRAFT_PATH
    draft = _read(path)
    assert draft["schema"] == source.DRAFT_SCHEMA
    assert "debate" not in draft and "debate_id" not in draft and "work_id" not in draft
    row, = draft["arguments"]
    assert row["translation"]["french"]["content"] == lock["pages"][0]["content"]
    assert row["translation"]["status"] == "pending"
    assert row["translation"]["citations"][0]["status"] == "pending"
    assert [v["fr"] for v in draft["vocabulary"]] == ["histoire", "politique"]
    draft["arguments"][0]["translation"]["summary"] = "A work in progress."
    write_json(path, draft)
    assert source.seal_source(tmp_path, saved, review, plan["source_sha256"], client=client,
                              with_quotes=False)["status"] == "detached_translation_review_ready"
    assert _read(path) == draft and len(seen) == 1
    assert not (tmp_path / "corpus").exists()
    assert not (tmp_path / ".state/editorial-workspaces").exists()
    assert not (tmp_path / ".state/published").exists()


def test_live_revision_change_blocks_source_and_quote_resume(tmp_path, monkeypatch):
    client, saved = scenario()
    review, plan = reviewed(client, saved)
    client.data["fr"]["French B"]["revision_id"] += 1
    with pytest.raises(RelevanceError, match="request changed"):
        source.seal_source(tmp_path, saved, review, plan["source_sha256"], client=client)
    assert not (tmp_path / ".state").exists()
    client.data["fr"]["French B"]["revision_id"] -= 1
    source.seal_source(tmp_path, saved, review, plan["source_sha256"], client=client, with_quotes=False)
    client.data["fr"]["French B"]["revision_id"] += 1
    monkeypatch.setattr(quote_auto, "prepare_configured",
                        lambda *a, **k: pytest.fail("No quote lookup from stale source"))
    with pytest.raises(RelevanceError, match="request changed"):
        source.prepare_quotes(tmp_path, saved["request_sha256"], client=client)


def test_modified_import_and_rehashed_source_lock_are_rejected(tmp_path):
    client, saved = scenario()
    review, plan = reviewed(client, saved)
    source.seal_source(tmp_path, saved, review, plan["source_sha256"], client=client, with_quotes=False)
    workspace, _, lock = source.verify_workspace(tmp_path, saved["request_sha256"])
    path = workspace / lock["pages"][0]["import"]["import_path"]
    path.write_text(FRENCH_CHILD + "extra", encoding="utf-8")
    with pytest.raises(RelevanceError, match="original French bytes changed"):
        source.quote_snapshot(tmp_path, saved["request_sha256"])
    path.write_bytes(FRENCH_CHILD.encode())
    lock["pages"][0]["content"]["summary"] = "Altered French source"
    lock["source_sha256"] = _digest({k: v for k,v in lock.items() if k != "source_sha256"})
    write_json(workspace / source.LOCK_PATH, lock)
    with pytest.raises(RelevanceError, match="source lock differs"):
        source.quote_snapshot(tmp_path, saved["request_sha256"])


@pytest.mark.parametrize("parameter", ["|custom=Unsupported", "|débat-dédié=", "|débat-dédié={{Débat détaillé|page=Other}}", "|rubriques=Not a section"])
def test_unsupported_source_never_silently_discarded(parameter):
    client = fixture()
    client.add("fr", "French B", "{{Argument|résumé=Source B" + parameter + "}}")
    saved = request.prepare_request("standalone", ["French B"], client=client)
    with pytest.raises(ValueError):
        source.prepare(saved, client=client)


def test_existing_candidate_cannot_be_retranslated():
    client = fixture()
    saved = request.prepare_request("standalone", ["French A"], client=client)
    with pytest.raises(RelevanceError, match="No untranslated page"):
        source.prepare(saved, client=client)


def test_detached_reader_runs_shared_preparation_without_fake_work(tmp_path):
    lock = "a" * 64
    snapshots = []
    workspace = tmp_path / "real-source"
    workspace.mkdir()

    def read():
        snapshots.append(1)
        return workspace, lock, [], {}

    ident = "direct-translation-" + lock
    result = runner.prepare(tmp_path, None, None, resolver_root=tmp_path / "resolver",
                            state=tmp_path / "unused", mode="prepared", snapshot_provider=read, lock_id=ident)
    assert result["occurrences"] == 0 and result["source_lock_sha256"] == lock
    assert len(snapshots) == 2
    lookup, search = runner.prepare_receipt_first_wave(tmp_path, None, None, resolver_root=tmp_path / "resolver",
                            state=tmp_path / "unused", mode="prepared", citation_ids=[],
                            snapshot_provider=read, lock_id=ident)
    assert search is None and lookup["occurrences"] == 0 and len(snapshots) == 3
    with pytest.raises(bridge.QuoteBridgeError, match="invalid_detached_quote_source"):
        runner._source_reader(tmp_path, "test", "WORK-TEST", read, ident)
    with pytest.raises(bridge.QuoteBridgeError, match="invalid_detached_quote_source"):
        runner._source_reader(tmp_path, None, None, read, "unsafe")
    with pytest.raises(bridge.QuoteBridgeError, match="unexpected_detached_lock"):
        runner._source_reader(tmp_path, "test", "WORK-TEST", None, ident)


def test_configured_quote_engine_does_not_dispatch_without_eligible_items(tmp_path):
    calls = []

    def read():
        calls.append(True)
        return tmp_path, "a" * 64, [], {}

    assert quote_auto.prepare_configured(tmp_path, None, None, environ={},
                                         registry_settings=object(), snapshot_provider=read,
                                         lock_id="direct-translation-" + "a" * 64) is None
    assert calls == [True]


def test_cli_prepares_detached_source_without_corpus(tmp_path, monkeypatch, capsys):
    import wikidebia_manage as manage
    client, saved = scenario()
    path = tmp_path / "request.json"
    write_json(path, saved)
    prepare = source.prepare
    monkeypatch.setattr(source, "prepare", lambda value, **kw: prepare(value, **kw, client=client))
    prefix = ["--root", str(tmp_path), "translation-direct-source", "--request", str(path)]
    assert manage.main(prefix) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "source_review_required" and not result["publication_authorized"]
    assert not (tmp_path / ".state").exists()


def test_cli_source_review_output_is_complete_and_exclusive(tmp_path, monkeypatch):
	import argparse
	client, saved = scenario()
	request_path = tmp_path / "request.json"
	write_json(request_path, saved)
	output = tmp_path / "source-review.json"
	real_prepare = source.prepare
	monkeypatch.setattr(source, "prepare",
		lambda saved, review=None: real_prepare(saved, review=review, client=client))
	parser = argparse.ArgumentParser()
	source.add_arguments(parser)
	args = parser.parse_args(["--request", str(request_path), "--output", str(output)])
	assert source.run(tmp_path, args) == 0
	raw = output.read_bytes()
	assert json.loads(raw)["review"]["reviewed_all"] is False
	assert source.run(tmp_path, args) == 2
	assert output.read_bytes() == raw
	assert not (tmp_path / ".state").exists()
