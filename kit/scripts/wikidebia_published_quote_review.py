"""Experimental, private review of published quote provenance.

This module prepares a candidate for an editor; it does NOT approve rights,
alter a translation lock, or enable a production rendering profile. A sealed
proposal is not proof of the truth of an editorial or legal attestation.
"""
from __future__ import annotations

import argparse
import copy
import json
import os
from pathlib import Path
import tempfile
import wikidebia_quote_bridge as bridge

import wikidebia_published_quote_contract as contract

# Compatibility names for callers of the private review helper.
SCHEMA = contract.SCHEMA
REVIEW = contract.REVIEW
PROJECTION = contract.PROJECTION
SOURCE_FIELDS = contract.SOURCE_FIELDS
OMISSION = contract.OMISSION
def fail(reason):
    raise bridge.QuoteBridgeError(reason)


def _check(function, *args):
    try:
        return function(*args)
    except contract.PublishedQuoteError as exc:
        raise bridge.QuoteBridgeError(str(exc)) from exc


def proposal(candidate,expected_sha,review):
    return _check(contract.proposal,candidate,expected_sha,review)


def make_evidence(candidate,expected_sha,review):
    return _check(contract.make_evidence,candidate,expected_sha,review)


blank = contract.blank


def prepare(request,handoff,handoff_sha,lock_sha,items,owners):
    """Return one candidate per strictly verified reviewed handoff row.

    The evidence from a real resolver run is private and still advisory.
    Do not manufacture metadata or review rights from license signals.
    """
    summary=bridge.inspect_handoff(request,handoff,handoff_sha,lock_sha,items,owners)
    wanted=bridge.validate_request(request,lock_sha,items)
    candidates=[]
    for row in handoff["rows"]:
        if row["state"]!=bridge.REVIEWED:
            continue
        item=wanted[row["id"]]
        fragments=_check(contract._validate_receipt,row,item)
        candidate={"schema":SCHEMA,"source_lock_sha256":lock_sha,
                   "request_sha256":summary["request_sha256"],"handoff_sha256":handoff_sha,
                   "page_id":owners[row["id"]],"item":copy.deepcopy(item),
                   "row":copy.deepcopy(row),
                   "target_url":row["published_passage"]["receipt"]["target"]["document"]["url"],
                   "plain_quote":OMISSION.join(fragments),
                   "rights":"unreviewed","publication_authorized":False}
        candidates.append(candidate)
    return candidates



def documentary_query(candidates, target_policy_sha256):
    """Build one text-free request for the current, revalidated candidates."""
    if not bridge.is_digest(target_policy_sha256):
        fail("portable_target_policy_required")
    indexed = bridge.unique_rows([{"id": c["item"]["id"], "candidate": c} for c in candidates], "id")
    items = []
    for cid, row in indexed.items():
        c = row["candidate"]
        if c.get("schema") != contract.SCHEMA:
            fail("portable_requires_resolver_candidate")
        _check(contract._validate_receipt, c["row"], c["item"])
        receipt = c["row"]["published_passage"]["receipt"]
        items.append({"id": cid, "receipt_sha256": receipt["entry_sha256"],
                      "document": receipt["target"]["document"],
                      "use_sha256": contract.documentary_use_sha256(c)})
    return {"schema": "wikidebia-documentary-query-1",
            "target_origin": contract.DOCUMENTARY_ORIGIN,
            "target_policy_sha256": target_policy_sha256, "items": items}


