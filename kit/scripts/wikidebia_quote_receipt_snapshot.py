"""Periodic authenticated encrypted registry export, served as a static file.

The public file contains only ciphertext plus a version, time and random nonce.
The encryption key is never sent to the HTTP server. The private registry and
the pinned import/export contract remain authoritative. The authenticated
payload may be the legacy v1, opt-in v2 documentary, or opt-in v3 retained
fragment bundle. The envelope encryption and key remain unchanged.
"""
from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import ssl
import stat
import struct
import tempfile
import time
from urllib.error import HTTPError, URLError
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
MAX_AGE_SECONDS = 1800  # Freshness indicator and explicit strict diagnostics.
MAX_FUTURE_SECONDS = 60
MAX_CIPHERTEXT = relay.MAX_BYTES + HEADER.size + 16


class SnapshotUnavailable(relay.bridge.QuoteBridgeError):
    """Transport failure, not a failed authenticity or content check."""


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
    if age < -MAX_FUTURE_SECONDS or (require_fresh and age > MAX_AGE_SECONDS):
        relay.fail("encrypted_receipt_snapshot_expired_or_clock_invalid")
    sha = hashlib.sha256(raw[:-1]).hexdigest()
    relay.verify_body(raw, sha)
    return raw, sha


def fetch(url, key, *, opener=None, now=None, require_fresh=True, return_blob=False):
    """HTTPS + authenticated encryption; freshness is a separate policy."""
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
            if response.status != 200:
                if response.status in (408, 429) or 500 <= response.status < 600:
                    raise SnapshotUnavailable("encrypted_receipt_snapshot_unavailable")
                relay.fail("encrypted_receipt_snapshot_unavailable")
            if response.headers.get("Content-Encoding", "identity") != "identity":
                relay.fail("invalid_encrypted_receipt_encoding")
            length = response.headers.get("Content-Length")
            if length is not None and (not re.fullmatch(r"[0-9]{1,9}", length)
                                       or not 0 < int(length) <= MAX_CIPHERTEXT):
                relay.fail("invalid_encrypted_receipt_size")
            blob = response.read(MAX_CIPHERTEXT + 1)
            if length is not None and len(blob) != int(length):
                relay.fail("invalid_encrypted_receipt_size")
    except relay.bridge.QuoteBridgeError:
        raise
    except HTTPError as exc:
        if exc.code in (408, 429) or 500 <= exc.code < 600:
            raise SnapshotUnavailable("encrypted_receipt_snapshot_unavailable") from None
        relay.fail("encrypted_receipt_snapshot_unavailable")
    except URLError as exc:
        if isinstance(exc.reason, ssl.SSLError):
            relay.fail("encrypted_receipt_tls_failed")
        if isinstance(exc.reason, OSError):
            raise SnapshotUnavailable("encrypted_receipt_snapshot_unavailable") from None
        relay.fail("encrypted_receipt_snapshot_unavailable")
    except ssl.SSLError:
        relay.fail("encrypted_receipt_tls_failed")
    except (TimeoutError, ConnectionError):
        raise SnapshotUnavailable("encrypted_receipt_snapshot_unavailable") from None
    except Exception:
        relay.fail("encrypted_receipt_snapshot_unavailable")
    raw, sha = unseal(blob, key, now=now, require_fresh=require_fresh)
    entries(raw)
    return (raw, sha, blob) if return_blob else (raw, sha)


def snapshot_status(blob, source, *, now=None):
    """Only call after authenticating the envelope, never on a raw header."""
    generated = HEADER.unpack(blob[:HEADER.size])[1]
    age = int(time.time() if now is None else now) - generated
    return {"authenticated": True, "source": source, "generated_at_unix": generated,
            "age_seconds": age,
            "authenticated_and_fresh": source == "remote" and
            -MAX_FUTURE_SECONDS <= age <= MAX_AGE_SECONDS}


