"""Read-only private receipt transport; TLS is provided by the reverse proxy.

Only the existing registry export is transported. No code, wiki text, model
calls, publication credentials or database files. The static snapshot may
opt in to separately scoped documentary attestations and explicitly
transferable fragments; the legacy HTTP relay continues to export only v1.
"""
from __future__ import annotations

import argparse
import hashlib
import hmac
import json
from http.server import BaseHTTPRequestHandler, HTTPServer
import os
from pathlib import Path
import re
import secrets
import tempfile
from urllib.parse import urlsplit
from urllib.request import (HTTPRedirectHandler, ProxyHandler, Request,
                            build_opener)

import wikidebia_quote_bridge as bridge
import wikidebia_quote_prepare as runner

MAX_BYTES = 64 * 1024 * 1024
MAX_ENTRIES = 50000
BUNDLE_V1 = "wikidebia-prepared-receipt-transfer-1"
BUNDLE_V2 = "wikidebia-prepared-receipt-transfer-2"
BUNDLE_V3 = "wikidebia-prepared-receipt-transfer-3"
BUNDLE_V4 = "wikidebia-prepared-receipt-transfer-4"
HEX = re.compile(r"[0-9a-f]{64}\Z")
ROUTE = "/receipts"


def fail(reason):
    raise bridge.QuoteBridgeError(reason)


def key_bytes(value):
    if not isinstance(value, str) or not HEX.fullmatch(value):
        fail("invalid_private_receipt_relay_key")
    return bytes.fromhex(value)


def mac(key, *parts):
    digest = hmac.new(key, digestmod=hashlib.sha256)
    for part in parts:
        digest.update(part)
    return digest.hexdigest()


def bearer(key):
    return "Bearer " + mac(key, b"wikidebia-receipt-relay-auth-v1")


def signature(key, nonce, sha, raw):
    return mac(key, b"wikidebia-receipt-relay-response-v1\n", nonce.encode("ascii"),
               b"\n", sha.encode("ascii"), b"\n", raw)


def verify_body(raw, sha):
    if (not isinstance(raw, bytes) or not 0 < len(raw) <= MAX_BYTES
            or not bridge.is_digest(sha) or not raw.endswith(b"\n")
            or hashlib.sha256(raw[:-1]).hexdigest() != sha):
        fail("invalid_private_receipt_relay_body")


def bundle_envelope(raw):
    """Check only the canonical transport envelope, not editorial evidence.

    The pinned resolver still independently validates every receipt and
    attestation inside the transaction. No text or identities are logged.
    """
    try:
        if not isinstance(raw, bytes) or not 0 < len(raw) <= MAX_BYTES:
            fail("invalid_private_receipt_bundle_envelope")
        value = json.loads(raw)
        if not isinstance(value, dict):
            fail("invalid_private_receipt_bundle_envelope")
        schema = value.get("schema")
        fields = {"schema", "entries", "rights", "auto_publish"}
        if schema in (BUNDLE_V2, BUNDLE_V3, BUNDLE_V4):
            fields.add("documentary_attestations")
        if schema in (BUNDLE_V3, BUNDLE_V4):
            fields.add("retained_passages")
        if schema == BUNDLE_V4:
            fields.add("prepared_correspondences")
        if (schema not in (BUNDLE_V1, BUNDLE_V2, BUNDLE_V3, BUNDLE_V4) or set(value) != fields
                or value["rights"] != "unreviewed" or value["auto_publish"] is not False
                or raw != bridge.canonical_json(value) + b"\n"
                or not isinstance(value["entries"], list)):
            fail("invalid_private_receipt_bundle_envelope")
        counts = {"entries": len(value["entries"])}
        if schema in (BUNDLE_V2, BUNDLE_V3, BUNDLE_V4):
            if not isinstance(value["documentary_attestations"], list):
                fail("invalid_private_receipt_bundle_envelope")
            counts["attestations"] = len(value["documentary_attestations"])
        if schema in (BUNDLE_V3, BUNDLE_V4):
            if not isinstance(value["retained_passages"], list):
                fail("invalid_private_receipt_bundle_envelope")
            counts["retained_passages"] = len(value["retained_passages"])
        if schema == BUNDLE_V4:
            if not isinstance(value["prepared_correspondences"], list):
                fail("invalid_private_receipt_bundle_envelope")
            counts["correspondences"] = len(value["prepared_correspondences"])
        if sum(counts.values()) > MAX_ENTRIES:
            fail("invalid_private_receipt_bundle_envelope")
        return value, counts
    except (ValueError, TypeError, KeyError, OverflowError, RecursionError):
        fail("invalid_private_receipt_bundle_envelope")


def bundle_counts(raw):
    return bundle_envelope(raw)[1]


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        fail("private_receipt_relay_redirect_refused")