def project_documentary_query(candidates, request, result, expected_sha, *,
                             target_policy_sha256, as_of):
    """Check one resolver response, then reconstruct each portable proof.

    No draft mutation or rights grant. Missing/ambiguous cases stay pending;
    the independent contract validates every proposed review before return.
    """
    if request != documentary_query(candidates, target_policy_sha256):
        fail("portable_query_candidate_binding_mismatch")
    if (not isinstance(result, dict) or not bridge.is_digest(expected_sha)
            or bridge.digest(result) != expected_sha
            or set(result) != {"schema", "request_sha256", "as_of", "rows",
                              "origin_receipts", "attestations", "auto_publish",
                              "fresh_documentary_verification"}
            or result["schema"] != "wikidebia-documentary-query-result-1"
            or result["request_sha256"] != bridge.digest(request)
            or result["as_of"] != as_of or result["auto_publish"] is not False
            or result["fresh_documentary_verification"] is not False
            or not isinstance(result["rows"], list)
            or not isinstance(result["attestations"], dict)
            or not isinstance(result["origin_receipts"], dict)):
        fail("portable_query_result_mismatch")
    indexed = bridge.unique_rows(result["rows"], "id")
    if set(indexed) != {c["item"]["id"] for c in candidates}:
        fail("portable_query_occurrence_coverage_mismatch")
    output, pending, blocked_local = {}, {}, set()
    used_attestations, used_origins = set(), set()
    for c, item in zip(candidates, request["items"]):
        cid = item["id"]
        a = indexed[cid].get("applicability")
        if (set(indexed[cid]) != {"id", "applicability"} or not isinstance(a, dict)
                or a.get("receipt_sha256") != item["receipt_sha256"]
                or a.get("document") != item["document"] or a.get("use_sha256") != item["use_sha256"]
                or a.get("target_origin") != request["target_origin"]
                or a.get("target_policy_sha256") != target_policy_sha256
                or a.get("as_of") != as_of or a.get("auto_publish") is not False
                or a.get("fresh_documentary_verification") is not False
                or not isinstance(a.get("scopes"), dict)
                or set(a["scopes"]) != set(contract.DOCUMENTARY_SCOPES)):
            fail("portable_query_occurrence_binding_mismatch")
        entries, origins = {}, {}
        for scope in a["scopes"].values():
            if (not isinstance(scope, dict) or set(scope) != {"status", "attestation_sha256s"}
                    or not isinstance(scope["attestation_sha256s"], list)):
                fail("portable_query_invalid_scope")
            for sha in scope["attestation_sha256s"]:
                entry = result["attestations"].get(sha) if bridge.is_digest(sha) else None
                if not isinstance(entry, dict) or bridge.digest(entry) != sha:
                    fail("portable_query_attestation_digest_mismatch")
                origin_sha = entry.get("origin_receipt_sha256")
                origin = result["origin_receipts"].get(origin_sha) if bridge.is_digest(origin_sha) else None
                if not isinstance(origin, dict) or bridge.digest(origin) != origin_sha:
                    fail("portable_query_origin_digest_mismatch")
                entries[sha] = entry
                origins[origin_sha] = origin
        used_attestations.update(entries)
        used_origins.update(origins)
        if a.get("status") == "documentary_review_required":
            reasons = a.get("reasons")
            if not isinstance(reasons, list) or not reasons or any(
                    not isinstance(reason, str) for reason in reasons):
                fail("portable_query_invalid_pending_reasons")
            pending[cid] = reasons
            # Absence of an attestation does not invalidate a complete,
            # explicitly reviewed local v1 proof. A contrary, expired,
            # competing or incompatible registry review must not be ignored.
            missing_only = {"edition:missing", "passage:missing",
                            "applicable_rights_missing"}
            if not set(reasons) <= missing_only:
                blocked_local.add(cid)
            continue
        if a.get("status") != "reviews_available":
            fail("portable_query_unknown_status")
        proof = {"applicability": a, "attestations": entries, "origin_receipts": origins}
        try:
            output[cid] = contract.make_portable_evidence(
                c, bridge.digest(c), proof, target_policy_sha256=target_policy_sha256, as_of=as_of)
        except contract.PublishedQuoteError as exc:
            # The document-wide projection intentionally abstains for
            # contextual rights, unsupported rendering or incomplete proof.
            pending[cid] = [str(exc)]
            blocked_local.add(cid)
    if used_attestations != set(result["attestations"]) or used_origins != set(result["origin_receipts"]):
        fail("portable_query_unreferenced_evidence")
    return {"evidence": output, "pending": pending,
            "blocked_local": sorted(blocked_local), "publication_authorized": False}


