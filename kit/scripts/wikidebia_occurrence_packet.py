"""Materialize a reviewed insertion as an immutable, independently checked packet.

Only one English page is proposed. The French locks are archived as provenance,
not rendered pages. This packet deliberately is not an installable corpus or
a final publication authorization.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

from wikidebia_corpus_build import (
    assert_control_directory, assert_no_symlinks, exclusive_lock, validate_debate_id, write_json,
)
from wikidebia_editorial_workspace import fsync_directory, validate_work_id
from wikidebia_occurrence_adoption import ARCHIVE, _safe_file, receipt_binding
from wikidebia_occurrence_insertion import preview_review
from wikidebia_translation_relevance import RelevanceError, _digest, _read
from wikidebia_translation_scope import _validated_inputs

SCHEMA = "wikidebia-occurrence-insertion-packet-1.0"
PACKET_NAME = "insertion-packet.json"


def _verify_packet(project_root, packet_root, expected):
    validator = project_root / "validator/src"
    if not (validator / "wikidebia_validator/occurrence_packet.py").is_file():
        raise RelevanceError("Independent occurrence packet validator missing")
    python = project_root / ".venv/bin/python"
    if not python.is_file():
        python = Path(sys.executable)
    runner = ("import sys,runpy; sys.path.insert(0,sys.argv.pop(1)); "
              "runpy.run_module('wikidebia_validator.occurrence_packet',run_name='__main__')")
    result = subprocess.run([str(python), "-I", "-B", "-c", runner, str(validator), str(packet_root)],
                            capture_output=True, text=True, check=False)
    if result.returncode:
        raise RelevanceError("Independent insertion packet validation failed: " + result.stderr[-2500:])
    verified = json.loads(result.stdout)
    if verified != {"status": "verified_occurrence_packet", "packet_sha256": expected,
                    "pages": 1, "publication_authorized": False, "installable_corpus": False}:
        raise RelevanceError("Unexpected independent occurrence packet validation result")


def _materialize(target, receipt, inputs, normalization):
    binding = receipt_binding(receipt)
    plan = receipt["preview"]
    context = plan["review"]["context"]
    registry, metadata, content = inputs
    evidence = {"registry": registry, "metadata": metadata, "content": content,
                "normalization": normalization}
    proof_path = ARCHIVE / (binding["preview_sha256"] + ".json")
    write_json(target / proof_path, receipt)
    write_json(target / "source.json", evidence)
    (target / "before.wiki").write_bytes(plan["before_text"].encode("utf-8"))
    (target / "after.wiki").write_bytes(plan["after_text"].encode("utf-8"))
    files = ("before.wiki", "after.wiki", "source.json", proof_path.as_posix())
    result = {
        "schema": SCHEMA, "debate_id": context["debate_id"], "work_id": context["work_id"],
        "occurrence_insertion": binding,
        "page": {
            "language": "en",
            "page_id": context["debate_id"] if context["parent_page_type"] == "debate" else context["parent_page_id"],
            "page_type": context["parent_page_type"], "title": context["parent_en"]["title"],
            "operation": "update", "observed_revision_id": plan["parent_observation"]["revision_id"],
            "observed_sha256": plan["parent_observation"]["content_sha256"],
            "proposed_sha256": plan["proposed_sha256"], "owner_approval_required": True,
        },
        "files": {rel: hashlib.sha256((target / rel).read_bytes()).hexdigest() for rel in sorted(files)},
        "publication_authorized": False, "installable_corpus": False, "remote_writes": 0,
    }
    result["packet_sha256"] = _digest(result)
    write_json(target / PACKET_NAME, result)
    return result


def build_packet(project_root: Path, debate_id: str, work_id: str, preview_sha256: str, *, client=None):
    root = project_root.expanduser().resolve()
    debate_id, work_id = validate_debate_id(debate_id), validate_work_id(work_id)
    if not isinstance(preview_sha256, str) or len(preview_sha256) != 64 or any(c not in "0123456789abcdef" for c in preview_sha256):
        raise RelevanceError("Invalid sealed insertion preview fingerprint")
    with exclusive_lock(root, debate_id, "materialize_occurrence_insertion_packet"):
        workspace, meta, inputs, normalization = _validated_inputs(root, debate_id, work_id)
        from wikidebia_scope_revision import PENDING_MARKER
        if PENDING_MARKER in meta:
            raise RelevanceError("Interrupted translation scope revision")
        receipt = _read(_safe_file(workspace, ARCHIVE / (preview_sha256 + ".json")))
        binding = receipt_binding(receipt)
        plan = receipt["preview"]
        context = plan["review"]["context"]
        if (binding["preview_sha256"] != preview_sha256 or context["debate_id"] != debate_id
                or context["work_id"] != work_id):
            raise RelevanceError("Insertion receipt belongs to another preview or Work")
        if client is None:
            from wikidebia_public_visibility import AnonymousMediaWiki
            client = AnonymousMediaWiki()
            client.headers["Cache-Control"] = "no-cache"
        if preview_review(inputs, normalization, plan["review"], client) != plan:
            raise RelevanceError("Insertion graph or public revisions changed after review")
        parent = assert_control_directory(workspace / "occurrence-insertion-packets", root, create=True)
        target = parent / preview_sha256
        if target.is_symlink():
            raise RelevanceError("Unsafe insertion packet directory")
        temp = Path(tempfile.mkdtemp(prefix=".packet-", dir=parent))
        try:
            packet = _materialize(temp, receipt, inputs, normalization)
            _verify_packet(root, temp, packet["packet_sha256"])
            if target.exists():
                assert_no_symlinks(target)
                if _read(target / PACKET_NAME) != packet:
                    raise RelevanceError("Existing insertion packet differs; do not overwrite")
                _verify_packet(root, target, packet["packet_sha256"])
            else:
                os.replace(temp, target)
                fsync_directory(parent)
        finally:
            shutil.rmtree(temp, ignore_errors=True)
        return {"status": "occurrence_packet_ready", "path": target.relative_to(root).as_posix(),
                "packet_sha256": packet["packet_sha256"], "pages": 1, "independent_validation": "passed",
                "adoption_candidate": {**packet["page"], "occurrence_insertion": binding},
                "publication_authorized": False, "installable_corpus": False, "remote_writes": 0}