def fetch(url, key, *, opener=None):
    """Fetch a bounded response over verified HTTPS; never forward credentials."""
    key = key_bytes(key)
    try:
        parsed = urlsplit(url)
        valid = (parsed.scheme == "https" and parsed.hostname and
                 parsed.username is None and parsed.password is None and
                 parsed.port in (None, 443) and parsed.path not in ("", "/") and
                 not parsed.query and not parsed.fragment and not re.search(r"\s", url))
    except (ValueError, TypeError):
        valid = False
    if not valid:
        fail("invalid_private_receipt_relay_url")
    nonce = secrets.token_hex(32)
    request = Request(url, headers={"Authorization": bearer(key),
                      "X-Wikidebia-Receipt-Nonce": nonce,
                      "Accept-Encoding": "identity", "Cache-Control": "no-store"})
    # Default TLS certificate verification; no redirects or proxy environment.
    opener = opener or build_opener(ProxyHandler({}), NoRedirect())
    try:
        with opener.open(request, timeout=120) as response:
            if response.status != 200:
                fail("private_receipt_relay_unavailable")
            headers = response.headers
            length = headers.get("Content-Length", "")
            if (not re.fullmatch(r"[0-9]{1,9}", length) or not 0 < int(length) <= MAX_BYTES
                    or headers.get("Content-Encoding", "identity") != "identity"):
                fail("invalid_private_receipt_relay_size")
            raw = response.read(int(length) + 1)
            if len(raw) != int(length):
                fail("invalid_private_receipt_relay_size")
            sha = headers.get("X-Wikidebia-Receipt-Sha256", "")
            sig = headers.get("X-Wikidebia-Receipt-Signature", "")
    except bridge.QuoteBridgeError:
        raise
    except Exception:
        # Never expose URLs, headers, response bodies or credentials in logs.
        fail("private_receipt_relay_unavailable")
    verify_body(raw, sha)
    if not HEX.fullmatch(sig) or not hmac.compare_digest(sig, signature(key, nonce, sha, raw)):
        fail("private_receipt_relay_signature_mismatch")
    return raw, sha


def export(project, resolver, state, *, include_attestations=False, include_retained_passages=False,
           include_correspondences=False):
    """Run the pinned export under the resolver's own campaign lock."""
    if include_correspondences:
        include_attestations = include_retained_passages = True
    state = runner._private_state(state, project, resolver, "prepared")
    with tempfile.TemporaryDirectory(prefix="wikidebia-receipt-export-") as name:
        temporary = Path(name)
        script = runner.pinned.materialize(resolver, temporary, entrypoint="registry_transfer.py",
            legacy_v1_export=not (include_attestations or include_retained_passages))
        bundle = temporary / "receipts.json"
        args = ["--state", str(state), "export", "--out", str(bundle)]
        if include_attestations:
            args.append("--include-attestations")
        if include_retained_passages:
            args.append("--include-retained-passages")
        if include_correspondences:
            args.append("--include-correspondences")
        result = runner._invoke(script, temporary, args, 90)
        if (result.get("rights") != "unreviewed" or result.get("auto_publish") is not False
                or bundle.is_symlink() or not bundle.is_file() or bundle.stat().st_mode & 0o077
                or not 0 < bundle.stat().st_size <= MAX_BYTES):
            fail("invalid_private_receipt_relay_export")
        raw, sha = bundle.read_bytes(), result.get("sha256")
        verify_body(raw, sha)
        counts = bundle_counts(raw)
        if (("attestations" in counts) != (include_attestations or include_retained_passages)
                or ("retained_passages" in counts) != include_retained_passages
                or ("correspondences" in counts) != include_correspondences
                or any(type(result.get(k)) is not int or result[k] != n
                       for k, n in counts.items())):
            fail("invalid_private_receipt_relay_export")
        return raw, sha


def handler(key, exporter):
    """A single fixed read-only endpoint; no paths or command options from HTTP."""
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def setup(self):
            self.request.settimeout(15)
            super().setup()

        def reply(self, status, raw=b"", headers=()):
            self.send_response(status)
            self.send_header("Cache-Control", "no-store, private")
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(len(raw)))
            for name, value in headers:
                self.send_header(name, value)
            self.end_headers()
            if raw:
                self.wfile.write(raw)

        def do_GET(self):
            if self.path != ROUTE:
                return self.reply(404)
            auth = self.headers.get("Authorization", "")
            nonce = self.headers.get("X-Wikidebia-Receipt-Nonce", "")
            if (not auth.isascii() or not hmac.compare_digest(auth, bearer(key))
                    or not HEX.fullmatch(nonce)):
                return self.reply(403)
            try:
                raw, sha = exporter()
                verify_body(raw, sha)
                # Even a mistakenly replaced exporter must not serve V3
                # through the historical non-snapshot endpoint.
                if "retained_passages" in bundle_counts(raw):
                    fail("retained_passages_require_encrypted_snapshot")
            except Exception:
                # Campaign lock contention, missing registry and other failures
                # must not masquerade as an empty successful registry.
                return self.reply(503)
            self.reply(200, raw, (("X-Wikidebia-Receipt-Sha256", sha),
                       ("X-Wikidebia-Receipt-Signature", signature(key, nonce, sha, raw))))
    return Handler


def read_key(path):
    path = Path(path).absolute()
    if (path != path.resolve(strict=True) or not path.is_file()
            or path.stat().st_mode & 0o077 or path.stat().st_size > 128):
        fail("private_receipt_relay_key_file_required")
    return key_bytes(path.read_text(encoding="ascii").strip())


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project-root", type=Path, required=True)
    parser.add_argument("--resolver-root", type=Path, required=True)
    parser.add_argument("--state", type=Path, required=True)
    parser.add_argument("--key-file", type=Path, required=True)
    parser.add_argument("--port", type=int, default=8769)
    args = parser.parse_args(argv)
    os.umask(0o077)
    try:
        key = read_key(args.key_file)
        runner._private_state(args.state, args.project_root, args.resolver_root, "prepared")
        # Verify the real registry, pinned code and dependencies before serving.
        exporter = lambda: export(args.project_root, args.resolver_root, args.state)
        exporter()
        with HTTPServer(("127.0.0.1", args.port), handler(key, exporter)) as server:
            server.serve_forever()
    except KeyboardInterrupt:
        return 0
    except Exception:
        print("Private receipt relay blocked; check local registry, pin, permissions and port.")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