def query_portable_reviews(project, resolver, state, candidates, *,
                           target_policy_sha256, as_of):
    """Experimental one-process lookup in the existing private registry.

    The coordinated release gates its use in the translation workflow.
    Only the pinned producer runs, without network or model calls.
    """
    import wikidebia_quote_prepare as runner
    request = documentary_query(candidates, target_policy_sha256)
    if not request["items"]:
        return {"evidence": {}, "pending": {}, "blocked_local": [], "publication_authorized": False}
    state = runner._private_state(state, project, resolver, "prepared")
    with tempfile.TemporaryDirectory(prefix="wikidebia-documentary-query-") as name:
        temporary = Path(name)
        request_path, output = temporary / "query.json", temporary / "result.json"
        request_path.write_bytes(bridge.canonical_json(request) + b"\n")
        request_path.chmod(0o600)
        script = runner.pinned.materialize(resolver, temporary, entrypoint="registry_transfer.py")
        summary = runner._invoke(script, temporary, [
            "--state", str(state), "query-attestations", "--request", str(request_path),
            "--sha256", bridge.digest(request), "--out", str(output)], 600)
        if (summary.get("auto_publish") is not False
                or summary.get("fresh_documentary_verification") is not False
                or summary.get("occurrences") != len(request["items"])
                or output.is_symlink() or not output.is_file()
                or output.stat().st_mode & 0o077 or not 0 < output.stat().st_size <= 64*1024*1024):
            fail("portable_query_invalid_summary")
        raw = output.read_bytes()
        result = json.loads(raw)
        if raw != bridge.canonical_json(result) + b"\n":
            fail("portable_query_noncanonical_result")
        return project_documentary_query(
            candidates, request, result, summary.get("sha256"),
            target_policy_sha256=target_policy_sha256, as_of=as_of)


def write_private(workspace, value, kind):
    """Immutable, content-addressed file inside the private audit directory."""
    if kind not in {"candidate","review-template","proposal","evidence","public-index","final-audit","resume-audit","automatic-report"}:
        fail("published_quote_invalid_artifact_kind")
    sha=bridge.digest(value)
    directory=workspace/"audits"/"quote-resolver"/"published-quotes"/kind
    directory.mkdir(mode=0o700,parents=True,exist_ok=True)
    if not directory.resolve().is_relative_to(workspace.resolve()):
        fail("published_quote_unsafe_output_directory")
    path=directory/(sha+".json")
    if path.is_symlink():
        fail("published_quote_unsafe_output_path")
    payload=bridge.canonical_json(value)+b"\n"
    def check():
        if (path.is_symlink() or not path.is_file() or
                path.stat().st_mode & 0o077 or path.read_bytes()!=payload):
            fail("published_quote_existing_private_artifact_changed")
    if path.exists():
        check()
        return path
    fd,tmp=tempfile.mkstemp(prefix=".quote-review-",dir=directory)
    try:
        with os.fdopen(fd,"wb") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        try:
            os.link(tmp,path)
        except FileExistsError:
            check()
    finally:
        os.unlink(tmp)
    return path


def _local_review_groups(batch):
    """Accept the original row list or a batch sharing explicit edition decisions."""
    if isinstance(batch, list):
        return {}, batch
    if (not isinstance(batch, dict) or set(batch) != {"shared_reviews", "rows"}
            or not isinstance(batch["shared_reviews"], dict) or not batch["shared_reviews"]):
        fail("published_quote_invalid_shared_batch")
    groups = batch["shared_reviews"]
    common_fields = set(contract.EDITION_FIELDS) - {"link", "location", "page"}
    for name, group in groups.items():
        required = {"target_urls", "edition", "edition_review", "applies_to_all_members"}
        if (not isinstance(name, str) or not name.strip()
                or not isinstance(group, dict) or not required <= set(group)
                or set(group) - required - {"rights_review"}
                or group["applies_to_all_members"] is not True):
            fail("published_quote_invalid_shared_review")
        urls = group["target_urls"]
        if (not isinstance(urls, list) or not urls
                or any(not isinstance(url, str) for url in urls)
                or len(urls) != len(set(urls))):
            fail("published_quote_invalid_shared_target_urls")
        for url in urls:
            _check(contract.https, url)
        edition = group["edition"]
        if (not isinstance(edition, dict) or not set(edition) <= common_fields
                or not edition.get("authors") or not edition.get("work")):
            fail("published_quote_invalid_shared_edition")
        ed = group["edition_review"]
        if not isinstance(ed, dict):
            fail("published_quote_invalid_shared_edition")
        _check(contract.text, ed.get("note"), 20)
        _check(contract._urls, ed.get("evidence_urls"))
        if "rights_review" in group:
            rights = group["rights_review"]
            if (not isinstance(rights, dict)
                    or rights.get("basis") not in
                       {"public_domain", "compatible_license", "explicit_permission"}):
                # A contextual quotation exception is never an edition-wide grant.
                fail("published_quote_contextual_rights_cannot_be_shared")
    return groups, batch["rows"]


