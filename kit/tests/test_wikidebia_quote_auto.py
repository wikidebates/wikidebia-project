"""Receipt-first routing; no model calls or remote wiki writes in these tests."""
import json
from pathlib import Path

import pytest

import wikidebia_quote_auto as auto
from test_wikidebia_quote_bridge import item, envelope, row_for
from test_wikidebia_published_quote_review import fixture, LOCK
from test_wikidebia_quote_prepare import setup, fake_resolver


@pytest.mark.parametrize("mode", ["integrated", "prepared"])
@pytest.mark.parametrize("shared_wave", [False, True])
def test_receipt_first_only_searches_true_misses(tmp_path, monkeypatch, mode, shared_wave):
    hit, hit_row = fixture()
    ids = ["A0002-C001", "A0003-C001", "A0004-C001", "A0005-C001"]
    missing, retry, conflict, ai = [item(cid) for cid in ids]
    ai['source_parameters'][1]['value'] = 'https://fr.wikisource.org/wiki/Texte'
    values = [hit, missing, retry, conflict, ai]
    workspace = tmp_path / "work"
    workspace.mkdir()
    owners = {v["id"]: v["id"].split("-C")[0] for v in values}
    monkeypatch.setattr(auto.bridge, "snapshot", lambda *a: (workspace, LOCK, values, owners))
    first_rows = [hit_row,
                  {**row_for(missing, "insufficient_evidence"), "evidence": {"reason": "prepared_receipt_not_found_search_not_run"}},
                  {**row_for(retry, "retry_documentary"), "evidence": {"reason": "prepared_correspondence_pending"}},
                  {**row_for(conflict, "insufficient_evidence"), "evidence": {"reason": "conflicting_reviewed_passages"}}]
    calls = []

    def fake(*args, **kwargs):
        calls.append(kwargs)
        lookup = kwargs["mode"] == "prepared"
        selected = [v for v in values if v["id"] in kwargs["citation_ids"]]
        assert selected == ([hit, missing, retry, conflict] if lookup else [missing])
        rows = first_rows if lookup else [row_for(missing, "insufficient_evidence")]
        request = {"schema": auto.bridge.REQUEST, "source_lock_sha256": LOCK, "items": selected}
        handoff = envelope(request, rows)
        req, out = tmp_path / (kwargs["mode"] + "-req.json"), tmp_path / (kwargs["mode"] + "-out.json")
        req.write_text(json.dumps(request)); out.write_text(json.dumps(handoff))
        return {"source_lock_sha256": LOCK, "fresh_audit_requests": 2,
                "retrieval_requests": 0 if lookup else 1,
                "batches": [{"request_path": str(req), "handoff_path": str(out),
                             "handoff_sha256": auto.bridge.digest(handoff)}]}

    monkeypatch.setattr(auto.runner, "SHARED_WAVE_ACTIVE", shared_wave)
    if shared_wave:
        def wave(*args, **kwargs):
            assert kwargs["mode"] == mode
            first = fake(*args, **{**kwargs, "mode": "prepared"})
            second = (fake(*args, **{**kwargs, "mode": "integrated",
                                     "citation_ids": {missing["id"]}, "audit_budget": 7})
                      if mode == "integrated" else None)
            return first, second
        monkeypatch.setattr(auto.runner, "prepare_receipt_first_wave", wave)
        monkeypatch.setattr(auto.runner, "prepare",
                            lambda *a, **kw: pytest.fail("Shared wave must not dispatch a second process"))
    else:
        monkeypatch.setattr(auto.runner, "prepare", fake)
    env = {"WIKIDEBIA_QUOTE_RESOLVER_ROOT": str(tmp_path / "resolver"),
           "WIKIDEBIA_QUOTE_RESOLVER_STATE": str(tmp_path / "state"),
           "WIKIDEBIA_QUOTE_RESOLVER_MODE": mode}
    result = auto.prepare_configured(tmp_path, "debate", "work", environ=env, audit_budget=9)
    assert calls[0]["mode"] == "prepared"
    assert calls[0]["citation_ids"] == {hit["id"], missing["id"], retry["id"], conflict["id"]}
    if mode == "integrated":
        assert len(calls) == 2 and calls[1]["citation_ids"] == {missing["id"]}
        assert calls[1]["audit_budget"] == 7 and result["retrieval_requests"] == 1
    else:
        assert len(calls) == 1 and result["retrieval_requests"] == 0
    assert result["candidates"] == 1 and result["states"]["retry_documentary"] == 1
    assert result["known_correspondence_hashes"] == {retry["id"]: auto.bridge.digest(first_rows[2])}
    assert result["known_correspondence_reasons"] == {"prepared_correspondence_pending": 1}
    assert result["receipt_lookup_occurrences"] == result["eligible_occurrences"] == 4
    assert result["correspondence_search_requested_occurrences"] == int(mode == "integrated")
    assert result["revalidated_candidates"] == 1
    report = json.loads(Path(result["report_path"]).read_text())
    assert report["counters"]["correspondence_search_requested_occurrences"] == int(mode == "integrated")
    assert report["occurrence_states"][hit["id"]] == auto.bridge.REVIEWED
    assert report["occurrence_states"][ai["id"]] == "ai_translation_required"
    assert report["states"]["ai_translation_required"] == 1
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


