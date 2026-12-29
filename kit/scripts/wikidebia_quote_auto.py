"""Private receipt-first preparation at an open English translation boundary."""
from __future__ import annotations

import argparse
from collections import Counter
from contextlib import closing
import fcntl
import hashlib
import json
import os
import re
from pathlib import Path
import sqlite3
import tempfile

import wikidebia_quote_bridge as bridge
import wikidebia_quote_prepare as runner
import wikidebia_published_quote_review as published



# This marker is only an optimization of the pinned, transactional import.
# Its presence is never sufficient to skip an import: the received canonical
# bytes and every affected registry row must still match. The registry schema
# read below is specific to the pinned producer; incompatibility is a miss.
IMPORT_CACHE = "last-receipt-import.json"
IMPORT_CACHE_SCHEMA = "wikidebia-receipt-import-cache-1"
MAX_TRANSFER_BYTES = 64 * 1024 * 1024
MAX_TRANSFER_ENTRIES = 50000


def _import_cache_marker(state, sha, result):
    count = result.get("entries")
    if (type(count) is not int or not 0 < count <= MAX_TRANSFER_ENTRIES
            or type(result.get("inserted")) is not int
            or type(result.get("already_present")) is not int
            or min(result["inserted"], result["already_present"]) < 0
            or result["inserted"] + result["already_present"] != count
            or type(result.get("conflicting_sources")) is not int
            or result["conflicting_sources"] != 0):
        return
    marker = {"schema": IMPORT_CACHE_SCHEMA, "bundle_sha256": sha,
              "resolver_commit": runner.pinned.RESOLVER_COMMIT, "entries": count}
    if "attestations" in result:
        att = result["attestations"]
        added, present = result.get("attestations_inserted"), result.get("attestations_already_present")
        if (type(att) is not int or not 0 <= att <= MAX_TRANSFER_ENTRIES - count
                or type(added) is not int or type(present) is not int
                or min(added, present) < 0 or added + present != att):
            return
        marker["attestations"] = att
    if "retained_passages" in result:
        retained = result["retained_passages"]
        added, present, skipped = (result.get(k) for k in
                                   ("retained_inserted", "retained_already_present", "retained_skipped"))
        if ("attestations" not in marker or type(retained) is not int
                or not 0 <= retained <= MAX_TRANSFER_ENTRIES - count - marker["attestations"]
                or any(type(n) is not int or n < 0 for n in (added, present, skipped))
                or skipped or added + present != retained):
            return
        marker["retained_passages"] = retained
    if "correspondences" in result:
        leads = result["correspondences"]
        added, present = result.get("correspondences_inserted"), result.get("correspondences_already_present")
        if ("retained_passages" not in marker or type(leads) is not int
                or not 0 <= leads <= MAX_TRANSFER_ENTRIES-count-marker["attestations"]-marker["retained_passages"]
                or type(added) is not int or type(present) is not int
                or min(added, present) < 0 or added+present != leads):
            return
        marker["correspondences"] = leads
    marker["receipt_sha256"] = bridge.digest(marker)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="wb", dir=state, prefix=".receipt-import-",
                                         delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(bridge.canonical_json(marker) + b"\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, state / IMPORT_CACHE)
    except OSError:
        # A successful pinned import is not invalidated by an optional cache.
        pass
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def _reuse_verified_import(state, raw, sha, *, allow_retained_passages=False):
    """Read-only equality check, never an independent receipt validator."""
    marker_path = state / IMPORT_CACHE
    db_path = state / "works.sqlite3"
    lock_path = state / "campaign.lock"
    try:
        if (marker_path.is_symlink() or not marker_path.is_file()
                or marker_path.stat().st_mode & 0o077 or marker_path.stat().st_size > 4096
                or not db_path.is_file() or not lock_path.is_file()):
            return None
        marker = bridge.load_json(marker_path)
        count = marker.get("entries")
        if (type(count) is not int or not 0 < count <= MAX_TRANSFER_ENTRIES
                or marker.get("schema") != IMPORT_CACHE_SCHEMA
                or marker.get("resolver_commit") != runner.pinned.RESOLVER_COMMIT
                or marker.get("bundle_sha256") != sha
                or marker.get("receipt_sha256") != bridge.digest(
                    {k: v for k, v in marker.items() if k != "receipt_sha256"})):
            return None
        # Match the exact canonical bytes which the pinned importer accepted.
        with raw.open("rb") as stream:
            data = stream.read(MAX_TRANSFER_BYTES + 1)
        if (len(data) > MAX_TRANSFER_BYTES or not data.endswith(b"\n")
                or hashlib.sha256(data[:-1]).hexdigest() != sha):
            return None
        from wikidebia_quote_receipt_relay import bundle_envelope
        bundle, counts = bundle_envelope(data)
        rows = bundle["entries"]
        extended = "attestations" in counts
        if counts["entries"] != count or extended != ("attestations" in marker):
            return None
        with_text = "retained_passages" in counts
        if (with_text != ("retained_passages" in marker)
                or (with_text and not allow_retained_passages)):
            return None
        expected_retained = {}
        if with_text:
            retained = marker["retained_passages"]
            if type(retained) is not int or retained != counts["retained_passages"]:
                return None
            for row in bundle["retained_passages"]:
                key, permission, fragments = row["receipt_sha256"], row["retention_sha256"], row["fragments"]
                if not bridge.is_digest(key) or not bridge.is_digest(permission) or key in expected_retained:
                    return None
                expected_retained[key] = (permission, bridge.digest(fragments),
                                          bridge.canonical_json(fragments).decode("utf-8"))
        with_correspondences = "correspondences" in counts
        if with_correspondences != ("correspondences" in marker):
            return None
        expected_correspondences = {}
        if with_correspondences:
            leads = marker["correspondences"]
            if type(leads) is not int or leads != counts["correspondences"]:
                return None
            for row in bundle["prepared_correspondences"]:
                key, entry = row["entry_sha256"], row["entry"]
                if (not bridge.is_digest(key) or bridge.digest(entry) != key
                        or not bridge.is_digest(entry["source_key"]) or key in expected_correspondences):
                    return None
                expected_correspondences[key] = (entry["source_key"], bridge.canonical_json(entry).decode("utf-8"))
        expected_attestations = {}
        if extended:
            att = marker["attestations"]
            if type(att) is not int or att != counts["attestations"]:
                return None
            for row in bundle["documentary_attestations"]:
                key, entry = row["attestation_sha256"], row["entry"]
                if (not bridge.is_digest(key) or bridge.digest(entry) != key
                        or key in expected_attestations):
                    return None
                scope_key = bridge.digest({"document": entry["document"], "scope": entry["scope"]})
                expected_attestations[key] = (scope_key, bridge.canonical_json(entry).decode("utf-8"))
        expected = {}
        sources = set()
        for row in rows:
            key = row["entry_sha256"]
            entry = row["entry"]
            source = entry["source"]["source_key"]
            if not bridge.is_digest(key) or not bridge.is_digest(source) or key in expected:
                return None
            expected[key] = (source, bridge.canonical_json(entry).decode("utf-8"))
            sources.add(source)
        # Same campaign lock as the pinned transfer and resolver. Recheck all
        # rows of the affected sources, not just the known keys: an extra
        # competing receipt must go through the real conflict-aware import.
        with lock_path.open("rb") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with closing(sqlite3.connect(db_path.as_uri() + "?mode=ro", uri=True, timeout=1)) as db:
                db.execute("BEGIN")
                selected = sorted(sources)
                seen = set()
                for start in range(0, len(selected), 200):
                    chunk = selected[start:start + 200]
                    placeholders = ",".join("?" for _ in chunk)
                    for key, source, entry in db.execute(
                            "SELECT entry_sha256,source_key,entry FROM prepared_citations_v1 "
                            "WHERE source_key IN (" + placeholders + ")", chunk):
                        if key in seen or expected.get(key) != (source, entry):
                            return None
                        seen.add(key)
                if seen != set(expected):
                    return None
                if extended:
                    # v2 is a complete snapshot, not a scoped transfer.
                    # Check all rows, including additional local decisions,
                    # rather than accidentally masking changed evidence.
                    if db.execute("SELECT count(*) FROM prepared_citations_v1").fetchone()[0] != count:
                        return None
                    actual = {}
                    for key, scope, entry in db.execute(
                            "SELECT attestation_sha256,scope_key,entry FROM documentary_attestations_v1"):
                        if key in actual or expected_attestations.get(key) != (scope, entry):
                            return None
                        actual[key] = (scope, entry)
                    if actual != expected_attestations:
                        return None
                if with_text:
                    # Locally authorised, non-transferable fragments may also
                    # exist. Compare every received row, not unrelated caches.
                    for key, expected_row in expected_retained.items():
                        row = db.execute(
                            "SELECT retention_sha256,fragments_sha256,fragments "
                            "FROM retained_passages_v1 WHERE receipt_sha256=?", (key,)).fetchone()
                        if row is None or tuple(row) != expected_row:
                            return None
                if with_correspondences:
                    actual = {key: (source, entry) for key, source, entry in db.execute(
                        "SELECT entry_sha256,source_key,entry FROM prepared_correspondences_v1")}
                    if actual != expected_correspondences:
                        return None
        result = {"bundle_sha256": sha, "entries": count, "inserted": 0,
                "already_present": count, "conflicting_sources": 0,
                "rights": "unreviewed", "auto_publish": False,
                "fresh_documentary_verification": False, "import_skipped": True}
        if extended:
            result.update(attestations=att, attestations_inserted=0,
                          attestations_already_present=att)
        if with_text:
            result.update(retained_passages=retained, retained_inserted=0,
                          retained_already_present=retained, retained_skipped=0)
        if with_correspondences:
            result.update(correspondences=leads, correspondences_inserted=0,
                          correspondences_already_present=leads)
        return result
    except (OSError, ValueError, RuntimeError, KeyError, TypeError, AttributeError, sqlite3.Error):
        return None


def import_bundle(project, resolver, state, bundle, sha, *, allow_retained_passages=False):
    """Import through the pinned transfer, or reuse an exactly verified prior import."""
    state = runner._private_state(state, project, resolver, "integrated")
    raw = Path(bundle).absolute()
    if (not bridge.is_digest(sha) or raw != raw.resolve(strict=True)
            or not raw.is_file() or raw.stat().st_mode & 0o077):
        raise bridge.QuoteBridgeError("invalid_private_receipt_bundle")
    for parent, allowed in ((Path(project).resolve(), (".state/quote-resolver", "private")),
                            (Path(resolver).resolve(), (".cache",))):
        if raw.is_relative_to(parent) and not any(raw.is_relative_to(parent / name) for name in allowed):
            raise bridge.QuoteBridgeError("receipt_bundle_overlaps_repository")
    reused = _reuse_verified_import(state, raw, sha, allow_retained_passages=allow_retained_passages)
    if reused is not None:
        return reused
    with tempfile.TemporaryDirectory(prefix="wikidebia-receipts-") as directory:
        temporary = Path(directory)
        script = runner.pinned.materialize(resolver, temporary, entrypoint="registry_transfer.py")
        args = ["--state", str(state), "import", "--bundle", str(raw), "--sha256", sha]
        if allow_retained_passages:
            args.append("--allow-retained-passages")
        result = runner._invoke(script, temporary, args, 600)
    if (result.get("bundle_sha256") != sha or result.get("rights") != "unreviewed"
            or result.get("auto_publish") is not False
            or result.get("fresh_documentary_verification") is not False):
        raise bridge.QuoteBridgeError("invalid_receipt_import_summary")
    if "retained_passages" in result and not allow_retained_passages:
        raise bridge.QuoteBridgeError("retained_passages_require_encrypted_snapshot")
    _import_cache_marker(state, sha, result)
    return result


def _state_for_import(project, resolver, state):
    default = project / ".state/quote-resolver"
    if state.absolute() == default and not state.exists():
        if default.resolve() != default:
            raise bridge.QuoteBridgeError("resolver_state_not_private")
        default.mkdir(parents=True, mode=0o700, exist_ok=True)
    return runner._private_state(state, project, resolver, "integrated")


def import_received(project, resolver, state, raw, sha, *, allow_retained_passages=False):
    """Import verified remote bytes through the existing private pinned path."""
    state = _state_for_import(project, resolver, state)
    with tempfile.TemporaryDirectory(prefix="wikidebia-remote-receipts-") as name:
        path = Path(name) / "receipts.json"
        path.write_bytes(raw)
        path.chmod(0o600)
        options = {"allow_retained_passages": True} if allow_retained_passages else {}
        return import_bundle(project, resolver, state, path, sha, **options)


# Cheap, offline, conservative gate. The pinned resolver remains authoritative
# for canonical MIA paths, revision binding, receipt matching and revalidation.
# Match the literal host, never a mention of it in a title, label or query.
_MIA_LINK = re.compile(
    r"(?:https?://|//)?(?:www\.)?marxists\.org(?::[0-9]+)?"
    r"(?:[/?#][^\s<>{}\[\]|\"\x27]*)?", re.I
)
_COMMENT = re.compile(r"<!--.*?-->", re.S)


def potential_mia_link(item):
    """Only a literal MIA link can justify opening the private registry."""
    link = bridge.parameter_pairs(item["source_parameters"]).get("lien", "")
    link = _COMMENT.sub("", link).strip()
    # MediaWiki's labelled external link: only the URL, not its label.
    if link.startswith("[") and not link.startswith("[[") and link.endswith("]"):
        parts = link[1:-1].strip().split(maxsplit=1)
        link = parts[0] if parts else ""
    return _MIA_LINK.fullmatch(link) is not None


def _has_documentary_registry(project, resolver, state):
    """Recognize a local enriched registry, never create it by probing."""
    path = state / "works.sqlite3"
    if not path.exists() and not path.is_symlink():
        return False
    state = runner._private_state(state, project, resolver, "prepared")
    with closing(sqlite3.connect((state / "works.sqlite3").as_uri() + "?mode=ro", uri=True)) as db:
        return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' "
                          "AND name='documentary_attestations_v1'").fetchone() is not None


