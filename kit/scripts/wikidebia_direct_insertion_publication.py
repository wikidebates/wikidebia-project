"""Publish one reviewed detached insertion into an existing English parent."""
from __future__ import annotations

from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys

from wikidebia_corpus_build import assert_no_symlinks, exclusive_lock
from wikidebia_detached_publication import DetachedEditPublisher, observe_prewrite, run_prepared
from wikidebia_direct_insertion import verify_archived_preview, verify_dependencies, verify_preview
from wikidebia_final_publication import _authorization, _common_remote
from wikidebia_occurrence_publication import _check_config, _control, _load, _once, _public_client, _seal
from wikidebia_publish import PublicationError
from wikidebia_translation_relevance import _read
from wikidebia_update import build_adapter

PROFILE = "direct_en_occurrence_1"
OPERATION = "workflow_direct_en_occurrence"
BASELINE = "wikidebia-direct-insertion-baseline-1.0"
PREFLIGHT = "wikidebia-direct-insertion-preflight-1.0"
RECEIPT = "wikidebia-direct-insertion-publication-1.0"
PACKET = "preview.json"
PAGE = "p0001"


def _require(condition, message):
    if not condition:
        raise PublicationError(message)


def _id(preview):
    return "direct-insertion-" + preview["preview_sha256"]


def _summary(preview):
    relation = preview["review"]["context"]["relation"]["relation"]
    kind = {"pro": "pro argument", "con": "con argument",
            "justification": "justification", "objection": "objection"}[relation]
    return "Addition of " + kind + ": " + preview["review"]["translated_label"]


def _baseline(preview):
    return _seal({"schema": BASELINE, "preview_sha256": preview["preview_sha256"],
                  "request_sha256": preview["request_sha256"], "scope": "single_existing_english_parent",
                  "complete_corpus": False, "publication_authorized": False}, "baseline_sha256")


def _config(root, directory, preview):
    config = _common_remote(root, _id(preview), directory / "packet", directory, ["en"])
    config.update({
        "publication_profile": PROFILE, "manifest_file": PACKET,
        "direct_insertion_preview_sha256": preview["preview_sha256"],
        "logs_dir": str(directory / "logs"),
        "change_tags": ["chatgpt"], "translation_change_tag": "translated-fr",
        "operation": {"id": OPERATION, "kind": "full_page", "languages": ["en"],
                      "page_types": [preview["pages"][0]["page_type"]],
                      "source_path_field": "file_path", "create_missing": False, "update_existing": True,
                      "edit_summaries": {"en": _summary(preview)}},
        "validator": {"fingerprint_path": str(root / "validator"), "scopes": ["direct_occurrence_delta"]},
    })
    return config


def _independent_delta(root, preview):
    """Reuse the independent validator's existing exact insertion invariant.

    The validator receives only one before/after pair, not a fictional corpus.
    """
    validator = root / "validator/src"
    _require((validator / "wikidebia_validator/occurrence_packet.py").is_file(),
             "Independent occurrence delta validator missing")
    python = root / ".venv/bin/python"
    if not python.is_file():
        python = Path(sys.executable)
    row = preview["pages"][0]
    evidence = {"before": row["before_text"], "after": row["after_text"],
                "page_type": row["page_type"], "relation": preview["review"]["context"]["relation"]["relation"],
                "title": row["child_title_en"], "label": preview["review"]["translated_label"]}
    runner = ("import sys,json; sys.path.insert(0,sys.argv[1]); "
              "from wikidebia_validator.occurrence_packet import verify_delta; "
              "verify_delta(**json.load(sys.stdin))")
    result = subprocess.run([str(python), "-I", "-B", "-c", runner, str(validator)],
                            input=json.dumps(evidence, ensure_ascii=False), text=True,
                            capture_output=True, check=False, timeout=30)
    _require(result.returncode == 0, "Independent occurrence delta validation failed: " + result.stderr[-2500:])


