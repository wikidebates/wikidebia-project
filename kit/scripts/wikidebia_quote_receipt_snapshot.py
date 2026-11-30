"""Periodic authenticated encrypted registry export, served as a static file.

The public file contains only ciphertext plus a version, time and random nonce.
The encryption key is never sent to the HTTP server. The private registry and
the pinned import/export contract remain authoritative. The authenticated
payload may be the legacy v1, opt-in v2 documentary, or opt-in v3 retained
fragment bundle. The envelope encryption and key remain unchanged.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import struct
import tempfile
import time
from urllib.parse import urlsplit
from urllib.request import Request, build_opener

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

import wikidebia_quote_receipt_relay as relay

FILENAME = "wikidebia-quote-receipts.enc"
DEFAULT_URL = "https://fr.wikidebates.org/" + FILENAME
MAGIC = b"WDBQR01\0"
HEADER = struct.Struct(">8sQ12s")
MAX_AGE_SECONDS = 1800
MAX_FUTURE_SECONDS = 60
MAX_CIPHERTEXT = relay.MAX_BYTES + HEADER.size + 16


def cipher(key):
    derived = HKDF(algorithm=hashes.SHA256(), length=32, salt=None,
                   info=b"wikidebia-private-receipt-snapshot-v1").derive(relay.key_bytes(key))
    return AESGCM(derived)


def seal(raw, sha, key, *, now=None):
    relay.verify_body(raw, sha)
    nonce = secrets.token_bytes(12)
    header = HEADER.pack(MAGIC, int(time.time() if now is None else now), nonce)
    return header + cipher(key).encrypt(nonce, raw, header)


def unseal(blob, key, *, now=None, require_fresh=True):
    if not isinstance(blob, bytes) or not HEADER.size + 16 < len(blob) <= MAX_CIPHERTEXT:
        relay.fail("invalid_encrypted_receipt_size")
    header = blob[:HEADER.size]
    version, generated, nonce = HEADER.unpack(header)
    if version != MAGIC:
        relay.fail("invalid_encrypted_receipt_version")
    try:
        raw = cipher(key).decrypt(nonce, blob[HEADER.size:], header)
    except InvalidTag:
        relay.fail("encrypted_receipt_authentication_failed")
    age = int(time.time() if now is None else now) - generated
    if require_fresh and (age > MAX_AGE_SECONDS or age < -MAX_FUTURE_SECONDS):
        relay.fail("encrypted_receipt_snapshot_expired_or_clock_invalid")
    sha = hashlib.sha256(raw[:-1]).hexdigest()
    relay.verify_body(raw, sha)
    return raw, sha


def fetch(url, key, *, opener=None, now=None):
    """HTTPS + authenticated encryption; cache-busting contains no secret."""
    relay.key_bytes(key)
    try:
        parts = urlsplit(url)
        valid = (parts.scheme == "https" and parts.hostname and
                 parts.username is None and parts.password is None and
                 parts.port in (None, 443) and parts.path.endswith("/" + FILENAME) and
                 not parts.query and not parts.fragment and not re.search(r"\s", url))
    except (ValueError, TypeError):
        valid = False
    if not valid:
        relay.fail("invalid_encrypted_receipt_url")
    # Identify this application explicitly instead of using urllib's default
    # User-Agent, which Cloudflare's Browser Integrity Check may reject (1010).
    request = Request(url + "?v=" + secrets.token_hex(16),
                      headers={"Accept-Encoding": "identity", "Cache-Control": "no-cache",
                               "User-Agent": "Wikidebia-Quote-Receipts/1.0"})
    # No secret in URL or headers. Allow the environment's normal HTTPS
    # transport, but refuse redirects and retain TLS verification.
    opener = opener or build_opener(relay.NoRedirect())
    try:
        with opener.open(request, timeout=120) as response:
            if response.status != 200 or response.headers.get("Content-Encoding", "identity") != "identity":
                relay.fail("encrypted_receipt_snapshot_unavailable")
            length = response.headers.get("Content-Length")
            if length is not None and (not re.fullmatch(r"[0-9]{1,9}", length)
                                       or not 0 < int(length) <= MAX_CIPHERTEXT):
                relay.fail("invalid_encrypted_receipt_size")
            blob = response.read(MAX_CIPHERTEXT + 1)
            if length is not None and len(blob) != int(length):
                relay.fail("invalid_encrypted_receipt_size")
    except relay.bridge.QuoteBridgeError:
        raise
    except Exception:
        relay.fail("encrypted_receipt_snapshot_unavailable")
    raw, sha = unseal(blob, key, now=now)
    entries(raw)
    return raw, sha


def counts(raw):
    value = relay.bundle_counts(raw)
    if not value["entries"]:
        relay.fail("encrypted_receipt_registry_empty_or_invalid")
    return value


def entries(raw):
    return counts(raw)["entries"]


def publish(project, resolver, state, key_file, docroot, *, include_attestations=False,
            include_retained_passages=False, include_correspondences=False, preserve_existing=False):
    """Only ciphertext can be written to the explicit web document root.

    The installed timer can preserve the already authenticated format after
    an explicit one-time migration. It never upgrades a new V1 by itself.
    Explicit format requests still cannot downgrade an existing snapshot.
    """
    project, resolver, state = (Path(p).resolve(strict=True) for p in (project, resolver, state))
    docroot = Path(docroot).resolve(strict=True)
    key_file = Path(key_file).absolute()
    if (not docroot.is_dir() or docroot == Path("/") or
            any(docroot.is_relative_to(p) or p.is_relative_to(docroot)
                for p in (project, resolver, state)) or
            key_file.resolve().is_relative_to(docroot)):
        relay.fail("invalid_encrypted_receipt_document_root")
    key = relay.read_key(key_file).hex()
    target = docroot / FILENAME
    if target.is_symlink() or (target.exists() and not target.is_file()):
        relay.fail("invalid_encrypted_receipt_output")
    if include_correspondences:
        include_retained_passages = True
    if include_retained_passages:
        include_attestations = True
    if target.exists():
        # Do not overwrite an unrelated or tampered file (or an old key's file).
        with target.open("rb") as stream:
            previous, _ = unseal(stream.read(MAX_CIPHERTEXT + 1), key, require_fresh=False)
        prior = counts(previous)
        if preserve_existing and not (include_attestations or include_retained_passages or include_correspondences):
            include_attestations = "attestations" in prior
            include_retained_passages = "retained_passages" in prior
            include_correspondences = "correspondences" in prior
        if (("attestations" in prior and not include_attestations)
                or ("retained_passages" in prior and not include_retained_passages)
                or ("correspondences" in prior and not include_correspondences)):
            relay.fail("encrypted_receipt_downgrade_refused")
    options = {"include_attestations": include_attestations}
    if include_retained_passages:
        options["include_retained_passages"] = True
    if include_correspondences:
        options["include_correspondences"] = True
    raw, sha = relay.export(project, resolver, state, **options)
    summary = counts(raw)
    if (("attestations" in summary) != include_attestations
            or ("retained_passages" in summary) != include_retained_passages
            or ("correspondences" in summary) != include_correspondences):
        relay.fail("encrypted_receipt_unexpected_bundle_schema")
    blob = seal(raw, sha, key)
    fd, name = tempfile.mkstemp(prefix=".wikidebia-ciphertext-", dir=docroot)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(blob)
            stream.flush()
            os.fsync(stream.fileno())
            os.fchmod(stream.fileno(), 0o644)
        os.replace(name, target)
    finally:
        Path(name).unlink(missing_ok=True)
    return {**summary, "bundle_sha256": sha, "encrypted_bytes": len(blob),
            "publication_authorized": False}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("publish")
    for name in ("project-root", "resolver-root", "state", "key-file", "docroot"):
        p.add_argument("--" + name, type=Path, required=True)
    p.add_argument("--include-attestations", action="store_true",
                   help="opt-in v2; requires a compatible pinned resolver and clients")
    p.add_argument("--include-retained-passages", action="store_true",
                   help="opt-in encrypted v3; only explicitly permitted fragments")
    p.add_argument("--include-correspondences", action="store_true",
                   help="opt-in encrypted v4; includes prepared correspondence metadata")
    for command in ("check", "sync"):
        c = sub.add_parser(command)
        c.add_argument("--url", default=os.environ.get("WIKIDEBIA_QUOTE_RECEIPTS_URL") or DEFAULT_URL)
        if command == "sync":
            c.add_argument("--project-root", type=Path, default=Path.cwd())
    try:
        args = parser.parse_args(argv)
        if args.command == "publish":
            result = publish(args.project_root, args.resolver_root, args.state,
                             args.key_file, args.docroot,
                             include_attestations=args.include_attestations,
                             include_retained_passages=args.include_retained_passages,
                             include_correspondences=args.include_correspondences,
                             preserve_existing=not (args.include_attestations or args.include_retained_passages or args.include_correspondences))
        else:
            raw, sha = fetch(args.url, os.environ.get("WIKIDEBIA_QUOTE_RECEIPTS_KEY"))
            result = {**counts(raw), "bundle_sha256": sha,
                      "authenticated_and_fresh": True, "publication_authorized": False}
            if args.command == "sync":
                from wikidebia_quote_auto import import_received
                project = args.project_root.resolve()
                resolver = Path(os.environ.get("WIKIDEBIA_QUOTE_RESOLVER_ROOT") or
                                project / ".state/quote-resolver-code").resolve()
                state = Path(os.environ.get("WIKIDEBIA_QUOTE_RESOLVER_STATE") or
                             project / ".state/quote-resolver")
                options = {"allow_retained_passages": True} if "retained_passages" in result else {}
                imported = import_received(project, resolver, state, raw, sha, **options)
                result["imported"] = imported
        print(json.dumps(result, sort_keys=True))
    except (ValueError, RuntimeError, OSError, TypeError, KeyError, AttributeError) as exc:
        reason = str(exc) if isinstance(exc, relay.bridge.QuoteBridgeError) else type(exc).__name__
        print(json.dumps({"status": "blocked", "reason": reason,
                          "publication_authorized": False}))
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