def _has_prepared_correspondences(project, resolver, state):
    path = state / "works.sqlite3"
    if not path.exists() and not path.is_symlink():
        return False
    state = runner._private_state(state, project, resolver, "prepared")
    with closing(sqlite3.connect((state / "works.sqlite3").as_uri() + "?mode=ro", uri=True)) as db:
        return (db.execute("SELECT 1 FROM sqlite_master WHERE type='table' "
                           "AND name='prepared_correspondences_v1'").fetchone() is not None
                and db.execute("SELECT 1 FROM prepared_correspondences_v1 LIMIT 1").fetchone() is not None)


def _documentary_registry_available(project, resolver, state, transfer, transport):
    """A V1 snapshot does not establish current portable documentary scope."""
    if transfer is not None and "attestations" in transfer:
        return True
    return transport == "local" and _has_documentary_registry(project, resolver, state)


def _import_remote_bundle(project, resolver, state, raw, sha, *, transport,
                          require_enriched_remote=False):
    from wikidebia_quote_receipt_relay import bundle_counts
    counts = bundle_counts(raw)
    if ("attestations" not in counts and
            (require_enriched_remote or _has_documentary_registry(project, resolver, state))):
        raise bridge.QuoteBridgeError("portable_registry_requires_enriched_snapshot")
    if ("correspondences" not in counts and
            _has_prepared_correspondences(project, resolver, state)):
        raise bridge.QuoteBridgeError("prepared_correspondence_snapshot_downgrade_refused")
    options = {}
    if "retained_passages" in counts:
        if transport != "encrypted_snapshot":
            raise bridge.QuoteBridgeError("retained_passages_require_encrypted_snapshot")
        options["allow_retained_passages"] = True
    return import_received(project, resolver, state, raw, sha, **options)