def test_no_configuration_and_partial_configuration(tmp_path, monkeypatch):
    assert auto.prepare_configured(tmp_path, "debate", "work", environ={}) is None
    source = item()
    monkeypatch.setattr(auto.bridge, "snapshot", lambda *a: (tmp_path, LOCK, [source], {source["id"]: "A0001"}))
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


def test_mia_prefilter_uses_only_literal_link_host():
    source = item()
    positive = (
        "https://www.marxists.org/francais/test/a.htm",
        "http://marxists.org/francais/test/a.htm#note",
        "marxists.org/francais/test/a.htm",
        "www.marxists.org/francais/test/a.htm",
        "//MARXISTS.ORG/francais/test/a.htm",
        "[https://www.marxists.org/francais/test/a.htm Texte]",
        "<!--note-->[https://marxists.org/francais/test/a.htm Texte]<!--fin-->",
    )
    negative = (
        "",
        "https://fr.wikisource.org/wiki/Texte",
        "https://wikirouge.net/texts/fr/Texte",
        "https://example.org/?source=https://marxists.org/francais/test/a.htm",
        "https://marxists.org.example.org/francais/test/a.htm",
        "https://notmarxists.org/francais/test/a.htm",
        "https://marxists.org@example.org/francais/test/a.htm",
        "[https://example.org/article marxists.org]",
        "<!--https://marxists.org/francais/test/a.htm-->",
        "[[Marxists.org]]",
    )
    for link in positive:
        source["source_parameters"][1]["value"] = link
        assert auto.potential_mia_link(source), link
    for link in negative:
        source["source_parameters"][1]["value"] = link
        assert not auto.potential_mia_link(source), link
    source["source_parameters"].pop()
    source["source_parameters"].append({"name": "ouvrage", "value": positive[0]})
    assert not auto.potential_mia_link(source)


def test_no_mia_skips_private_configuration_transport_and_resolver(tmp_path, monkeypatch):
    import wikidebia_quote_receipt_snapshot as encrypted
    import wikidebia_quote_receipt_relay as relay

    def forbidden(*a, **kw):
        pytest.fail("Private receipt access is unnecessary without a MIA link")

    for module, name in ((encrypted, "fetch"), (relay, "fetch"),
                         (auto, "import_received"), (auto, "import_bundle"),
                         (auto.runner, "_private_state"), (auto.runner, "prepare")):
        monkeypatch.setattr(module, name, forbidden)
    non_mia = item()
    non_mia["source_parameters"][1]["value"] = "https://fr.wikisource.org/wiki/Texte"
    no_link = item("A0002-C001")
    no_link["source_parameters"].pop()
    configs = (
        {"WIKIDEBIA_QUOTE_RECEIPTS_KEY": "a"*64},
        {"WIKIDEBIA_QUOTE_RECEIPTS_URL": "https://example.org/private/receipts",
         "WIKIDEBIA_QUOTE_RECEIPTS_KEY": "a"*64},
        {"WIKIDEBIA_QUOTE_RECEIPTS_URL": "https://example.org/private/receipts"},
        {"WIKIDEBIA_QUOTE_RECEIPTS_BUNDLE": str(tmp_path / "unavailable.json"),
         "WIKIDEBIA_QUOTE_RECEIPTS_SHA256": "b"*64},
        {"WIKIDEBIA_QUOTE_RESOLVER_STATE": str(tmp_path / "unavailable")},
    )
    for items in ([], [non_mia, no_link]):
        owners = {src["id"]: src["id"].split("-C")[0] for src in items}
        monkeypatch.setattr(auto.bridge, "snapshot", lambda *a: (tmp_path, LOCK, items, owners))
        for config in configs:
            for mode in ("prepared", "integrated"):
                env = {**config, "WIKIDEBIA_QUOTE_RESOLVER_MODE": mode}
                assert auto.prepare_configured(tmp_path, "debate", "work", environ=env) is None
    assert not (tmp_path / ".state" / "quote-resolver").exists()