def _materialize(root, directory, saved, preview):
    packet = _control(root, (".state", "direct-insertion-publication", preview["preview_sha256"], "packet"),
                      create=True)
    _require(packet.parent == directory, "Unexpected insertion packet location")
    _once(packet / "request.json", saved)
    _once(packet / PACKET, preview)
    path = packet / (PAGE + ".wiki")
    raw = preview["pages"][0]["after_text"].encode("utf-8")
    _require(not path.is_symlink(), "Unsafe insertion page file")
    if path.exists():
        _require(path.is_file() and path.read_bytes() == raw, "Archived insertion page differs")
    else:
        path.write_bytes(raw)


class DirectInsertionPublisher(DetachedEditPublisher):
    language = "en"
    implementation_fingerprints = (
        "wikidebia_direct_insertion_publication.py", "wikidebia_direct_insertion.py",
        "wikidebia_detached_publication.py", "wikidebia_occurrence_insertion.py",
        "wikidebia_translation_request.py", "wikidebia_direct_links.py",
    )

    def __init__(self, root, directory, preview, config, adapter, *, client):
        self.transaction = directory
        self.preview = preview
        self.public_reader = client
        self.packet_root = directory / "packet"
        self.rows = {PAGE: preview["pages"][0]}
        super().__init__(config, adapter, directory / "publication-config.json")
        _require(self.project_root == root and self.root == self.packet_root,
                 "Insertion publisher outside its canonical transaction")

    def _transaction_id(self):
        return _id(self.preview)

    def _edit_row(self, pid):
        row = self.rows[pid]
        return {**row, "title": row["title_en"], "revision_id": row["english_revision_id"],
                "after_raw_sha256": row["english_after_raw_sha256"],
                "operation": "update" if row["operation"] == "add_relation" else "skip"}

    def _prepared(self):
        return _prepared(self)

    def _validate_configuration(self):
        _check_config(self.config, _config(self.project_root, self.transaction, self.preview))
        _require(self.config_path == self.transaction / "publication-config.json"
                 and _load(self.transaction, self.config_path.name) == self.config,
                 "Direct insertion configuration changed")

    def _validate_local(self):
        assert_no_symlinks(self.packet_root)
        saved = _load(self.packet_root, "request.json", "request_sha256")
        preview = _load(self.packet_root, PACKET, "preview_sha256")
        _require(preview == self.preview, "Archived direct insertion preview changed")
        verify_archived_preview(saved, preview)
        _require({p.name for p in self.packet_root.iterdir()} == {"request.json", PACKET, PAGE + ".wiki"},
                 "Unexpected files in direct insertion packet")
        row = self.rows[PAGE]
        raw = (self.packet_root / (PAGE + ".wiki")).read_bytes()
        _require(raw == row["after_text"].encode("utf-8")
                 and sha256(raw).hexdigest() == row["english_after_raw_sha256"],
                 "Exact English insertion bytes changed")
        _independent_delta(self.project_root, preview)
        return {"status": "verified_direct_insertion_delta", "preview_sha256": preview["preview_sha256"],
                "pages": 1, "publication_authorized": False, "complete_corpus": False}

    def _summary_for_page(self, language, page_id, page_type):
        _require(language == "en" and page_id == PAGE, "Unexpected insertion summary scope")
        return _summary(self.preview)

    def _package_fingerprints(self):
        result = super()._package_fingerprints()
        result["direct_insertion_preview_sha256"] = self.preview["preview_sha256"]
        result["direct_insertion_request_sha256"] = self.preview["request_sha256"]
        for name in self.implementation_fingerprints:
            result[name] = sha256(Path(__file__).with_name(name).read_bytes()).hexdigest()
        return result

    def _verify_dependencies(self, action, revision, text):
        saved = _load(self.packet_root, "request.json", "request_sha256")
        verify_dependencies(saved, self.preview, self.public_reader,
                            parent_revision=revision, parent_text=text)

    def _save_published_state(self, language, actions, plan):
        _require(language == "en" and len(actions) == 1 and actions == plan["actions"],
                 "Unexpected insertion receipt population")
        _, preflight, _ = self._prepared()
        action = actions[0]
        _, user = self._site("en")
        revision, text, completed = self._verify_remote_row(action, user)
        row = self.rows[PAGE]
        _require(completed and text == row["after_text"], "English insertion not attested")
        self._verify_dependencies(action, revision, text)
        result = _seal({"schema": RECEIPT, "status": "published",
                        "scope": "single_existing_english_parent", "complete_corpus": False,
                        "public_verified": True, "preview_sha256": self.preview["preview_sha256"],
                        "preflight_sha256": preflight["preflight_sha256"], "plan_sha256": plan["plan_sha256"],
                        "title_en": row["title_en"], "child_title_en": row["child_title_en"],
                        "revision_id": revision, "raw_sha256": sha256(text.encode("utf-8")).hexdigest(),
                        "english_relation_additions": 1, "french_writes": 0}, "receipt_sha256")
        # No synthetic corpus or global inventory is installed.
        _once(self.transaction / "final-receipt.json", result)