def synchronize(project, resolver, state, url, key, *, require_fresh=False,
                require_enriched_remote=False):
    """Authenticate and import the latest available snapshot.

    Serialize remote imports and the authenticated high-water mark in the
    private state. Never substitute a cache for an invalid response or an
    explicitly strict freshness check. Age alone is not an authenticity
    failure. An authenticated old file is not evidence that the remote
    rights registry is current; callers must retain the reported provenance
    and age and check applicable documentary decisions.
    """
    import wikidebia_quote_auto as auto

    state = auto._state_for_import(project, resolver, state)
    # Scope the encrypted cache to this URL and dedicated key, without
    # recording the secret in a filename, report, or request.
    scope = relay.mac(relay.key_bytes(key), b"wikidebia-snapshot-cache-v1\n",
                      url.encode("utf-8"))
    cache = state / ("authenticated-snapshot-" + scope + ".enc")
    lock_path = state / "encrypted-snapshot-sync.lock"
    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    with os.fdopen(fd, "rb") as lock:
        info = os.fstat(lock.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077:
            relay.fail("invalid_private_snapshot_lock")
        fcntl.flock(lock, fcntl.LOCK_EX)
        cached = None
        if cache.is_symlink() or (cache.exists() and
                (not cache.is_file() or cache.stat().st_mode & 0o077)):
            relay.fail("invalid_private_snapshot_cache")
        if cache.exists():
            with cache.open("rb") as stream:
                previous = stream.read(MAX_CIPHERTEXT + 1)
            previous_raw, previous_sha = unseal(previous, key, require_fresh=False)
            entries(previous_raw)
            cached = (previous_raw, previous_sha, previous)
        source = "remote"
        try:
            raw, sha, blob = fetch(url, key, require_fresh=require_fresh, return_blob=True)
        except SnapshotUnavailable:
            if require_fresh or cached is None:
                raise
            raw, sha, blob = cached
            source = "cache_unavailable"
        if source == "remote" and cached is not None:
            current_time = HEADER.unpack(blob[:HEADER.size])[1]
            previous_time = HEADER.unpack(cached[2][:HEADER.size])[1]
            if current_time == previous_time and sha != cached[1]:
                relay.fail("encrypted_receipt_snapshot_timestamp_conflict")
            if current_time < previous_time:
                if require_fresh:
                    relay.fail("encrypted_receipt_snapshot_rollback_refused")
                raw, sha, blob = cached
                source = "cache_newer"
        meta = snapshot_status(blob, source)
        if require_fresh and not meta["authenticated_and_fresh"]:
            relay.fail("encrypted_receipt_snapshot_expired_or_clock_invalid")
        # Save the authenticated envelope before attempting its import: if a
        # new import fails, a later outage must not replay older evidence.
        if source == "remote" and (cached is None or cached[2] != blob):
            fd, name = tempfile.mkstemp(prefix=".authenticated-snapshot-", dir=state)
            try:
                with os.fdopen(fd, "wb") as stream:
                    stream.write(blob)
                    stream.flush()
                    os.fsync(stream.fileno())
                os.replace(name, cache)
            finally:
                Path(name).unlink(missing_ok=True)
        imported = auto._import_remote_bundle(
            project, resolver, state, raw, sha, transport="encrypted_snapshot",
            require_enriched_remote=require_enriched_remote)
        return raw, sha, imported, meta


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
        c.add_argument("--require-fresh", action="store_true",
                       help="require a recent remote snapshot; no local fallback")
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
            key = os.environ.get("WIKIDEBIA_QUOTE_RECEIPTS_KEY")
            if args.command == "sync":
                project = args.project_root.resolve()
                resolver = Path(os.environ.get("WIKIDEBIA_QUOTE_RESOLVER_ROOT") or
                                project / ".state/quote-resolver-code").resolve()
                state = Path(os.environ.get("WIKIDEBIA_QUOTE_RESOLVER_STATE") or
                             project / ".state/quote-resolver")
                raw, sha, imported, meta = synchronize(
                    project, resolver, state, args.url, key, require_fresh=args.require_fresh)
            else:
                raw, sha, blob = fetch(args.url, key, require_fresh=args.require_fresh, return_blob=True)
                meta = snapshot_status(blob, "remote")
            result = {**counts(raw), "bundle_sha256": sha, **meta,
                      "publication_authorized": False}
            if args.command == "sync":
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