def _import_cache_fixture(tmp_path, monkeypatch):
    import sqlite3

    project, resolver, state = [tmp_path / name for name in ("project", "resolver", "state")]
    for path in (project, resolver, state):
        path.mkdir(mode=0o700)
    db_path = state / "works.sqlite3"
    lock = state / "campaign.lock"
    lock.touch(mode=0o600)
    rows = []
    for n in range(2):
        entry = {"source": {"source_key": str(n + 1) * 64}, "fixture": n}
        rows.append({"entry_sha256": auto.bridge.digest(entry), "entry": entry})
    rows.sort(key=lambda row: row["entry_sha256"])
    value = {"schema": "wikidebia-prepared-receipt-transfer-1", "entries": rows,
             "rights": "unreviewed", "auto_publish": False}
    bundle = tmp_path / "bundle.json"
    bundle.write_bytes(auto.bridge.canonical_json(value) + b"\n")
    bundle.chmod(0o600)
    sha = auto.bridge.digest(value)
    calls = []

    def pinned_import(script, temporary, args, timeout):
        calls.append(args)
        with sqlite3.connect(db_path) as db:
            db.execute("CREATE TABLE IF NOT EXISTS prepared_citations_v1 "
                       "(entry_sha256 TEXT PRIMARY KEY, source_key TEXT, entry TEXT)")
            for row in rows:
                entry = row["entry"]
                db.execute("INSERT OR REPLACE INTO prepared_citations_v1 VALUES (?,?,?)",
                           (row["entry_sha256"], entry["source"]["source_key"],
                            auto.bridge.canonical_json(entry).decode("utf-8")))
        db_path.chmod(0o600)
        return {"bundle_sha256": sha, "entries": len(rows), "inserted": len(rows),
                "already_present": 0, "conflicting_sources": 0, "rights": "unreviewed",
                "auto_publish": False, "fresh_documentary_verification": False}

    monkeypatch.setattr(auto.runner.pinned, "materialize", lambda *a, **kw: Path("fake.py"))
    monkeypatch.setattr(auto.runner, "_invoke", pinned_import)
    return (project, resolver, state, bundle, sha), rows, calls


def test_unchanged_verified_import_skips_pinned_transfer(tmp_path, monkeypatch):
    import sqlite3

    args, rows, calls = _import_cache_fixture(tmp_path, monkeypatch)
    state = args[2]
    assert auto.import_bundle(*args)["inserted"] == 2
    assert (state / auto.IMPORT_CACHE).stat().st_mode & 0o077 == 0
    # Additional local receipts for unrelated sources must not cause a reimport.
    with sqlite3.connect(state / "works.sqlite3") as db:
        db.execute("INSERT INTO prepared_citations_v1 VALUES (?,?,?)", ("a"*64, "b"*64, "{}"))
    result = auto.import_bundle(*args)
    assert result["import_skipped"] is True
    assert result["already_present"] == 2 and result["inserted"] == 0
    assert result["fresh_documentary_verification"] is False and result["auto_publish"] is False
    assert len(calls) == 1


@pytest.mark.parametrize("fault", ["missing", "altered", "conflict", "marker", "pin", "database"])
def test_import_cache_falls_back_to_pinned_transfer(tmp_path, monkeypatch, fault):
    import sqlite3

    args, rows, calls = _import_cache_fixture(tmp_path, monkeypatch)
    state = args[2]
    auto.import_bundle(*args)
    db_path = state / "works.sqlite3"
    if fault == "marker":
        (state / auto.IMPORT_CACHE).write_text("{}")
    elif fault == "pin":
        monkeypatch.setattr(auto.runner.pinned, "RESOLVER_COMMIT", "f"*40)
    elif fault == "database":
        db_path.unlink()
    else:
        with sqlite3.connect(db_path) as db:
            if fault == "missing":
                db.execute("DELETE FROM prepared_citations_v1 WHERE entry_sha256=?",
                           (rows[0]["entry_sha256"],))
            elif fault == "altered":
                db.execute("UPDATE prepared_citations_v1 SET entry='{}' WHERE entry_sha256=?",
                           (rows[0]["entry_sha256"],))
            else:
                db.execute("INSERT INTO prepared_citations_v1 VALUES (?,?,?)",
                           ("a"*64, rows[0]["entry"]["source"]["source_key"], "{}"))
    assert not auto.import_bundle(*args).get("import_skipped", False)
    assert len(calls) == 2


def test_import_cache_does_not_bypass_bundle_validation(tmp_path, monkeypatch):
    args, rows, calls = _import_cache_fixture(tmp_path, monkeypatch)
    auto.import_bundle(*args)
    args[3].write_bytes(b"{}\n")

    def refuse(*a, **kw):
        raise auto.bridge.QuoteBridgeError("pinned_refuses_changed_bundle")

    monkeypatch.setattr(auto.runner, "_invoke", refuse)
    with pytest.raises(auto.bridge.QuoteBridgeError, match="pinned_refuses_changed_bundle"):
        auto.import_bundle(*args)


