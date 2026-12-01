"""Static encrypted transport, no network or private data."""
import hashlib
import io
import json

import pytest

import wikidebia_quote_auto as auto
from test_wikidebia_quote_bridge import item
import wikidebia_quote_receipt_snapshot as snapshot

KEY = "a" * 64
RAW = auto.bridge.canonical_json({
    "schema": snapshot.relay.BUNDLE_V1, "entries": [{"synthetic": "private-fixture"}],
    "rights": "unreviewed", "auto_publish": False,
}) + b"\n"
SHA = hashlib.sha256(RAW[:-1]).hexdigest()
NOW = 1800000000


def test_authenticated_encryption_random_nonce():
    a = snapshot.seal(RAW, SHA, KEY, now=NOW)
    b = snapshot.seal(RAW, SHA, KEY, now=NOW)
    assert a != b and RAW not in a and b"private-fixture" not in a
    assert snapshot.unseal(a, KEY, now=NOW) == (RAW, SHA)
    assert snapshot.unseal(b, KEY, now=NOW) == (RAW, SHA)


@pytest.mark.parametrize("fault", ["wrong_key", "time", "nonce", "body", "truncated", "version",
                                   "old", "future", "plaintext"])
def test_reject_unauthenticated_or_stale(fault):
    key, now = KEY, NOW
    blob = bytearray(snapshot.seal(RAW, SHA, KEY, now=NOW))
    if fault == "wrong_key":
        key = "b" * 64
    elif fault in ("time", "nonce", "body", "version"):
        blob[{"time": 10, "nonce": 16, "body": -1, "version": 0}[fault]] ^= 1
    elif fault == "truncated":
        del blob[-4:]
    elif fault == "old":
        now += snapshot.MAX_AGE_SECONDS + 1
    elif fault == "future":
        now -= snapshot.MAX_FUTURE_SECONDS + 1
    elif fault == "plaintext":
        blob = RAW
    with pytest.raises(snapshot.relay.bridge.QuoteBridgeError):
        snapshot.unseal(bytes(blob), key, now=now)


@pytest.mark.parametrize("fault", [None, "length", "encoding", "http", "stale"])
def test_download_sends_no_secret(fault):
    blob = snapshot.seal(RAW, SHA, KEY, now=NOW)
    class Response(io.BytesIO):
        status = 404 if fault == "http" else 200
        headers = {"Content-Length": str(len(blob) + (1 if fault == "length" else 0)),
                   "Content-Encoding": "gzip" if fault == "encoding" else "identity"}
    class Opener:
        def open(self, req, timeout):
            assert req.full_url.startswith(snapshot.DEFAULT_URL + "?v=")
            assert KEY not in req.full_url and KEY not in str(req.header_items())
            assert "authorization" not in {k.lower() for k, _ in req.header_items()}
            assert req.get_method() == "GET"
            assert req.get_header("User-agent") == "Wikidebia-Quote-Receipts/1.0"
            return Response(blob)
    now = NOW + snapshot.MAX_AGE_SECONDS + 1 if fault == "stale" else NOW
    if fault:
        with pytest.raises(snapshot.relay.bridge.QuoteBridgeError):
            snapshot.fetch(snapshot.DEFAULT_URL, KEY, opener=Opener(), now=now)
    else:
        assert snapshot.fetch(snapshot.DEFAULT_URL, KEY, opener=Opener(), now=now) == (RAW, SHA)


@pytest.mark.parametrize("url", ["http://example.org/wikidebia-quote-receipts.enc",
                                  "https://user@example.org/wikidebia-quote-receipts.enc",
                                  "https://example.org/wikidebia-quote-receipts.enc?key=x",
                                  "https://example.org/other.enc"])
def test_refuse_invalid_url(url):
    with pytest.raises(snapshot.relay.bridge.QuoteBridgeError, match="invalid_encrypted_receipt_url"):
        snapshot.fetch(url, KEY, opener=object())