def _configured_registry(project, env, *, require_enriched_remote=False, synchronize=True,
                         require_fresh=False):
    """Resolve and synchronize using the existing transport and import cache.

    Call only after establishing that private access is needed. Preparation
    and publication may use authenticated historical data after synchronization
    has been attempted. Strict freshness is an explicit diagnostic policy.
    A legacy snapshot cannot establish portable scope.
    Offline review/application checks only consult already imported local state.
    
    """
    root = env.get("WIKIDEBIA_QUOTE_RESOLVER_ROOT")
    state = env.get("WIKIDEBIA_QUOTE_RESOLVER_STATE")
    bundle = env.get("WIKIDEBIA_QUOTE_RECEIPTS_BUNDLE")
    sha = env.get("WIKIDEBIA_QUOTE_RECEIPTS_SHA256")
    url = env.get("WIKIDEBIA_QUOTE_RECEIPTS_URL")
    key = env.get("WIKIDEBIA_QUOTE_RECEIPTS_KEY")
    transport = env.get("WIKIDEBIA_QUOTE_RECEIPTS_TRANSPORT") or (
        "private_https" if url and not url.endswith(".enc") else "encrypted_snapshot")
    remote = bool(url or key or env.get("WIKIDEBIA_QUOTE_RECEIPTS_TRANSPORT"))
    default = project / ".state/quote-resolver"
    if remote and not root:
        root = str(project / ".state/quote-resolver-code")
    if remote and not state:
        state = str(default)
    if synchronize and remote:
        if (bundle or sha or transport not in {"encrypted_snapshot", "private_https"}
                or (transport == "private_https" and not url)):
            raise bridge.QuoteBridgeError("incomplete_private_quote_relay_configuration")
        if not key:
            # Missing credentials cannot make previously imported local
            # evidence disappear. Do not fetch, import, search or claim
            # freshness. The ordinary local proof/applicability checks still
            # run, and strict diagnostics retain the configuration error.
            if (not require_fresh and root and state
                    and (Path(state) / "works.sqlite3").is_file()
                    and Path(root).is_dir()):
                resolver, local_state = Path(root).resolve(), Path(state)
                runner._private_state(local_state, project, resolver, "prepared")
                if require_enriched_remote and not _has_documentary_registry(project, resolver, local_state):
                    raise bridge.QuoteBridgeError("portable_registry_requires_enriched_snapshot")
                return resolver, local_state, "prepared", {
                    "registry_warning": "Clé du registre absente ; seules les preuves locales disponibles sont consultées."
                }, "local"
            raise bridge.QuoteBridgeError("incomplete_private_quote_relay_configuration")
    if not state and (default / "works.sqlite3").is_file():
        state = str(default)
    if not any((state, bundle, sha)):
        return None
    if not root or not state or bool(bundle) != bool(sha):
        raise bridge.QuoteBridgeError("incomplete_private_quote_configuration")
    resolver, state = Path(root).resolve(), Path(state)
    mode = env.get("WIKIDEBIA_QUOTE_RESOLVER_MODE", "integrated")
    if mode not in runner.MODES:
        raise bridge.QuoteBridgeError("invalid_automatic_quote_mode")
    if not synchronize:
        runner._private_state(state, project, resolver, "prepared")
        transfer = None
    elif remote:
        if transport == "encrypted_snapshot":
            from wikidebia_quote_receipt_snapshot import synchronize as sync_snapshot, DEFAULT_URL
            _, _, imported, status = sync_snapshot(
                project, resolver, state, url or DEFAULT_URL, key,
                require_fresh=require_fresh, require_enriched_remote=require_enriched_remote)
            transfer = {**imported, "snapshot_status": status}
            if not status["authenticated_and_fresh"]:
                # An incomplete view must never trigger redundant searches
                # on supposed misses. Known receipts still follow normal checks.
                mode = "prepared"
        else:
            from wikidebia_quote_receipt_relay import fetch
            raw, remote_sha = fetch(url, key)
            transfer = _import_remote_bundle(
                project, resolver, state, raw, remote_sha, transport=transport,
                require_enriched_remote=require_enriched_remote)
    else:
        transfer = import_bundle(project, resolver, state, bundle, sha) if bundle else None
    return resolver, state, mode, transfer, transport if remote else "local"