@pytest.mark.parametrize("fault", [None, "missing", "changed", "scope", "competing", "extra_receipt"])
def test_enriched_import_cache_requires_exact_documentary_registry(tmp_path, monkeypatch, fault):
    import sqlite3
    from wikidebia_quote_receipt_relay import BUNDLE_V2

    args, rows, calls = _import_cache_fixture(tmp_path, monkeypatch)
    project, resolver, state, bundle, _ = args
    original_invoke = auto.runner._invoke
    attestation = {"document": {"fixture": "english-document"}, "scope": {"kind": "edition"},
                   "origin_receipt_sha256": rows[0]["entry_sha256"], "decision": {"fixture": True}}
    att_key = auto.bridge.digest(attestation)
    scope_key = auto.bridge.digest({"document": attestation["document"], "scope": attestation["scope"]})
    att_raw = auto.bridge.canonical_json(attestation).decode("utf-8")
    value = {"schema": BUNDLE_V2, "entries": rows,
             "documentary_attestations": [{"attestation_sha256": att_key, "entry": attestation}],
             "rights": "unreviewed", "auto_publish": False}
    bundle.write_bytes(auto.bridge.canonical_json(value) + b"\n")
    sha = auto.bridge.digest(value)
    db_path = state / "works.sqlite3"

    def import_fixture(*a):
        result = original_invoke(*a)
        with sqlite3.connect(db_path) as db:
            db.execute("CREATE TABLE IF NOT EXISTS documentary_attestations_v1 "
                       "(attestation_sha256 TEXT PRIMARY KEY, scope_key TEXT, entry TEXT)")
            db.execute("INSERT OR REPLACE INTO documentary_attestations_v1 VALUES (?,?,?)",
                       (att_key, scope_key, att_raw))
        return {**result, "bundle_sha256": sha, "attestations": 1,
                "attestations_inserted": 1, "attestations_already_present": 0}

    monkeypatch.setattr(auto.runner, "_invoke", import_fixture)
    args = (project, resolver, state, bundle, sha)
    assert auto.import_bundle(*args)["attestations"] == 1
    with sqlite3.connect(db_path) as db:
        if fault == "missing":
            db.execute("DELETE FROM documentary_attestations_v1")
        elif fault == "changed":
            db.execute("UPDATE documentary_attestations_v1 SET entry='{}'")
        elif fault == "scope":
            db.execute("UPDATE documentary_attestations_v1 SET scope_key=?", ("f"*64,))
        elif fault == "competing":
            db.execute("INSERT INTO documentary_attestations_v1 VALUES (?,?,?)",
                       ("f"*64, scope_key, "{}"))
        elif fault == "extra_receipt":
            db.execute("INSERT INTO prepared_citations_v1 VALUES (?,?,?)",
                       ("f"*64, "e"*64, "{}"))
    result = auto.import_bundle(*args)
    assert result.get("import_skipped", False) == (fault is None)
    assert len(calls) == (1 if fault is None else 2)
    if fault is None:
        assert result["attestations_already_present"] == 1
        assert result["attestations_inserted"] == 0
        assert result["auto_publish"] is False

