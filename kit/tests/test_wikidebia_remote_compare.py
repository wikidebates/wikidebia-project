from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))


def load_module(name: str):
    path = SCRIPTS / f"{name}.py"
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


remote = load_module("wikidebia_remote_compare")
update = sys.modules.get("wikidebia_update") or load_module("wikidebia_update")


class FakeReadAdapter:
    def __init__(self, pages):
        self.pages = pages
        self.language = None
        self.write_calls = 0

    def open_language(self, language, expected_user):
        self.language = language

    def assert_identity(self, expected_user):
        assert expected_user

    def close_language(self):
        self.language = None

    def read_page(self, title):
        row = self.pages.get((self.language, title))
        if row is None:
            return False, None, ""
        return True, row[0], row[1]

    def backlinks(self, title):
        return []

    def write_page(self, **kwargs):
        self.write_calls += 1
        raise AssertionError("write_page ne doit jamais être appelé")

    def move_page(self, **kwargs):
        self.write_calls += 1
        raise AssertionError("move_page ne doit jamais être appelé")

    def delete_page(self, **kwargs):
        self.write_calls += 1
        raise AssertionError("delete_page ne doit jamais être appelé")


class BatchFakeReadAdapter(FakeReadAdapter):
    def __init__(self, pages):
        super().__init__(pages)
        self.batch_calls = []
        self.direct_reads = 0

    def read_pages(self, titles):
        self.batch_calls.append((self.language, list(titles)))
        return {
            title: ((False, None, "") if (self.language, title) not in self.pages else (
                True,
                self.pages[(self.language, title)][0],
                self.pages[(self.language, title)][1],
            ))
            for title in titles
        }

    def read_page(self, title):
        self.direct_reads += 1
        return super().read_page(title)


class RevisionBatchFakeAdapter(BatchFakeReadAdapter):
    def __init__(self, pages):
        super().__init__(pages)
        self.revision_calls = []

    def read_page_revisions(self, titles):
        self.revision_calls.append((self.language, list(titles)))
        return {
            title: ((False, None) if (self.language, title) not in self.pages else (
                True, self.pages[(self.language, title)][0],
            ))
            for title in titles
        }


class FailOnLanguageBatchAdapter(BatchFakeReadAdapter):
    def __init__(self, pages, language):
        super().__init__(pages)
        self.fail_language = language

    def read_pages(self, titles):
        if self.language == self.fail_language:
            self.batch_calls.append((self.language, list(titles)))
            raise RuntimeError("coupure réseau simulée")
        return super().read_pages(titles)


class FailSecondBatchAdapter:
    def __init__(self, fail=True):
        self.calls = []
        self.fail = fail

    def read_pages(self, titles):
        self.calls.append(list(titles))
        if self.fail and len(self.calls) == 2:
            raise RuntimeError("coupure au deuxième lot")
        return {title: (True, index + 1, f"texte {title}") for index, title in enumerate(titles)}


def fake_validate_plan(project_root, plan_path, json_path, text_path):
    plan = json.loads(plan_path.read_text(encoding="utf-8"))
    unsigned = dict(plan)
    claimed = unsigned.pop("plan_sha256")
    assert claimed == update.sha_object(unsigned)
    report = {"validator_version": "0.4.29", "result": "passed", "summary": {"errors": 0, "warnings": 0}}
    json_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    text_path.write_text("Plan valide.\n", encoding="utf-8")
    return report