def _expand_shared_review(candidate, groups, binding):
    """Expand actual shared and passage decisions into the unchanged v1 proof.

    No equivalence, coverage or rights decision is inferred from a URL prefix,
    an author, a work title, or another quotation's successful review.
    """
    required = {"group", "edition", "evidence_urls", "note", "completeness_review"}
    if (not isinstance(binding, dict) or not required <= set(binding)
            or set(binding) - required - {"rights_review"}
            or not isinstance(binding["group"], str)
            or binding["group"] not in groups):
        fail("published_quote_invalid_shared_review_binding")
    group = groups[binding["group"]]
    if candidate["target_url"] not in group["target_urls"]:
        fail("published_quote_shared_target_not_reviewed")
    specific = binding["edition"]
    if (not isinstance(specific, dict)
            or not set(specific) <= {"article", "volume", "issue", "location", "page"}
            or set(specific) & set(group["edition"])):
        fail("published_quote_shared_edition_override")
    urls = binding["evidence_urls"]
    _check(contract._urls, urls)
    if candidate["target_url"] not in urls:
        fail("published_quote_shared_passage_evidence_missing")
    note = _check(contract.text, binding["note"], 20)
    if ("rights_review" in binding) == ("rights_review" in group):
        fail("published_quote_shared_rights_scope_ambiguous")
    decision = blank(candidate)
    decision["status"] = "reviewed_for_proposal"
    decision["edition"].update(copy.deepcopy(group["edition"]))
    decision["edition"].update(copy.deepcopy(specific))
    decision["edition"]["link"] = candidate["target_url"]
    decision["edition_review"] = copy.deepcopy(group["edition_review"])
    ed = decision["edition_review"]
    ed["note"] += "\\nPassage-specific edition check: " + note
    ed["evidence_urls"] = list(dict.fromkeys(ed["evidence_urls"] + urls))
    decision["rights_review"] = copy.deepcopy(
        group["rights_review"] if "rights_review" in group else binding["rights_review"])
    decision["completeness_review"] = copy.deepcopy(binding["completeness_review"])
    return decision


def local_batch(workspace, lock, items, owners, rows):
    """Stage direct observations or finish stored candidates without rerunning
    the resolver. A batch supplies real editorial decisions, never defaults.
    """
    groups, rows = _local_review_groups(rows)
    if not isinstance(rows, list) or not rows:
        fail("published_quote_local_batch_empty")
    indexed = bridge.unique_rows(items, "id")
    directory = workspace / "audits/quote-resolver/published-quotes/candidate"
    prepared, seen = [], set()
    for entry in rows:
        if not isinstance(entry, dict):
            fail("published_quote_local_batch_invalid_row")
        review_fields = set(entry) & {"review", "shared_review"}
        if len(review_fields) > 1:
            fail("published_quote_local_batch_invalid_row")
        if "candidate_sha256" in entry:
            if not review_fields or set(entry) != {"candidate_sha256"} | review_fields:
                fail("published_quote_local_batch_invalid_row")
            sha = entry["candidate_sha256"]
            if not bridge.is_digest(sha):
                fail("published_quote_local_candidate_digest_mismatch")
            path = directory / (sha + ".json")
            if (not directory.resolve().is_relative_to(workspace.resolve())
                    or path.is_symlink() or not path.is_file() or path.stat().st_mode & 0o077):
                fail("published_quote_local_candidate_missing")
            candidate = bridge.load_json(path)
            if bridge.digest(candidate) != sha:
                fail("published_quote_local_candidate_digest_mismatch")
        else:
            required = {"citation_id", "target_url", "quote", "locator"}
            if not required <= set(entry) or set(entry) - required - review_fields:
                fail("published_quote_local_batch_invalid_row")
            cid = entry["citation_id"]
            if not isinstance(cid, str) or cid not in indexed:
                fail("published_quote_local_candidate_occurrence_missing")
            candidate = _check(contract.direct_candidate, lock, indexed[cid], owners[cid],
                               entry["target_url"], entry["quote"], entry["locator"])
            sha = bridge.digest(candidate)
        cid = (candidate.get("item") or {}).get("id")
        if (not isinstance(cid, str) or cid in seen or cid not in indexed
                or candidate.get("item") != indexed[cid]
                or candidate.get("source_lock_sha256") != lock
                or candidate.get("page_id") != owners[cid]):
            fail("published_quote_local_candidate_binding_mismatch")
        seen.add(cid)
        evidence = None
        if "review" in entry:
            decision = copy.deepcopy(entry["review"])
            if not isinstance(decision, dict):
                fail("published_quote_local_review_invalid")
            # Bind the actual candidate, not an asserted new editorial fact.
            decision.setdefault("candidate_sha256", sha)
            evidence = make_evidence(candidate, sha, decision)
        elif "shared_review" in entry:
            decision = _expand_shared_review(candidate, groups, entry["shared_review"])
            evidence = make_evidence(candidate, sha, decision)
        prepared.append((cid, sha, candidate, evidence))
    # Validate the entire input before producing any immutable files.
    artifacts = []
    for cid, sha, candidate, evidence in prepared:
        artifact = {"citation_id": cid, "candidate_sha256": sha,
                    "candidate_path": str(write_private(workspace, candidate, "candidate"))}
        if evidence is None:
            artifact["review_template_path"] = str(write_private(workspace, blank(candidate), "review-template"))
        else:
            artifact.update(evidence_sha256=evidence["evidence_sha256"],
                            evidence_path=str(write_private(workspace, evidence, "evidence")))
        artifacts.append(artifact)
    return {"candidates": len(artifacts), "reviewed": sum("evidence_path" in a for a in artifacts),
            "artifacts": artifacts, "publication_authorized": False, "translation_mutated": False}