def test_portable_preparation_queries_once_and_omits_redundant_review_template(tmp_path, monkeypatch):
    from test_wikidebia_published_quote_review import portable_fixture

    src, row = fixture()
    workspace = tmp_path / "work"
    workspace.mkdir()
    owners = {src["id"]: "A0001"}
    monkeypatch.setattr(auto.bridge, "snapshot", lambda *a: (workspace, LOCK, [src], owners))
    monkeypatch.setattr(auto.published.contract, "PORTABLE_ACTIVE", True)
    req = {"schema": auto.bridge.REQUEST, "source_lock_sha256": LOCK, "items": [src]}
    handoff = envelope(req, [row])
    request_path, output_path = tmp_path / "request.json", tmp_path / "handoff.json"
    request_path.write_text(json.dumps(req))
    output_path.write_text(json.dumps(handoff))
    calls = []

    def lookup(*args, **kwargs):
        assert kwargs["mode"] == "prepared"
        calls.append("lookup")
        return {"source_lock_sha256": LOCK, "fresh_audit_requests": 2, "retrieval_requests": 0,
                "batches": [{"request_path": str(request_path), "handoff_path": str(output_path),
                             "handoff_sha256": auto.bridge.digest(handoff)}]}

    def documentary(*args, **kwargs):
        candidates = args[3]
        assert len(candidates) == 1
        assert kwargs["target_policy_sha256"] == auto.published.contract.documentary_policy_sha256()
        calls.append("documentary")
        return {"evidence": {src["id"]: portable_fixture(candidates[0])}, "pending": {},
                "blocked_local": [], "publication_authorized": False}

    state = tmp_path / ".state" / "quote-resolver"
    state.mkdir(mode=0o700, parents=True)
    import sqlite3
    db = sqlite3.connect(state / "works.sqlite3")
    with db:
        db.execute("CREATE TABLE documentary_attestations_v1 (fixture TEXT)")
    db.close()
    (state / "works.sqlite3").chmod(0o600)
    monkeypatch.setattr(auto.runner, "SHARED_WAVE_ACTIVE", True)
    monkeypatch.setattr(auto.runner, "prepare_receipt_first_wave",
                        lambda *a, **kw: (lookup(*a, **kw), None))
    monkeypatch.setattr(auto.published, "query_portable_reviews", documentary)
    env = {"WIKIDEBIA_QUOTE_RESOLVER_ROOT": str(tmp_path / "resolver"),
           "WIKIDEBIA_QUOTE_RESOLVER_STATE": str(state),
           "WIKIDEBIA_QUOTE_RESOLVER_MODE": "prepared"}
    result = auto.prepare_configured(tmp_path, "debate", "work", environ=env)
    assert calls == ["lookup", "documentary"] and result["retrieval_requests"] == 0
    report = json.loads(Path(result["report_path"]).read_text())
    entry, = report["candidates"]
    assert "review_template_path" not in entry
    assert entry["documentary_evidence_sha256"] == result["portable_reuse"]["evidence_hashes"][src["id"]]
    proof_path, = (workspace / "audits/quote-resolver/published-quotes/evidence").glob("*.json")
    proof = json.loads(proof_path.read_text())
    assert proof["documentary_proof"] and proof_path.stat().st_mode & 0o077 == 0
    assert proof["evidence_sha256"] == entry["documentary_evidence_sha256"]
    assert not result["publication_authorized"]

@pytest.mark.parametrize("case", ["unchanged", "later_day", "missing", "conflict", "changed", "missing_config",
                                  "fresh_snapshot", "old_snapshot", "cached_snapshot", "cached_conflict"])
def test_final_portable_registry_check_reuses_only_current_identical_attestations(tmp_path, monkeypatch, case):
    from copy import deepcopy
    from test_wikidebia_published_quote_review import prepare, portable_fixture

    contract = auto.published.contract
    monkeypatch.setattr(contract, "PORTABLE_ACTIVE", True)
    monkeypatch.setattr(contract, "documentary_today", lambda: "2026-11-30")
    src, row = fixture()
    candidate, = prepare(src, row)
    cid = src["id"]
    wrapper = portable_fixture(candidate)
    proof = contract.lockable_portable_evidence(wrapper)
    arguments = [{"id": "A0001", "citations": [{
        "id": cid, "translation_origin": "published_translation",
        "published_quote_evidence": proof,
    }]}]
    saved = deepcopy(arguments)
    calls = []
    synchronized = case in {"fresh_snapshot", "old_snapshot", "cached_snapshot", "cached_conflict"}
    meta = {"authenticated": True,
            "source": "cache_unavailable" if case.startswith("cached_") else "remote",
            "generated_at_unix": 1800000000,
            "age_seconds": 60 if case == "fresh_snapshot" else 86400 * 7,
            "authenticated_and_fresh": case == "fresh_snapshot"}

    def forbidden(*a, **kw):
        pytest.fail("No correspondence search or fresh handoff at final check")

    monkeypatch.setattr(auto.runner, "prepare", forbidden)
    def settings(*a, **kw):
        calls.append("settings")
        assert kw["require_enriched_remote"] is True
        assert kw["synchronize"] is synchronized
        assert kw["require_fresh"] is False
        transfer = {"snapshot_status": meta} if synchronized else None
        return None if case == "missing_config" else (tmp_path, tmp_path, "prepared", transfer,
                                                       "encrypted_snapshot" if synchronized else "local")

    def lookup(*a, **kw):
        calls.append("query")
        assert a[3] == [candidate]
        assert kw["target_policy_sha256"] == contract.documentary_policy_sha256()
        result = {"evidence": {}, "pending": {}, "blocked_local": [],
                  "publication_authorized": False}
        if case in ("missing", "conflict", "cached_conflict"):
            result["pending"][cid] = ["passage:missing" if case == "missing"
                                      else "rights_document:competing_attestations"]
            if case != "missing":
                result["blocked_local"] = [cid]
        else:
            current = deepcopy(wrapper["documentary_proof"])
            current["applicability"]["as_of"] = contract.documentary_today()
            if case == "changed":
                scope = current["applicability"]["scopes"]["passage"]
                old = scope["attestation_sha256s"][0]
                attestation = current["attestations"].pop(old)
                attestation["decision"]["page"] = "28"
                new = contract.digest(attestation)
                current["attestations"][new] = attestation
                scope["attestation_sha256s"] = [new]
                current["applicability"]["projected_metadata"]["page"] = "28"
            result["evidence"][cid] = contract.make_portable_evidence(
                candidate, contract.digest(candidate), current,
                target_policy_sha256=kw["target_policy_sha256"], as_of=kw["as_of"])
        return result

    monkeypatch.setattr(auto, "_configured_registry", settings)
    monkeypatch.setattr(auto.published, "query_portable_reviews", lookup)
    if case == "later_day":
        monkeypatch.setattr(contract, "documentary_today", lambda: "2026-12-01")
    if case in ("unchanged", "later_day", "fresh_snapshot", "old_snapshot", "cached_snapshot"):
        result = auto.check_portable_registry(tmp_path, arguments, LOCK, environ={}, synchronize=synchronized)
        if synchronized:
            assert result.pop("registry_snapshot") == meta
            warning = result.pop("registry_freshness_warning", None)
            assert bool(warning) is not meta["authenticated_and_fresh"]
            if warning:
                assert "révocations ultérieures non confirmées" in warning
        assert result == {"checked": 1, "publication_authorized": False,
                          "fresh_documentary_verification": False}
    else:
        with pytest.raises(auto.bridge.QuoteBridgeError, match=(
                "configuration_required" if case == "missing_config" else "review_required")):
            auto.check_portable_registry(tmp_path, arguments, LOCK, environ={}, synchronize=synchronized)
    assert arguments == saved
    assert calls == (["settings"] if case == "missing_config" else ["settings", "query"])


