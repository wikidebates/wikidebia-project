"""Private receipt-first preparation at an open English translation boundary."""
from __future__ import annotations

import argparse
from collections import Counter
import json
import os
import re
from pathlib import Path
import tempfile

import wikidebia_quote_bridge as bridge
import wikidebia_quote_prepare as runner
import wikidebia_published_quote_review as published


def import_bundle(project, resolver, state, bundle, sha):
    """Use only the pinned transfer implementation; no copy of the registry DB."""
    state = runner._private_state(state, project, resolver, "integrated")
    raw = Path(bundle).absolute()
    if (not bridge.is_digest(sha) or raw != raw.resolve(strict=True)
            or not raw.is_file() or raw.stat().st_mode & 0o077):
        raise bridge.QuoteBridgeError("invalid_private_receipt_bundle")
    for parent, allowed in ((Path(project).resolve(), (".state/quote-resolver", "private")),
                            (Path(resolver).resolve(), (".cache",))):
        if raw.is_relative_to(parent) and not any(raw.is_relative_to(parent / name) for name in allowed):
            raise bridge.QuoteBridgeError("receipt_bundle_overlaps_repository")
    with tempfile.TemporaryDirectory(prefix="wikidebia-receipts-") as directory:
        temporary = Path(directory)
        script = runner.pinned.materialize(resolver, temporary, entrypoint="registry_transfer.py")
        result = runner._invoke(script, temporary, ["--state", str(state), "import",
                                "--bundle", str(raw), "--sha256", sha], 600)
    if (result.get("bundle_sha256") != sha or result.get("rights") != "unreviewed"
            or result.get("auto_publish") is not False
            or result.get("fresh_documentary_verification") is not False):
        raise bridge.QuoteBridgeError("invalid_receipt_import_summary")
    return result


def import_received(project, resolver, state, raw, sha):
    """Import verified remote bytes through the existing private pinned path."""
    default = project / ".state/quote-resolver"
    if state.absolute() == default and not state.exists():
        if default.resolve() != default:
            raise bridge.QuoteBridgeError("resolver_state_not_private")
        default.mkdir(parents=True, mode=0o700, exist_ok=True)
    runner._private_state(state, project, resolver, "integrated")
    with tempfile.TemporaryDirectory(prefix="wikidebia-remote-receipts-") as name:
        path = Path(name) / "receipts.json"
        path.write_bytes(raw)
        path.chmod(0o600)
        return import_bundle(project, resolver, state, path, sha)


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


def prepare_configured(project, debate, work, *, environ=None, audit_budget=500,
                       retrieval_budget=300):
    """Lookup eligible MIA receipts first; search only exact misses, never failures.

    An unconfigured installation retains the explicit manual workflow. No
    candidate becomes a translation or a rights attestation automatically.
    """
    env = os.environ if environ is None else environ
    project = Path(project).resolve()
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
    # An unconfigured workflow keeps its previous fast path. With any private
    # configuration, inspect the locked citations before validating credentials,
    # opening private state, downloading/importing receipts or running the resolver.
    if not any((state, bundle, sha, remote)) and not (default / "works.sqlite3").is_file():
        return None
    workspace, lock, items, owners = bridge.snapshot(project, debate, work)
    eligible = {item["id"] for item in items if potential_mia_link(item)}
    if not eligible:
        return None
    if remote and (not key or bundle or sha or
                   transport not in {"encrypted_snapshot", "private_https"} or
                   (transport == "private_https" and not url)):
        raise bridge.QuoteBridgeError("incomplete_private_quote_relay_configuration")
    if remote and not root:
        root = str(project / ".state/quote-resolver-code")
    if remote and not state:
        state = str(default)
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
    if remote:
        if transport == "encrypted_snapshot":
            from wikidebia_quote_receipt_snapshot import fetch, DEFAULT_URL
            url = url or DEFAULT_URL
        else:
            from wikidebia_quote_receipt_relay import fetch
        raw, remote_sha = fetch(url, key)
        transfer = import_received(project, resolver, state, raw, remote_sha)
    else:
        transfer = import_bundle(project, resolver, state, bundle, sha) if bundle else None
    kwargs = dict(resolver_root=resolver, state=state, retrieval_budget=retrieval_budget)
    lookup = runner.prepare(project, debate, work, mode="prepared",
                            audit_budget=audit_budget, citation_ids=eligible, **kwargs)
    missing = set()
    # Retain full occurrence accounting, but do not send unrelated citations
    # to the resolver. These go directly through the ordinary AI route.
    rows = {item["id"]: "ai_translation_required" for item in items
            if item["id"] not in eligible}
    candidates = []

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
                if (row["state"] == "insufficient_evidence" and
                        (row.get("evidence") or {}).get("reason") ==
                        "prepared_receipt_not_found_search_not_run"):
                    missing.add(cid)
            for candidate in published.prepare(request, handoff, batch["handoff_sha256"],
                                               lock, items, owners):
                candidates.append({"id": candidate["item"]["id"],
                    "candidate_sha256": bridge.digest(candidate),
                    "candidate_path": str(published.write_private(workspace, candidate, "candidate")),
                    "review_template_path": str(published.write_private(
                        workspace, published.blank(candidate), "review-template"))})
        if seen != expected:
            raise bridge.QuoteBridgeError("automatic_quote_coverage_mismatch")

    consume(lookup, eligible)
    searched = None
    if missing and mode == "integrated":
        remaining = audit_budget - lookup["fresh_audit_requests"]
        if remaining <= 0:
            raise bridge.QuoteBridgeError("resolver_work_budget_exhausted")
        selected = set(missing)
        searched = runner.prepare(project, debate, work, mode="integrated",
                                  audit_budget=remaining, citation_ids=selected, **kwargs)
        consume(searched, selected)
    if bridge.snapshot(project, debate, work) != (workspace, lock, items, owners):
        raise bridge.QuoteBridgeError("automatic_quote_source_changed")
    report = {"schema": "wikidebia-automatic-quote-preparation-1", "source_lock_sha256": lock,
              "mode": mode, "states": dict(Counter(rows.values())),
              "occurrence_states": rows,
              "receipt_import": transfer, "receipt_transport": transport if remote else "local",
              "lookup": lookup, "search": searched,
              "candidates": candidates, "rights": "unreviewed",
              "publication_authorized": False, "translation_mutated": False}
    path = published.write_private(workspace, report, "automatic-report")
    return {"report_path": str(path), "states": report["states"],
            "candidates": len(candidates), "fresh_audit_requests": lookup["fresh_audit_requests"] +
            (searched or {}).get("fresh_audit_requests", 0),
            "retrieval_requests": (searched or {}).get("retrieval_requests", 0),
            "publication_authorized": False}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("debate_id")
    parser.add_argument("--work-id", required=True)
    parser.add_argument("--project-root", type=Path, default=Path.cwd())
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