def main(argv=None):
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("debate_id")
    p.add_argument("--work-id",required=True)
    p.add_argument("--project-root",type=Path,default=Path.cwd())
    p.add_argument("--request",type=Path)
    p.add_argument("--handoff",type=Path)
    p.add_argument("--handoff-sha")
    p.add_argument("--local-batch",type=Path,help="Local direct observations and/or explicit reviews of stored candidates")
    p.add_argument("--review",type=Path)
    p.add_argument("--candidate-sha")
    a=p.parse_args(argv)
    if (a.review is None)!=(a.candidate_sha is None):
        p.error("--review and --candidate-sha are required together")
    handoff_options = (a.request, a.handoff, a.handoff_sha)
    if a.local_batch is not None:
        if any(handoff_options) or a.review is not None:
            p.error("--local-batch is independent of handoff and review options")
    elif not all(handoff_options) and (any(handoff_options) or a.review is None):
        p.error("Supply a complete handoff, --local-batch, or --candidate-sha with --review")
    try:
        workspace,lock,items,owners=bridge.snapshot(a.project_root.resolve(),a.debate_id,a.work_id)
        if a.local_batch is not None or not any(handoff_options):
            rows = (json.loads(a.local_batch.read_text(encoding="utf-8")) if a.local_batch is not None
                    else [{"candidate_sha256": a.candidate_sha, "review": bridge.load_json(a.review)}])
            result = local_batch(workspace, lock, items, owners, rows)
            print(json.dumps(result, sort_keys=True))
            return 0
        candidates=prepare(bridge.load_json(a.request),bridge.load_json(a.handoff),
                           a.handoff_sha,lock,items,owners)
        if a.review is not None:
            matches=[c for c in candidates if bridge.digest(c)==a.candidate_sha]
            if len(matches)!=1:
                fail("published_quote_candidate_not_in_current_handoff")
            evidence=make_evidence(matches[0],a.candidate_sha,bridge.load_json(a.review))
            value=evidence["proposal"]
            result={"candidate_sha256":a.candidate_sha,"proposal_sha256":bridge.digest(value),
                    "proposal_path":str(write_private(workspace,value,"proposal")),
                    "evidence_sha256":evidence["evidence_sha256"],
                    "evidence_path":str(write_private(workspace,evidence,"evidence"))}
        else:
            result={"candidates":len(candidates),"artifacts":[
                {"candidate_sha256":bridge.digest(c),
                 "candidate_path":str(write_private(workspace,c,"candidate")),
                 "review_template_path":str(write_private(workspace,blank(c),"review-template"))}
                for c in candidates]}
        result.update(publication_authorized=False,translation_mutated=False)
    except (ValueError,RuntimeError,OSError,KeyError,TypeError,AttributeError) as exc:
        print(json.dumps({"status":"blocked","reason":str(exc) if isinstance(exc,bridge.QuoteBridgeError) else type(exc).__name__}))
        return 1
    print(json.dumps(result,sort_keys=True))
    return 0


if __name__=="__main__":
    raise SystemExit(main())