def test_progressive_portable_registry_checks_multiple_pages_in_one_query(tmp_path, monkeypatch):
    from copy import deepcopy
    from test_wikidebia_published_quote_review import portable_fixture

    contract = auto.published.contract
    monkeypatch.setattr(contract, "PORTABLE_ACTIVE", True)
    candidates, wrappers, arguments = [], {}, []
    for page_id in ("A0001", "A0002"):
        src, row = fixture(source_item=item(page_id + "-C001"))
        req = {"schema": auto.bridge.REQUEST, "source_lock_sha256": LOCK, "items": [src]}
        handoff = envelope(req, [row])
        candidate, = auto.published.prepare(req, handoff, auto.bridge.digest(handoff),
                                            LOCK, [src], {src["id"]: page_id})
        wrapper = portable_fixture(candidate)
        candidates.append(candidate)
        wrappers[src["id"]] = wrapper
        arguments.append({"id": page_id, "citations": [{
            "id": src["id"], "translation_origin": "published_translation",
            "published_quote_evidence": contract.lockable_portable_evidence(wrapper),
        }]})
    saved = deepcopy(arguments)
    calls = []
    monkeypatch.setattr(auto, "_configured_registry",
                        lambda *a, **kw: (tmp_path, tmp_path, "prepared", None, "local"))

    def lookup(*a, **kw):
        calls.append(a[3])
        return {"evidence": {"A0001-C001": wrappers["A0001-C001"]},
                "pending": {"A0002-C001": ["passage:missing"]},
                "blocked_local": [], "publication_authorized": False}

    monkeypatch.setattr(auto.published, "query_portable_reviews", lookup)
    result = auto.check_portable_registry(tmp_path, arguments, LOCK, defer_conflicts=True)
    assert result == {"checked": 1, "deferred_page_ids": ["A0002"],
                      "publication_authorized": False, "fresh_documentary_verification": False}
    assert calls == [candidates]
    with pytest.raises(auto.bridge.QuoteBridgeError, match="A0002-C001"):
        auto.check_portable_registry(tmp_path, arguments, LOCK)
    assert arguments == saved and calls == [candidates, candidates]


@pytest.mark.parametrize("fresh", [True, False])
def test_final_publication_reports_snapshot_freshness_without_blocking(tmp_path, monkeypatch, capsys, fresh):
    import wikidebia_final_publication as final

    result = {"checked": 1, "publication_authorized": False,
              "fresh_documentary_verification": False,
              "registry_snapshot": {"authenticated": True, "source": "remote" if fresh else "cache_unavailable",
                                    "age_seconds": 60 if fresh else 86400,
                                    "authenticated_and_fresh": fresh}}
    if not fresh:
        result["registry_freshness_warning"] = "révocations ultérieures non confirmées"
    calls = []
    def check(root, package, *, synchronize, page_ids):
        assert synchronize
        calls.append(page_ids)
        return result
    monkeypatch.setattr(auto, "check_portable_package", check)
    plan = {"actions": [
        {"page_id": "A0001", "operation": "skip"},
        {"page_id": "A0002", "operation": "create"},
        {"page_id": "A0003", "operation": "update"},
    ]}
    assert final._check_current_portable_package(
        tmp_path, tmp_path / "release", synchronize=True, plan=plan) == result
    assert calls == [{"A0002", "A0003"}]
    plan["actions"] = plan["actions"][:1]
    assert final._check_current_portable_package(
        tmp_path, tmp_path / "release", synchronize=True, plan=plan) is None
    assert calls == [{"A0002", "A0003"}]
    output = capsys.readouterr()
    assert output.out == ""
    if fresh:
        assert output.err == ""
    else:
        assert "Avertissement citations" in output.err
        assert "cache_unavailable" in output.err and "86400" in output.err