def make_release(tmp_path: Path, *, authorize_summary_changes=True):
    project = tmp_path / "project"
    work_id = "EDIT-REMOTE-001"
    workspace = project / ".state/editorial-workspaces/debat_test" / work_id
    release_copy = workspace / "release-copy"
    files = {
        "imports/fr/debate/debate.wiki": "{{Débat|sujet=Débat test}}\n",
        "imports/fr/arguments/A0001.wiki": "{{Argument|résumé=Ancien argument}}\n",
        "output/fr/debate/debate.wiki": "{{Débat|sujet=Débat test|introduction=Version révisée}}\n",
        "output/fr/arguments/A0001.wiki": "{{Argument|résumé=Argument révisé}}\n",
        "output/en/debate/debate.wiki": "{{Debate|topic=Test debate}}\n",
        "output/en/arguments/A0001.wiki": "{{Argument|summary=Revised argument}}\n",
    }
    for rel, text in files.items():
        path = release_copy / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    provenance = {
        "schema": "wikidebia-import-provenance-1.0",
        "pages": [
            {"kind": "debate", "page_id": None, "canonical_title": "Débat test", "revision_id": 10, "import_path": "imports/fr/debate/debate.wiki"},
            {"kind": "argument", "page_id": "A0001", "canonical_title": "Ancien argument", "revision_id": 11, "import_path": "imports/fr/arguments/A0001.wiki"},
        ],
    }
    (release_copy / "data").mkdir(parents=True, exist_ok=True)
    (release_copy / "data/import_provenance.json").write_text(json.dumps(provenance, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    pages = [
        {"language": "fr", "page_id": "debat_test", "page_type": "debate", "canonical_title": "Débat test", "file_path": "output/fr/debate/debate.wiki"},
        {"language": "fr", "page_id": "A0001", "page_type": "argument", "canonical_title": "Argument amélioré", "file_path": "output/fr/arguments/A0001.wiki"},
        {"language": "en", "page_id": "debat_test", "page_type": "debate", "canonical_title": "Test debate", "file_path": "output/en/debate/debate.wiki"},
        {"language": "en", "page_id": "A0001", "page_type": "argument", "canonical_title": "Improved argument", "file_path": "output/en/arguments/A0001.wiki"},
    ]
    if authorize_summary_changes:
        pages[1]["summary_change_authorization"] = {
            "decision": "explicit_user_request", "action": "edit",
            "instruction": "Réécris le résumé de cet argument pour ce scénario de comparaison.",
        }
    manifest = {
        "debate_id": "debat_test", "global_status": "release_ready", "version": "test-release",
        "publication_gate": {"remote_write_authorized": False}, "pages": pages,
    }
    (release_copy / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    release_sha = remote.full_tree_sha256(release_copy)
    meta = {
        "schema": "wikidebia-editorial-workspace-1.0", "debate_id": "debat_test", "work_id": work_id,
        "normative_revision": "1.2.27", "status": "release_ready",
        "release_copy": {"path": "release-copy", "tree_sha256": release_sha, "status": "release_ready"},
    }
    meta["workspace_sha256"] = remote.workspace_receipt_hash(meta)
    (workspace / "workspace.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    receipt_dir = project / ".state/corpus-releases/debat_test" / work_id
    receipt_dir.mkdir(parents=True, exist_ok=True)
    receipt = {"schema": "wikidebia-local-release-receipt-1.0", "debate_id": "debat_test", "work_id": work_id, "release_copy_tree_sha256": release_sha}
    receipt["receipt_sha256"] = remote._canonical_sha(receipt, "receipt_sha256")
    (receipt_dir / "release-receipt.json").write_text(json.dumps(receipt, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    baseline = remote._import_baseline(release_copy, "debat_test")
    remote_pages = {("fr", row["canonical_title"]): (row["revision_id"], row["content"]) for row in baseline}
    return project, workspace, work_id, release_sha, remote_pages


def _stub_corpus_validation(monkeypatch):
    monkeypatch.setattr(update.RemoteUpdatePlanner, "_validate_new_corpus", lambda self: {
        "validator_version": "0.4.29", "result": "passed", "summary": {"errors": 0, "warnings": 0}
    })
    monkeypatch.setattr(remote.RemoteUpdatePlanner, "_validate_new_corpus", lambda self: {
        "validator_version": "0.4.29", "result": "passed", "summary": {"errors": 0, "warnings": 0}
    })


def test_remote_comparison_builds_signed_read_only_plan(tmp_path: Path, monkeypatch):
    _stub_corpus_validation(monkeypatch)
    project, workspace, work_id, release_sha, pages = make_release(tmp_path)
    adapter = FakeReadAdapter(pages)
    result = remote.compare_workspace(
        project, "debat_test", work_id, release_sha,
        comparison_id="REMOTE-20260803-001", adapter=adapter, validate_plan_fn=fake_validate_plan,
    )
    assert result["status"] == "plan_ready"
    assert result["remote_write_performed"] is False
    assert adapter.write_calls == 0
    run = project / ".state/remote-comparisons/debat_test" / work_id / "REMOTE-20260803-001"
    plan = json.loads((run / "update-plan.json").read_text(encoding="utf-8"))
    receipt = json.loads((run / "comparison-receipt.json").read_text(encoding="utf-8"))
    inventory = json.loads((run / "remote-inventory.json").read_text(encoding="utf-8"))
    assert "read_only_comparison_completed" in plan["preconditions"]
    assert "plan_not_executed" in plan["preconditions"]
    assert plan["counts"]["move"] == 1
    assert plan["counts"]["update"] == 1
    assert plan["counts"]["create"] == 2
    assert not plan["operations"]["manual_review"]
    assert not plan["operations"]["blocked"]
    assert receipt["plan_sha256"] == plan["plan_sha256"]
    assert receipt["comparison_schema"] == remote.COMPARISON_SCHEMA
    assert receipt["remote_write_performed"] is False
    assert receipt["execution_authorized"] is False
    assert inventory["remote_write_performed"] is False
    assert inventory["write_attempts"] == 0
    fr_baseline = json.loads((run / "baseline/fr.json").read_text(encoding="utf-8"))
    en_baseline = json.loads((run / "baseline/en.json").read_text(encoding="utf-8"))
    assert fr_baseline["source"]["kind"] == "graph_extraction_snapshot"
    assert len(fr_baseline["pages"]) == 2
    assert en_baseline["source"]["kind"] == "new_language_empty_baseline"
    assert en_baseline["pages"] == []
    meta = json.loads((workspace / "workspace.json").read_text(encoding="utf-8"))
    assert meta["status"] == "remote_plan_ready"


def test_remote_comparison_prefetches_each_language_snapshot(tmp_path: Path, monkeypatch):
    _stub_corpus_validation(monkeypatch)
    project, _workspace, work_id, release_sha, pages = make_release(tmp_path)
    adapter = BatchFakeReadAdapter(pages)

    result = remote.compare_workspace(
        project, "debat_test", work_id, release_sha,
        comparison_id="REMOTE-20260803-006", adapter=adapter,
        validate_plan_fn=fake_validate_plan,
    )

    assert result["status"] == "plan_ready"
    assert [language for language, _titles in adapter.batch_calls] == ["fr", "en"]
    assert adapter.direct_reads == 0
    run = project / ".state/remote-comparisons/debat_test" / work_id / "REMOTE-20260803-006"
    events = [json.loads(line) for line in (run / "read-only-events.jsonl").read_text().splitlines()]
    prefetched = [row for row in events if row["event"] == "prefetch_pages"]
    assert [(row["language"], row["batch_count"]) for row in prefetched] == [("fr", 1), ("en", 1)]


def test_read_checkpoint_resumes_after_the_last_complete_batch(tmp_path: Path):
    identity = {
        "debate_id": "debat_test",
        "work_id": "EDIT-REMOTE-001",
        "comparison_id": "REMOTE-20260803-007",
        "scope": "fr",
        "release_copy_tree_sha256": "a" * 64,
    }
    path = tmp_path / "read-checkpoint.json"
    first_checkpoint = remote.RemoteReadCheckpoint(path, identity)
    first_base = FailSecondBatchAdapter()
    first = remote.ReadOnlyRecordingAdapter(first_base, first_checkpoint)
    first.current_language = "fr"
    titles = [f"Argument {index:03d}" for index in range(120)]

    try:
        first.prefetch_pages(titles)
    except RuntimeError as exc:
        assert "deuxième lot" in str(exc)
    else:
        raise AssertionError("la coupure simulée n’a pas interrompu la lecture")

    sealed = json.loads(path.read_text(encoding="utf-8"))
    assert sealed["page_count"] == 50
    assert sealed["completed_batches"] == 1
    assert sealed["checkpoint_sha256"] == remote._canonical_sha(sealed, "checkpoint_sha256")

    resumed_checkpoint = remote.RemoteReadCheckpoint(path, identity)
    resumed_base = FailSecondBatchAdapter(fail=False)
    resumed = remote.ReadOnlyRecordingAdapter(resumed_base, resumed_checkpoint)
    resumed.current_language = "fr"
    resumed.prefetch_pages(titles)

    assert [len(batch) for batch in resumed_base.calls] == [50, 20]
    assert resumed.checkpoint_pages_reused == 50
    assert resumed.network_pages_read == 70
    assert json.loads(path.read_text(encoding="utf-8"))["page_count"] == 120


def test_prefetch_reuses_signed_content_when_revision_is_unchanged(tmp_path: Path):
    identity = {
        "debate_id": "debat_test", "work_id": "EDIT-REMOTE-001",
        "comparison_id": "REMOTE-20260803-009", "scope": "fr",
        "release_copy_tree_sha256": "a" * 64,
    }
    checkpoint = remote.RemoteReadCheckpoint(tmp_path / "checkpoint.json", identity)
    base = RevisionBatchFakeAdapter({
        ("fr", "Stable"): (10, "texte stable"),
        ("fr", "Changed"): (12, "nouveau texte"),
        ("fr", "New"): (1, "nouvelle page"),
    })
    previous = {
        ("fr", "Stable"): (True, 10, "texte stable"),
        ("fr", "Changed"): (True, 11, "ancien texte"),
        ("fr", "Missing"): (False, None, ""),
    }
    recorder = remote.ReadOnlyRecordingAdapter(base, checkpoint, previous)
    recorder.open_language("fr", "reader")

    recorder.prefetch_pages(["Stable", "Changed", "New", "Missing"])

    assert base.revision_calls == [("fr", ["Stable", "Changed", "New", "Missing"])]
    assert base.batch_calls == [("fr", ["Changed", "New"])]
    assert recorder.previous_pages_reused == 2
    assert recorder.network_pages_read == 2
    assert recorder.revision_metadata_pages_read == 4
    assert recorder.read_page("Stable") == (True, 10, "texte stable")
    assert json.loads((tmp_path / "checkpoint.json").read_text())["page_count"] == 4


def test_remote_comparison_resumes_same_id_without_rereading_completed_language(tmp_path: Path, monkeypatch):
    _stub_corpus_validation(monkeypatch)
    project, _workspace, work_id, release_sha, pages = make_release(tmp_path)
    comparison_id = "REMOTE-20260803-008"
    interrupted = FailOnLanguageBatchAdapter(pages, "en")

    try:
        remote.compare_workspace(
            project, "debat_test", work_id, release_sha,
            comparison_id=comparison_id, adapter=interrupted,
            validate_plan_fn=fake_validate_plan,
        )
    except remote.RemoteComparisonError as exc:
        assert "Reprise exacte" in str(exc)
        assert f"--comparison-id {comparison_id}" in str(exc)
    else:
        raise AssertionError("la comparaison interrompue a réussi")

    run = project / ".state/remote-comparisons/debat_test" / work_id / comparison_id
    checkpoint = json.loads((run / "read-checkpoint.json").read_text(encoding="utf-8"))
    assert {row["language"] for row in checkpoint["pages"]} == {"fr"}
    french_checkpoint_count = checkpoint["page_count"]

    resumed_adapter = BatchFakeReadAdapter(pages)
    result = remote.compare_workspace(
        project, "debat_test", work_id, release_sha,
        comparison_id=comparison_id, adapter=resumed_adapter,
        validate_plan_fn=fake_validate_plan,
    )

    assert result["status"] == "plan_ready"
    assert result["comparison_resumed"] is True
    assert result["checkpoint_pages_reused"] == french_checkpoint_count
    assert result["network_pages_read"] == 2
    assert [language for language, _titles in resumed_adapter.batch_calls] == ["en"]
    receipt = json.loads((run / "comparison-receipt.json").read_text(encoding="utf-8"))
    assert receipt["read_checkpoint_page_count"] == french_checkpoint_count + 2
    assert receipt["read_checkpoint_sha256"] == json.loads(
        (run / "read-checkpoint.json").read_text(encoding="utf-8")
    )["checkpoint_sha256"]


def test_tampered_read_checkpoint_is_rejected(tmp_path: Path):
    identity = {
        "debate_id": "debat_test",
        "work_id": "EDIT-REMOTE-001",
        "comparison_id": "REMOTE-20260803-009",
        "scope": "fr",
        "release_copy_tree_sha256": "a" * 64,
    }
    path = tmp_path / "read-checkpoint.json"
    checkpoint = remote.RemoteReadCheckpoint(path, identity)
    checkpoint.begin_language("fr", ["Argument"])
    checkpoint.record_batch("fr", ["Argument"], {"Argument": (True, 1, "texte")})
    value = json.loads(path.read_text(encoding="utf-8"))
    value["pages"][0]["content"] = "texte falsifié"
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    try:
        remote.RemoteReadCheckpoint(path, identity)
    except remote.RemoteComparisonError as exc:
        assert "Empreinte" in str(exc)
    else:
        raise AssertionError("checkpoint falsifié accepté")


def test_remote_comparison_classifies_human_change_for_manual_review(tmp_path: Path, monkeypatch):
    _stub_corpus_validation(monkeypatch)
    project, workspace, work_id, release_sha, pages = make_release(tmp_path)
    key = next(key for key in pages if key[0] == "fr" and key[1] != "Débat test")
    revision, _ = pages[key]
    pages[key] = (revision + 100, "Modification humaine indépendante\n")
    result = remote.compare_workspace(
        project, "debat_test", work_id, release_sha,
        comparison_id="REMOTE-20260803-002", adapter=FakeReadAdapter(pages), validate_plan_fn=fake_validate_plan,
    )
    assert result["status"] == "manual_review"
    assert result["counts"]["manual_review"] == 1
    run = project / ".state/remote-comparisons/debat_test" / work_id / "REMOTE-20260803-002"
    plan = json.loads((run / "update-plan.json").read_text(encoding="utf-8"))
    assert len(plan["comparisons"]) == 1
    meta = json.loads((workspace / "workspace.json").read_text(encoding="utf-8"))
    assert meta["status"] == "remote_plan_manual_review"


def test_remote_comparison_requires_exact_release_hash(tmp_path: Path, monkeypatch):
    _stub_corpus_validation(monkeypatch)
    project, workspace, work_id, _, pages = make_release(tmp_path)
    try:
        remote.compare_workspace(
            project, "debat_test", work_id, "0" * 64,
            comparison_id="REMOTE-20260803-003", adapter=FakeReadAdapter(pages), validate_plan_fn=fake_validate_plan,
        )
    except remote.RemoteComparisonError as exc:
        assert "empreinte confirmée" in str(exc)
    else:
        raise AssertionError("Une empreinte de release-copy erronée a été acceptée")
    assert not (project / ".state/remote-comparisons/debat_test" / work_id / "REMOTE-20260803-003").exists()


def test_remote_comparison_prefers_signed_published_state(tmp_path: Path, monkeypatch):
    _stub_corpus_validation(monkeypatch)
    project, workspace, work_id, release_sha, pages = make_release(tmp_path)
    state_dir = project / ".state/published/debat_test/fr"
    state_dir.mkdir(parents=True)
    baseline = remote._import_baseline(workspace / "release-copy", "debat_test")
    state = {
        "state_version": update.STATE_VERSION,
        "debate_id": "debat_test", "language": "fr", "corpus_version": "old", "publication_date": "2026-08-03",
        "source_manifest_sha256": "0" * 64, "plan_sha256": "1" * 64,
        "pages": [{k: row[k] for k in ("page_id", "page_type", "canonical_title", "content_sha256", "revision_id", "status")} for row in baseline],
    }
    state["state_sha256"] = update.sha_object(state)
    (state_dir / "latest.json").write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    remote.compare_workspace(
        project, "debat_test", work_id, release_sha,
        comparison_id="REMOTE-20260803-004", adapter=FakeReadAdapter(pages), validate_plan_fn=fake_validate_plan,
    )
    run = project / ".state/remote-comparisons/debat_test" / work_id / "REMOTE-20260803-004"
    fr_baseline = json.loads((run / "baseline/fr.json").read_text(encoding="utf-8"))
    assert fr_baseline["source"]["kind"] == "published_state_receipt"


def test_remote_comparison_applies_signed_publication_url_replacement(tmp_path: Path, monkeypatch):
    _stub_corpus_validation(monkeypatch)
    project, workspace, work_id, _release_sha, pages = make_release(tmp_path)
    release = workspace / "release-copy"
    source = release / "output/en/arguments/A0001.wiki"
    old_url = "https://archive.is/example"
    new_url = "https://example.org/original"
    source.write_text(source.read_text(encoding="utf-8") + old_url + "\n", encoding="utf-8")

    manifest_path = release / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["editorial_controls"] = {
        "manual_remote_adoption_path": "data/manual_remote_adoptions.json",
        "publication_url_replacements_path": "data/publication_url_replacements.json",
    }
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    replacement = {
        "version": "1.0", "debate_id": "debat_test", "entries": [{
            "language": "en", "page_id": "A0001", "old_url": old_url, "new_url": new_url,
            "owner_approved": True,
            "reason": "MediaWiki rejects the archive host; retain the exact original cited article.",
            "authorization_receipt_sha256": "a" * 64,
        }],
    }
    (release / "data/publication_url_replacements.json").write_text(
        json.dumps(replacement, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    adoption = {
        "version": "1.0", "debate_id": "debat_test", "decision": "Décision explicite du propriétaire",
        "entries": [{
            "language": "en", "page_id": "A0001", "title": "Improved argument",
            "reason": "Earlier remote revision explicitly adopted before URL sanitization.",
            "allow_proposed_change": True, "observed_revision_id": 50,
            "observed_sha256": "b" * 64, "allowed_lifecycle_parameter_changes": [],
        }],
    }
    (release / "data/manual_remote_adoptions.json").write_text(
        json.dumps(adoption, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )

    release_sha = remote.full_tree_sha256(release)
    meta_path = workspace / "workspace.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    meta["release_copy"]["tree_sha256"] = release_sha
    meta["workspace_sha256"] = remote.workspace_receipt_hash(meta)
    meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    receipt_path = project / ".state/corpus-releases/debat_test" / work_id / "release-receipt.json"
    receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    receipt["release_copy_tree_sha256"] = release_sha
    receipt["receipt_sha256"] = remote._canonical_sha(receipt, "receipt_sha256")
    receipt_path.write_text(json.dumps(receipt, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    remote_text = source.read_text(encoding="utf-8").replace(old_url, new_url)
    pages[("en", "Improved argument")] = (99, remote_text)
    result = remote.compare_workspace(
        project, "debat_test", work_id, release_sha, scope="en",
        comparison_id="REMOTE-20260803-005", adapter=FakeReadAdapter(pages), validate_plan_fn=fake_validate_plan,
    )
    assert result["status"] == "plan_ready"
    assert result["counts"]["skip"] == 1
    assert result["counts"]["blocked"] == 0
    plan = json.loads((project / ".state/remote-comparisons/debat_test" / work_id / "REMOTE-20260803-005/update-plan.json").read_text(encoding="utf-8"))
    skipped = next(row for row in plan["operations"]["skip"] if row["page_id"] == "A0001")
    effective = project / skipped["source_path"]
    assert skipped["new_sha256"] == update.sha_text(remote_text)
    assert new_url in effective.read_text(encoding="utf-8")
    assert old_url not in effective.read_text(encoding="utf-8")


def _with_reconstructed_english_import(project, workspace, work_id, pages, *, reconstructed=False):
    release = workspace / "release-copy"
    provenance_path = release / "data/import_provenance.json"
    provenance = json.loads(provenance_path.read_text(encoding="utf-8"))
    rows = []
    for page_id, title, revision, text in (
        ("A0001", "Improved argument", 50, "{{Argument|summary=Revised argument}}\n"),
        ("A0002", "A reused argument", 51, "{{Argument|summary=Retain this page}}\n"),
    ):
        rel = f"imports/en/arguments/{page_id}.wiki"
        path = release / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        rows.append({"kind": "argument", "page_id": page_id, "canonical_title": title,
                     "revision_id": revision, "import_path": rel, "sha256": remote.sha256_file(path)})
        pages[("en", title)] = (revision, text)
    provenance["existing_english_pages"] = rows
    if reconstructed:
        provenance["reconstruction_identity"] = {"node_ids": {"Ancien argument": "A0001"}, "reserved_ids": ["A0001", "A0002"], "conflicts": [], "warnings": []}
    remote.write_json(provenance_path, provenance)
    (release / "output/en/arguments/A0001.wiki").write_text(
        "{{Argument|summary=Revised argument|keywords=example}}\n", encoding="utf-8")
    release_sha = remote.full_tree_sha256(release)
    meta_path = workspace / "workspace.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    meta["release_copy"]["tree_sha256"] = release_sha
    meta["workspace_sha256"] = remote.workspace_receipt_hash(meta)
    remote.write_json(meta_path, meta)
    receipt_path = project / ".state/corpus-releases/debat_test" / work_id / "release-receipt.json"
    receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    receipt["release_copy_tree_sha256"] = release_sha
    receipt["receipt_sha256"] = remote._canonical_sha(receipt, "receipt_sha256")
    remote.write_json(receipt_path, receipt)
    return release_sha


def test_reconstructed_english_import_is_compared_without_old_receipt(tmp_path, monkeypatch):
    _stub_corpus_validation(monkeypatch)
    project, workspace, work_id, _, pages = make_release(tmp_path)
    release_sha = _with_reconstructed_english_import(project, workspace, work_id, pages)
    adapter = FakeReadAdapter(pages)
    result = remote.compare_workspace(
        project, "debat_test", work_id, release_sha, scope="en",
        comparison_id="REMOTE-20261206-001", adapter=adapter, validate_plan_fn=fake_validate_plan,
    )
    assert result["status"] == "plan_ready"
    assert result["counts"]["update"] == 1
    assert result["counts"]["create"] == 1
    assert result["counts"]["delete"] == result["counts"]["redirect"] == 0
    assert adapter.write_calls == 0
    run = project / ".state/remote-comparisons/debat_test" / work_id / "REMOTE-20261206-001"
    baseline = json.loads((run / "baseline/en.json").read_text())
    assert baseline["source"]["kind"] == "bilingual_graph_extraction_snapshot"
    assert [row["page_id"] for row in baseline["pages"]] == ["A0001"]
    plan = json.loads((run / "update-plan.json").read_text())
    operation = plan["operations"]["update"][0]
    assert operation["expected_revision_id"] == 50
    assert operation["title"] == "Improved argument"
    assert operation["old_sha256"] == update.sha_text(pages[("en", "Improved argument")][1])


def test_reconstructed_english_comparison_respects_human_changes(tmp_path, monkeypatch):
    _stub_corpus_validation(monkeypatch)
    project, workspace, work_id, _, pages = make_release(tmp_path)
    release_sha = _with_reconstructed_english_import(project, workspace, work_id, pages)
    pages[("en", "Improved argument")] = (52, "{{Argument|summary=Human edit}}\n")
    adapter = FakeReadAdapter(pages)
    result = remote.compare_workspace(
        project, "debat_test", work_id, release_sha, scope="en",
        comparison_id="REMOTE-20261206-002", adapter=adapter, validate_plan_fn=fake_validate_plan,
    )
    assert result["counts"]["update"] == 0
    assert result["counts"]["blocked"] + result["counts"]["manual_review"] == 1
    assert adapter.write_calls == 0

def test_reconstruction_comparison_uses_current_titles_not_stale_local_ids(tmp_path, monkeypatch):
    _stub_corpus_validation(monkeypatch)
    project, workspace, work_id, _, pages = make_release(tmp_path)
    release_sha = _with_reconstructed_english_import(project, workspace, work_id, pages, reconstructed=True)
    # The historic inventory belonged to a different ordering of the graph.
    old = {
        "debate_id": "debat_test", "language": "en", "pages": [{
            "page_id": "A0001", "page_type": "argument", "canonical_title": "A reused argument",
            "revision_id": 51, "content_sha256": update.sha_text(pages[("en", "A reused argument")][1]),
            "status": "published",
        }],
    }
    old["state_sha256"] = update.sha_object(old)
    state_path = project / ".state/published/debat_test/en/latest.json"
    remote.write_json(state_path, old)
    old_bytes = state_path.read_bytes()
    result = remote.compare_workspace(
        project, "debat_test", work_id, release_sha, scope="en",
        comparison_id="REMOTE-20261206-003", adapter=FakeReadAdapter(pages),
        validate_plan_fn=fake_validate_plan,
    )
    assert result["status"] == "plan_ready"
    assert result["counts"]["update"] == 1
    assert result["counts"]["move"] == result["counts"]["delete"] == 0
    assert state_path.read_bytes() == old_bytes
    run = project / ".state/remote-comparisons/debat_test" / work_id / "REMOTE-20261206-003"
    plan = json.loads((run / "update-plan.json").read_text())
    assert plan["scope_mode"] == "no_delete"
    assert plan["state_source"]["kind"] == "remote_inventory"
    assert plan["operations"]["update"][0]["title"] == "Improved argument"
    # An unreadable historical receipt cannot block a new read-only observation.
    state_path.write_text("not JSON", encoding="utf-8")
    result = remote.compare_workspace(
        project, "debat_test", work_id, release_sha, scope="en",
        comparison_id="REMOTE-20261206-004", adapter=FakeReadAdapter(pages),
        validate_plan_fn=fake_validate_plan,
    )
    assert result["status"] == "plan_ready"
    assert result["counts"]["update"] == 1


def test_reconstructed_delta_keeps_unchanged_english_text_and_isolates_missing_correspondence(tmp_path):
    project, workspace, work, _, pages = make_release(tmp_path)
    _with_reconstructed_english_import(project, workspace, work, pages, reconstructed=True)
    release = workspace / "release-copy"
    (release / "imports/fr/debate/debate.wiki").write_text(
        "{{Débat|sujet=Débat test|interlangue={{Lien interlangue|langue=en|page=Existing debate}}}}", encoding="utf-8")
    before = (release / "imports/en/arguments/A0001.wiki").read_bytes()
    result = remote.prepare_reconstructed_english_delta(release)
    by_id = {row["page_id"]: row for row in result["pages"]}
    assert by_id["A0001"]["status"] == "existing_page_review"
    assert "résumé" in by_id["A0001"]["fr_changed_fields"]
    assert by_id["debat_test"]["status"] == "correspondence_review"
    assert by_id["debat_test"]["en_title"] == "Existing debate"
    assert (release / "imports/en/arguments/A0001.wiki").read_bytes() == before
    assert result["remote_write_performed"] is False


def _classification_checkpoint(tmp_path):
    root = tmp_path / "checkpoint"
    root.mkdir()
    fr = "{{Argument\n|résumé=Un résumé français\n|rubriques=Politique, Société\n|mots-clés=communisme, égalité\n}}\n"
    en = "{{Argument\n|summary=Historical English summary\n|quotes={{Quote|quote=Preserve this quotation}}\n|justifications={{Justification|page=Existing justification}}\n|sections=Politics\n}}\n"
    provenance = {"pages": [], "existing_english_pages": []}
    manifest = {"debate_id": "debat_test", "pages": []}
    for i in range(1, 4):
        pid = f"A{i:04d}"
        for rel, text in ((f"imports/fr/{pid}.wiki", fr), (f"output/fr/{pid}.wiki", fr), (f"imports/en/{pid}.wiki", en)):
            path = root / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(text.encode())
        provenance["pages"].append({"page_id": pid, "kind": "argument", "canonical_title": f"Argument {i}", "import_path": f"imports/fr/{pid}.wiki"})
        provenance["existing_english_pages"].append({"page_id": pid, "kind": "argument", "canonical_title": f"Existing argument {i}", "revision_id": 40+i, "import_path": f"imports/en/{pid}.wiki", "sha256": remote.sha256_file(root / f"imports/en/{pid}.wiki")})
        manifest["pages"].append({"language": "fr", "page_id": pid, "page_type": "argument", "canonical_title": f"Argument {i}", "file_path": f"output/fr/{pid}.wiki", "sha256": remote.sha256_file(root / f"output/fr/{pid}.wiki")})
    remote.write_json(root / "data/import_provenance.json", provenance)
    remote.write_json(root / "manifest.json", manifest)
    return root


def test_classification_delta_render_preserves_published_text_and_defers_unreviewed_pages(tmp_path):
    checkpoint = _classification_checkpoint(tmp_path)
    review = remote.prepare_reconstructed_english_delta(checkpoint)
    assert len(review["pages"]) == 3
    for row in review["pages"]:
        assert row["classification"]["expected_sections"] == ["Politics", "Society"]
        assert row["classification"]["fields"] == ["sections", "keywords"]
    review["pages"][0]["classification"]["review"] = {"decision": "approved", "keywords": ["communism", "equality"], "note": "Equivalent concepts in source order."}
    review["pages"][1]["classification"]["review"] = {"decision": "approved", "keywords": ["communism", "communism"], "note": "Invalid repeated term."}
    projection = tmp_path / "projection"
    result = remote.render_reconstructed_classification_delta(checkpoint, review, projection)
    assert result["pages"] == 1
    assert {row["page_id"] for row in result["deferred"]} == {"A0002", "A0003"}
    before = (checkpoint / "imports/en/A0001.wiki").read_text()
    after = (projection / "output/en/A0001.wiki").read_text()
    assert update.changed_top_level_parameters(before, after, "en", "argument") == ["keywords", "sections"]
    assert "|summary=Historical English summary\n|quotes={{Quote|quote=Preserve this quotation}}\n|justifications={{Justification|page=Existing justification}}\n" in after
    assert (checkpoint / "imports/en/A0001.wiki").read_text() == before
    assert not (projection / "output/en/A0002.wiki").exists()


def test_classification_delta_does_not_accept_modified_context(tmp_path):
    checkpoint = _classification_checkpoint(tmp_path)
    review = remote.prepare_reconstructed_english_delta(checkpoint)
    item = review["pages"][0]["classification"]
    item["expected_sections"] = ["Science"]
    item["review"] = {"decision": "approved", "keywords": ["communism", "equality"], "note": "Reviewed."}
    result = remote.render_reconstructed_classification_delta(checkpoint, review, tmp_path / "projection")
    assert result["pages"] == 0
    assert result["deferred"][0]["reason"] == "Contexte de classification divergent"


def test_classification_delta_cannot_adopt_other_revision(tmp_path):
    checkpoint = _classification_checkpoint(tmp_path)
    review = remote.prepare_reconstructed_english_delta(checkpoint)
    review["pages"][0]["en_revision_id"] = 9999
    review["pages"][0]["classification"]["review"] = {"decision": "approved", "keywords": ["communism", "equality"], "note": "Reviewed."}
    result = remote.render_reconstructed_classification_delta(checkpoint, review, tmp_path / "projection")
    assert result["pages"] == 0
    assert result["deferred"][0]["reason"] == "Contexte de classification divergent"


def test_classification_delta_independent_validator_checks_only_permitted_fields(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(SCRIPTS.parents[1] / "validator/src"))
    from wikidebia_validator.validator import validate_package
    checkpoint = _classification_checkpoint(tmp_path)
    review = remote.prepare_reconstructed_english_delta(checkpoint)
    review["pages"][0]["classification"]["review"] = {"decision": "approved", "keywords": ["communism", "equality"], "note": "Reviewed."}
    projection = tmp_path / "projection"
    remote.render_reconstructed_classification_delta(checkpoint, review, projection)
    assert not validate_package(projection, scopes=["editorial-delta"]).errors
    assert validate_package(projection, scopes=["editorial-delta", "all"]).errors
    manifest = json.loads((projection / "manifest.json").read_text())
    page = projection / manifest["pages"][0]["file_path"]
    page.write_text(page.read_text().replace("Historical English summary", "Rewritten without review"), encoding="utf-8")
    manifest["pages"][0]["sha256"] = remote.sha256_file(page)
    remote.write_json(projection / "manifest.json", manifest)
    assert validate_package(projection, scopes=["editorial-delta"]).errors


def _classification_writer(tmp_path, *, conflict=True, english_only=False, rename=False, retarget=False):
    from test_wikidebia_publish import FakeAdapter, module as publisher_module
    checkpoint = _classification_checkpoint(tmp_path)
    if english_only:
        provenance_path = checkpoint / "data/import_provenance.json"
        provenance = json.loads(provenance_path.read_text())
        for row in provenance["pages"]:
            row["sha256"] = remote.sha256_file(checkpoint / row["import_path"])
        remote.write_json(provenance_path, provenance)
    if retarget:
        assert rename
        parent = checkpoint / "imports/en/A0002.wiki"
        parent.write_text(parent.read_text().replace("page=Existing justification",
            "page=Existing_argument_1|displayed-title=Preserved label|warnings=Preserved warning"), encoding="utf-8")
        provenance_path = checkpoint / "data/import_provenance.json"
        provenance = json.loads(provenance_path.read_text())
        provenance["existing_english_pages"][1]["sha256"] = remote.sha256_file(parent)
        remote.write_json(provenance_path, provenance)
    review = remote.prepare_reconstructed_english_delta(checkpoint, english_only=english_only)
    for row in review["pages"]:
        row["classification"]["review"] = {"decision": "approved", "keywords": ["communism", "equality"], "note": "Reviewed concepts."}
        if english_only:
            row["text_corrections"]["summary"]["review"] = {
                "decision": "approved",
                "replacements": [{"old": "Historical", "new": "Existing"}],
                "note": "Reviewed English wording against unchanged French source.",
            }
    if rename:
        assert english_only
        review["pages"][0]["title_correction"]["review"] = {
            "decision": "approved", "new_title": "Corrected argument title",
            "note": "The title now states the argument precisely.",
        }
    projection = tmp_path / "projection"
    assert remote.render_reconstructed_classification_delta(checkpoint, review, projection, english_only=english_only)["pages"] == 3
    validator = SCRIPTS.parents[1] / "validator"
    config = {
        "project_root": str(tmp_path), "corpus_root": str(projection), "debate_id": "debat_test",
        "publication_profile": publisher_module.DIRECT_INTERLANGUAGE_PROFILE,
        "validator": {"command": [sys.executable, str(validator / "scripts/wikidebia_validate.py"), "validate"],
                      "scopes": ["editorial-delta"], "fingerprint_path": str(validator), "max_warnings": 0},
        "sites": {"en": {"code": "en", "expected_user": "ChatGPT"}},
        "logs_dir": str(tmp_path / "logs"), "change_tags": ["chatgpt"],
        "verification_attempts": 1, "verification_delay_seconds": 0, "write_delay_seconds": 0,
        "operation": {"id": "workflow_editorial_update_en", "kind": "full_page", "languages": ["en"],
                      "page_types": ["argument", "debate"], "create_missing": False, "update_existing": True,
                      "source_path_field": "file_path", "edit_summaries": {"en": "Correction of classification"}},
    }
    config_path = tmp_path / "config.json"
    remote.write_json(config_path, config)
    original = (checkpoint / "imports/en/A0001.wiki").read_text()
    parent_original = (checkpoint / "imports/en/A0002.wiki").read_text()
    modified = parent_original.replace("|sections=Politics", "|sections=Economy")
    adapter = FakeAdapter({("en", "Existing argument 1"): (41, original),
                           ("en", "Existing argument 2"): (142, modified) if conflict else (42, parent_original)})
    if rename:
        adapter.move_calls = []
        adapter.user_rights = lambda: {"move", "edit"}

        def move_page(*, old_title, new_title, reason, expected_user, leave_redirect):
            assert leave_redirect and expected_user == "ChatGPT"
            old, new = (adapter.language, old_title), (adapter.language, new_title)
            assert old in adapter.pages and new not in adapter.pages
            adapter.pages[new] = adapter.pages.pop(old)
            adapter.next_revision += 1
            adapter.pages[old] = (adapter.next_revision, update.redirect_text(adapter.language, new_title))
            adapter.move_calls.append((old_title, new_title, reason))

        adapter.move_page = move_page
    writer = publisher_module.GenericPublisher(config, adapter, config_path)
    return publisher_module, writer, adapter, original, modified


def test_classification_delta_existing_writer_never_creates_or_overwrites_conflicts(tmp_path):
    import pytest
    publisher_module, writer, adapter, original, modified = _classification_writer(tmp_path)
    plan = writer.build_plan()
    assert not adapter.revisions
    assert [row["page_id"] for row in plan["actions"]] == ["A0001"]
    assert {row["page_id"] for row in plan["deferred_actions"]} == {"A0002", "A0003"}
    assert plan["actions"][0]["operation"] == "update"
    assert plan["actions"][0]["change_tags"] == ["chatgpt"]
    with pytest.raises(publisher_module.PublicationError):
        writer.publish(plan=plan, confirmation="0" * 64)
    assert not adapter.revisions
    assert writer.publish(plan=plan, confirmation=plan["plan_sha256"])["updated"] == 1
    assert adapter.pages[("en", "Existing argument 2")] == (142, modified)
    assert ("en", "Existing argument 3") not in adapter.pages
    assert update.changed_top_level_parameters(original, adapter.pages[("en", "Existing argument 1")][1], "en", "argument") == ["keywords", "sections"]
    assert writer.publish(plan=plan, confirmation=plan["plan_sha256"])["skipped"] == 1
    assert len(adapter.revisions) == 1


def test_classification_delta_conflict_after_plan_does_not_stop_next_page(tmp_path):
    import pytest
    publisher_module, writer, adapter, original, modified = _classification_writer(tmp_path, conflict=False)
    plan = writer.build_plan()
    assert [row["page_id"] for row in plan["actions"]] == ["A0001", "A0002"]
    adapter.pages[("en", "Existing argument 1")] = (141, modified)
    with pytest.raises(publisher_module.PartialPublicationError) as caught:
        writer.publish(plan=plan, confirmation=plan["plan_sha256"])
    assert caught.value.deferred_page_ids == ("A0001",)
    assert adapter.pages[("en", "Existing argument 1")] == (141, modified)
    assert update.changed_top_level_parameters(original, adapter.pages[("en", "Existing argument 2")][1], "en", "argument") == ["keywords", "sections"]
    assert ("en", "Existing argument 3") not in adapter.pages
    assert len(adapter.revisions) == 1


def test_classification_delta_keeps_unrelated_human_edits_and_reuses_already_corrected_fields(tmp_path):
    publisher_module, writer, adapter, original, _ = _classification_writer(tmp_path, conflict=False)
    human = original.replace("Historical English summary", "Concurrent editorial improvement").replace(
        "|sections=Politics", "|sections=Politics, Society"
    )
    adapter.pages[("en", "Existing argument 1")] = (141, human)
    plan = writer.build_plan()
    assert [row["page_id"] for row in plan["actions"]] == ["A0001", "A0002"]
    first = plan["actions"][0]
    assert first["remote_revision_id"] == 141
    assert writer.publish(plan=plan, confirmation=plan["plan_sha256"])["updated"] == 2
    new_text = adapter.pages[("en", "Existing argument 1")][1]
    assert "Concurrent editorial improvement" in new_text
    assert update.changed_top_level_parameters(human, new_text, "en", "argument") == ["keywords"]
    assert writer.publish(plan=plan, confirmation=plan["plan_sha256"])["skipped"] == 2


def test_classification_delta_rejects_replaced_remote_model(tmp_path):
    publisher_module, writer, adapter, original, _ = _classification_writer(tmp_path, conflict=False)
    adapter.pages[("en", "Existing argument 1")] = (141, "{{Redirect|target=Another page}}")
    plan = writer.build_plan()
    assert [row["page_id"] for row in plan["actions"]] == ["A0002"]
    assert {row["page_id"] for row in plan["deferred_actions"]} == {"A0001", "A0003"}


def _changed_french_summary(checkpoint, pid="A0001"):
    path = checkpoint / f"output/fr/{pid}.wiki"
    path.write_text(path.read_text().replace("Un résumé français", "Un résumé français corrigé"), encoding="utf-8")
    manifest = json.loads((checkpoint / "manifest.json").read_text())
    next(row for row in manifest["pages"] if row["page_id"] == pid)["sha256"] = remote.sha256_file(path)
    remote.write_json(checkpoint / "manifest.json", manifest)


def test_reviewed_prose_delta_can_advance_independently_of_pending_classification(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(SCRIPTS.parents[1] / "validator/src"))
    from wikidebia_validator.validator import validate_package
    checkpoint = _classification_checkpoint(tmp_path)
    _changed_french_summary(checkpoint)
    review = remote.prepare_reconstructed_english_delta(checkpoint)
    page = review["pages"][0]
    assert page["text_corrections"]["summary"]["fr_after"] == "Un résumé français corrigé"
    page["text_corrections"]["summary"]["review"] = {
        "decision": "approved",
        "replacements": [{"old": "Historical", "new": "Corrected"}],
        "note": "The French source correction is reflected in the English wording.",
    }
    projection = tmp_path / "projection"
    result = remote.render_reconstructed_classification_delta(checkpoint, review, projection)
    assert result["pages"] == 1
    original = (checkpoint / "imports/en/A0001.wiki").read_text()
    actual = (projection / "output/en/A0001.wiki").read_text()
    assert actual == original.replace("Historical English summary", "Corrected English summary")
    assert not validate_package(projection, scopes=["editorial-delta"]).errors
    assert {row["page_id"] for row in result["deferred"]} == {"A0001", "A0002", "A0003"}
    manifest = json.loads((projection / "manifest.json").read_text())
    manifest["pages"][0]["text_edits"]["summary"]["replacements"][0]["new"] = "Unreviewed"
    remote.write_json(projection / "manifest.json", manifest)
    assert validate_package(projection, scopes=["editorial-delta"]).errors


def test_reviewed_prose_delta_leaves_structured_content_for_documentary_review(tmp_path):
    checkpoint = _classification_checkpoint(tmp_path)
    _changed_french_summary(checkpoint)
    path = checkpoint / "imports/en/A0001.wiki"
    path.write_text(path.read_text().replace("Historical English summary", "Historical English summary<ref>Source</ref>"), encoding="utf-8")
    provenance = json.loads((checkpoint / "data/import_provenance.json").read_text())
    provenance["existing_english_pages"][0]["sha256"] = remote.sha256_file(path)
    remote.write_json(checkpoint / "data/import_provenance.json", provenance)
    row = remote.prepare_reconstructed_english_delta(checkpoint)["pages"][0]
    assert "summary" not in row.get("text_corrections", {})
    assert "résumé" in row["fr_changed_fields"]


def test_reviewed_prose_delta_cannot_inject_wikicode_or_replace_ambiguous_text(tmp_path):
    checkpoint = _classification_checkpoint(tmp_path)
    _changed_french_summary(checkpoint, "A0001")
    _changed_french_summary(checkpoint, "A0002")
    review = remote.prepare_reconstructed_english_delta(checkpoint)
    for row, substitution in zip(review["pages"][:2], [
        {"old": "Historical", "new": "{{Quote|quote=Inserted}}"},
        {"old": "not present", "new": "Something else"},
    ]):
        row["text_corrections"]["summary"]["review"] = {
            "decision": "approved", "replacements": [substitution], "note": "Reviewed wording.",
        }
        row["classification"]["review"] = {
            "decision": "approved", "keywords": ["communism", "equality"], "note": "Reviewed concepts.",
        }
    projection = tmp_path / "projection"
    result = remote.render_reconstructed_classification_delta(checkpoint, review, projection)
    assert result["pages"] == 2
    for pid in ("A0001", "A0002"):
        before = (checkpoint / f"imports/en/{pid}.wiki").read_text()
        after = (projection / f"output/en/{pid}.wiki").read_text()
        assert update.changed_top_level_parameters(before, after, "en", "argument") == ["keywords", "sections"]


def _relation_delta_fixture(tmp_path, *, move=False, unknown=False):
    checkpoint = _classification_checkpoint(tmp_path)
    fr_before = checkpoint / "imports/fr/A0001.wiki"
    fr_after = checkpoint / "output/fr/A0001.wiki"
    en_before = checkpoint / "imports/en/A0001.wiki"
    old_fr = fr_before.read_text().replace("|rubriques=", "|justifications={{Justification|page=Argument 2|titre-affiché=Ancien libellé}}\n|rubriques=")
    if move:
        new_fr = old_fr.replace("|justifications={{Justification|page=Argument 2|titre-affiché=Ancien libellé}}",
                                "|objections={{Objection|page=Argument 2|titre-affiché=Nouvelle objection}}")
    else:
        new_fr = old_fr.replace("Ancien libellé}}", "Libellé corrigé}}\n{{Justification|page=" +
                               ("Unknown argument" if unknown else "Argument 3") + "|titre-affiché=Autre justification}}")
    fr_before.write_text(old_fr, encoding="utf-8")
    fr_after.write_text(new_fr, encoding="utf-8")
    old_en = en_before.read_text().replace("{{Justification|page=Existing justification}}",
                    "{{Justification|page=Existing argument 2|displayed-title=Old label|warnings=Keep warning}}" +
                    ("" if move else "\n{{Justification|page=English-only argument|displayed-title=Independent link}}"))
    en_before.write_text(old_en, encoding="utf-8")
    provenance = json.loads((checkpoint / "data/import_provenance.json").read_text())
    provenance["existing_english_pages"][0]["sha256"] = remote.sha256_file(en_before)
    remote.write_json(checkpoint / "data/import_provenance.json", provenance)
    manifest = json.loads((checkpoint / "manifest.json").read_text())
    manifest["pages"][0]["sha256"] = remote.sha256_file(fr_after)
    remote.write_json(checkpoint / "manifest.json", manifest)
    return checkpoint


def _approve_relation_review(review, labels):
    page = review["pages"][0]
    page["relation_corrections"]["review"] = {
        "decision": "approved", "labels": labels, "note": "Apply the reviewed French placement and contextual wording.",
    }
    return page


def test_reconstructed_relation_delta_preserves_independent_english_links(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(SCRIPTS.parents[1] / "validator/src"))
    from wikidebia_validator.validator import validate_package
    checkpoint = _relation_delta_fixture(tmp_path)
    review = remote.prepare_reconstructed_english_delta(checkpoint)
    page = _approve_relation_review(review, {"justifications": {
        "Existing argument 2": "Corrected label", "Existing argument 3": "Another justification",
    }})
    operations = page["relation_corrections"]["fields"][0]["operations"]
    assert [op["kind"] for op in operations] == ["relabel", "add"]
    projection = tmp_path / "projection"
    result = remote.render_reconstructed_classification_delta(checkpoint, review, projection)
    assert result["pages"] == 1
    original = (checkpoint / "imports/en/A0001.wiki").read_text()
    actual = (projection / "output/en/A0001.wiki").read_text()
    assert update.changed_top_level_parameters(original, actual, "en", "argument") == ["justifications"]
    assert "{{Justification|page=Existing argument 2|displayed-title=Corrected label|warnings=Keep warning}}" in actual
    assert "{{Justification|page=English-only argument|displayed-title=Independent link}}" in actual
    assert "{{Justification|page=Existing argument 3|displayed-title=Another justification}}" in actual
    manifest = json.loads((projection / "manifest.json").read_text())
    assert "displayed title" in manifest["pages"][0]["edit_summary"]
    assert not validate_package(projection, scopes=["editorial-delta"]).errors
    path = projection / manifest["pages"][0]["file_path"]
    path.write_text(actual.replace("Independent link", "Unreviewed change"), encoding="utf-8")
    manifest["pages"][0]["sha256"] = remote.sha256_file(path)
    remote.write_json(projection / "manifest.json", manifest)
    assert validate_package(projection, scopes=["editorial-delta"]).errors


def test_reconstructed_relation_delta_moves_between_families_and_omits_empty_parameter(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(SCRIPTS.parents[1] / "validator/src"))
    from wikidebia_validator.validator import validate_package
    checkpoint = _relation_delta_fixture(tmp_path, move=True)
    review = remote.prepare_reconstructed_english_delta(checkpoint)
    _approve_relation_review(review, {"objections": {"Existing argument 2": "New objection"}})
    projection = tmp_path / "projection"
    assert remote.render_reconstructed_classification_delta(checkpoint, review, projection)["pages"] == 1
    actual = (projection / "output/en/A0001.wiki").read_text()
    assert "|justifications=" not in actual
    assert "{{Objection|page=Existing argument 2|displayed-title=New objection|warnings=Keep warning}}" in actual
    manifest = json.loads((projection / "manifest.json").read_text())
    assert "Removal of the justification" in manifest["pages"][0]["edit_summary"]
    assert "Apply the reviewed French placement" in manifest["pages"][0]["edit_summary"]
    assert not validate_package(projection, scopes=["editorial-delta"]).errors


def test_unknown_relation_correspondence_does_not_block_classification(tmp_path):
    checkpoint = _relation_delta_fixture(tmp_path, unknown=True)
    review = remote.prepare_reconstructed_english_delta(checkpoint)
    page = review["pages"][0]
    assert "relation_corrections" not in page
    assert "justifications" in page["fr_changed_fields"]
    page["classification"]["review"] = {
        "decision": "approved", "keywords": ["communism", "equality"], "note": "Reviewed concepts.",
    }
    projection = tmp_path / "projection"
    assert remote.render_reconstructed_classification_delta(checkpoint, review, projection)["pages"] == 1
    before = (checkpoint / "imports/en/A0001.wiki").read_text()
    after = (projection / "output/en/A0001.wiki").read_text()
    assert update.changed_top_level_parameters(before, after, "en", "argument") == ["keywords", "sections"]


def test_english_only_delta_uses_imports_and_preserves_french_source(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(SCRIPTS.parents[1] / "validator/src"))
    from wikidebia_validator.validator import validate_package
    checkpoint = _classification_checkpoint(tmp_path)
    provenance_path = checkpoint / "data/import_provenance.json"
    provenance = json.loads(provenance_path.read_text())
    for row in provenance["pages"]:
        row["sha256"] = remote.sha256_file(checkpoint / row["import_path"])
    remote.write_json(provenance_path, provenance)
    # A graph initialization has no rendered output manifest.
    manifest_path = checkpoint / "manifest.json"
    manifest = json.loads(manifest_path.read_text())
    manifest["pages"] = []
    remote.write_json(manifest_path, manifest)
    review = remote.prepare_reconstructed_english_delta(checkpoint, english_only=True)
    assert review["editorial_scope"] == "en"
    page = review["pages"][0]
    assert page["fr_changed_fields"] == []
    assert page["fr_before"] == page["fr_after"]
    page["text_corrections"]["summary"]["review"] = {
        "decision": "approved",
        "replacements": [{"old": "Historical", "new": "Existing"}],
        "note": "Correct the English expression without changing the French meaning.",
    }
    projection = tmp_path / "projection"
    result = remote.render_reconstructed_classification_delta(checkpoint, review, projection, english_only=True)
    assert result["pages"] == 1
    original = (checkpoint / "imports/en/A0001.wiki").read_text()
    assert (projection / "output/en/A0001.wiki").read_text() == original.replace("Historical", "Existing")
    assert not validate_package(projection, scopes=["editorial-delta"]).errors
    generated_path = projection / "manifest.json"
    generated = json.loads(generated_path.read_text())
    generated["publication_scope"].pop("editorial_scope")
    remote.write_json(generated_path, generated)
    assert validate_package(projection, scopes=["editorial-delta"]).errors


def test_english_only_delta_refuses_changed_import_and_scope_switch(tmp_path):
    import pytest
    checkpoint = _classification_checkpoint(tmp_path)
    provenance_path = checkpoint / "data/import_provenance.json"
    provenance = json.loads(provenance_path.read_text())
    for row in provenance["pages"]:
        row["sha256"] = remote.sha256_file(checkpoint / row["import_path"])
    remote.write_json(provenance_path, provenance)
    review = remote.prepare_reconstructed_english_delta(checkpoint, english_only=True)
    with pytest.raises(remote.RemoteComparisonError):
        remote.render_reconstructed_classification_delta(checkpoint, review, tmp_path / "wrong_scope")
    path = checkpoint / "imports/fr/A0001.wiki"
    path.write_text(path.read_text().replace("français", "modifié"), encoding="utf-8")
    page = remote.prepare_reconstructed_english_delta(checkpoint, english_only=True)["pages"][0]
    assert page["status"] == "source_review"
    assert not page.get("text_corrections")


def test_english_only_delta_reuses_publisher_without_touching_french_pages(tmp_path):
    publisher_module, writer, adapter, original, modified = _classification_writer(tmp_path, english_only=True)
    french = "{{Argument|résumé=Un résumé français}}"
    adapter.pages[("fr", "Argument 1")] = (11, french)
    plan = writer.build_plan()
    assert [row["page_id"] for row in plan["actions"]] == ["A0001"]
    assert all(row["language"] == "en" for row in plan["actions"])
    assert writer.publish(plan=plan, confirmation=plan["plan_sha256"])["updated"] == 1
    assert adapter.pages[("fr", "Argument 1")] == (11, french)
    assert adapter.pages[("en", "Existing argument 2")] == (142, modified)
    assert ("en", "Existing argument 3") not in adapter.pages
    after = adapter.pages[("en", "Existing argument 1")][1]
    assert "Existing English summary" in after
    assert "{{Quote|quote=Preserve this quotation}}" in after
    assert update.changed_top_level_parameters(original, after, "en", "argument") == ["keywords", "sections", "summary"]
    assert writer.publish(plan=plan, confirmation=plan["plan_sha256"])["skipped"] == 1
    assert len(adapter.revisions) == 1


def _reference_delta_fixture(tmp_path, *, english_only=False, extra_fr_change=False):
    checkpoint = _classification_checkpoint(tmp_path)
    fr_path = checkpoint / "imports/fr/A0001.wiki"
    fr_after = checkpoint / "output/fr/A0001.wiki"
    en_path = checkpoint / "imports/en/A0001.wiki"
    old = "https://example.org/old"
    new = "https://example.org/corrected"
    fr = fr_path.read_text().replace("|rubriques=", "|références-sitographiques={{Référence sitographique|lien=" + old +
        "|site=Site historique|auteurs=Nom}}\n|rubriques=")
    en = en_path.read_text().replace("|sections=", "|webliography={{Web reference|link=" + old +
        "|site=Historical site|authors=Name|warnings=Preserve}}{{Web reference|link=https://example.net/independent|site=Independent}}\n|sections=")
    after = fr if english_only else fr.replace(old, new)
    if extra_fr_change:
        after = after.replace("Site historique", "Autre site")
    fr_path.write_text(fr, encoding="utf-8")
    fr_after.write_text(after, encoding="utf-8")
    en_path.write_text(en, encoding="utf-8")
    manifest = json.loads((checkpoint / "manifest.json").read_text())
    manifest["pages"][0]["sha256"] = remote.sha256_file(fr_after)
    remote.write_json(checkpoint / "manifest.json", manifest)
    provenance = json.loads((checkpoint / "data/import_provenance.json").read_text())
    provenance["existing_english_pages"][0]["sha256"] = remote.sha256_file(en_path)
    for row in provenance["pages"]:
        row["sha256"] = remote.sha256_file(checkpoint / row["import_path"])
    remote.write_json(checkpoint / "data/import_provenance.json", provenance)
    return checkpoint, old, new, en


def test_reference_delta_corrects_only_reviewed_links_and_preserves_independent_references(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(SCRIPTS.parents[1] / "validator/src"))
    from wikidebia_validator.validator import validate_package
    checkpoint, old, new, en = _reference_delta_fixture(tmp_path)
    review = remote.prepare_reconstructed_english_delta(checkpoint)
    row = review["pages"][0]
    context = row["reference_corrections"]["webliography"]
    assert context["expected_replacements"] == [{"old": old, "new": new}]
    context["review"].update(decision="approved", note="The corrected URL identifies the same reviewed resource.")
    projection = tmp_path / "projection"
    result = remote.render_reconstructed_classification_delta(checkpoint, review, projection)
    assert result["pages"] == 1
    output = projection / "output/en/A0001.wiki"
    assert output.read_text() == en.replace(old, new)
    assert not validate_package(projection, scopes=["editorial-delta"]).errors
    manifest = json.loads((projection / "manifest.json").read_text())
    assert manifest["pages"][0]["edit_summary"].startswith("Corrected 1 reference URL")
    output.write_text(output.read_text().replace("Historical site", "Unreviewed site"))
    manifest["pages"][0]["sha256"] = remote.sha256_file(output)
    remote.write_json(projection / "manifest.json", manifest)
    assert validate_package(projection, scopes=["editorial-delta"]).errors


def test_reference_delta_english_only_and_invalid_url_are_independent(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(SCRIPTS.parents[1] / "validator/src"))
    from wikidebia_validator.validator import validate_package
    checkpoint, old, new, en = _reference_delta_fixture(tmp_path, english_only=True)
    review = remote.prepare_reconstructed_english_delta(checkpoint, english_only=True)
    row = review["pages"][0]
    context = row["reference_corrections"]["webliography"]
    assert context["expected_replacements"] is None
    context["review"].update(decision="approved", replacements=[{"old": old, "new": new}],
                             note="Correct the reviewed resource URL in English only.")
    projection = tmp_path / "projection"
    assert remote.render_reconstructed_classification_delta(checkpoint, review, projection, english_only=True)["pages"] == 1
    assert (projection / "output/en/A0001.wiki").read_text() == en.replace(old, new)
    assert not validate_package(projection, scopes=["editorial-delta"]).errors
    context["review"]["replacements"][0]["new"] = "file:///private/secret"
    row["classification"]["review"].update(decision="approved", keywords=["communism", "equality"], note="Reviewed concepts.")
    invalid = tmp_path / "invalid"
    assert remote.render_reconstructed_classification_delta(checkpoint, review, invalid, english_only=True)["pages"] == 1
    assert update.changed_top_level_parameters(en, (invalid / "output/en/A0001.wiki").read_text(),
                                               "en", "argument") == ["keywords", "sections"]


def test_reference_delta_defers_other_metadata_and_preserves_quotes(tmp_path):
    checkpoint, old, new, en = _reference_delta_fixture(tmp_path, extra_fr_change=True)
    review = remote.prepare_reconstructed_english_delta(checkpoint)
    row = review["pages"][0]
    assert "reference_corrections" not in row
    assert "références-sitographiques" in row["fr_changed_fields"]
    row["classification"]["review"].update(decision="approved", keywords=["communism", "equality"], note="Reviewed concepts.")
    projection = tmp_path / "projection"
    result = remote.render_reconstructed_classification_delta(checkpoint, review, projection)
    assert result["pages"] == 1
    assert update.changed_top_level_parameters(en, (projection / "output/en/A0001.wiki").read_text(),
                                               "en", "argument") == ["keywords", "sections"]
    assert any("références-sitographiques" in item.get("fields", []) for item in result["deferred"])


def test_reference_delta_debate_reference_layout_matches_active_models(monkeypatch):
    monkeypatch.syspath_prepend(str(SCRIPTS.parents[1] / "validator/src"))
    from wikidebia_validator.wikicode import PARAM_TEMPLATE_ALLOWED, _editorial_reference_layout

    for page_type in ("argument", "debate"):
        layout = list(remote._reference_layout(page_type))
        assert {en: fr for fr, en, _, _ in layout} == _editorial_reference_layout(page_type)
        for fr, en, fr_model, en_model in layout:
            assert fr_model in PARAM_TEMPLATE_ALLOWED[fr]
            assert en_model in PARAM_TEMPLATE_ALLOWED[en]


def test_editorial_rename_only_projection_preserves_every_content_byte(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(SCRIPTS.parents[1] / "validator/src"))
    from wikidebia_validator.validator import validate_package
    checkpoint = _classification_checkpoint(tmp_path)
    provenance_path = checkpoint / "data/import_provenance.json"
    provenance = json.loads(provenance_path.read_text())
    for row in provenance["pages"]:
        row["sha256"] = remote.sha256_file(checkpoint / row["import_path"])
    remote.write_json(provenance_path, provenance)
    review = remote.prepare_reconstructed_english_delta(checkpoint, english_only=True)
    row = review["pages"][0]
    row["title_correction"]["review"].update(
        decision="approved", new_title="Corrected argument title", note="Clarify the proposition.")
    projection = tmp_path / "projection"
    assert remote.render_reconstructed_classification_delta(checkpoint, review, projection, english_only=True)["pages"] == 1
    manifest = json.loads((projection / "manifest.json").read_text())
    entry = manifest["pages"][0]
    assert entry["canonical_title"] == "Corrected argument title"
    assert entry["title_edit"]["old_title"] == "Existing argument 1"
    assert entry["changed_fields"] == []
    assert (projection / entry["file_path"]).read_bytes() == (checkpoint / row["en_source"]).read_bytes()
    assert not validate_package(projection, scopes=["editorial-delta"]).errors
    entry["title_edit"]["old_title"] = entry["canonical_title"]
    remote.write_json(projection / "manifest.json", manifest)
    assert validate_package(projection, scopes=["editorial-delta"]).errors


def test_editorial_rename_resumes_after_move_before_content_edit(tmp_path):
    import pytest
    publisher, writer, adapter, original, modified = _classification_writer(
        tmp_path, english_only=True, rename=True)
    plan = writer.build_plan()
    action = plan["actions"][0]
    assert action["operation"] == "move"
    assert action["title"] == "Corrected argument title"
    assert plan["counts"]["en"]["move"] == 1
    write = adapter.write_page

    def stop_after_move(**kwargs):
        raise RuntimeError("interruption")

    adapter.write_page = stop_after_move
    with pytest.raises(RuntimeError, match="interruption"):
        writer.publish(plan=plan, confirmation=plan["plan_sha256"])
    assert adapter.pages[("en", "Corrected argument title")] == (41, original)
    old = adapter.pages[("en", "Existing argument 1")]
    assert old[1] == "#REDIRECT [[Corrected argument title]]\n"
    adapter.write_page = write
    result = writer.publish(plan=plan, confirmation=plan["plan_sha256"])
    assert result["updated"] == 1
    assert len(adapter.move_calls) == 1
    assert adapter.pages[("en", "Existing argument 1")] == old
    assert "Existing English summary" in adapter.pages[("en", "Corrected argument title")][1]
    assert adapter.pages[("en", "Existing argument 2")] == (142, modified)
    assert writer.publish(plan=plan, confirmation=plan["plan_sha256"])["skipped"] == 1
    assert len(adapter.move_calls) == 1


def test_editorial_rename_collision_is_local_and_never_overwrites_destination(tmp_path):
    import pytest
    publisher, writer, adapter, original, _ = _classification_writer(
        tmp_path, conflict=False, english_only=True, rename=True)
    plan = writer.build_plan()
    assert [row["operation"] for row in plan["actions"]] == ["move", "update"]
    target = (501, "{{Argument|summary=Independent human page}}")
    adapter.pages[("en", "Corrected argument title")] = target
    with pytest.raises(publisher.PartialPublicationError) as caught:
        writer.publish(plan=plan, confirmation=plan["plan_sha256"])
    assert caught.value.deferred_page_ids == ("A0001",)
    assert adapter.pages[("en", "Corrected argument title")] == target
    assert adapter.pages[("en", "Existing argument 1")] == (41, original)
    assert not adapter.move_calls
    assert "Existing English summary" in adapter.pages[("en", "Existing argument 2")][1]
    fresh = writer.build_plan()
    assert [row["page_id"] for row in fresh["actions"]] == ["A0002"]
    assert {row["page_id"] for row in fresh["deferred_actions"]} == {"A0001", "A0003"}


def test_bilingual_rename_review_preserves_other_fields_and_defers_reserved_title(tmp_path):
    checkpoint = _classification_checkpoint(tmp_path)
    manifest_path = checkpoint / "manifest.json"
    manifest = json.loads(manifest_path.read_text())
    manifest["pages"][0]["canonical_title"] = "Titre français corrigé"
    remote.write_json(manifest_path, manifest)
    review = remote.prepare_reconstructed_english_delta(checkpoint)
    row = review["pages"][0]
    assert row["title_correction"]["required"] is True
    row["title_correction"]["review"].update(
        decision="approved", new_title="Existing argument 2", note="Proposed title.")
    row["classification"]["review"].update(
        decision="approved", keywords=["communism", "equality"], note="Reviewed concepts.")
    projection = tmp_path / "projection"
    result = remote.render_reconstructed_classification_delta(checkpoint, review, projection)
    assert result["pages"] == 1
    assert any("canonical_title" in finding.get("fields", []) for finding in result["deferred"])
    page = json.loads((projection / "manifest.json").read_text())["pages"][0]
    assert page["canonical_title"] == "Existing argument 1"
    assert not page.get("title_edit")
    assert page["changed_fields"] == ["keywords", "sections"]


def test_rename_retargets_previously_unchanged_parent_without_rewriting_label(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(SCRIPTS.parents[1] / "validator/src"))
    from wikidebia_validator.validator import validate_package
    checkpoint = _classification_checkpoint(tmp_path)
    parent = checkpoint / "imports/en/A0002.wiki"
    original = parent.read_text().replace("page=Existing justification",
        "page=Existing_argument_1|displayed-title=Preserve label|warnings=Preserve warning")
    original = original.replace("|sections=Politics", "|sections=Politics, Society\n|keywords=communism, equality")
    parent.write_text(original, encoding="utf-8")
    provenance_path = checkpoint / "data/import_provenance.json"
    provenance = json.loads(provenance_path.read_text())
    provenance["existing_english_pages"][1]["sha256"] = remote.sha256_file(parent)
    remote.write_json(provenance_path, provenance)
    manifest_path = checkpoint / "manifest.json"
    manifest = json.loads(manifest_path.read_text())
    manifest["pages"][0]["canonical_title"] = "Titre français corrigé"
    remote.write_json(manifest_path, manifest)
    review = remote.prepare_reconstructed_english_delta(checkpoint)
    assert "A0002" not in {row["page_id"] for row in review["pages"]}
    review["pages"][0]["title_correction"]["review"].update(
        decision="approved", new_title="Corrected argument title", note="Clarify proposition.")
    projection = tmp_path / "projection"
    result = remote.render_reconstructed_classification_delta(checkpoint, review, projection)
    assert result["pages"] == 2
    package = json.loads((projection / "manifest.json").read_text())
    row = next(row for row in package["pages"] if row["page_id"] == "A0002")
    output = projection / row["file_path"]
    assert row["changed_fields"] == ["justifications"]
    assert row["link_retargets"][0]["page_id"] == "A0001"
    assert output.read_text() == original.replace("Existing_argument_1", "Corrected argument title")
    assert not validate_package(projection, scopes=["editorial-delta"]).errors
    output.write_text(output.read_text().replace("Preserve label", "Unreviewed label"), encoding="utf-8")
    row["sha256"] = remote.sha256_file(output)
    remote.write_json(projection / "manifest.json", package)
    assert validate_package(projection, scopes=["editorial-delta"]).errors


def test_rename_link_dependencies_defer_and_resume_only_affected_pages(tmp_path):
    import pytest
    publisher, writer, adapter, original, _ = _classification_writer(
        tmp_path, conflict=False, english_only=True, rename=True, retarget=True)
    parent = adapter.pages[("en", "Existing argument 2")]
    adapter.pages[("en", "Existing argument 3")] = (43, original)
    plan = writer.build_plan()
    assert [action["page_id"] for action in plan["actions"]] == ["A0001", "A0002", "A0003"]
    target = (501, "{{Argument|summary=Independent human page}}")
    adapter.pages[("en", "Corrected argument title")] = target
    with pytest.raises(publisher.PartialPublicationError) as caught:
        writer.publish(plan=plan, confirmation=plan["plan_sha256"])
    assert set(caught.value.deferred_page_ids) == {"A0001", "A0002"}
    assert adapter.pages[("en", "Existing argument 2")] == parent
    assert adapter.pages[("en", "Corrected argument title")] == target
    assert "Existing English summary" in adapter.pages[("en", "Existing argument 3")][1]
    fresh = writer.build_plan()
    assert [row["page_id"] for row in fresh["actions"]] == ["A0003"]
    assert {row["page_id"] for row in fresh["deferred_actions"]} == {"A0001", "A0002"}
    del adapter.pages[("en", "Corrected argument title")]
    result = writer.publish(plan=plan, confirmation=plan["plan_sha256"])
    assert result["moved"] == 1
    assert result["updated"] == 1
    assert result["skipped"] == 1
    assert len(adapter.move_calls) == 1
    text = adapter.pages[("en", "Existing argument 2")][1]
    assert "|page=Corrected argument title|displayed-title=Preserved label|warnings=Preserved warning" in text
    assert "Existing English summary" in text
    assert writer.publish(plan=plan, confirmation=plan["plan_sha256"])["skipped"] == 3
    assert len(adapter.move_calls) == 1


def _bilingual_rename_projection(tmp_path, *, english_only=False):
    checkpoint = _classification_checkpoint(tmp_path)
    provenance_path = checkpoint / "data/import_provenance.json"
    provenance = json.loads(provenance_path.read_text())
    manifest_path = checkpoint / "manifest.json"
    manifest = json.loads(manifest_path.read_text())
    for i, row in enumerate(provenance["pages"], 1):
        path = checkpoint / row["import_path"]
        if i <= 2:
            text = path.read_text().replace("|rubriques=", "|interlangue={{Lien interlangue\n|langue=en\n|page=Existing_argument_" +
                                            str(i) + "\n}}\n|rubriques=")
            path.write_text(text, encoding="utf-8")
            manifest["pages"][i-1]["canonical_title"] = f"Argument français corrigé {i}"
        row["revision_id"] = 20 + i
        row["sha256"] = remote.sha256_file(path)
    remote.write_json(provenance_path, provenance)
    remote.write_json(manifest_path, manifest)
    review = remote.prepare_reconstructed_english_delta(checkpoint, english_only=english_only)
    for i in (1, 2):
        row = next(row for row in review["pages"] if row["page_id"] == f"A{i:04d}")
        row["title_correction"]["review"].update(
            decision="approved", new_title=f"Corrected argument title {i}", note="Clarify proposition.")
    projection = tmp_path / "projection"
    result = remote.render_reconstructed_classification_delta(checkpoint, review, projection, english_only=english_only)
    return checkpoint, projection, result


def test_bilingual_rename_projects_only_existing_french_interlanguage_links(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(SCRIPTS.parents[1] / "validator/src"))
    from wikidebia_validator.validator import validate_package
    checkpoint, projection, result = _bilingual_rename_projection(tmp_path)
    assert result["pages"] == 4
    package = json.loads((projection / "manifest.json").read_text())
    french = [row for row in package["pages"] if row["language"] == "fr"]
    assert {row["canonical_title"] for row in french} == {"Argument français corrigé 1", "Argument français corrigé 2"}
    assert all(row["changed_fields"] == ["interlangue"] for row in french)
    row = french[0]
    output = projection / row["file_path"]
    original = (checkpoint / "imports/fr/A0001.wiki").read_text()
    assert output.read_text() == original.replace("Existing_argument_1", "Corrected argument title 1")
    assert not validate_package(projection, scopes=["editorial-delta"]).errors
    output.write_text(output.read_text().replace("Un résumé français", "Un changement non examiné"), encoding="utf-8")
    row["sha256"] = remote.sha256_file(output)
    remote.write_json(projection / "manifest.json", package)
    assert validate_package(projection, scopes=["editorial-delta"]).errors


def test_english_only_rename_never_projects_french_retargets(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(SCRIPTS.parents[1] / "validator/src"))
    from wikidebia_validator.validator import validate_package
    _, projection, result = _bilingual_rename_projection(tmp_path, english_only=True)
    package = json.loads((projection / "manifest.json").read_text())
    assert result["pages"] == 2
    assert {row["language"] for row in package["pages"]} == {"en"}
    assert package["publication_scope"]["editorial_scope"] == "en"
    assert not validate_package(projection, scopes=["editorial-delta"]).errors


def test_bilingual_rename_publishes_independent_french_link_and_resumes_conflict(tmp_path):
    import pytest
    from test_wikidebia_publish import FakeAdapter, module as publisher
    checkpoint, projection, _ = _bilingual_rename_projection(tmp_path)
    validator = SCRIPTS.parents[1] / "validator"
    config = {
        "project_root": str(tmp_path), "corpus_root": str(projection), "debate_id": "debat_test",
        "publication_profile": publisher.DIRECT_INTERLANGUAGE_PROFILE,
        "validator": {"command": [sys.executable, str(validator / "scripts/wikidebia_validate.py"), "validate"],
                      "scopes": ["editorial-delta"], "fingerprint_path": str(validator), "max_warnings": 0},
        "sites": {lang: {"code": lang, "expected_user": "ChatGPT"} for lang in ("fr", "en")},
        "logs_dir": str(tmp_path / "logs"), "change_tags": ["chatgpt"],
        "verification_attempts": 1, "verification_delay_seconds": 0, "write_delay_seconds": 0,
        "operation": {"id": "workflow_editorial_update_en", "kind": "full_page", "languages": ["en", "fr"],
                      "page_types": ["argument", "debate"], "create_missing": False, "update_existing": True,
                      "source_path_field": "file_path", "edit_summaries": {"en": "Editorial correction", "fr": "Actualisation du lien"}},
    }
    config_path = tmp_path / "config.json"
    remote.write_json(config_path, config)
    live_pages = {}
    for i in (1, 2):
        pid = f"A{i:04d}"
        original_fr = (checkpoint / f"imports/fr/{pid}.wiki").read_text()
        # The French checkpoint may have published unrelated changes since import.
        live_pages["fr", f"Argument français corrigé {i}"] = (
            60+i, original_fr.replace("Un résumé français", "Résumé français revu"))
        live_pages["en", f"Existing argument {i}"] = (
            40+i, (checkpoint / f"imports/en/{pid}.wiki").read_text())
    adapter = FakeAdapter(live_pages)
    adapter.user_rights = lambda: {"move", "edit"}
    moved = []

    def move_page(*, old_title, new_title, reason, expected_user, leave_redirect):
        assert adapter.language == "en" and leave_redirect and expected_user == "ChatGPT"
        old, new = ("en", old_title), ("en", new_title)
        assert old in adapter.pages and new not in adapter.pages
        adapter.pages[new] = adapter.pages.pop(old)
        adapter.next_revision += 1
        adapter.pages[old] = (adapter.next_revision, update.redirect_text("en", new_title))
        moved.append(old_title)

    adapter.move_page = move_page
    writer = publisher.GenericPublisher(config, adapter, config_path)
    plan = writer.build_plan()
    assert [(a["language"], a["operation"]) for a in plan["actions"]] == [
        ("en", "move"), ("en", "move"), ("fr", "update"), ("fr", "update")]
    target = ("en", "Corrected argument title 1")
    adapter.pages[target] = (501, "{{Argument|summary=Independent human page}}")
    with pytest.raises(publisher.PartialPublicationError) as caught:
        writer.publish(plan=plan, confirmation=plan["plan_sha256"])
    assert caught.value.deferred_page_ids == ("A0001",)
    assert adapter.pages["fr", "Argument français corrigé 1"] == live_pages["fr", "Argument français corrigé 1"]
    assert adapter.pages["fr", "Argument français corrigé 2"][1] == (
        live_pages["fr", "Argument français corrigé 2"][1].replace("Existing_argument_2", "Corrected argument title 2"))
    assert moved == ["Existing argument 2"]
    del adapter.pages[target]
    result = writer.publish(plan=plan, confirmation=plan["plan_sha256"])
    assert result == {"created": 0, "updated": 1, "skipped": 2, "moved": 1}
    assert adapter.pages["fr", "Argument français corrigé 1"][1] == (
        live_pages["fr", "Argument français corrigé 1"][1].replace("Existing_argument_1", "Corrected argument title 1"))
    assert moved == ["Existing argument 2", "Existing argument 1"]
    assert writer.publish(plan=plan, confirmation=plan["plan_sha256"])["skipped"] == 4
    assert len(moved) == 2


def test_existing_french_interlanguage_retarget_never_creates_or_overwrites_a_link():
    import pytest
    old, new = "Old argument", "Corrected argument"
    before = "{{Argument|résumé=Preserve|interlangue={{Lien interlangue|langue=en|page=Old_argument}}}}\n"
    after = update.retarget_existing_french_interlanguage(before, "argument", old, new)
    assert after == before.replace("Old_argument", new)
    assert update.retarget_existing_french_interlanguage(after, "argument", old, new) == after
    with pytest.raises(update.UpdateError):
        update.retarget_existing_french_interlanguage("{{Argument|résumé=Preserve}}", "argument", old, new)
    with pytest.raises(update.UpdateError):
        update.retarget_existing_french_interlanguage(before.replace("Old_argument", "Independent target"),
                                                      "argument", old, new)


def _quote_link_delta_fixture(tmp_path, *, english_only=False):
    checkpoint = _classification_checkpoint(tmp_path)
    old, new = "https://example.org/quote-old", "https://example.org/quote-new"
    fr_path = checkpoint / "imports/fr/A0001.wiki"
    fr_after = checkpoint / "output/fr/A0001.wiki"
    en_path = checkpoint / "imports/en/A0001.wiki"
    fr = fr_path.read_text().replace("|rubriques=", "|citations={{Citation|citation=Passage historique|auteurs=Nom|lien=" + old +
        "}}\n|rubriques=")
    en = en_path.read_text().replace("{{Quote|quote=Preserve this quotation}}",
        "{{Quote|quote=Preserve this quotation|authors=Name|link=" + old +
        "}}{{Quote|quote=Independent quotation|link=https://example.net/independent}}")
    fr_path.write_text(fr, encoding="utf-8")
    fr_after.write_text(fr if english_only else fr.replace(old, new), encoding="utf-8")
    en_path.write_text(en, encoding="utf-8")
    manifest = json.loads((checkpoint / "manifest.json").read_text())
    manifest["pages"][0]["sha256"] = remote.sha256_file(fr_after)
    remote.write_json(checkpoint / "manifest.json", manifest)
    provenance = json.loads((checkpoint / "data/import_provenance.json").read_text())
    provenance["existing_english_pages"][0]["sha256"] = remote.sha256_file(en_path)
    for row in provenance["pages"]:
        row["sha256"] = remote.sha256_file(checkpoint / row["import_path"])
    remote.write_json(checkpoint / "data/import_provenance.json", provenance)
    return checkpoint, old, new, en


def test_quote_link_delta_needs_specific_consent_and_preserves_every_other_quote_byte(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(SCRIPTS.parents[1] / "validator/src"))
    from wikidebia_validator.validator import validate_package
    checkpoint, old, new, en = _quote_link_delta_fixture(tmp_path)
    review = remote.prepare_reconstructed_english_delta(checkpoint)
    row = review["pages"][0]
    context = row["reference_corrections"]["quotes"]
    assert context["expected_replacements"] == [{"old": old, "new": new}]
    context["review"].update(decision="approved", note="Reviewed identical quotation in the corrected source.")
    refused = tmp_path / "refused"
    assert remote.render_reconstructed_classification_delta(checkpoint, review, refused)["pages"] == 0
    context["review"]["citation_change_authorization"] = {
        "decision": "explicit_user_request", "action": "edit",
        "instruction": "Test fixture: correct only this quotation source URL."}
    projection = tmp_path / "projection"
    assert remote.render_reconstructed_classification_delta(checkpoint, review, projection)["pages"] == 1
    output = projection / "output/en/A0001.wiki"
    assert output.read_text() == en.replace(old, new)
    assert not validate_package(projection, scopes=["editorial-delta"]).errors
    manifest = json.loads((projection / "manifest.json").read_text())
    assert manifest["pages"][0]["edit_summary"].startswith("Corrected 1 quotation source URL")
    auth = manifest["pages"][0].pop("citation_change_authorization")
    remote.write_json(projection / "manifest.json", manifest)
    assert validate_package(projection, scopes=["editorial-delta"]).errors
    manifest["pages"][0]["citation_change_authorization"] = auth
    output.write_text(output.read_text().replace("authors=Name", "authors=Other name"), encoding="utf-8")
    manifest["pages"][0]["sha256"] = remote.sha256_file(output)
    remote.write_json(projection / "manifest.json", manifest)
    assert validate_package(projection, scopes=["editorial-delta"]).errors


def test_english_only_quote_review_is_optional_and_does_not_block_independent_classification(tmp_path):
    checkpoint, old, new, en = _quote_link_delta_fixture(tmp_path, english_only=True)
    review = remote.prepare_reconstructed_english_delta(checkpoint, english_only=True)
    row = review["pages"][0]
    context = row["reference_corrections"]["quotes"]
    assert context["review"]["decision"] == "not_requested"
    assert "quotes" not in row["en_findings"]
    row["classification"]["review"].update(decision="approved", keywords=["communism", "equality"],
                                          note="Reviewed concepts.")
    projection = tmp_path / "projection"
    result = remote.render_reconstructed_classification_delta(checkpoint, review, projection, english_only=True)
    assert result["pages"] == 1
    assert update.changed_top_level_parameters(en, (projection / "output/en/A0001.wiki").read_text(),
                                               "en", "argument") == ["keywords", "sections"]
    assert not any("quotes" in finding.get("fields", []) or "quotes" in finding.get("en_fields", [])
                   for finding in result["deferred"])
    context["review"].update(decision="approved", replacements=[{"old": old, "new": new}],
                             note="Reviewed URL.", citation_change_authorization={
                                 "decision": "explicit_user_request", "action": "edit",
                                 "instruction": "Test fixture: correct only this quotation source URL."})
    assert remote.render_reconstructed_classification_delta(checkpoint, review, tmp_path / "approved",
                                                             english_only=True)["pages"] == 1
    assert "|link=" + new in (tmp_path / "approved/output/en/A0001.wiki").read_text()


def _reference_metadata_fixture(tmp_path, *, english_only=False):
    checkpoint, old, new, en = _reference_delta_fixture(tmp_path, english_only=True)
    target = checkpoint / "output/fr/A0001.wiki"
    text = target.read_text()
    if not english_only:
        target.write_text(text.replace("auteurs=Nom", "auteurs=Nom corrigé"), encoding="utf-8")
    manifest = json.loads((checkpoint / "manifest.json").read_text())
    manifest["pages"][0]["sha256"] = remote.sha256_file(target)
    remote.write_json(checkpoint / "manifest.json", manifest)
    return checkpoint, old, en


def test_reference_metadata_review_preserves_link_and_other_historical_fields(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(SCRIPTS.parents[1] / "validator/src"))
    from wikidebia_validator.validator import validate_package
    checkpoint, link, en = _reference_metadata_fixture(tmp_path)
    review = remote.prepare_reconstructed_english_delta(checkpoint)
    row = review["pages"][0]
    context = row["reference_corrections"]["webliography"]
    assert context["metadata_required"]
    assert context["metadata_candidates"] == [{"link": link, "parameter": "authors", "old": "Name",
                                               "fr_before": "Nom", "fr_after": "Nom corrigé"}]
    context["review"].update(decision="approved", note="Reviewed the corrected author credit.",
                             metadata_replacements=[{"link": link, "parameter": "authors",
                                                     "old": "Name", "new": "Corrected Name"}])
    projection = tmp_path / "projection"
    result = remote.render_reconstructed_classification_delta(checkpoint, review, projection)
    assert result["pages"] == 1
    output = projection / "output/en/A0001.wiki"
    assert output.read_text() == en.replace("authors=Name", "authors=Corrected Name")
    assert not validate_package(projection, scopes=["editorial-delta"]).errors
    manifest = json.loads((projection / "manifest.json").read_text())
    assert manifest["pages"][0]["edit_summary"].startswith("Corrected reference metadata (authors)")
    output.write_text(output.read_text().replace("Historical site", "Another site"), encoding="utf-8")
    manifest["pages"][0]["sha256"] = remote.sha256_file(output)
    remote.write_json(projection / "manifest.json", manifest)
    assert validate_package(projection, scopes=["editorial-delta"]).errors


def test_reference_metadata_english_only_refuses_role_labels_without_blocking_classification(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(SCRIPTS.parents[1] / "validator/src"))
    from wikidebia_validator.validator import validate_package
    checkpoint, link, en = _reference_metadata_fixture(tmp_path, english_only=True)
    review = remote.prepare_reconstructed_english_delta(checkpoint, english_only=True)
    row = review["pages"][0]
    context = row["reference_corrections"]["webliography"]
    assert not context["metadata_required"]
    context["review"].update(decision="approved", note="Reviewed author credits.",
                             metadata_replacements=[{"link": link, "parameter": "authors", "old": "Name",
                                                     "new": "First Author, Second Author"}])
    projection = tmp_path / "projection"
    assert remote.render_reconstructed_classification_delta(checkpoint, review, projection, english_only=True)["pages"] == 1
    assert (projection / "output/en/A0001.wiki").read_text() == en.replace("authors=Name", "authors=First Author, Second Author")
    assert not validate_package(projection, scopes=["editorial-delta"]).errors
    context["review"]["metadata_replacements"][0]["new"] = "First Author (ed.)"
    row["classification"]["review"].update(decision="approved", keywords=["communism", "equality"],
                                          note="Reviewed concepts.")
    refused = tmp_path / "refused"
    assert remote.render_reconstructed_classification_delta(checkpoint, review, refused, english_only=True)["pages"] == 1
    assert update.changed_top_level_parameters(en, (refused / "output/en/A0001.wiki").read_text(),
                                               "en", "argument") == ["keywords", "sections"]


def _reference_membership_fixture(tmp_path, *, remove=False, english_field=True):
    checkpoint, old, _, en = _reference_delta_fixture(tmp_path, english_only=True)
    target = checkpoint / "output/fr/A0001.wiki"
    text = target.read_text()
    added_link = "https://example.org/new-document"
    if remove:
        text = text.replace("|références-sitographiques={{Référence sitographique|lien=" + old +
                            "|site=Site historique|auteurs=Nom}}\n", "")
    else:
        text = text.replace(
            "|site=Site historique|auteurs=Nom}}", "|site=Site historique|auteurs=Nom}}" +
            "{{Référence sitographique|lien=" + added_link + "|site=New publication}}")
    target.write_text(text, encoding="utf-8")
    manifest = json.loads((checkpoint / "manifest.json").read_text())
    manifest["pages"][0]["sha256"] = remote.sha256_file(target)
    remote.write_json(checkpoint / "manifest.json", manifest)
    if not english_field:
        path = checkpoint / "imports/en/A0001.wiki"
        from wikidebia_publish import remove_parameter
        en = remove_parameter(en, "webliography")
        path.write_text(en, encoding="utf-8")
        provenance = json.loads((checkpoint / "data/import_provenance.json").read_text())
        provenance["existing_english_pages"][0]["sha256"] = remote.sha256_file(path)
        remote.write_json(checkpoint / "data/import_provenance.json", provenance)
    return checkpoint, old, added_link, en


def test_reference_membership_addition_preserves_existing_references_and_quotes(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(SCRIPTS.parents[1] / "validator/src"))
    from wikidebia_validator.validator import validate_package
    checkpoint, old, link, en = _reference_membership_fixture(tmp_path)
    review = remote.prepare_reconstructed_english_delta(checkpoint)
    context = review["pages"][0]["reference_corrections"]["webliography"]
    assert context["membership"]["added"][0]["link"] == link
    context["review"].update(decision="approved", note="Reviewed the added publication.",
                             additions=[{"link": link, "site": "New publication"}])
    projection = tmp_path / "projection"
    assert remote.render_reconstructed_classification_delta(checkpoint, review, projection)["pages"] == 1
    output = projection / "output/en/A0001.wiki"
    assert output.read_text() == en.replace(
        "|site=Independent}}", "|site=Independent}}{{Web reference|link=" + link + "|site=New publication}}")
    assert not validate_package(projection, scopes=["editorial-delta"]).errors
    manifest = json.loads((projection / "manifest.json").read_text())
    assert manifest["pages"][0]["edit_summary"].startswith("Added 1 reviewed reference")
    output.write_text(output.read_text().replace("site=Independent", "site=Changed"), encoding="utf-8")
    manifest["pages"][0]["sha256"] = remote.sha256_file(output)
    remote.write_json(projection / "manifest.json", manifest)
    assert validate_package(projection, scopes=["editorial-delta"]).errors


def test_reference_membership_adds_missing_field_and_requires_specific_removal_request(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(SCRIPTS.parents[1] / "validator/src"))
    from wikidebia_validator.validator import validate_package
    from wikidebia_publish import extract_parameter
    add_root = tmp_path / "add"
    add_root.mkdir()
    checkpoint, old, link, en = _reference_membership_fixture(add_root, english_field=False)
    review = remote.prepare_reconstructed_english_delta(checkpoint)
    context = review["pages"][0]["reference_corrections"]["webliography"]
    context["review"].update(decision="approved", note="Reviewed new publication.",
                             additions=[{"link": link, "site": "New publication"}])
    projection = add_root / "projection"
    assert remote.render_reconstructed_classification_delta(checkpoint, review, projection)["pages"] == 1
    assert extract_parameter((projection / "output/en/A0001.wiki").read_text(), "webliography") == (
        "{{Web reference|link=" + link + "|site=New publication}}")
    assert not validate_package(projection, scopes=["editorial-delta"]).errors
    remove_root = tmp_path / "remove"
    remove_root.mkdir()
    checkpoint, old, link, en = _reference_membership_fixture(remove_root, remove=True)
    review = remote.prepare_reconstructed_english_delta(checkpoint)
    context = review["pages"][0]["reference_corrections"]["webliography"]
    context["review"].update(decision="approved", note="Reviewed removal.", removals=[{"link": old}])
    assert remote.render_reconstructed_classification_delta(checkpoint, review, remove_root / "refused")["pages"] == 0
    context["review"]["removals"][0]["instruction"] = "Test fixture: remove only the named reference."
    projection = remove_root / "projection"
    assert remote.render_reconstructed_classification_delta(checkpoint, review, projection)["pages"] == 1
    output = projection / "output/en/A0001.wiki"
    assert output.read_text() == en.replace(
        "{{Web reference|link=" + old + "|site=Historical site|authors=Name|warnings=Preserve}}", "")
    assert not validate_package(projection, scopes=["editorial-delta"]).errors
    manifest = json.loads((projection / "manifest.json").read_text())
    manifest["pages"][0]["reference_edits"]["webliography"]["removals"][0].pop("instruction")
    remote.write_json(projection / "manifest.json", manifest)
    assert validate_package(projection, scopes=["editorial-delta"]).errors


def test_reference_membership_english_only_removes_last_reference_and_overlays_live_summary(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(SCRIPTS.parents[1] / "validator/src"))
    from wikidebia_validator.validator import validate_package
    from wikidebia_publish import GenericPublisher, remove_parameter
    checkpoint, old, _, en = _reference_delta_fixture(tmp_path, english_only=True)
    path = checkpoint / "imports/en/A0001.wiki"
    en = en.replace("{{Web reference|link=https://example.net/independent|site=Independent}}", "")
    path.write_text(en, encoding="utf-8")
    provenance_path = checkpoint / "data/import_provenance.json"
    provenance = json.loads(provenance_path.read_text())
    provenance["existing_english_pages"][0]["sha256"] = remote.sha256_file(path)
    remote.write_json(provenance_path, provenance)
    review = remote.prepare_reconstructed_english_delta(checkpoint, english_only=True)
    context = review["pages"][0]["reference_corrections"]["webliography"]
    context["review"].update(decision="approved", note="Specific editorial removal request.",
                             removals=[{"link": old, "instruction": "Test fixture: remove the named reference."}])
    projection = tmp_path / "projection"
    result = remote.render_reconstructed_classification_delta(checkpoint, review, projection, english_only=True)
    assert result["pages"] == 1
    manifest = json.loads((projection / "manifest.json").read_text())
    row = manifest["pages"][0]
    proposed = (projection / row["file_path"]).read_text()
    assert proposed == remove_parameter(en, "webliography")
    assert not validate_package(projection, scopes=["editorial-delta"]).errors
    writer = object.__new__(GenericPublisher)
    writer.root = projection
    live = en.replace("Historical English summary", "Independent human wording")
    desired = writer._editorial_delta_overlay(row, proposed, live)
    assert desired == remove_parameter(live, "webliography")
    assert writer._editorial_delta_overlay(row, proposed, desired) == desired


def _missing_translation_checkpoint(tmp_path):
    root = _classification_checkpoint(tmp_path)
    provenance_path = root / "data/import_provenance.json"
    provenance = json.loads(provenance_path.read_text())
    manifest_path = root / "manifest.json"
    manifest = json.loads(manifest_path.read_text())
    provenance["existing_english_pages"] = [row for row in provenance["existing_english_pages"]
                                            if row["page_id"] == "A0002"]
    fr_debate = ("{{Débat|sujet=Débat test|introduction=Introduction historique"
                 "|arguments-pour={{Argument pour|page=Argument 1|titre-affiché=Premier contexte}}"
                 "|rubriques=Politique, Société|mots-clés=communisme, égalité"
                 "|interlangue={{Lien interlangue|langue=en|page=Existing debate}}}}")
    en_debate = ("{{Debate|topic=Test|introduction=Preserve the historical debate"
                 "|pro-arguments={{Pro argument|page=Independent argument|displayed-title=Independent wording}}"
                 "|sections=Politics, Society|keywords=communism, equality}}")
    for rel, text in (("imports/fr/debate.wiki", fr_debate), ("output/fr/debate.wiki", fr_debate),
                      ("imports/en/debate.wiki", en_debate)):
        (root / rel).write_text(text, encoding="utf-8")
    provenance["pages"].append({"kind": "debate", "page_id": None, "canonical_title": "Débat test",
                                "import_path": "imports/fr/debate.wiki",
                                "sha256": remote.sha256_file(root / "imports/fr/debate.wiki")})
    provenance["existing_english_pages"].append({"kind": "debate", "page_id": None,
        "canonical_title": "Existing debate", "revision_id": 88, "import_path": "imports/en/debate.wiki",
        "sha256": remote.sha256_file(root / "imports/en/debate.wiki")})
    manifest["pages"].append({"language": "fr", "page_type": "debate", "page_id": "debat_test",
        "canonical_title": "Débat test", "file_path": "output/fr/debate.wiki",
        "sha256": remote.sha256_file(root / "output/fr/debate.wiki")})
    for i, relation in ((1, "|objections={{Objection|page=Argument 3|titre-affiché=Autre contexte}}"),
                        (2, "|justifications={{Justification|page=Argument 1|titre-affiché=Contexte du parent}}")):
        pid = f"A{i:04d}"
        for prefix in ("imports/fr", "output/fr"):
            path = root / f"{prefix}/{pid}.wiki"
            path.write_text(path.read_text().replace("|rubriques=", relation + "\n|rubriques="), encoding="utf-8")
        manifest["pages"][i-1]["sha256"] = remote.sha256_file(root / f"output/fr/{pid}.wiki")
    for row in provenance["pages"]:
        row["sha256"] = remote.sha256_file(root / row["import_path"])
    remote.write_json(provenance_path, provenance)
    remote.write_json(manifest_path, manifest)
    remote.write_json(root / "data/registre_debat.json", {"graph": {
        "nodes": [{"id": f"A{i:04d}", "status": "active"} for i in range(1, 4)],
        "occurrences": [{"node_id": "A0001", "depth": 1, "branch": "pro"},
                        {"node_id": "A0002", "depth": 1, "branch": "con"}],
        "edges": [{"parent_node_id": "A0002", "child_node_id": "A0001",
                   "relation": "justification", "status": "active"},
                  {"parent_node_id": "A0001", "child_node_id": "A0003",
                   "relation": "objection", "status": "active"}]}})
    return root


def test_reconstructed_missing_translations_reuse_existing_parents_and_keep_placements(tmp_path):
    root = _missing_translation_checkpoint(tmp_path)
    before = remote.full_tree_sha256(root)
    report = remote.prepare_reconstructed_english_delta(root)
    scope = report["missing_translation_scope"]
    assert scope["status"] == "insertion_context_prepared"
    assert scope["publication_authorized"] is False
    assert scope["debate_anchor"]["title"] == "Existing debate"
    assert scope["debate_anchor"]["revision_id"] == 88
    assert scope["debate_anchor"]["sha256"] == remote.sha256_file(root / "imports/en/debate.wiki")
    assert set(scope["existing_parents"]) == {"debat_test", "A0002"}
    first, third = scope["arguments"]
    assert [first["page_id"], third["page_id"]] == ["A0001", "A0003"]
    assert {(p["parent_id"], p["en_field"], p["fr_label"], p["mode"]) for p in first["incoming"]} == {
        ("debat_test", "pro-arguments", "Premier contexte", "existing_parent"),
        ("A0002", "justifications", "Contexte du parent", "existing_parent")}
    assert first["outgoing"][0]["child_id"] == "A0003"
    assert first["outgoing"][0]["mode"] == "child_translation"
    assert third["incoming"][0]["mode"] == "parent_translation"
    assert scope["deferred"] == []
    assert remote.full_tree_sha256(root) == before
    assert "missing_translation_scope" not in remote.prepare_reconstructed_english_delta(
        root, english_only=True)


def test_reconstructed_insertion_does_not_reuse_ambiguous_or_changed_parent(tmp_path):
    root = _missing_translation_checkpoint(tmp_path)
    (root / "imports/en/A0002.wiki").write_text("Changed since extraction", encoding="utf-8")
    scope = remote.prepare_reconstructed_english_delta(root)["missing_translation_scope"]
    assert scope["status"] == "insertion_context_partial"
    assert set(scope["existing_parents"]) == {"debat_test"}
    assert [(row["page_id"], row.get("parent_id")) for row in scope["deferred"]] == [("A0001", "A0002")]
    assert scope["arguments"][1]["incoming"][0]["mode"] == "parent_translation"
    provenance_path = root / "data/import_provenance.json"
    provenance = json.loads(provenance_path.read_text())
    provenance["existing_english_pages"].append({
        **provenance["existing_english_pages"][0], "canonical_title": "Competing title"})
    remote.write_json(provenance_path, provenance)
    report = remote.prepare_reconstructed_english_delta(root)
    assert next(row for row in report["pages"] if row["page_id"] == "A0002")["status"] == "correspondence_review"
    scope = report["missing_translation_scope"]
    assert set(scope["existing_parents"]) == {"debat_test"}
    assert scope["arguments"][0]["incoming"][0]["parent_id"] == "debat_test"


def test_insertion_relations_reuse_ordinary_relation_editor(tmp_path):
    root = _missing_translation_checkpoint(tmp_path)
    before = remote.full_tree_sha256(root)
    prepared = remote.prepare_reconstructed_insertion_relations(root, {"A0001": "New English argument"})
    assert set(prepared["parents"]) == {"debat_test", "A0002"}
    assert prepared["translated_titles"] == {"A0001": "New English argument"}
    assert prepared["publication_authorized"] is False
    assert prepared["remote_write_performed"] is False
    for parent_id, parent in prepared["parents"].items():
        context = parent["relation_corrections"]
        field = context["fields"][0]
        label = "First context" if parent_id == "debat_test" else "Parent context"
        assert field["operations"][0]["fr_after"]["label"] in ("Premier contexte", "Contexte du parent")
        text = (root / parent["import_path"]).read_text()
        decision = {"labels": {field["en_field"]: {"New English argument": label}}}
        proposed = remote._apply_reviewed_relation_edits(text, parent["page_type"], context, decision)
        assert "page=New English argument|displayed-title=" + label in proposed
        assert update.changed_top_level_parameters(text, proposed, "en", parent["page_type"]) == [field["en_field"]]
        if parent_id == "debat_test":
            assert "Independent argument|displayed-title=Independent wording" in proposed
        assert remote._apply_reviewed_relation_edits(proposed, parent["page_type"], context, decision) == proposed
    assert remote.full_tree_sha256(root) == before


def test_insertion_relations_defer_bad_parent_but_keep_translation_and_other_placement(tmp_path):
    root = _missing_translation_checkpoint(tmp_path)
    (root / "imports/en/A0002.wiki").write_text("Changed since extraction", encoding="utf-8")
    scope = remote.prepare_reconstructed_english_delta(root)["missing_translation_scope"]
    assert scope["translation_candidate_ids"] == ["A0001", "A0003"]
    result = remote.prepare_reconstructed_insertion_relations(root, {"A0001": "New English argument"})
    assert set(result["parents"]) == {"debat_test"}
    assert result["translated_titles"] == {"A0001": "New English argument"}
    assert any(row["page_id"] == "A0001" and row.get("parent_id") == "A0002"
               for row in result["deferred"])


def test_insertion_relations_preserve_existing_label_and_reject_title_collisions(tmp_path):
    root = _missing_translation_checkpoint(tmp_path)
    path = root / "imports/en/debate.wiki"
    text = path.read_text().replace("Independent wording}}", "Independent wording}}{{Pro argument|page=New English argument|displayed-title=Historical contextual label}}")
    path.write_text(text, encoding="utf-8")
    provenance_path = root / "data/import_provenance.json"
    provenance = json.loads(provenance_path.read_text())
    next(row for row in provenance["existing_english_pages"] if row["kind"] == "debate")["sha256"] = remote.sha256_file(path)
    remote.write_json(provenance_path, provenance)
    result = remote.prepare_reconstructed_insertion_relations(root, {"A0001": "New English argument"})
    assert set(result["parents"]) == {"A0002"}
    assert result["already_linked"] == [{"page_id": "A0001", "parent_id": "debat_test", "en_field": "pro-arguments"}]
    assert path.read_text() == text
    collision = remote.prepare_reconstructed_insertion_relations(root, {"A0001": "Existing debate", "A0003": "Another new argument"})
    assert collision["translated_titles"] == {"A0003": "Another new argument"}
    assert any(row["page_id"] == "A0001" and "ambigu" in row["reason"] for row in collision["deferred"])
    duplicate = remote.prepare_reconstructed_insertion_relations(root, {"A0001": "Same title", "A0003": "Same title"})
    assert duplicate["translated_titles"] == {}


def test_reconstructed_parent_preview_only_adds_reviewed_renderable_placements(tmp_path):
    root = _missing_translation_checkpoint(tmp_path)
    before = remote.full_tree_sha256(root)
    placements = remote.prepare_reconstructed_insertion_relations(root, {"A0001": "New English argument"})
    labels = [{"id": "insertion:debat_test:pro-arguments:A0001", "target_node_id": "A0001",
               "translated_text": "The reviewed debate context"}]
    preview = remote.preview_reconstructed_insertion_parents(root, placements, labels, ["A0001"])
    assert [row["page_id"] for row in preview["parents"]] == ["debat_test"]
    parent = preview["parents"][0]
    assert parent["changed_parameters"] == ["pro-arguments"]
    assert parent["inserted_page_ids"] == ["A0001"]
    assert "Preserve the historical debate" in parent["rendered_text"]
    assert "Independent argument|displayed-title=Independent wording" in parent["rendered_text"]
    assert "New English argument|displayed-title=The reviewed debate context" in parent["rendered_text"]
    assert [(row["page_id"], row["parent_id"]) for row in preview["deferred"]] == [("A0001", "A0002")]
    assert preview["publication_authorized"] is False
    assert remote.preview_reconstructed_insertion_parents(root, placements, labels, [])["parents"] == []
    assert remote.full_tree_sha256(root) == before


def test_published_insertions_use_existing_delta_and_preserve_live_relations(tmp_path, monkeypatch):
    import pytest
    monkeypatch.syspath_prepend(str(SCRIPTS.parents[1] / "validator/src"))
    from wikidebia_validator.validator import validate_package
    from wikidebia_publish import GenericPublisher, PageRevisionConflict, sha_text

    root = _missing_translation_checkpoint(tmp_path)
    before = remote.full_tree_sha256(root)
    title = "New English argument"
    target = "{{Argument|summary=Reviewed translation.}}"
    titles = {"A0001": title, "A0003": "Another new argument"}
    labels = [
        {"id": "insertion:debat_test:pro-arguments:A0001", "target_node_id": "A0001",
         "translated_text": "The reviewed debate context"},
        {"id": "insertion:A0002:justifications:A0001", "target_node_id": "A0001",
         "translated_text": "The reviewed parent context"},
    ]
    pair = {
        "fr": {"page_id": "A0001", "language": "fr", "page_type": "argument",
               "canonical_title": "Argument 1"},
        "en": {"page_id": "A0001", "language": "en", "page_type": "argument",
               "canonical_title": title, "publication_sha256": sha_text(target)},
    }
    empty = remote.render_reconstructed_insertion_delta(root, titles, labels, {}, tmp_path / "empty")
    assert empty["pages"] == 0
    assert empty["published_page_ids"] == []

    projection = tmp_path / "projection"
    result = remote.render_reconstructed_insertion_delta(root, titles, labels, {"A0001": pair}, projection)
    assert result["pages"] == 2
    assert result["published_page_ids"] == ["A0001"]
    assert any(row["page_id"] == "A0003" for row in result["deferred"])
    report = validate_package(projection, scopes=["editorial-delta"])
    assert not report.errors
    manifest_path = projection / "manifest.json"
    manifest = json.loads(manifest_path.read_text())
    row = next(row for row in manifest["pages"] if row["page_type"] == "debate")
    edits = row["relation_edits"]
    assert edits["insertion_targets"] == {title: {"page_id": "A0001", "fr_title": "Argument 1",
        "en_title": title, "sha256": sha_text(target)}}
    original = (projection / row["baseline_path"]).read_text()
    proposed = (projection / row["file_path"]).read_text()
    live = original.replace("Preserve the historical debate", "Human introduction").replace(
        "Independent wording}}", "Independent wording}}\n{{Pro argument|page=Human addition|displayed-title=New wording}}")
    writer = object.__new__(GenericPublisher)
    writer.root = projection
    writer.adapter = BatchFakeReadAdapter({("en", title): (101, target)})
    writer.adapter.open_language("en", "bot")
    desired = writer._editorial_delta_overlay(row, proposed, live)
    assert "Human introduction" in desired and "page=Human addition" in desired
    assert "page=Independent argument|displayed-title=Independent wording" in desired
    assert "page=New English argument|displayed-title=The reviewed debate context" in desired
    assert update.changed_top_level_parameters(live, desired, "en", "debate") == ["pro-arguments"]
    assert writer.adapter.batch_calls == [("en", [title])]
    human_label = desired.replace("The reviewed debate context", "Human label")
    writer.adapter.pages.clear()
    assert writer._editorial_delta_overlay(row, proposed, human_label) == human_label
    assert writer.adapter.batch_calls == [("en", [title])]
    with pytest.raises(PageRevisionConflict, match="cible absente ou divergente"):
        writer._editorial_delta_overlay(row, proposed, live)

    # A human correction to the already published translation does not
    # require the original content digest or an additional authorization.
    writer.adapter.pages[("en", title)] = (102, "{{Argument|summary=Improved human wording.}}")
    assert writer._editorial_delta_overlay(row, proposed, live) == desired
    for replacement in ("#REDIRECT [[Other argument]]", "{{Debate|topic=Unrelated}}", "Unstructured text"):
        writer.adapter.pages[("en", title)] = (103, replacement)
        with pytest.raises(PageRevisionConflict):
            writer._editorial_delta_overlay(row, proposed, live)
    assert writer.adapter.write_calls == 0

    edits["insertion_targets"][title]["fr_title"] = "Unrelated French argument"
    remote.write_json(manifest_path, manifest)
    assert validate_package(projection, scopes=["editorial-delta"]).errors
    assert remote.full_tree_sha256(root) == before


def test_append_insertions_preserves_pending_parent_correction_then_reuses_completed_output(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(SCRIPTS.parents[1] / "validator/src"))
    from wikidebia_validator.validator import validate_package
    from wikidebia_publish import sha_text

    root = _missing_translation_checkpoint(tmp_path)
    review = remote.prepare_reconstructed_english_delta(root)
    parent_review = next(row for row in review["pages"] if row["page_id"] == "A0002")
    parent_review["classification"]["review"] = {"decision": "approved",
        "keywords": ["communism", "equality"], "note": "Reviewed equivalent keywords."}
    title = "New English argument"
    titles = {"A0001": title}
    labels = [{"id": "insertion:debat_test:pro-arguments:A0001", "target_node_id": "A0001",
               "translated_text": "The reviewed debate context"},
              {"id": "insertion:A0002:justifications:A0001", "target_node_id": "A0001",
               "translated_text": "The reviewed parent context"}]
    pair = {"A0001": {
        "fr": {"page_id": "A0001", "language": "fr", "page_type": "argument", "canonical_title": "Argument 1"},
        "en": {"page_id": "A0001", "language": "en", "page_type": "argument", "canonical_title": title,
               "publication_sha256": sha_text("{{Argument|summary=Reviewed translation.}}")}}}
    projection = tmp_path / "ordinary"
    ordinary = remote.render_reconstructed_classification_delta(root, review, projection)
    first = remote.append_reconstructed_insertion_delta(root, projection, ordinary, titles, labels, pair)
    manifest = json.loads((projection / "manifest.json").read_text())
    rows = {row["page_id"]: row for row in manifest["pages"]}
    assert set(rows) == {"A0002", "debat_test"}
    assert "insertion_targets" not in (rows["A0002"].get("relation_edits") or {})
    assert "insertion_targets" in rows["debat_test"]["relation_edits"]
    assert any(row["page_id"] == "A0002" and row["reason"] == "insertion_after_ordinary_parent" for row in first["deferred"])
    assert not any(row["page_id"] == "A0001" and row["reason"] == "translation_required" for row in first["deferred"])
    assert not validate_package(projection, scopes=["editorial-delta"]).errors

    corrected = rows["A0002"]
    projection = tmp_path / "next"
    ordinary = remote.render_reconstructed_classification_delta(root, review, projection)
    second = remote.append_reconstructed_insertion_delta(root, projection, ordinary, titles, labels, pair,
        applied_ordinary={"A0002": (corrected["canonical_title"], corrected["sha256"])})
    manifest = json.loads((projection / "manifest.json").read_text())
    rows = {row["page_id"]: row for row in manifest["pages"]}
    assert all("insertion_targets" in row["relation_edits"] for row in rows.values())
    assert not any(row["reason"] == "insertion_after_ordinary_parent" for row in second["deferred"])
    assert not validate_package(projection, scopes=["editorial-delta"]).errors


def test_insertion_reconciliation_clears_only_french_additions_covered_by_translation(tmp_path, monkeypatch):
    from wikidebia_publish import sha_text, remove_parameter, replace_parameter

    root = _missing_translation_checkpoint(tmp_path)
    old = root / "imports/fr/debate.wiki"
    original = old.read_text()
    old.write_text(remove_parameter(original, "arguments-pour"), encoding="utf-8")
    provenance_path = root / "data/import_provenance.json"
    provenance = json.loads(provenance_path.read_text())
    row = next(row for row in provenance["pages"] if row["kind"] == "debate")

    def refresh():
        row["sha256"] = remote.sha256_file(old)
        remote.write_json(provenance_path, provenance)
        return remote.prepare_reconstructed_english_delta(root)

    titles = {"A0001": "New English argument", "A0003": "Another new argument"}
    pairs = {pid: {
        "fr": {"page_id": pid, "language": "fr", "page_type": "argument",
               "canonical_title": "Argument " + str(int(pid[1:]))},
        "en": {"page_id": pid, "language": "en", "page_type": "argument",
               "canonical_title": title, "publication_sha256": sha_text(title)},
    } for pid, title in titles.items()}
    labels = [{"id": "insertion:debat_test:pro-arguments:A0001", "target_node_id": "A0001",
               "translated_text": "The debate context"},
              {"id": "insertion:A0002:justifications:A0001", "target_node_id": "A0001",
               "translated_text": "The parent context"}]
    review = refresh()
    projection = tmp_path / "pure"
    ordinary = remote.render_reconstructed_classification_delta(root, review, projection)
    assert any(row["page_id"] == "debat_test" and "arguments-pour" in row.get("fields", [])
               for row in ordinary["deferred"])
    result = remote.append_reconstructed_insertion_delta(root, projection, ordinary, titles, labels, pairs)
    assert not any(row["page_id"] == "debat_test" and "arguments-pour" in row.get("fields", [])
                   for row in result["deferred"])
    assert result["published_insertion_page_ids"] == ["A0001", "A0003"]
    # A simultaneous French removal still needs independent review.
    old.write_text(replace_parameter(original, "arguments-pour",
        "{{Argument pour|page=Argument 3|titre-affiché=Old placement}}"), encoding="utf-8")
    review = refresh()
    projection = tmp_path / "mixed"
    ordinary = remote.render_reconstructed_classification_delta(root, review, projection)
    result = remote.append_reconstructed_insertion_delta(root, projection, ordinary, titles, labels, pairs)
    assert any(row["page_id"] == "debat_test" and "arguments-pour" in row.get("fields", [])
               for row in result["deferred"])


def test_completed_ordinary_correction_is_not_replayed_after_an_independent_insertion(tmp_path):
    root = _missing_translation_checkpoint(tmp_path)
    review = remote.prepare_reconstructed_english_delta(root)
    parent_review = next(row for row in review["pages"] if row["page_id"] == "A0002")
    parent_review["classification"]["review"] = {"decision": "approved",
        "keywords": ["communism", "equality"], "note": "Reviewed equivalent keywords."}
    projection = tmp_path / "ordinary"
    ordinary = remote.render_reconstructed_classification_delta(root, review, projection)
    manifest = json.loads((projection / "manifest.json").read_text())
    corrected = next(row for row in manifest["pages"] if row["page_id"] == "A0002")
    result = remote.append_reconstructed_insertion_delta(root, projection, ordinary, {}, [], {},
        applied_ordinary={"A0002": (corrected["canonical_title"], corrected["sha256"])})
    assert result["pages"] == 0
    assert {row["page_id"] for row in result["deferred"]} >= {"A0001", "A0003"}
    assert json.loads((projection / "manifest.json").read_text())["pages"] == []


def test_mixed_relation_review_can_finish_before_missing_translation_is_published(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(SCRIPTS.parents[1] / "validator/src"))
    from wikidebia_validator.validator import validate_package
    from wikidebia_publish import sha_text, replace_parameter

    root = _missing_translation_checkpoint(tmp_path)
    fr_before = root / "imports/fr/debate.wiki"
    fr_after = root / "output/fr/debate.wiki"
    en_before = root / "imports/en/debate.wiki"
    fr_before.write_text(replace_parameter(fr_before.read_text(), "arguments-pour",
        "{{Argument pour|page=Argument 2|titre-affiché=Ancien contexte}}"), encoding="utf-8")
    fr_after.write_text(replace_parameter(fr_after.read_text(), "arguments-pour",
        "{{Argument pour|page=Argument 2|titre-affiché=Nouveau contexte}}\n"
        "{{Argument pour|page=Argument 1|titre-affiché=Premier contexte}}"), encoding="utf-8")
    en_before.write_text(replace_parameter(en_before.read_text(), "pro-arguments",
        "{{Pro argument|page=Existing argument 2|displayed-title=Old context}}\n"
        "{{Pro argument|page=Independent argument|displayed-title=Independent wording}}"), encoding="utf-8")
    provenance_path = root / "data/import_provenance.json"
    provenance = json.loads(provenance_path.read_text())
    for collection in ("pages", "existing_english_pages"):
        for row in provenance[collection]:
            row["sha256"] = remote.sha256_file(root / row["import_path"])
    remote.write_json(provenance_path, provenance)
    manifest_path = root / "manifest.json"
    manifest = json.loads(manifest_path.read_text())
    next(row for row in manifest["pages"] if row["page_type"] == "debate")["sha256"] = remote.sha256_file(fr_after)
    remote.write_json(manifest_path, manifest)

    review = remote.prepare_reconstructed_english_delta(root)
    debate = next(row for row in review["pages"] if row["page_id"] == "debat_test")
    context = debate["relation_corrections"]
    operations = context["fields"][0]["operations"]
    assert [(op["kind"], op["en_title"]) for op in operations] == [("relabel", "Existing argument 2")]
    context["review"] = {"decision": "approved", "labels": {"pro-arguments": {
        "Existing argument 2": "New reviewed context"}}, "note": "The existing placement was independently reviewed."}
    first = tmp_path / "ordinary"
    result = remote.render_reconstructed_classification_delta(root, review, first)
    projected = json.loads((first / "manifest.json").read_text())
    ordinary = next(row for row in projected["pages"] if row["page_id"] == "debat_test")
    corrected = (first / ordinary["file_path"]).read_text()
    assert "Existing argument 2|displayed-title=New reviewed context" in corrected
    assert "New English argument" not in corrected
    assert any(row["page_id"] == "A0001" for row in result["deferred"])
    assert not validate_package(first, scopes=["editorial-delta"]).errors

    titles = {"A0001": "New English argument"}
    pairs = {"A0001": {
        "fr": {"page_id": "A0001", "language": "fr", "page_type": "argument",
               "canonical_title": "Argument 1"},
        "en": {"page_id": "A0001", "language": "en", "page_type": "argument",
               "canonical_title": titles["A0001"], "publication_sha256": sha_text(titles["A0001"])}}}
    labels = [{"id": "insertion:debat_test:pro-arguments:A0001", "target_node_id": "A0001",
               "translated_text": "The new placement"}]
    second = tmp_path / "insertion"
    result = remote.render_reconstructed_classification_delta(root, review, second)
    combined = remote.append_reconstructed_insertion_delta(root, second, result, titles, labels, pairs,
        applied_ordinary={"debat_test": (ordinary["canonical_title"], ordinary["sha256"])})
    projected = json.loads((second / "manifest.json").read_text())
    insertion = next(row for row in projected["pages"] if row["page_id"] == "debat_test")
    live, added = remote.overlay_published_translation_insertions(corrected, "debate", insertion["relation_edits"])
    assert added == {"New English argument"}
    assert "Existing argument 2|displayed-title=New reviewed context" in live
    assert "New English argument|displayed-title=The new placement" in live
    assert "Independent argument|displayed-title=Independent wording" in live
    assert not any(row["page_id"] == "debat_test" and row["reason"] == "insertion_after_ordinary_parent"
                   for row in combined["deferred"])
    assert not validate_package(second, scopes=["editorial-delta"]).errors