def _preflight(publisher, baseline, plan):
    row = publisher.preview["pages"][0]
    return _seal({"schema": PREFLIGHT, "status": "ready", "scope": "single_existing_english_parent",
                  "complete_corpus": False, "baseline_sha256": baseline["baseline_sha256"],
                  "preview_sha256": publisher.preview["preview_sha256"],
                  "plan_sha256": plan["plan_sha256"], "title_en": row["title_en"],
                  "child_title_en": row["child_title_en"], "english_revision_id": row["english_revision_id"],
                  "summary": _summary(publisher.preview), "counts": publisher.preview["counts"],
                  "owner_approval_required": True, "remote_write_authorized": False,
                  "remote_write_performed": False}, "preflight_sha256")


def _prepared(publisher):
    directory = publisher.transaction
    baseline = _load(directory, "baseline.json", "baseline_sha256")
    _require(baseline == _baseline(publisher.preview), "Direct insertion baseline differs")
    plan = _load(directory, "publication-plan.json", "plan_sha256")
    preflight = _load(directory, "preflight.json", "preflight_sha256")
    _require(preflight == _preflight(publisher, baseline, plan), "Direct insertion preflight differs")
    publisher._verify_package_fingerprints(plan)
    return baseline, preflight, plan


def _observe_prewrite(publisher, saved, plan):
    return observe_prewrite(publisher, saved, plan, verify_preview)


def run_publication(project_root, saved, preview, *, confirm_preflight_sha256=None, adapter=None, client=None):
    root = project_root.expanduser().resolve()
    verify_archived_preview(saved, preview)
    public = client if client is not None else _public_client()
    if preview["status"] == "already_present":
        _require(confirm_preflight_sha256 is None, "No authorization needed for existing relation")
        verify_preview(saved, preview, client=public)
        return {"status": "already_present", "public_verified": True,
                "english_relation_additions": 0, "french_writes": 0, "remote_writes": 0}
    with exclusive_lock(root, "direct-insertion-publication", OPERATION):
        directory = _control(root, (".state", "direct-insertion-publication", preview["preview_sha256"]), create=True)
        assert_no_symlinks(directory)
        if confirm_preflight_sha256 is not None:
            _require((directory / "preflight.json").is_file(),
                     "Prepare the exact insertion preflight before confirmation")
        _materialize(root, directory, saved, preview)
        expected = _config(root, directory, preview)
        path = directory / "publication-config.json"
        if path.exists():
            config = _load(directory, path.name)
            _check_config(config, expected)
        else:
            config = expected
            _once(path, config)
        publisher = DirectInsertionPublisher(root, directory, preview, config,
                                             adapter if adapter is not None else build_adapter(config, root), client=public)
        return run_prepared(publisher, saved, confirm_preflight_sha256, baseline=_baseline,
                            preflight=_preflight, observe=_observe_prewrite, authorize=_authorization)


def add_arguments(parser):
    parser.add_argument("--request", type=Path, required=True)
    parser.add_argument("--preview", type=Path, required=True)
    parser.add_argument("--confirm-preflight-sha256")


def run(project_root, args):
    try:
        result = run_publication(project_root, _read(args.request), _read(args.preview),
                                 confirm_preflight_sha256=args.confirm_preflight_sha256)
        print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))
        return 0
    except (OSError, ValueError, RuntimeError, KeyError, TypeError) as exc:
        print("Publication de l'insertion bloquée : " + str(exc), file=sys.stderr)
        return 2