def test_atomic_ciphertext_only_and_preserve_old_on_export_failure(tmp_path, monkeypatch):
    project, resolver, state, web, private = [tmp_path / x for x in
                                             ("project", "resolver", "state", "web", "private")]
    for p in (project, resolver, state, web, private):
        p.mkdir(mode=0o700)
    key = private / "key"
    key.write_text(KEY)
    key.chmod(0o600)
    monkeypatch.setattr(snapshot.relay, "export", lambda *a, **kw: (RAW, SHA))
    result = snapshot.publish(project, resolver, state, key, web)
    target = web / snapshot.FILENAME
    old = target.read_bytes()
    assert result["entries"] == 1 and result["publication_authorized"] is False
    assert snapshot.unseal(old, KEY) == (RAW, SHA)
    assert list(web.iterdir()) == [target] and target.stat().st_mode & 0o777 == 0o644
    snapshot.publish(project, resolver, state, key, web)
    current = target.read_bytes()
    assert current != old
    def broken(*a, **kw):
        raise RuntimeError("simulated export failure")
    monkeypatch.setattr(snapshot.relay, "export", broken)
    with pytest.raises(RuntimeError):
        snapshot.publish(project, resolver, state, key, web)
    assert target.read_bytes() == current
    with pytest.raises(snapshot.relay.bridge.QuoteBridgeError):
        snapshot.publish(project, resolver, state, key, project)


def test_refuse_unrelated_output(tmp_path, monkeypatch):
    project, resolver, state, web, private = [tmp_path / x for x in
                                             ("project", "resolver", "state", "web", "private")]
    for p in (project, resolver, state, web, private):
        p.mkdir(mode=0o700)
    key = private / "key"
    key.write_text(KEY)
    key.chmod(0o600)
    target = web / snapshot.FILENAME
    target.write_bytes(b"unrelated")
    with pytest.raises(snapshot.relay.bridge.QuoteBridgeError):
        snapshot.publish(project, resolver, state, key, web)
    assert target.read_bytes() == b"unrelated"


def test_key_only_configuration_sync_before_lookup(tmp_path, monkeypatch):
    project, workspace = tmp_path / "project", tmp_path / "work"
    for path in (project, workspace):
        path.mkdir(mode=0o700)
    monkeypatch.setattr(auto.bridge, "snapshot",
                        lambda *a: (workspace, "e"*64, [item("A0001-C001")], {"A0001-C001": "A0001"}))
    calls = []
    def fetch(url, key, *, require_fresh, return_blob):
        assert url == snapshot.DEFAULT_URL and key == KEY
        assert not require_fresh and return_blob
        calls.append("fetch")
        return RAW, SHA, snapshot.seal(RAW, SHA, KEY)
    def import_bundle(project, resolver, state, path, sha):
        assert resolver == project / ".state/quote-resolver-code"
        assert state == project / ".state/quote-resolver"
        assert path.read_bytes() == RAW and path.stat().st_mode & 0o077 == 0 and sha == SHA
        calls.append("import")
        return {"entries": 1}
    def prepare(*a, **kw):
        assert kw["mode"] == "integrated"
        calls.append("lookup")
        raise auto.bridge.QuoteBridgeError("test_stop")
    monkeypatch.setattr(snapshot, "fetch", fetch)
    monkeypatch.setattr(auto, "import_bundle", import_bundle)
    monkeypatch.setattr(auto.runner, "SHARED_WAVE_ACTIVE", True)
    monkeypatch.setattr(auto.runner, "prepare_receipt_first_wave", prepare)
    with pytest.raises(auto.bridge.QuoteBridgeError, match="test_stop"):
        auto.prepare_configured(project, "debate", "work", environ={"WIKIDEBIA_QUOTE_RECEIPTS_KEY": KEY})
    assert calls == ["fetch", "import", "lookup"]
    calls.clear()
    def stale(*a, **kw):
        calls.append("expired")
        raise auto.bridge.QuoteBridgeError("encrypted_receipt_snapshot_expired_or_clock_invalid")
    monkeypatch.setattr(snapshot, "fetch", stale)
    with pytest.raises(auto.bridge.QuoteBridgeError, match="expired"):
        auto.prepare_configured(project, "debate", "work", environ={"WIKIDEBIA_QUOTE_RECEIPTS_KEY": KEY})
    assert calls == ["expired"]


def test_fresh_empty_registry_is_refused_before_import():
    raw = auto.bridge.canonical_json({**json.loads(RAW), "entries": []}) + b"\n"
    blob = snapshot.seal(raw, hashlib.sha256(raw[:-1]).hexdigest(), KEY, now=NOW)
    class Response(io.BytesIO):
        status = 200
        headers = {}
    class Opener:
        def open(self, req, timeout):
            return Response(blob)
    with pytest.raises(snapshot.relay.bridge.QuoteBridgeError, match="registry_empty"):
        snapshot.fetch(snapshot.DEFAULT_URL, KEY, opener=Opener(), now=NOW)


