"""Offline cross-repository v2/v3 transport exercise; no real rights or data."""
from pathlib import Path
from tempfile import TemporaryDirectory
import argparse
from datetime import datetime, timezone
from types import SimpleNamespace
import json
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]


def exercise(resolver, expected_sha, legacy_root):
    actual = subprocess.check_output(
        ["git", "-C", str(resolver), "rev-parse", "HEAD"], text=True).strip()
    assert actual == expected_sha
    sys.path[:0] = [str(ROOT / "kit/scripts"), str(ROOT / "validator/src"),
                    str(resolver), str(resolver / "tests")]
    import wikidebia_quote_auto as auto
    import wikidebia_quote_receipt_relay as relay
    import wikidebia_quote_receipt_snapshot as snapshot
    import wikidebia_published_quote_review as published
    from wikidebia_validator import published_quote_contract as independent
    from test_translation_handoff import locked, request
    from translation_handoff import prepare_handoff
    from alignment_store import document_identity
    from citation_registry import CitationRegistry, fingerprint
    from documentary_attestations import COMMON_EDITION_FIELDS, DocumentaryAttestations, SCHEMA
    from documentary_preparation import (REPLY, plan_reviews, record_planned_reply, summarize,
                                          write_receipt_plan)
    from test_citation_registry import RAW, QUOTE, ENGLISH, candidate, document, ref, review
    from work_library import WorkLibrary

    assert auto.runner.pinned.RESOLVER_COMMIT == expected_sha
    assert auto.runner.SHARED_WAVE_ACTIVE
    assert published.contract.PORTABLE_ACTIVE and independent.PORTABLE_ACTIVE
    assert subprocess.check_output(["git", "-C", str(legacy_root), "rev-parse", "HEAD"],
                                   text=True).strip() == auto.runner.pinned.LEGACY_V1_EXPORT_COMMIT
    policy = published.contract.documentary_policy_sha256()
    assert policy == independent.documentary_policy_sha256()
    with TemporaryDirectory(prefix="enriched-quote-contract-") as tmp:
        base = Path(tmp)
        state, web, dest, private = [base / name for name in ("state", "web", "dest", "private")]
        for p in (state, web, dest, private):
            p.mkdir(mode=0o700)
        # Exercise the actual pinned new command without touching the network.
        # Non-MIA items must remain outside even the shared receipt-first audit.
        wave_state = base / "wave-state"
        wave_state.mkdir(mode=0o700)
        wave_items = [locked(RAW.replace("https://www.marxists.org/francais/test/a.htm",
                                         "https://example.org/text"),
                             cid="A0001-C001"),
                      locked(RAW.replace("https://www.marxists.org/francais/test/a.htm",
                                         "https://example.org/other"),
                             cid="A0002-C001")]
        wave_requests = [request(item) for item in wave_items]
        with TemporaryDirectory(prefix="pinned-wave-") as tmp_wave:
            temporary = Path(tmp_wave)
            script = auto.runner.pinned.materialize(resolver, temporary,
                                                     entrypoint="translation_handoff.py")
            output = temporary / "wave.json"
            args = ["--state", str(wave_state), "--audit-budget", "10", "prepare-wave",
                    "--out", str(output), "--budget", "10", "--lookup-only"]
            for i, req in enumerate(wave_requests):
                path = temporary / ("request-" + str(i) + ".json")
                path.write_bytes(published.bridge.canonical_json(req) + b"\n")
                path.chmod(0o600)
                args.extend(["--request", str(path)])
            summary = auto.runner._invoke(script, temporary, args, 60)
            wave = json.loads(output.read_text())
            assert summary["wave_sha256"] == published.bridge.digest(wave)
            assert len(wave["lookup"]) == 2 and not wave["search"]
            for req, result in zip(wave_requests, wave["lookup"]):
                inspected = auto.runner._inspect_result(wave_state, req, result,
                    req["source_lock_sha256"], wave_items,
                    {item["id"]: item["id"].split("-C")[0] for item in wave_items},
                    10, 10, "prepared")
                assert inspected["states"] == {"ai_translation_required": 1}
                assert inspected["fresh_audit_requests"] == inspected["retrieval_requests"] == 0
        doc = document()
        identity = document_identity(doc)
        raws = (RAW, RAW.replace(QUOTE, "Une autre citation de test."))
        with WorkLibrary(state / "works.sqlite3") as lib:
            reg = CitationRegistry(lib.db)
            receipts = []
            for raw, span in zip(raws, ([0, 20], [21, 43])):
                rf, cand = ref(raw), candidate(doc)
                rv = review(raw, rf, doc, cand, "boundary_adjustment", [span])
                receipts.append(reg.record(raw, rf, doc, cand, rv)["entry_sha256"])
            store = DocumentaryAttestations(reg)
            metadata = dict.fromkeys(COMMON_EDITION_FIELDS)
            metadata.update(authors="Synthetic author", work="Synthetic work", link=doc.url)
            common = {"schema": SCHEMA, "document": identity,
                      "origin_receipt_sha256": receipts[0], "auto_publish": False,
                      "review": {"reviewer": "test-editor", "reviewed_on": "2026-01-01",
                                 "valid_until": None, "evidence_urls": [doc.url],
                                 "note": "Synthetic fixture only."}}
            # Feed the same explicit new-batch plan used outside Codex,
            # rather than seeding the portable registry by a test-only route.
            today = datetime.now(timezone.utc).date().isoformat()
            rights_scope = {"kind": "rights_document", "target_origin": "https://en.wikidebates.org",
                            "target_policy_sha256": policy}
            options = {"target_origin": rights_scope["target_origin"],
                       "target_policy_sha256": policy, "include_retention": False}
            summary = write_receipt_plan(reg, receipts, state / "outgoing", options)
            plan_path = Path(summary["plan_path"])
            plan = json.loads(plan_path.read_text())
            plan_request = plan["request"]
            assert fingerprint(plan) == summary["plan_sha256"]
            assert plan_path.stat().st_mode & 0o077 == 0
            assert summary["missing_by_kind"] == {"edition": 1, "rights_document": 1, "passage": 2}
            assert write_receipt_plan(reg, receipts, state / "outgoing", options) == summary
            pages = dict(zip(receipts, ("12", "28")))
            reviews = []
            for task_sha, task in plan["tasks"].items():
                scope = task["scope"]
                if scope["kind"] == "edition":
                    decision = {"metadata": metadata, "applies_to_all_passages": True,
                                "missing_metadata_reviewed": True, "translation_credit_reviewed": True}
                elif scope["kind"] == "rights_document":
                    decision = {"status": "reuse_reviewed", "basis": "compatible_license",
                                "conditions": "Synthetic conditions only.",
                                "all_passages_covered": True, "all_conditions_representable": True}
                else:
                    assert scope["kind"] == "passage"
                    decision = {"status": "confirmed", "page": pages[scope["receipt_sha256"]],
                                "location": None, "same_work_and_authorship_confirmed": True,
                                "full_meaning_and_boundaries_confirmed": True,
                                "passage_metadata_reviewed": True}
                reviews.append({"task_sha256": task_sha, "review": common["review"], "decision": decision})
            reply = {"schema": REPLY, "plan_sha256": fingerprint(plan), "reviews": reviews}
            recorded = record_planned_reply(reg, plan, fingerprint(plan), reply, fingerprint(reply),
                                            as_of=today)
            assert recorded["inserted"] == 4 and recorded["remaining_missing_by_kind"] == {}
            assert summarize(plan_reviews(reg, plan_request, as_of=today))["missing_by_kind"] == {}
        (state / "works.sqlite3").chmod(0o600)
        key_file = private / "key"
        key_file.write_text("a"*64)
        key_file.chmod(0o600)
        raw_legacy, sha_legacy = relay.export(ROOT, legacy_root, state)
        raw_current, sha_current = relay.export(ROOT, resolver, state)
        assert (raw_legacy, sha_legacy) == (raw_current, sha_current)
        legacy = snapshot.publish(ROOT, legacy_root, state, key_file, web)
        assert legacy["entries"] == 2 and "attestations" not in legacy
        enriched = snapshot.publish(ROOT, resolver, state, key_file, web, include_attestations=True)
        assert enriched["entries"] == 2 and enriched["attestations"] == 4
        cipher = (web / snapshot.FILENAME).read_bytes()
        raw, sha = snapshot.unseal(cipher, "a"*64)
        assert sha == enriched["bundle_sha256"]
        assert relay.bundle_counts(raw) == {"entries": 2, "attestations": 4}
        assert json.loads(raw)["schema"] == relay.BUNDLE_V2
        for text in (QUOTE, ENGLISH):
            assert text.encode() not in raw
        result = auto.import_received(ROOT, resolver, dest, raw, sha)
        assert result["inserted"] == 2 and result["attestations_inserted"] == 4
        again = auto.import_received(ROOT, resolver, dest, raw, sha)
        assert again["import_skipped"] is True
        assert again["attestations_already_present"] == 4
        with WorkLibrary(dest / "works.sqlite3") as lib:
            store = DocumentaryAttestations(CitationRegistry(lib.db))
            for receipt in receipts:
                evidence = store.lookup(receipt, identity,
                    target_origin="https://en.wikidebates.org", target_policy_sha256=policy,
                    use_sha256="2"*64, as_of="2026-02-01")
                assert evidence["edition"]["status"] == "attestation_found"
                assert evidence["rights_document"]["status"] == "attestation_found"
                assert evidence["rights_use"]["status"] == "missing"
                assert evidence["auto_publish"] is False
            items = [locked(text, cid=f"A{i:04d}-C001", title=f"Fixture {i}", revision=i+7)
                     for i, text in enumerate(raws, 1)]
            req = request(*items)
            owners = {item["id"]: item["id"].split("-")[0] for item in items}
            pages = {(item["wiki_title"], item["revision"]): text for item, text in zip(items, raws)}
            def never_retrieve(case):
                raise AssertionError("Prepared portable candidates must not search for a correspondence")
            audit = SimpleNamespace(document=lambda *_: doc, publication={})
            retrieval = SimpleNamespace(client=SimpleNamespace(events=[]), retrieve=never_retrieve)
            handoff = prepare_handoff(req, CitationRegistry(lib.db), retrieval,
                                      lambda title, rev: pages[title, rev], audit, search_missing=False)
            candidates = published.prepare(req, handoff, published.bridge.digest(handoff),
                                           req["source_lock_sha256"], items, owners)
            assert len(candidates) == 2 and not handoff["packets"]
        # The actual pinned subprocess returns compact evidence, which the kit
        # projects and the separately packaged validator checks independently.
        today = datetime.now(timezone.utc).date().isoformat()
        outcome = published.query_portable_reviews(ROOT, resolver, dest, candidates,
            target_policy_sha256=policy, as_of=today)
        assert not outcome["pending"] and len(outcome["evidence"]) == 2
        assert outcome["publication_authorized"] is False
        arguments = []
        for cand, page in zip(candidates, ("12", "28")):
            proof = outcome["evidence"][cand["item"]["id"]]
            params = independent.verify_portable_evidence(
                proof, req["source_lock_sha256"], cand["item"], cand["page_id"],
                target_policy_sha256=policy, as_of=today)["parameters"]
            actual = {p["name"]: p["value"] for p in params}
            assert actual["page"] == page and actual["quote"] == cand["plain_quote"]
            assert actual["work"] == "Synthetic work"
            lockable = published.contract.lockable_portable_evidence(proof)
            assert independent.verify_evidence(lockable, req["source_lock_sha256"],
                cand["item"], cand["page_id"]) == lockable["proposal"]
            arguments.append({"id": cand["page_id"], "citations": [{
                "id": cand["item"]["id"], "translation_origin": "published_translation",
                "published_quote_evidence": lockable}]})
        env = {"WIKIDEBIA_QUOTE_RESOLVER_ROOT": str(resolver),
               "WIKIDEBIA_QUOTE_RESOLVER_STATE": str(dest)}
        before = published.bridge.digest(arguments)
        checked = auto.check_portable_registry(ROOT, arguments, req["source_lock_sha256"], environ=env)
        assert checked["checked"] == 2 and not checked["publication_authorized"]
        assert published.bridge.digest(arguments) == before
        with WorkLibrary(dest / "works.sqlite3") as lib:
            store = DocumentaryAttestations(CitationRegistry(lib.db))
            store.record({**common, "scope": rights_scope,
                          "decision": {"status": "denied", "basis": None,
                                       "conditions": "Synthetic contrary decision.",
                                       "all_passages_covered": True,
                                       "all_conditions_representable": False}})
        conflict = published.query_portable_reviews(ROOT, resolver, dest, candidates,
            target_policy_sha256=policy, as_of=today)
        assert not conflict["evidence"]
        assert set(conflict["blocked_local"]) == set(owners)
        try:
            auto.check_portable_registry(ROOT, arguments, req["source_lock_sha256"], environ=env)
        except published.bridge.QuoteBridgeError as exc:
            assert "portable_registry_review_required" in str(exc)
        else:
            raise AssertionError("New contrary attestations must block final checks")
        assert published.bridge.digest(arguments) == before
        with WorkLibrary(dest / "works.sqlite3") as lib:
            with lib.db:
                lib.db.execute("DELETE FROM documentary_attestations_v1")
        pending = published.query_portable_reviews(ROOT, resolver, dest, candidates,
            target_policy_sha256=policy, as_of=today)
        assert not pending["evidence"] and len(pending["pending"]) == 2
        assert not pending["blocked_local"]
        restored = auto.import_received(ROOT, resolver, dest, raw, sha)
        assert not restored.get("import_skipped", False)
        assert restored["attestations_inserted"] == 4
        # V3 remains a separate, explicit opt-in on the same encrypted
        # static transport. V2 still carries no quote text.
        from retained_passages import RetainedPassages, BATCH
        from unittest.mock import patch
        from io import BytesIO
        dest_v3 = base / "dest-v3"
        dest_v3.mkdir(mode=0o700)
        def retention(receipt, *, transfer=False, denied=False):
            return {**common, "origin_receipt_sha256": receipt,
                    "scope": {"kind": "retention", "receipt_sha256": receipt},
                    "decision": {"status": "denied" if denied else "retention_reviewed",
                                 "basis": None if denied else "public_domain",
                                 "conditions": "Synthetic retention permission only.",
                                 "local_storage_allowed": not denied,
                                 "encrypted_transfer_allowed": transfer and not denied,
                                 "conditions_satisfied": not denied}}
        with WorkLibrary(state / "works.sqlite3") as lib:
            reg = CitationRegistry(lib.db)
            retained = RetainedPassages(reg)
            passages = []
            for index, (receipt, source) in enumerate(zip(receipts, raws)):
                permission = retained.reviews.record(retention(receipt, transfer=index == 0))
                fragments = reg.reconstruct(source, ref(source), doc)["fragments"]
                passages.append({"receipt_sha256": receipt, "retention_sha256": permission,
                                 "fragments": fragments})
            batch = {"schema": BATCH, "passages": passages}
            assert retained.record_many(batch, fingerprint(batch))["inserted"] == 2
        current = snapshot.publish(ROOT, resolver, state, key_file, web,
                                   include_retained_passages=True)
        assert current["entries"] == 2 and current["attestations"] == 6
        assert current["retained_passages"] == 1
        cipher = (web / snapshot.FILENAME).read_bytes()
        class Response(BytesIO):
            status = 200
            headers = {}
        class Opener:
            def open(self, req, timeout):
                return Response(cipher)
        raw3, sha3 = snapshot.fetch(snapshot.DEFAULT_URL, "a"*64, opener=Opener())
        bundle3 = json.loads(raw3)
        assert bundle3["schema"] == relay.BUNDLE_V3
        assert bundle3["retained_passages"] == passages[:1]
        for fragment in passages[0]["fragments"]:
            assert fragment["text"].encode() not in cipher
        try:
            auto.import_received(ROOT, resolver, dest_v3, raw3, sha3)
        except published.bridge.QuoteBridgeError:
            pass
        else:
            raise AssertionError("A direct import cannot silently accept retained text")
        result3 = auto.import_received(ROOT, resolver, dest_v3, raw3, sha3, allow_retained_passages=True)
        assert result3["retained_inserted"] == 1 and not result3["retained_skipped"]
        again3 = auto.import_received(ROOT, resolver, dest_v3, raw3, sha3, allow_retained_passages=True)
        assert again3["import_skipped"] and again3["retained_already_present"] == 1
        with WorkLibrary(dest_v3 / "works.sqlite3") as lib:
            reg = CitationRegistry(lib.db)
            retained = RetainedPassages(reg)
            assert retained.load(receipts[0]) == passages[0]["fragments"]
            assert retained.load(receipts[1]) is None
            with patch("citation_registry.selected_fragments",
                       side_effect=AssertionError("Unexpected fragment reconstruction")):
                assert reg.reconstruct(raws[0], ref(raws[0]), doc, retained=retained)["fragments"] == passages[0]["fragments"]
            with lib.db:
                lib.db.execute("DELETE FROM retained_passages_v1")
        restored3 = auto.import_received(ROOT, resolver, dest_v3, raw3, sha3, allow_retained_passages=True)
        assert not restored3.get("import_skipped", False) and restored3["retained_inserted"] == 1
        with WorkLibrary(state / "works.sqlite3") as lib:
            RetainedPassages(CitationRegistry(lib.db)).reviews.record(retention(receipts[0], denied=True))
        revised = snapshot.publish(ROOT, resolver, state, key_file, web,
                                   include_retained_passages=True)
        assert revised["retained_passages"] == 0
        raw4, sha4 = snapshot.unseal((web / snapshot.FILENAME).read_bytes(), "a"*64)
        auto.import_received(ROOT, resolver, dest_v3, raw4, sha4, allow_retained_passages=True)
        replay = auto.import_received(ROOT, resolver, dest_v3, raw3, sha3, allow_retained_passages=True)
        assert replay["retained_skipped"] == 1 and not replay.get("import_skipped", False)
        with WorkLibrary(dest_v3 / "works.sqlite3") as lib:
            assert RetainedPassages(CitationRegistry(lib.db)).load(receipts[0]) is None
        # V4 uses the exact same encrypted file and key, with metadata-only
        # correspondence rows alongside the existing receipts/attestations.
        from prepared_correspondences import INDEX, PreparedCorrespondences, lookup_known
        from citation_registry import source_identity
        from external_documents import WIKISOURCE, EDITORIAL
        assert independent.EXACT_EXTERNAL_TARGETS == published.contract.EXACT_EXTERNAL_TARGETS == frozenset(WIKISOURCE) | frozenset(EDITORIAL)
        identity = source_identity(raws[0], ref(raws[0]))
        known = {"case_id": "synthetic-known", "source_key": identity["source_key"],
                 "citation_ref": ref(raws[0]), "wiki_title": "Synthetic fixture",
                 "cohort": "synthetic", "route": "candidate_semantic_or_boundary_review",
                 "disposition": "located_pending", "target_url": doc.url,
                 "evidence": {"path": "synthetic-only"}, "receipt_sha256": None,
                 "staging_report": None, "rights": "unreviewed", "auto_publish": False}
        index = {"schema": INDEX, "inventory_sha256": "a"*64, "entries": [known]}
        with WorkLibrary(state / "works.sqlite3") as lib:
            reg = CitationRegistry(lib.db)
            assert PreparedCorrespondences(reg).record_index(index, fingerprint(index))["correspondences_inserted"] == 1
        summary4 = snapshot.publish(ROOT, resolver, state, key_file, web, include_correspondences=True)
        assert summary4["correspondences"] == 1
        cipher4 = (web / snapshot.FILENAME).read_bytes()
        assert b"synthetic-known" not in cipher4
        raw5, sha5 = snapshot.unseal(cipher4, "a"*64)
        assert json.loads(raw5)["schema"] == relay.BUNDLE_V4
        dest_v4 = base / "dest-v4"
        dest_v4.mkdir(mode=0o700)
        result4 = auto.import_received(ROOT, resolver, dest_v4, raw5, sha5, allow_retained_passages=True)
        assert result4["correspondences_inserted"] == 1
        repeat4 = auto.import_received(ROOT, resolver, dest_v4, raw5, sha5, allow_retained_passages=True)
        assert repeat4["import_skipped"] and repeat4["correspondences_already_present"] == 1
        with WorkLibrary(dest_v4 / "works.sqlite3") as lib:
            reg = CitationRegistry(lib.db)
            assert lookup_known(reg, known, None)["reason"] == "prepared_correspondence_pending"
            with lib.db:
                lib.db.execute("DELETE FROM prepared_correspondences_v1")
        repaired = auto.import_received(ROOT, resolver, dest_v4, raw5, sha5, allow_retained_passages=True)
        assert repaired["correspondences_inserted"] == 1 and not repaired.get("import_skipped", False)
    print("V2/V3/V4 encrypted transport and portable projection: pinned export/query, exact fragment transfer, atomic import, cache recovery, revocation and independent verification passed; synthetic only")