def test_final_portable_check_skips_private_registry_for_legacy_works(tmp_path, monkeypatch):
    def forbidden(*a, **kw):
        pytest.fail("Legacy or non-MIA quotations must not access the private registry")
    monkeypatch.setattr(auto, "_configured_registry", forbidden)
    monkeypatch.setattr(auto.published, "query_portable_reviews", forbidden)
    assert auto.check_portable_registry(tmp_path, [
        {"id": "A0001", "citations": [{"id": "A0001-C001", "translation_origin": "ai_translation"},
                                    {"id": "A0001-C002", "published_quote_evidence": {"schema": "legacy"}}]}
    ], LOCK, environ={}) is None
    assert auto.check_portable_package(tmp_path, tmp_path) is None
    # A previous publication can carry a portable proof without making the
    # registry a dependency of a new, unrelated page.
    data = tmp_path / "data"
    data.mkdir()
    previous = {"id": "A0001", "citations": [
        {"published_quote_evidence": {"documentary_proof": {}}}]}
    new = {"id": "A0002", "citations": [
        {"published_quote_evidence": {"documentary_proof": {}}}]}
    (data / "en_content_lock.json").write_text(json.dumps({"arguments": [previous, new]}))
    assert auto.check_portable_package(tmp_path, tmp_path, page_ids={"A0003"}) is None
    (data / "fr_content_lock.json").write_text("{}")
    def selected_only(project, arguments, lock_sha, *, synchronize):
        assert arguments == [new]
        assert synchronize is True
        return {"checked": 1}
    monkeypatch.setattr(auto, "check_portable_registry", selected_only)
    assert auto.check_portable_package(
        tmp_path, tmp_path, synchronize=True, page_ids={"A0002"}) == {"checked": 1}


def test_portable_registry_requires_enriched_remote_snapshot(tmp_path, monkeypatch):
    import wikidebia_quote_receipt_snapshot as snapshot
    from wikidebia_quote_receipt_relay import BUNDLE_V1
    bundle = {"schema": BUNDLE_V1, "entries": [], "rights": "unreviewed", "auto_publish": False}
    raw = auto.bridge.canonical_json(bundle) + b"\n"
    monkeypatch.setattr(snapshot, "fetch", lambda *a, **kw:
                        (raw, auto.bridge.digest(bundle), snapshot.seal(raw, auto.bridge.digest(bundle), "a"*64)))
    def forbidden(*a, **kw):
        pytest.fail("A legacy remote snapshot is insufficient for a portable final check")
    monkeypatch.setattr(auto, "import_received", forbidden)
    with pytest.raises(auto.bridge.QuoteBridgeError, match="requires_enriched_snapshot"):
        auto._configured_registry(tmp_path, {"WIKIDEBIA_QUOTE_RECEIPTS_KEY": "a"*64},
                                  require_enriched_remote=True)


@pytest.mark.parametrize("transport", ["local", "encrypted_snapshot", "private_https"])
def test_documentary_capability_depends_on_actual_enriched_registry(tmp_path, transport):
    import sqlite3
    project, resolver, state = (tmp_path / name for name in ("project", "resolver", "state"))
    for p in (project, resolver, state):
        p.mkdir(mode=0o700)
    db = sqlite3.connect(state / "works.sqlite3")
    (state / "works.sqlite3").chmod(0o600)
    try:
        with db:
            db.execute("CREATE TABLE prepared_citations_v1 (fixture TEXT)")
        assert not auto._documentary_registry_available(project, resolver, state, None, transport)
        assert auto._documentary_registry_available(project, resolver, state,
                                                    {"entries": 1, "attestations": 0}, transport)
        with db:
            db.execute("CREATE TABLE documentary_attestations_v1 (fixture TEXT)")
        assert auto._documentary_registry_available(project, resolver, state, None, transport) == (transport == "local")
    finally:
        db.close()


