"""Independently verify and archive an exact detached render packet.

Local only: no fresh public check, no authorization, no corpus installation.
The eventual publisher must repeat current public identity and quote checks.
"""
from __future__ import annotations

from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

from wikidebia_corpus_build import assert_no_symlinks, exclusive_lock, write_json
from wikidebia_direct_translation_review import (
    SOURCES_PATH, _convergence_path, _final_path, _hex, _lock_id,
    _verify_convergence, _verify_finalized, build_render,
)
from wikidebia_direct_translation_source import DRAFT_PATH, LOCK_PATH
from wikidebia_editorial_workspace import fsync_directory
from wikidebia_detached_support import _load
from wikidebia_quote_index_stage import stored_index
from wikidebia_direct_page_evidence import DirectPageError as RelevanceError, _digest

SCHEMA = "wikidebia-detached-translation-render-packet-1.0"


def _require(condition, message):
    if not condition:
        raise RelevanceError(message)


def verify_packet(root, directory, expected):
    assert_no_symlinks(directory)
    validator = root / "validator/src"
    _require((validator / "wikidebia_validator/detached_translation_render.py").is_file(),
             "Independent detached render validator is missing")
    python = root / ".venv/bin/python"
    if not python.is_file():
        python = Path(sys.executable)
    runner = ("import sys,runpy; sys.path.insert(0,sys.argv.pop(1)); "
              "runpy.run_module('wikidebia_validator.detached_translation_render',run_name='__main__')")
    proc = subprocess.run([str(python),"-I","-B","-c",runner,str(validator),str(directory)],
                          capture_output=True,text=True,check=False)
    _require(proc.returncode == 0, "Independent detached render validation failed: " + proc.stderr[-3500:])
    result = json.loads(proc.stdout)
    _require(result == expected, "Unexpected independent detached render validation result")
    return result


def build_packet(root, request_sha, preview_sha):
    root = root.resolve()
    _require(_hex(preview_sha), "Invalid detached render preview identity")
    with exclusive_lock(root, _lock_id(request_sha), "detached_render_packet"):
        from wikidebia_direct_translation_source import verify_workspace
        workspace, _, _ = verify_workspace(root, request_sha)
        preview_rel = "renders/" + preview_sha + ".json"
        preview = _load(workspace, preview_rel, "preview_sha256")
        ident = preview["finalization_id"]
        workspace,saved,lock,review,_ = _verify_finalized(root,request_sha,ident)
        convergence_rel = _convergence_path(workspace,ident).relative_to(workspace).as_posix()
        convergence = _load(workspace,convergence_rel)
        _verify_convergence(convergence,review,request_sha,require_converged=True)
        _require(preview == build_render(workspace,request_sha,lock,review,convergence)
                 and preview["preview_sha256"] == preview_sha,
                 "Detached render differs from canonical finalized review")
        paths = {
            "request.json": workspace / "request.json",
            "source-lock.json": workspace / LOCK_PATH,
            "draft.json": workspace / DRAFT_PATH,
            "working-sources.json": workspace / SOURCES_PATH,
            "review.json": _final_path(workspace,ident),
            "convergence.json": workspace / convergence_rel,
            "preview.json": workspace / preview_rel,
        }
        audit = review.get("quote_duplicate_audit")
        if audit is not None:
            index_sha = audit["index_sha256"]
            stored_index(workspace,index_sha)
            paths["quote-index.json"] = (workspace / "audits/quote-resolver/published-quotes/public-index" /
                                         (index_sha + ".json"))
        payload = {name:path.read_bytes() for name,path in paths.items()}
        manifest = {"schema":SCHEMA,"request_sha256":saved["request_sha256"],"preview_sha256":preview_sha,
                    "files":[{"path":name,"sha256":sha256(raw).hexdigest()} for name,raw in sorted(payload.items())],
                    "publication_authorized":False,"installable_corpus":False}
        manifest["packet_sha256"] = _digest(manifest)
        result = {"status":"verified_detached_translation_render","packet_sha256":manifest["packet_sha256"],
                  "preview_sha256":preview_sha,"english_pages":len(preview["pages"]),"french_pages":len(preview["pages"]),
                  "publication_authorized":False,"installable_corpus":False}
        parent = workspace / "render-packets"
        parent.mkdir(exist_ok=True)
        directory = parent / manifest["packet_sha256"]
        if directory.exists():
            verify_packet(root,directory,result)
        else:
            staging = Path(tempfile.mkdtemp(prefix=".packet-",dir=parent))
            try:
                for name,raw in payload.items():
                    path = staging / name
                    path.write_bytes(raw)
                    path.chmod(0o600)
                write_json(staging / "packet.json",manifest)
                (staging / "packet.json").chmod(0o600)
                verify_packet(root,staging,result)
                # Refuse a concurrent editorial edit during materialization.
                _require(all(path.read_bytes() == payload[name] for name,path in paths.items()),
                         "Detached render packet source changed during validation")
                os.replace(staging,directory)
                fsync_directory(parent)
            finally:
                if staging.exists():
                    shutil.rmtree(staging)
        return {**result,"packet_path":str(directory),"fresh_public_verification":False,
                "remote_writes":0}
