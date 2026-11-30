"""No network outside loopback, no real registry or credential in these tests."""
import hashlib
import http.client
import io
from pathlib import Path
import threading
from http.server import HTTPServer

import pytest

import wikidebia_quote_auto as auto
from test_wikidebia_quote_bridge import item
import wikidebia_quote_receipt_relay as relay

KEY = "a" * 64
RAW = auto.bridge.canonical_json({"schema": relay.BUNDLE_V1,
    "entries": [{"synthetic": "test-only"}], "rights": "unreviewed", "auto_publish": False}) + b"\n"
SHA = hashlib.sha256(RAW[:-1]).hexdigest()


class Response(io.BytesIO):
    status = 200

    def __init__(self, raw, headers):
        super().__init__(raw)
        self.headers = headers


@pytest.mark.parametrize("fault", [None, "body", "signature", "nonce", "size", "encoding"])
def test_https_fetch_binds_response_to_request(fault):
    class Opener:
        def open(self, req, timeout):
            headers = {k.lower(): v for k, v in req.header_items()}
            assert req.full_url == "https://example.org/private/receipts"
            assert headers["authorization"] == relay.bearer(bytes.fromhex(KEY))
            assert KEY not in headers.values()
            nonce = headers["x-wikidebia-receipt-nonce"]
            raw = RAW.replace(b"synthetic", b"different") if fault == "body" else RAW
            sign = relay.signature(bytes.fromhex(KEY), "b" * 64 if fault == "nonce" else nonce, SHA, RAW)
            return Response(raw, {"Content-Length": str(0 if fault == "size" else len(raw)),
                                  "Content-Encoding": "gzip" if fault == "encoding" else "identity",
                                  "X-Wikidebia-Receipt-Sha256": SHA,
                                  "X-Wikidebia-Receipt-Signature": "c" * 64 if fault == "signature" else sign})
    if fault:
        with pytest.raises(relay.bridge.QuoteBridgeError):
            relay.fetch("https://example.org/private/receipts", KEY, opener=Opener())
    else:
        assert relay.fetch("https://example.org/private/receipts", KEY, opener=Opener()) == (RAW, SHA)


@pytest.mark.parametrize("url", ["http://example.org/receipts", "https://user@example.org/receipts",
                                  "https://example.org/receipts?secret=x", "https://example.org:444/receipts"])
def test_refuse_unsafe_url_before_any_request(url):
    with pytest.raises(relay.bridge.QuoteBridgeError, match="invalid_private_receipt_relay_url"):
        relay.fetch(url, KEY, opener=object())


def test_fixed_endpoint_checks_authentication_and_failure():
    calls = []
    def export():
        calls.append(1)
        if len(calls) > 1:
            raise RuntimeError("private internal details")
        return RAW, SHA
    with HTTPServer(("127.0.0.1", 0), relay.handler(bytes.fromhex(KEY), export)) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            def request(path, headers):
                with_connection = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)
                try:
                    with_connection.request("GET", path, headers=headers)
                    response = with_connection.getresponse()
                    return response.status, response.read(), response.getheaders()
                finally:
                    with_connection.close()
            auth = {"Authorization": relay.bearer(bytes.fromhex(KEY)), "X-Wikidebia-Receipt-Nonce": "d" * 64}
            assert request(relay.ROUTE, {})[:2] == (403, b"")
            assert request(relay.ROUTE + "?export=all", auth)[:2] == (404, b"")
            assert not calls
            status, raw, headers = request(relay.ROUTE, auth)
            assert status == 200 and raw == RAW
            assert dict(headers)["X-Wikidebia-Receipt-Signature"] == relay.signature(bytes.fromhex(KEY), "d" * 64, SHA, RAW)
            assert request(relay.ROUTE, auth)[:2] == (503, b"")
            assert len(calls) == 2
        finally:
            server.shutdown()
            thread.join()


def test_remote_config_imports_before_lookup_and_blocks_on_failure(tmp_path, monkeypatch):
    project, resolver, workspace = [tmp_path / name for name in ("project", "resolver", "work")]
    for path in (project, resolver, workspace):
        path.mkdir(mode=0o700)
    state = project / ".state/quote-resolver"
    env = {"WIKIDEBIA_QUOTE_RESOLVER_ROOT": str(resolver), "WIKIDEBIA_QUOTE_RECEIPTS_URL": "https://example.org/private/receipts",
           "WIKIDEBIA_QUOTE_RECEIPTS_KEY": KEY}
    monkeypatch.setattr(auto.bridge, "snapshot", lambda *a: (workspace, "e" * 64, [item("A0001-C001")], {"A0001-C001": "A0001"}))
    calls = []
    def fetch(url, key):
        calls.append("fetch")
        return RAW, SHA
    def import_bundle(project, resolver, state, path, sha):
        calls.append("import")
        assert path.stat().st_mode & 0o077 == 0 and path.read_bytes() == RAW and sha == SHA
        return {"entries": 1}
    def prepare(*a, **kw):
        calls.append("lookup")
        assert kw["mode"] == "integrated"
        raise auto.bridge.QuoteBridgeError("test_stop_after_transfer")
    monkeypatch.setattr(relay, "fetch", fetch)
    monkeypatch.setattr(auto, "import_bundle", import_bundle)
    monkeypatch.setattr(auto.runner, "SHARED_WAVE_ACTIVE", True)
    monkeypatch.setattr(auto.runner, "prepare_receipt_first_wave", prepare)
    with pytest.raises(auto.bridge.QuoteBridgeError, match="test_stop_after_transfer"):
        auto.prepare_configured(project, "debate", "work", environ=env)
    assert state.is_dir() and state.stat().st_mode & 0o077 == 0
    assert calls == ["fetch", "import", "lookup"]
    calls.clear()
    def unavailable(*a):
        calls.append("fetch_failed")
        raise relay.bridge.QuoteBridgeError("private_receipt_relay_unavailable")
    monkeypatch.setattr(relay, "fetch", unavailable)
    with pytest.raises(auto.bridge.QuoteBridgeError, match="private_receipt_relay_unavailable"):
        auto.prepare_configured(project, "debate", "work", environ=env)
    assert calls == ["fetch_failed"]


def test_pinned_subprocess_creates_private_files(tmp_path):
    script = tmp_path / "synthetic.py"
    script.write_text('from pathlib import Path\nPath("new.sqlite3").touch()\nPath("campaign.lock").touch()\nprint("{}")\n')
    assert auto.runner._invoke(script, tmp_path, [], 10) == {}
    for name in ("new.sqlite3", "campaign.lock"):
        assert (tmp_path / name).stat().st_mode & 0o077 == 0


def test_legacy_http_endpoint_refuses_retained_text():
    value = {"schema": relay.BUNDLE_V3, "entries": [], "documentary_attestations": [],
             "retained_passages": [{"synthetic": "private fragment"}],
             "rights": "unreviewed", "auto_publish": False}
    raw = auto.bridge.canonical_json(value) + b"\n"
    sha = auto.bridge.digest(value)
    with HTTPServer(("127.0.0.1", 0), relay.handler(bytes.fromhex(KEY), lambda: (raw, sha))) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            connection = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)
            try:
                connection.request("GET", relay.ROUTE, headers={"Authorization": relay.bearer(bytes.fromhex(KEY)),
                    "X-Wikidebia-Receipt-Nonce": "d"*64})
                response = connection.getresponse()
                assert response.status == 503 and response.read() == b""
            finally:
                connection.close()
        finally:
            server.shutdown()
            thread.join()