def test_explicit_sync_no_work_no_retrieval(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("WIKIDEBIA_QUOTE_RECEIPTS_KEY", KEY)
    monkeypatch.delenv("WIKIDEBIA_QUOTE_RECEIPTS_URL", raising=False)
    monkeypatch.delenv("WIKIDEBIA_QUOTE_RESOLVER_ROOT", raising=False)
    monkeypatch.delenv("WIKIDEBIA_QUOTE_RESOLVER_STATE", raising=False)
    monkeypatch.setattr(snapshot, "fetch", lambda *a, **kw: (RAW, SHA, snapshot.seal(RAW, SHA, KEY)))
    calls = []
    def receive(project, resolver, state, raw, sha):
        assert project == tmp_path and resolver == tmp_path / ".state/quote-resolver-code"
        assert state == tmp_path / ".state/quote-resolver" and raw == RAW and sha == SHA
        calls.append("import")
        return {"entries": 1, "inserted": 1, "auto_publish": False}
    monkeypatch.setattr(auto, "import_received", receive)
    assert snapshot.main(["sync", "--project-root", str(tmp_path)]) == 0
    result = json.loads(capsys.readouterr().out)
    assert calls == ["import"] and result["imported"]["inserted"] == 1
    assert result["authenticated_and_fresh"] and not result["publication_authorized"]


def enriched():
    value = {**json.loads(RAW), "schema": snapshot.relay.BUNDLE_V2,
             "documentary_attestations": [{"synthetic": "private-documentary-fixture"}]}
    raw = auto.bridge.canonical_json(value) + b"\n"
    return raw, hashlib.sha256(raw[:-1]).hexdigest()


def test_enriched_snapshot_reuses_same_key_and_rejects_downgrade(tmp_path, monkeypatch):
    project, resolver, state, web, private = [tmp_path / x for x in
                                             ("project", "resolver", "state", "web", "private")]
    for p in (project, resolver, state, web, private):
        p.mkdir(mode=0o700)
    key = private / "key"
    key.write_text(KEY)
    key.chmod(0o600)
    raw, sha = enriched()
    calls = []
    def export(*a, include_attestations=False):
        calls.append(include_attestations)
        return (raw, sha) if include_attestations else (RAW, SHA)
    monkeypatch.setattr(snapshot.relay, "export", export)
    snapshot.publish(project, resolver, state, key, web)
    summary = snapshot.publish(project, resolver, state, key, web, include_attestations=True)
    blob = (web / snapshot.FILENAME).read_bytes()
    assert summary["entries"] == summary["attestations"] == 1
    assert b"private-documentary-fixture" not in blob
    assert snapshot.unseal(blob, KEY) == (raw, sha)
    assert snapshot.counts(raw) == {"entries": 1, "attestations": 1}
    class Response(io.BytesIO):
        status = 200
        headers = {}
    class Opener:
        def open(self, req, timeout):
            return Response(blob)
    assert snapshot.fetch(snapshot.DEFAULT_URL, KEY, opener=Opener()) == (raw, sha)
    with pytest.raises(snapshot.relay.bridge.QuoteBridgeError, match="downgrade_refused"):
        snapshot.publish(project, resolver, state, key, web)
    assert (web / snapshot.FILENAME).read_bytes() == blob
    assert calls == [False, True]


@pytest.mark.parametrize("fault", ["unknown_schema", "missing_attestations", "wrong_type",
                                  "unexpected_field", "noncanonical", "too_many", "auto_publish"])
def test_authenticated_but_invalid_enriched_envelope_refused(monkeypatch, fault):
    raw, _ = enriched()
    value = json.loads(raw)
    if fault == "unknown_schema":
        value["schema"] = "unknown"
    elif fault == "missing_attestations":
        del value["documentary_attestations"]
    elif fault == "wrong_type":
        value["documentary_attestations"] = {}
    elif fault == "unexpected_field":
        value["unexpected"] = True
    elif fault == "too_many":
        monkeypatch.setattr(snapshot.relay, "MAX_ENTRIES", 1)
    elif fault == "auto_publish":
        value["auto_publish"] = True
    raw = (json.dumps(value).encode() if fault == "noncanonical"
           else auto.bridge.canonical_json(value)) + b"\n"
    blob = snapshot.seal(raw, hashlib.sha256(raw[:-1]).hexdigest(), KEY, now=NOW)
    class Response(io.BytesIO):
        status = 200
        headers = {}
    class Opener:
        def open(self, req, timeout):
            return Response(blob)
    with pytest.raises(snapshot.relay.bridge.QuoteBridgeError, match="bundle_envelope"):
        snapshot.fetch(snapshot.DEFAULT_URL, KEY, opener=Opener(), now=NOW)


def retained_bundle():
    value = {**json.loads(enriched()[0]), "schema": snapshot.relay.BUNDLE_V3,
             "retained_passages": [{"synthetic": "private-english-fragment"}]}
    raw = auto.bridge.canonical_json(value) + b"\n"
    return raw, auto.bridge.digest(value)


def test_v3_snapshot_uses_same_key_and_refuses_both_downgrades(tmp_path, monkeypatch):
    project, resolver, state, web, private = [tmp_path / x for x in
                                             ("project", "resolver", "state", "web", "private")]
    for path in (project, resolver, state, web, private):
        path.mkdir(mode=0o700)
    key = private / "key"
    key.write_text(KEY)
    key.chmod(0o600)
    raw, sha = retained_bundle()
    calls = []
    def export(*args, include_attestations=False, include_retained_passages=False):
        calls.append((include_attestations, include_retained_passages))
        return (raw, sha) if include_retained_passages else (enriched() if include_attestations else (RAW, SHA))
    monkeypatch.setattr(snapshot.relay, "export", export)
    snapshot.publish(project, resolver, state, key, web, include_attestations=True)
    result = snapshot.publish(project, resolver, state, key, web, include_retained_passages=True)
    blob = (web / snapshot.FILENAME).read_bytes()
    assert result["retained_passages"] == 1 and result["attestations"] == 1
    assert b"private-english-fragment" not in blob
    assert snapshot.unseal(blob, KEY) == (raw, sha)
    for opts in ({}, {"include_attestations": True}):
        with pytest.raises(auto.bridge.QuoteBridgeError, match="downgrade_refused"):
            snapshot.publish(project, resolver, state, key, web, **opts)
        assert (web / snapshot.FILENAME).read_bytes() == blob
    assert calls == [(True, False), (True, True)]


@pytest.mark.parametrize("fault", ["missing_fragments", "wrong_type", "wrong_schema", "limit"])
def test_authenticated_invalid_v3_envelope_rejected(monkeypatch, fault):
    value = json.loads(retained_bundle()[0])
    if fault == "missing_fragments":
        del value["retained_passages"]
    elif fault == "wrong_type":
        value["retained_passages"] = {}
    elif fault == "wrong_schema":
        value["schema"] = snapshot.relay.BUNDLE_V2
    else:
        monkeypatch.setattr(snapshot.relay, "MAX_ENTRIES", 2)
    raw = auto.bridge.canonical_json(value) + b"\n"
    blob = snapshot.seal(raw, auto.bridge.digest(value), KEY, now=NOW)
    class Response(io.BytesIO):
        status = 200
        headers = {}
    class Opener:
        def open(self, req, timeout):
            return Response(blob)
    with pytest.raises(auto.bridge.QuoteBridgeError, match="bundle_envelope"):
        snapshot.fetch(snapshot.DEFAULT_URL, KEY, opener=Opener(), now=NOW)


def test_v3_sync_explicitly_permits_private_text_import(tmp_path, monkeypatch, capsys):
    raw, sha = retained_bundle()
    monkeypatch.setenv("WIKIDEBIA_QUOTE_RECEIPTS_KEY", KEY)
    monkeypatch.setattr(snapshot, "fetch", lambda *a, **kw: (raw, sha, snapshot.seal(raw, sha, KEY)))
    calls = []
    def receive(project, resolver, state, received, digest, *, allow_retained_passages=False):
        assert received == raw and digest == sha and allow_retained_passages is True
        calls.append("import")
        return {"retained_passages": 1, "retained_inserted": 1, "auto_publish": False}
    monkeypatch.setattr(auto, "import_received", receive)
    assert snapshot.main(["sync", "--project-root", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert "private-english-fragment" not in out
    assert json.loads(out)["retained_passages"] == 1
    assert calls == ["import"]


def test_installed_timer_keeps_explicitly_migrated_format_without_upgrading_by_itself(tmp_path, monkeypatch, capsys):
    project, resolver, state, web, private = [tmp_path / x for x in
                                             ("project", "resolver", "state", "web", "private")]
    for path in (project, resolver, state, web, private):
        path.mkdir(mode=0o700)
    key = private / "key"
    key.write_text(KEY)
    key.chmod(0o600)
    calls = []
    def export(*args, include_attestations=False, include_retained_passages=False):
        calls.append((include_attestations, include_retained_passages))
        return retained_bundle() if include_retained_passages else (enriched() if include_attestations else (RAW, SHA))
    monkeypatch.setattr(snapshot.relay, "export", export)
    args = ["publish", "--project-root", str(project), "--resolver-root", str(resolver),
            "--state", str(state), "--docroot", str(web), "--key-file", str(key)]
    for flags, schema in (([], snapshot.relay.BUNDLE_V1),
                          (["--include-attestations"], snapshot.relay.BUNDLE_V2),
                          ([], snapshot.relay.BUNDLE_V2),
                          (["--include-retained-passages"], snapshot.relay.BUNDLE_V3),
                          ([], snapshot.relay.BUNDLE_V3)):
        assert snapshot.main(args + flags) == 0
        capsys.readouterr()
        raw, _ = snapshot.unseal((web / snapshot.FILENAME).read_bytes(), KEY)
        assert json.loads(raw)["schema"] == schema
    assert calls == [(False, False), (True, False), (True, False), (True, True), (True, True)]
    assert snapshot.main(args + ["--include-attestations"]) == 1
    assert "downgrade_refused" in capsys.readouterr().out



def test_v4_snapshot_preserves_prepared_correspondences_and_refuses_downgrade(tmp_path, monkeypatch):
    project, resolver, state, web, private = [tmp_path / name for name in
                                             ("project", "resolver", "state", "web", "private")]
    for path in (project, resolver, state, web, private):
        path.mkdir(mode=0o700)
    key = private / "key"
    key.write_text(KEY)
    key.chmod(0o600)
    value = {**json.loads(retained_bundle()[0]), "schema": snapshot.relay.BUNDLE_V4,
             "prepared_correspondences": [{"fixture": "private-known-correspondence"}]}
    raw = auto.bridge.canonical_json(value) + b"\n"
    calls = []
    def export(*args, **kwargs):
        calls.append(kwargs)
        return raw, auto.bridge.digest(value)
    monkeypatch.setattr(snapshot.relay, "export", export)
    summary = snapshot.publish(project, resolver, state, key, web, include_correspondences=True)
    assert summary["correspondences"] == 1
    blob = (web / snapshot.FILENAME).read_bytes()
    assert b"private-known-correspondence" not in blob
    assert snapshot.unseal(blob, KEY)[0] == raw
    with pytest.raises(auto.bridge.QuoteBridgeError, match="downgrade_refused"):
        snapshot.publish(project, resolver, state, key, web, include_retained_passages=True)
    snapshot.publish(project, resolver, state, key, web, preserve_existing=True)
    assert calls == [{"include_attestations": True, "include_retained_passages": True,
                      "include_correspondences": True}]*2
    bad = {**value, "prepared_correspondences": {}}
    with pytest.raises(auto.bridge.QuoteBridgeError, match="bundle_envelope"):
        snapshot.counts(auto.bridge.canonical_json(bad) + b"\n")

def test_old_authentic_envelope_is_preparation_data_not_current_evidence():
    blob = snapshot.seal(RAW, SHA, KEY, now=NOW)
    later = NOW + 86400 * 7
    class Response(io.BytesIO):
        status = 200
        headers = {}
    class Opener:
        def open(self, req, timeout):
            return Response(blob)
    raw, sha, received = snapshot.fetch(snapshot.DEFAULT_URL, KEY, opener=Opener(),
                                         now=later, require_fresh=False, return_blob=True)
    assert (raw, sha, received) == (RAW, SHA, blob)
    meta = snapshot.snapshot_status(received, "remote", now=later)
    assert meta["authenticated"] and not meta["authenticated_and_fresh"]
    assert meta["age_seconds"] == 86400 * 7
    with pytest.raises(auto.bridge.QuoteBridgeError, match="expired"):
        snapshot.fetch(snapshot.DEFAULT_URL, KEY, opener=Opener(), now=later)
    with pytest.raises(auto.bridge.QuoteBridgeError, match="expired"):
        snapshot.unseal(blob, KEY, now=NOW - 61, require_fresh=False)
    with pytest.raises(auto.bridge.QuoteBridgeError, match="authentication_failed"):
        snapshot.unseal(blob, "b"*64, now=later, require_fresh=False)


def test_authenticated_preparation_cache_and_strict_publication(tmp_path, monkeypatch):
    import time
    project = tmp_path / "project"
    project.mkdir(mode=0o700)
    env = {"WIKIDEBIA_QUOTE_RECEIPTS_KEY": KEY}
    old = snapshot.seal(RAW, SHA, KEY, now=int(time.time()) - 86400)
    calls = []
    def receive(*args, **kw):
        calls.append(args[3:5])
        return {"entries": 1}
    monkeypatch.setattr(auto, "import_received", receive)
    def fetch(*args, require_fresh, return_blob):
        assert return_blob
        if require_fresh:
            raise auto.bridge.QuoteBridgeError("encrypted_receipt_snapshot_expired_or_clock_invalid")
        return RAW, SHA, old
    monkeypatch.setattr(snapshot, "fetch", fetch)
    settings = auto._configured_registry(project, env)
    assert settings[2] == "prepared"
    assert settings[3]["snapshot_status"]["source"] == "remote"
    assert not settings[3]["snapshot_status"]["authenticated_and_fresh"]
    cached = list(settings[1].glob("authenticated-snapshot-*.enc"))
    assert len(cached) == 1 and cached[0].read_bytes() == old
    assert cached[0].stat().st_mode & 0o077 == 0
    with pytest.raises(auto.bridge.QuoteBridgeError, match="expired"):
        auto._configured_registry(project, env, require_fresh=True)
    def unavailable(*a, **kw):
        raise snapshot.SnapshotUnavailable("encrypted_receipt_snapshot_unavailable")
    monkeypatch.setattr(snapshot, "fetch", unavailable)
    settings = auto._configured_registry(project, env)
    assert settings[2] == "prepared"
    assert settings[3]["snapshot_status"]["source"] == "cache_unavailable"
    with pytest.raises(snapshot.SnapshotUnavailable):
        auto._configured_registry(project, env, require_fresh=True)
    assert calls == [(RAW, SHA), (RAW, SHA)]
    def invalid(*a, **kw):
        raise auto.bridge.QuoteBridgeError("encrypted_receipt_authentication_failed")
    monkeypatch.setattr(snapshot, "fetch", invalid)
    with pytest.raises(auto.bridge.QuoteBridgeError, match="authentication_failed"):
        auto._configured_registry(project, env)
    assert len(calls) == 2


def test_newer_authenticated_cache_prevents_remote_rollback(tmp_path, monkeypatch):
    import time
    project = tmp_path / "project"
    project.mkdir(mode=0o700)
    env = {"WIKIDEBIA_QUOTE_RECEIPTS_KEY": KEY}
    now = int(time.time())
    newer_raw, newer_sha = enriched()
    newer = snapshot.seal(newer_raw, newer_sha, KEY, now=now)
    older = snapshot.seal(RAW, SHA, KEY, now=now - 10)
    calls = []
    def receive(*args, **kw):
        calls.append(args[3:5])
        return {"entries": 1, "attestations": 1}
    monkeypatch.setattr(auto, "import_received", receive)
    monkeypatch.setattr(snapshot, "fetch", lambda *a, **kw: (newer_raw, newer_sha, newer))
    assert auto._configured_registry(project, env)[2] == "integrated"
    monkeypatch.setattr(snapshot, "fetch", lambda *a, **kw: (RAW, SHA, older))
    settings = auto._configured_registry(project, env)
    assert settings[2] == "prepared"
    assert settings[3]["snapshot_status"]["source"] == "cache_newer"
    with pytest.raises(auto.bridge.QuoteBridgeError, match="rollback_refused"):
        auto._configured_registry(project, env, require_fresh=True)
    assert calls == [(newer_raw, newer_sha), (newer_raw, newer_sha)]


def test_old_snapshot_sync_cli_reports_age_without_claiming_freshness(tmp_path, monkeypatch, capsys):
    import time
    old = snapshot.seal(RAW, SHA, KEY, now=int(time.time()) - 86400)
    monkeypatch.setenv("WIKIDEBIA_QUOTE_RECEIPTS_KEY", KEY)
    monkeypatch.delenv("WIKIDEBIA_QUOTE_RESOLVER_STATE", raising=False)
    monkeypatch.delenv("WIKIDEBIA_QUOTE_RESOLVER_ROOT", raising=False)
    monkeypatch.setattr(snapshot, "fetch", lambda *a, **kw: (RAW, SHA, old))
    monkeypatch.setattr(auto, "import_received", lambda *a, **kw: {"entries": 1})
    assert snapshot.main(["sync", "--project-root", str(tmp_path)]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["authenticated"] and not result["authenticated_and_fresh"]
    assert result["age_seconds"] >= 86400 and not result["publication_authorized"]