def prepare_configured(project, debate, work, *, environ=None, audit_budget=500,
                       retrieval_budget=300, citation_ids=None, registry_settings=None,
                       query_documentary=True, page_ids=None, snapshot_provider=None, lock_id=None):
    """Lookup eligible MIA receipts first; search only exact misses, never failures.

    An unconfigured installation retains the explicit manual workflow. No
    candidate becomes a translation or a rights attestation automatically.
    """
    env = os.environ if environ is None else environ
    project = Path(project).resolve()
    # Do not open private state or validate credentials for non-MIA Works.
    configured = any(env.get(name) for name in (
        "WIKIDEBIA_QUOTE_RESOLVER_STATE", "WIKIDEBIA_QUOTE_RECEIPTS_BUNDLE",
        "WIKIDEBIA_QUOTE_RECEIPTS_SHA256", "WIKIDEBIA_QUOTE_RECEIPTS_URL",
        "WIKIDEBIA_QUOTE_RECEIPTS_KEY", "WIKIDEBIA_QUOTE_RECEIPTS_TRANSPORT"))
    if registry_settings is None and not configured and not (project / ".state/quote-resolver/works.sqlite3").is_file():
        return None
    # The detached path supplies an immutable, independently reconstructed
    # source snapshot. It uses exactly the same pinned resolver, private
    # registry, budgets, candidate and portable-review machinery.
    if snapshot_provider is None and lock_id is None:
        read_source = lambda: bridge.snapshot(project, debate, work)
    else:
        _, read_source = runner._source_reader(project, debate, work, snapshot_provider, lock_id)
    workspace, lock, items, owners = read_source()
    if page_ids is not None:
        selected_pages = set(page_ids)
        if citation_ids is not None or any(not isinstance(nid, str) or not nid for nid in selected_pages):
            raise bridge.QuoteBridgeError("invalid_prepared_correspondence_page_selection")
        # Keep the full locked snapshot for evidence verification; only dispatch
        # and account for citations owned by newly selected translation pages.
        scoped_items = [item for item in items if owners[item["id"]] in selected_pages]
    else:
        scoped_items = items
    eligible = {item["id"] for item in scoped_items if potential_mia_link(item)}
    if citation_ids is not None:
        selected = set(citation_ids)
        if not selected or not selected <= eligible:
            raise bridge.QuoteBridgeError("invalid_prepared_correspondence_resume_selection")
        eligible = selected
    if not eligible:
        return None
    settings = registry_settings if registry_settings is not None else _configured_registry(project, env)
    if settings is None:
        return None
    resolver, state, mode, transfer, transport = settings
    if citation_ids is not None:
        # Only a targeted continuation can use this option; never search again.
        mode = "prepared"
    documentary_available = (published.contract.PORTABLE_ACTIVE and
                             _documentary_registry_available(project, resolver, state, transfer, transport))
    kwargs = dict(resolver_root=resolver, state=state, retrieval_budget=retrieval_budget)
    if snapshot_provider is not None:
        kwargs.update(snapshot_provider=snapshot_provider, lock_id=lock_id)
    shared_wave = runner.SHARED_WAVE_ACTIVE
    if shared_wave:
        lookup, searched = runner.prepare_receipt_first_wave(
            project, debate, work, mode=mode, audit_budget=audit_budget,
            citation_ids=eligible, **kwargs)
    else:
        lookup = runner.prepare(project, debate, work, mode="prepared",
                                audit_budget=audit_budget, citation_ids=eligible, **kwargs)
        searched = None
    missing = set()
    # Retain full occurrence accounting, but do not send unrelated citations
    # to the resolver. These go directly through the ordinary AI route.
    rows = {item["id"]: "ai_translation_required" for item in scoped_items
            if item["id"] not in eligible and citation_ids is None}
    known_correspondences = {}
    candidates = []
    candidate_values = []

    def consume(result, expected):
        if result["source_lock_sha256"] != lock:
            raise bridge.QuoteBridgeError("automatic_quote_source_changed")
        seen = set()
        for batch in result["batches"]:
            request = bridge.load_json(Path(batch["request_path"]))
            handoff = bridge.load_json(Path(batch["handoff_path"]))
            bridge.inspect_handoff(request, handoff, batch["handoff_sha256"], lock, items, owners)
            for row in handoff["rows"]:
                cid = row["id"]
                if cid not in expected or cid in seen:
                    raise bridge.QuoteBridgeError("automatic_quote_coverage_mismatch")
                seen.add(cid)
                rows[cid] = row["state"]
                reason = (row.get("evidence") or {}).get("reason", "")
                if row["state"] == "retry_documentary" and isinstance(reason, str) and reason.startswith("prepared_correspondence_"):
                    known_correspondences[cid] = {"sha256": bridge.digest(row), "reason": reason,
                        "handoff_sha256": batch["handoff_sha256"],
                        "handoff_path": str(batch["handoff_path"])}
                if (row["state"] == "insufficient_evidence" and
                        (row.get("evidence") or {}).get("reason") ==
                        "prepared_receipt_not_found_search_not_run"):
                    missing.add(cid)
            for candidate in published.prepare(request, handoff, batch["handoff_sha256"],
                                               lock, items, owners):
                candidate_values.append(candidate)
                candidates.append({"id": candidate["item"]["id"],
                    "candidate_sha256": bridge.digest(candidate),
                    "candidate_path": str(published.write_private(workspace, candidate, "candidate"))})
        if seen != expected:
            raise bridge.QuoteBridgeError("automatic_quote_coverage_mismatch")

    consume(lookup, eligible)
    search_requested = 0
    if missing and mode == "integrated":
        selected = set(missing)
        search_requested = len(selected)
        if not shared_wave:
            remaining = audit_budget - lookup["fresh_audit_requests"]
            if remaining <= 0:
                raise bridge.QuoteBridgeError("resolver_work_budget_exhausted")
            searched = runner.prepare(project, debate, work, mode="integrated",
                                      audit_budget=remaining, citation_ids=selected, **kwargs)
        if searched is None:
            raise bridge.QuoteBridgeError("automatic_quote_coverage_mismatch")
        consume(searched, selected)
    elif searched is not None:
        raise bridge.QuoteBridgeError("automatic_quote_coverage_mismatch")
    if read_source() != (workspace, lock, items, owners):
        raise bridge.QuoteBridgeError("automatic_quote_source_changed")
    portable_reuse = None
    if documentary_available and candidate_values and query_documentary:
        contract = published.contract
        outcome = published.query_portable_reviews(project, resolver, state, candidate_values,
            target_policy_sha256=contract.documentary_policy_sha256(),
            as_of=contract.documentary_today())
        hashes = {}
        for cid, value in outcome["evidence"].items():
            proof = contract.lockable_portable_evidence(value)
            if proof["candidate"]["item"]["id"] != cid:
                raise bridge.QuoteBridgeError("portable_query_occurrence_binding_mismatch")
            published.write_private(workspace, proof, "evidence")
            hashes[cid] = proof["evidence_sha256"]
        portable_reuse = {"evidence_hashes": hashes, "pending": outcome["pending"],
                          "blocked_local": outcome["blocked_local"]}
        if read_source() != (workspace, lock, items, owners):
            raise bridge.QuoteBridgeError("automatic_quote_source_changed")
    for entry, candidate in zip(candidates, candidate_values):
        sha = (portable_reuse or {}).get("evidence_hashes", {}).get(entry["id"])
        if sha is not None:
            entry["documentary_evidence_sha256"] = sha
        else:
            entry["review_template_path"] = str(published.write_private(
                workspace, published.blank(candidate), "review-template"))
    # Count dispatches, not inferred savings or total Codex/model usage.
    counters = {"eligible_occurrences": len(eligible), "receipt_lookup_occurrences": len(eligible),
                "correspondence_search_requested_occurrences": search_requested,
                "revalidated_candidates": len(candidates),
                "fresh_audit_requests": lookup["fresh_audit_requests"] + (searched or {}).get("fresh_audit_requests", 0),
                "retrieval_requests": (searched or {}).get("retrieval_requests", 0)}
    report = {"schema": "wikidebia-automatic-quote-preparation-1", "source_lock_sha256": lock,
              "mode": mode, "states": dict(Counter(rows.values())),
              "occurrence_states": rows,
              "receipt_import": transfer, "receipt_transport": transport,
              "documentary_registry_status": ("available" if documentary_available else "legacy_receipts_only"),
              "lookup": lookup, "search": searched, "counters": counters,
              "candidates": candidates, "rights": "unreviewed",
              "publication_authorized": False, "translation_mutated": False}
    if known_correspondences:
        report["known_correspondences"] = known_correspondences
    if portable_reuse is not None:
        report["portable_reuse"] = portable_reuse
    path = published.write_private(workspace, report, "automatic-report")
    result = {"report_path": str(path), "states": report["states"],
            "documentary_registry_status": report["documentary_registry_status"],
            "candidates": len(candidates),
            "candidate_hashes": {candidate["id"]: candidate["candidate_sha256"] for candidate in candidates},
            **counters,
            "publication_authorized": False}
    if transfer and "snapshot_status" in transfer:
        result["snapshot_status"] = transfer["snapshot_status"]
    if transfer and transfer.get("registry_warning"):
        result["registry_warning"] = transfer["registry_warning"]
    if known_correspondences:
        result["known_correspondence_hashes"] = {cid: value["sha256"] for cid, value in known_correspondences.items()}
        result["known_correspondence_reasons"] = dict(Counter(value["reason"] for value in known_correspondences.values()))
    if portable_reuse is not None:
        result["portable_reuse"] = portable_reuse
    return result



