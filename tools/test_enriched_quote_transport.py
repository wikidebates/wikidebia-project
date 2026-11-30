"""Offline cross-repository v2 transport exercise; no real rights or data."""
from pathlib import Path
from tempfile import TemporaryDirectory
import argparse
import json
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]


def exercise(resolver, expected_sha):
    actual = subprocess.check_output(
        ["git", "-C", str(resolver), "rev-parse", "HEAD"], text=True).strip()
    assert actual == expected_sha
    sys.path[:0] = [str(ROOT / "kit/scripts"), str(ROOT / "validator/src"),
                    str(resolver), str(resolver / "tests")]
    import wikidebia_quote_auto as auto
    import wikidebia_quote_receipt_relay as relay
    import wikidebia_quote_receipt_snapshot as snapshot
    from alignment_store import document_identity
    from citation_registry import CitationRegistry
    from documentary_attestations import COMMON_EDITION_FIELDS, DocumentaryAttestations, SCHEMA
    from test_citation_registry import RAW, QUOTE, ENGLISH, candidate, document, ref, review
    from work_library import WorkLibrary

    # Only this test process may substitute the experimental producer.
    # The production pin and existing cross-repository test are unchanged.
    auto.runner.pinned.RESOLVER_COMMIT = expected_sha
    with TemporaryDirectory(prefix="enriched-quote-contract-") as tmp:
        base = Path(tmp)
        state, web, dest, private = [base / name for name in ("state", "web", "dest", "private")]
        for p in (state, web, dest, private):
            p.mkdir(mode=0o700)
        doc = document()
        identity = document_identity(doc)
        with WorkLibrary(state / "works.sqlite3") as lib:
            reg = CitationRegistry(lib.db)
            receipts = []
            for raw in (RAW, RAW.replace(QUOTE, "Une autre citation de test.")):
                rf, cand = ref(raw), candidate(doc)
                receipts.append(reg.record(raw, rf, doc, cand, review(raw, rf, doc, cand))["entry_sha256"])
            store = DocumentaryAttestations(reg)
            metadata = dict.fromkeys(COMMON_EDITION_FIELDS)
            metadata.update(authors="Synthetic author", work="Synthetic work", link=doc.url)
            common = {"schema": SCHEMA, "document": identity,
                      "origin_receipt_sha256": receipts[0], "auto_publish": False,
                      "review": {"reviewer": "test-editor", "reviewed_on": "2026-01-01",
                                 "valid_until": None, "evidence_urls": [doc.url],
                                 "note": "Synthetic fixture only."}}
            store.record({**common, "scope": {"kind": "edition"},
                          "decision": {"metadata": metadata, "applies_to_all_passages": True,
                                       "missing_metadata_reviewed": True,
                                       "translation_credit_reviewed": True}})
            rights_scope = {"kind": "rights_document", "target_origin": "https://en.wikidebates.org",
                            "target_policy_sha256": "1"*64}
            store.record({**common, "scope": rights_scope,
                          "decision": {"status": "reuse_reviewed", "basis": "compatible_license",
                                       "conditions": "Synthetic conditions only.",
                                       "all_passages_covered": True,
                                       "all_conditions_representable": True}})
        (state / "works.sqlite3").chmod(0o600)
        key_file = private / "key"
        key_file.write_text("a"*64)
        key_file.chmod(0o600)
        legacy = snapshot.publish(ROOT, resolver, state, key_file, web)
        assert legacy["entries"] == 2 and "attestations" not in legacy
        enriched = snapshot.publish(ROOT, resolver, state, key_file, web, include_attestations=True)
        assert enriched["entries"] == enriched["attestations"] == 2
        cipher = (web / snapshot.FILENAME).read_bytes()
        raw, sha = snapshot.unseal(cipher, "a"*64)
        assert sha == enriched["bundle_sha256"]
        assert relay.bundle_counts(raw) == {"entries": 2, "attestations": 2}
        assert json.loads(raw)["schema"] == relay.BUNDLE_V2
        for text in (QUOTE, ENGLISH):
            assert text.encode() not in raw
        result = auto.import_received(ROOT, resolver, dest, raw, sha)
        assert result["inserted"] == result["attestations_inserted"] == 2
        again = auto.import_received(ROOT, resolver, dest, raw, sha)
        assert again["import_skipped"] is True
        assert again["attestations_already_present"] == 2
        with WorkLibrary(dest / "works.sqlite3") as lib:
            store = DocumentaryAttestations(CitationRegistry(lib.db))
            for receipt in receipts:
                evidence = store.lookup(receipt, identity,
                    target_origin="https://en.wikidebates.org", target_policy_sha256="1"*64,
                    use_sha256="2"*64, as_of="2026-02-01")
                assert evidence["edition"]["status"] == "attestation_found"
                assert evidence["rights_document"]["status"] == "attestation_found"
                assert evidence["rights_use"]["status"] == "missing"
                assert evidence["auto_publish"] is False
            with lib.db:
                lib.db.execute("DELETE FROM documentary_attestations_v1")
        restored = auto.import_received(ROOT, resolver, dest, raw, sha)
        assert not restored.get("import_skipped", False)
        assert restored["attestations_inserted"] == 2
    print("Enriched transport: v1/v2 pinned export, encrypted snapshot, atomic import, cache and evidence recovery passed; synthetic only")


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--resolver-root", type=Path, required=True)
    p.add_argument("--expected-sha", required=True)
    args = p.parse_args()
    exercise(args.resolver_root.resolve(), args.expected_sha)