def exercise_shared_chapters(resolver, producer):
    """The new recording tool writes data readable by the unchanged client pin."""
    assert subprocess.check_output(
        ["git", "-C", str(producer), "rev-parse", "HEAD"], text=True).strip() == "9ed5f53ddf1fae77533213035068bc28e2925231"
    import wikidebia_quote_auto as auto
    import wikidebia_quote_receipt_snapshot as snapshot
    import wikidebia_published_quote_review as published
    from wikidebia_validator import published_quote_contract as independent
    from test_translation_handoff import locked, request
    from translation_handoff import prepare_handoff
    from alignment_store import encode
    from citation_registry import CitationRegistry, fingerprint
    from documentary_attestations import COMMON_EDITION_FIELDS
    from documentary_preparation import REPLY, plan_reviews, request_for, summarize
    from test_citation_registry import RAW, QUOTE, candidate, document, ref, review
    from work_library import WorkLibrary

    policy = published.contract.documentary_policy_sha256()
    origin = published.contract.DOCUMENTARY_ORIGIN
    today = datetime.now(timezone.utc).date().isoformat()
    with TemporaryDirectory(prefix="shared-chapter-transport-") as tmp:
        base = Path(tmp)
        state, dest, web, private = [base / name for name in ("state", "dest", "web", "private")]
        for path in (state, dest, web, private):
            path.mkdir(mode=0o700)
        docs = [document(url="https://www.marxists.org/archive/test/chapter-" + str(i) + ".htm")
                for i in range(2)]
        raws = [RAW.replace(QUOTE, "Passage français synthétique " + str(i)) for i in range(2)]
        with WorkLibrary(state / "works.sqlite3") as lib:
            reg = CitationRegistry(lib.db)
            receipts = []
            for raw, doc in zip(raws, docs):
                rf, cand = ref(raw), candidate(doc)
                receipts.append(reg.record(raw, rf, doc, cand,
                    review(raw, rf, doc, cand, "boundary_adjustment", [[0, 20]]))["entry_sha256"])
            plan = plan_reviews(reg, request_for(receipts, target_origin=origin,
                target_policy_sha256=policy), as_of=today)
        (state / "works.sqlite3").chmod(0o600)
        common = {"reviewer": "Synthetic editor", "reviewed_on": "2026-01-01",
                  "valid_until": None, "evidence_urls": ["https://example.org/edition"],
                  "note": "Synthetic shared edition review of both explicit chapter documents."}
        metadata = dict.fromkeys(COMMON_EDITION_FIELDS - {"link"})
        metadata.update(authors="Synthetic author", work="Synthetic work", publisher="Synthetic publisher")
        reviews = []
        for kind, decision in (
            ("edition", {"metadata": metadata, "applies_to_all_passages": True,
                         "missing_metadata_reviewed": True, "translation_credit_reviewed": True}),
            ("rights_document", {"status": "reuse_reviewed", "basis": "public_domain",
                                 "conditions": "Synthetic conditions for both chapters.",
                                 "all_passages_covered": True, "all_conditions_representable": True}),
        ):
            reviews.append({"task_sha256s": [key for key, task in plan["tasks"].items()
                                              if task["scope"]["kind"] == kind],
                            "reviewed_target_urls": [doc.url for doc in docs],
                            "review": common, "decision": decision})
        page_by_receipt = dict(zip(receipts, ("12", "28")))
        for key, task in plan["tasks"].items():
            scope = task["scope"]
            if scope["kind"] == "passage":
                reviews.append({"task_sha256": key,
                                "review": {**common, "evidence_urls": [
                                    plan["documents"][task["document_sha256"]]["url"]]},
                                "decision": {"status": "confirmed",
                                             "page": page_by_receipt[scope["receipt_sha256"]],
                                             "location": None, "same_work_and_authorship_confirmed": True,
                                             "full_meaning_and_boundaries_confirmed": True,
                                             "passage_metadata_reviewed": True}})
        reply = {"schema": REPLY, "plan_sha256": fingerprint(plan), "reviews": reviews}
        plan_path, reply_path = private / "plan.json", private / "reply.json"
        for path, value in ((plan_path, plan), (reply_path, reply)):
            path.write_text(encode(value) + "\n", encoding="utf-8")
            path.chmod(0o600)
        # Only recording needs the new producer. The snapshot, transfer,
        # lookup and validator all continue to use the previously tested pin.
        args = ["--state", str(state), "record-attestations",
                "--plan", str(plan_path), "--plan-sha256", fingerprint(plan),
                "--reply", str(reply_path), "--sha256", fingerprint(reply)]
        result = auto.runner._invoke(producer / "registry_transfer.py", private, args, 60)
        assert result["inserted"] == 6 and result["remaining_missing_by_kind"] == {}
        key_file = private / "key"
        key_file.write_text("a"*64)
        key_file.chmod(0o600)
        exported = snapshot.publish(ROOT, resolver, state, key_file, web, include_attestations=True)
        assert exported["entries"] == 2 and exported["attestations"] == 6
        raw, sha = snapshot.unseal((web / snapshot.FILENAME).read_bytes(), "a"*64)
        imported = auto.import_received(ROOT, resolver, dest, raw, sha)
        assert imported["inserted"] == 2 and imported["attestations_inserted"] == 6
        items = [locked(text, cid=f"A{i:04d}-C001", title=f"Fixture {i}", revision=i+7)
                 for i, text in enumerate(raws, 1)]
        req = request(*items)
        owners = {item["id"]: item["id"].split("-")[0] for item in items}
        pages = {(item["wiki_title"], item["revision"]): text for item, text in zip(items, raws)}
        # Synthetic audit maps the original French occurrence to the exact
        # reviewed English chapter rather than performing a live request.
        # Each chapter uses a separate request to avoid ambiguity in the
        # synthetic audit fixture.
        candidates = []
        with WorkLibrary(dest / "works.sqlite3") as lib:
            reg = CitationRegistry(lib.db)
            def never_retrieve(case):
                raise AssertionError("Prepared chapter review must not search")
            for item, doc in zip(items, docs):
                single = request(item)
                assert single["source_lock_sha256"] == req["source_lock_sha256"]
                audit = SimpleNamespace(document=lambda *args, current=doc: current, publication={})
                retrieval = SimpleNamespace(client=SimpleNamespace(events=[]), retrieve=never_retrieve)
                handoff = prepare_handoff(single, reg, retrieval,
                    lambda title, rev: pages[title, rev], audit, search_missing=False)
                candidates.extend(published.prepare(single, handoff, published.bridge.digest(handoff),
                    single["source_lock_sha256"], [item], {item["id"]: owners[item["id"]]}))
            assert len(candidates) == 2
            # A different passage in the same chapter retains document scopes.
            next_raw = RAW.replace(QUOTE, "Nouveau passage synthétique.")
            rf, cand = ref(next_raw), candidate(docs[0])
            next_receipt = reg.record(next_raw, rf, docs[0], cand,
                review(next_raw, rf, docs[0], cand, "boundary_adjustment", [[21, 43]]))["entry_sha256"]
            later = plan_reviews(reg, request_for([next_receipt], target_origin=origin,
                target_policy_sha256=policy), as_of=today)
            assert summarize(later)["missing_by_kind"] == {"passage": 1}
        outcome = published.query_portable_reviews(ROOT, resolver, dest, candidates,
            target_policy_sha256=policy, as_of=today)
        assert not outcome["pending"] and len(outcome["evidence"]) == 2
        assert outcome["publication_authorized"] is False
        for cand, doc, page in zip(candidates, docs, ("12", "28")):
            value = outcome["evidence"][cand["item"]["id"]]
            proof = independent.verify_portable_evidence(value, req["source_lock_sha256"],
                cand["item"], cand["page_id"], target_policy_sha256=policy, as_of=today)
            params = {p["name"]: p["value"] for p in proof["parameters"]}
            assert params["link"] == doc.url and params["page"] == page
            assert params["quote"] == cand["plain_quote"] and params["work"] == "Synthetic work"
    print("Shared chapter reviews: new recorder, unchanged client pin and independent validator compatible; synthetic only")


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--resolver-root", type=Path, required=True)
    p.add_argument("--expected-sha", required=True)
    p.add_argument("--legacy-root", type=Path, required=True)
    p.add_argument("--grouped-producer-root", type=Path)
    args = p.parse_args()
    exercise(args.resolver_root.resolve(), args.expected_sha, args.legacy_root.resolve())
    if args.grouped_producer_root:
        exercise_shared_chapters(args.resolver_root.resolve(), args.grouped_producer_root.resolve())