def check_portable_registry(project, arguments, lock_sha, *, environ=None, synchronize=False,
                            defer_conflicts=False):
    """Compare selected portable evidence to one current registry query.

    No new correspondence search, source download, editorial decision or model
    call. Review/application checks are local; immediately before new
    English writes, attempt synchronization through the configured transport.
    Age alone does not invalidate authenticated evidence. The latest known
    authenticated encrypted snapshot can be used after transport failure.
    Authentication, integrity, local documentary applicability and conflicts
    remain mandatory. A successful result says the selected reviews match
    the available registry, not that no newer revocation exists or that the
    underlying legal or textual claims were newly researched.
    """
    contract = published.contract
    selected, candidates, owners, invalid_pages = {}, [], {}, set()
    for argument in arguments:
        for row in argument.get("citations") or []:
            proof = row.get("published_quote_evidence")
            if not isinstance(proof, dict) or "documentary_proof" not in proof:
                continue
            cid = row.get("id")
            if isinstance(cid, str) and cid in owners:
                # A non-unique identity makes the query scope ambiguous.
                raise bridge.QuoteBridgeError("portable_registry_occurrence_mismatch")
            if isinstance(cid, str):
                owners[cid] = argument["id"]
            try:
                if (not isinstance(cid, str)
                        or row.get("translation_origin") != "published_translation"):
                    raise bridge.QuoteBridgeError("portable_registry_occurrence_mismatch")
                candidate = proof.get("candidate") or {}
                item = candidate.get("item")
                if not isinstance(item, dict) or item.get("id") != cid:
                    raise bridge.QuoteBridgeError("portable_registry_occurrence_mismatch")
                # The independent contract also verifies the actual French
                # import and rendered fields before any publication.
                contract.verify_evidence(proof, lock_sha, item, argument["id"])
            except (ValueError, KeyError, TypeError, AttributeError):
                if not defer_conflicts:
                    raise
                invalid_pages.add(argument["id"])
                continue
            selected[cid] = proof
            candidates.append(candidate)
    if not selected:
        if defer_conflicts and invalid_pages:
            return {"checked": 0, "deferred_page_ids": sorted(invalid_pages),
                    "publication_authorized": False,
                    "fresh_documentary_verification": False}
        return None
    project = Path(project).resolve()
    settings = _configured_registry(project, os.environ if environ is None else environ,
                                    require_enriched_remote=True, synchronize=synchronize,
                                    require_fresh=False)
    if settings is None:
        raise bridge.QuoteBridgeError("portable_registry_configuration_required")
    resolver, state, _, transfer, _ = settings
    outcome = published.query_portable_reviews(
        project, resolver, state, candidates,
        target_policy_sha256=contract.documentary_policy_sha256(),
        as_of=contract.documentary_today())
    refused = set(selected) - set(outcome["evidence"])
    for cid, wrapper in outcome["evidence"].items():
        if cid not in selected:
            raise bridge.QuoteBridgeError("portable_registry_occurrence_mismatch")
        fresh = contract.lockable_portable_evidence(wrapper)
        previous = selected[cid]
        # A later consultation day changes only this date and the outer
        # digest. Compare every other field, including the original evidence
        # and all scope references. Never rewrite the signed review or lock.
        def comparable(value):
            import copy
            result = copy.deepcopy(value)
            del result["evidence_sha256"]
            del result["documentary_proof"]["applicability"]["as_of"]
            return result
        if comparable(fresh) != comparable(previous):
            refused.add(cid)
    if refused and not defer_conflicts:
        raise bridge.QuoteBridgeError(
            "portable_registry_review_required: " + ", ".join(sorted(refused)))
    result = {"checked": len(selected) - len(refused), "publication_authorized": False,
              "fresh_documentary_verification": False}
    if defer_conflicts:
        # Keep the strict ordinary release gate unchanged. The progressive
        # caller may retain other pages from this same authenticated query.
        result["deferred_page_ids"] = sorted(invalid_pages | {owners[cid] for cid in refused})
    if transfer and transfer.get("registry_warning"):
        result["registry_freshness_warning"] = transfer["registry_warning"]
    snapshot = (transfer or {}).get("snapshot_status")
    if synchronize and snapshot is not None:
        result["registry_snapshot"] = dict(snapshot)
        if not snapshot["authenticated_and_fresh"]:
            result["registry_freshness_warning"] = (
                "Registre authentifié non récent ; décisions utilisées contrôlées "
                "dans le dernier état disponible, révocations ultérieures non confirmées."
            )
    return result