def test_remote_v1_cannot_downgrade_previously_enriched_registry(tmp_path, monkeypatch):
    import sqlite3
    import wikidebia_quote_receipt_snapshot as snapshot
    from test_wikidebia_quote_receipt_snapshot import RAW, SHA, KEY
    project, state, resolver = (tmp_path / name for name in ("project", "state", "resolver"))
    for p in (project, state, resolver):
        p.mkdir(mode=0o700)
    db = sqlite3.connect(state / "works.sqlite3")
    with db:
        db.execute("CREATE TABLE documentary_attestations_v1 (fixture TEXT)")
    db.close()
    (state / "works.sqlite3").chmod(0o600)
    monkeypatch.setattr(snapshot, "fetch", lambda *a, **kw: (RAW, SHA, snapshot.seal(RAW, SHA, KEY)))
    monkeypatch.setattr(auto, "import_received",
                        lambda *a, **kw: pytest.fail("Must not import downgrade"))
    env = {"WIKIDEBIA_QUOTE_RECEIPTS_KEY": KEY,
           "WIKIDEBIA_QUOTE_RESOLVER_ROOT": str(resolver),
           "WIKIDEBIA_QUOTE_RESOLVER_STATE": str(state)}
    with pytest.raises(auto.bridge.QuoteBridgeError, match="requires_enriched_snapshot"):
        auto._configured_registry(project, env)



def test_missing_relay_key_reuses_local_registry_without_search_or_sync(tmp_path, monkeypatch):
    resolver = tmp_path / "resolver"
    resolver.mkdir()
    state = tmp_path / "state"
    state.mkdir()
    (state / "works.sqlite3").touch()
    env = {"WIKIDEBIA_QUOTE_RESOLVER_ROOT": str(resolver),
           "WIKIDEBIA_QUOTE_RESOLVER_STATE": str(state),
           "WIKIDEBIA_QUOTE_RECEIPTS_URL": "https://example.test/registry.enc"}
    monkeypatch.setattr(auto.runner, "_private_state", lambda *args: state)
    monkeypatch.setattr(auto, "_has_documentary_registry", lambda *args: True)
    configured = auto._configured_registry(tmp_path, env, require_enriched_remote=True)
    assert configured[:3] == (resolver, state, "prepared")
    assert configured[3]["registry_warning"] and "snapshot_status" not in configured[3]
    assert configured[4] == "local"
    with pytest.raises(auto.bridge.QuoteBridgeError, match="incomplete_private_quote_relay_configuration"):
        auto._configured_registry(tmp_path, env, require_fresh=True)


def test_scope_expansion_dispatches_only_new_page_citations(tmp_path, monkeypatch):
    src, row = fixture()
    old = item("A0002-C001")
    workspace = tmp_path / "work"
    workspace.mkdir()
    owners = {src["id"]: "A0001", old["id"]: "A0002"}
    monkeypatch.setattr(auto.bridge, "snapshot", lambda *a: (workspace, LOCK, [src, old], owners))
    monkeypatch.setattr(auto.published.contract, "PORTABLE_ACTIVE", False)
    req = {"schema": auto.bridge.REQUEST, "source_lock_sha256": LOCK, "items": [src]}
    handoff = envelope(req, [row])
    request_path, output_path = tmp_path / "request.json", tmp_path / "handoff.json"
    request_path.write_text(json.dumps(req))
    output_path.write_text(json.dumps(handoff))
    calls = []

    def wave(*args, **kwargs):
        calls.append(kwargs)
        assert kwargs["mode"] == "integrated"
        assert kwargs["citation_ids"] == {src["id"]}
        return {"source_lock_sha256": LOCK, "fresh_audit_requests": 1, "retrieval_requests": 0,
                "batches": [{"request_path": str(request_path), "handoff_path": str(output_path),
                             "handoff_sha256": auto.bridge.digest(handoff)}]}, None

    monkeypatch.setattr(auto.runner, "SHARED_WAVE_ACTIVE", True)
    monkeypatch.setattr(auto.runner, "prepare_receipt_first_wave", wave)
    env = {"WIKIDEBIA_QUOTE_RESOLVER_ROOT": str(tmp_path / "resolver"),
           "WIKIDEBIA_QUOTE_RESOLVER_STATE": str(tmp_path / "state"),
           "WIKIDEBIA_QUOTE_RESOLVER_MODE": "integrated"}
    result = auto.prepare_configured(tmp_path, "debate", "work", environ=env, page_ids=["A0001"])
    assert len(calls) == 1
    assert result["eligible_occurrences"] == 1
    assert set(result["candidate_hashes"]) == {src["id"]}
    report = json.loads(Path(result["report_path"]).read_text())
    assert set(report["occurrence_states"]) == {src["id"]}
    assert auto.prepare_configured(tmp_path, "debate", "work", environ=env, page_ids=[]) is None
    assert len(calls) == 1