def check_portable_package(project, root, *, synchronize=False, page_ids=None):
    """Check portable quotations only for the selected pages of a sealed release."""
    root = Path(root)
    path = root / "data/en_content_lock.json"
    if not path.is_file():
        return None
    arguments = bridge.load_json(path).get("arguments") or []
    if page_ids is not None:
        selected = set(page_ids)
        arguments = [argument for argument in arguments if argument["id"] in selected]
    if not any(isinstance(q.get("published_quote_evidence"), dict)
               and "documentary_proof" in q["published_quote_evidence"]
               for a in arguments for q in a.get("citations") or []):
        return None
    lock_sha = hashlib.sha256((root / "data/fr_content_lock.json").read_bytes()).hexdigest()
    return check_portable_registry(project, arguments, lock_sha, synchronize=synchronize)


def build_parser():
	parser = argparse.ArgumentParser(description=__doc__)
	parser.add_argument("debate_id")
	parser.add_argument("--work-id", required=True)
	parser.add_argument("--project-root", type=Path, default=Path.cwd())
	return parser


def main(argv=None):
	parser = build_parser()
	args = parser.parse_args(argv)
	try:
		result = prepare_configured(args.project_root, args.debate_id, args.work_id)
	except (ValueError, RuntimeError, OSError, KeyError, TypeError, AttributeError) as exc:
		reason = str(exc) if isinstance(exc, bridge.QuoteBridgeError) else type(exc).__name__
		print(json.dumps({"status": "blocked", "reason": reason, "publication_authorized": False}))
		return 1
	print(json.dumps(result or {"status": "not_configured_or_no_mia_citations", "publication_authorized": False}, sort_keys=True))
	return 0


if __name__ == "__main__":
    raise SystemExit(main())
