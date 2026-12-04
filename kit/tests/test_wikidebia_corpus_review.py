from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
import pytest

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


init = load_module("wikidebia_corpus_init")
review = load_module("wikidebia_corpus_review")
promote = load_module("wikidebia_corpus_promote")
common = sys.modules["wikidebia_corpus_build"]


def _fake_validator(project_root, package, json_output, text_output, *, previous_status=None):
    report = {
        "result": "passed",
        "validator_version": common.VALIDATOR_VERSION,
        "summary": {"errors": 0, "warnings": 0},
        "previous_status": previous_status,
    }
    common.write_json(json_output, report)
    text_output.parent.mkdir(parents=True, exist_ok=True)
    text_output.write_text("Validation de test : RÉUSSIE\n", encoding="utf-8", newline="\n")
    return report


# These unit tests cover the graph-review and promotion state machine. The real
# validator is exercised once in the clean end-to-end bundle verification.
review.run_validator = _fake_validator
promote.run_validator = _fake_validator

# Reuse the extraction fixture already maintained for corpus-init.
from test_wikidebia_corpus_init import make_extraction  # noqa: E402


def make_project(tmp_path: Path) -> tuple[Path, Path]:
    project = tmp_path / "project"
    (project / ".state" / "corpus-builds").mkdir(parents=True)
    validator_source = Path(__file__).resolve().parents[2] / "validator_src"
    # The standalone kit test tree used in the bundle build has validator_src as a sibling.
    if not validator_source.is_dir():
        validator_source = Path(__file__).resolve().parents[2] / "validator"
    (project / "validator").mkdir()
    shutil.copytree(validator_source / "src", project / "validator" / "src")
    source = make_extraction(tmp_path / "source")
    build = project / ".state" / "corpus-builds" / "debat_test"
    init.build_corpus(source, build, debate_id="debat_test", short_code="TEST", scope_summary=None, overwrite=False)
    return project, build


def complete_reviews(build: Path, *, decision: str = "approved") -> str:
    placement_path = build / common.PLACEMENT_REVIEW
    placement = json.loads(placement_path.read_text(encoding="utf-8"))
    for entry in placement["entries"]:
        entry["placement_status"] = "approved"
        entry["direct_fit"] = True
        entry["rationale"] = "Cette occurrence vise exactement sa cible logique immédiate et conserve sa fonction argumentative."
        if entry["declared_depth"] == 1:
            block = entry["main_argument_review"]
            block["direct_answer_to_debate"] = True
            block["autonomous_without_parent"] = True
            block["organizes_distinct_argument_family"] = True
            block["more_general_nonduplicate_parent_available"] = False
            block["principally_supports_or_attacks_specific_argument"] = False
            block["principally_example_or_specialization"] = False
        else:
            entry["subordinate_review"]["parent_is_best_immediate_target"] = True
            entry["subordinate_review"]["relation_to_parent_explicit"] = True
    common.write_json(placement_path, placement)

    envelope_path = build / common.REVIEW_ENVELOPE
    envelope = json.loads(envelope_path.read_text(encoding="utf-8"))
    envelope["decision"] = decision
    envelope["reviewer"] = "Relecteur test"
    envelope["reviewed_at"] = "2026-08-03T19:00:00+00:00"
    envelope["attestations"] = {key: True for key in common.REQUIRED_ATTESTATIONS}
    envelope["blocking_issues"] = [] if decision == "approved" else ["Le graphe doit être repris."]
    envelope["notes"] = "Revue formelle complète du graphe importé."
    common.write_json(envelope_path, envelope)
    return envelope["source_build_sha256"]


def test_prepare_creates_occurrence_ledger_without_changing_status(tmp_path: Path):
    project, build = make_project(tmp_path)
    result = review.make_review_template(build, "debat_test", overwrite=False)
    assert result["status"] == "review_prepared"
    manifest = json.loads((build / "manifest.json").read_text(encoding="utf-8"))
    placement = json.loads((build / common.PLACEMENT_REVIEW).read_text(encoding="utf-8"))
    assert manifest["global_status"] == "graph_draft"
    assert len(placement["entries"]) == 4
    assert {entry["placement_status"] for entry in placement["entries"]} == {"pending"}
    reservation_report = json.loads((build / common.PLACEMENT_RESERVATIONS_JSON).read_text(encoding="utf-8"))
    assert reservation_report["summary"]["total"] == len(placement["entries"])
    assert reservation_report["no_automatic_graph_mutation"] is True
    assert (build / common.PLACEMENT_RESERVATIONS_TXT).is_file()
    assert not (build / "output").exists()


def test_prepare_reuses_only_untouched_matching_template_when_requested(tmp_path: Path):
    _project, build = make_project(tmp_path)
    first = review.make_review_template(build, "debat_test", overwrite=False)

    reused = review.make_review_template(
        build,
        "debat_test",
        overwrite=False,
        reuse_matching=True,
    )

    assert first["source_build_sha256"] == reused["source_build_sha256"]
    assert reused["status"] == "review_reused"


def test_prepare_does_not_reuse_edited_template(tmp_path: Path):
    _project, build = make_project(tmp_path)
    review.make_review_template(build, "debat_test", overwrite=False)
    placement_path = build / common.PLACEMENT_REVIEW
    placement = json.loads(placement_path.read_text(encoding="utf-8"))
    placement["entries"][0]["rationale"] = "édition inachevée"
    common.write_json(placement_path, placement)

    try:
        review.make_review_template(
            build,
            "debat_test",
            overwrite=False,
            reuse_matching=True,
        )
    except common.CorpusBuildError as exc:
        assert "revue préparée existe déjà" in str(exc)
    else:
        raise AssertionError("modèle de revue édité réutilisé silencieusement")


def test_finalize_approved_review_sets_graph_validated_only(tmp_path: Path):
    project, build = make_project(tmp_path)
    review.make_review_template(build, "debat_test", overwrite=False)
    complete_reviews(build)
    result = review.finalize_review(project, build, "debat_test")
    manifest = json.loads((build / "manifest.json").read_text(encoding="utf-8"))
    registry = json.loads((build / "data/registre_debat.json").read_text(encoding="utf-8"))
    assert result["status"] == "approved"
    assert manifest["global_status"] == "graph_validated"
    assert registry["graph"]["lifecycle"]["status"] == "validated"
    assert registry["graph"]["lifecycle"]["locked_at"] is None
    assert manifest["pages"] == []
    assert not (build / "output").exists()
    assert (build / common.PROMOTION_READY).is_file()
    approved_report = json.loads((build / common.PLACEMENT_RESERVATIONS_JSON).read_text(encoding="utf-8"))
    assert approved_report["summary"]["attested_maintains"] == len(
        json.loads((build / common.PLACEMENT_REVIEW).read_text(encoding="utf-8"))["entries"]
    )
    assert approved_report["summary"]["arbitrations"] == 0


def test_finalize_rejects_incomplete_occurrence_review(tmp_path: Path):
    project, build = make_project(tmp_path)
    review.make_review_template(build, "debat_test", overwrite=False)
    complete_reviews(build)
    placement = json.loads((build / common.PLACEMENT_REVIEW).read_text(encoding="utf-8"))
    placement["entries"][0]["direct_fit"] = False
    common.write_json(build / common.PLACEMENT_REVIEW, placement)
    try:
        review.finalize_review(project, build, "debat_test")
    except common.CorpusBuildError as exc:
        assert "Revue incomplète" in str(exc)
    else:
        raise AssertionError("revue de placement incomplète acceptée")
    assert json.loads((build / "manifest.json").read_text())["global_status"] == "graph_draft"


def test_preserved_placements_require_explicit_mode_and_remain_bound_to_public_source(tmp_path: Path):
    project, build = make_project(tmp_path)
    review.make_review_template(build, "debat_test", overwrite=False)
    complete_reviews(build)
    placement_path = build / common.PLACEMENT_REVIEW
    placement = common.load_json(placement_path)
    entry = next(row for row in placement["entries"] if row["declared_depth"] != 1)
    entry.update(placement_status=common.PRESERVED_PLACEMENT, direct_fit=False)
    entry["subordinate_review"]["parent_is_best_immediate_target"] = False
    entry["rationale"] = "Le placement publié est conservé à la demande du propriétaire en vue de la traduction."
    common.write_json(placement_path, placement)

    with pytest.raises(common.CorpusBuildError, match="Revue incomplète"):
        review.finalize_review(project, build, "debat_test")
    finalized = review.finalize_review(project, build, "debat_test", preserve_imported_source=True)
    assert common.load_json(build / common.REVIEW_ENVELOPE)["preserved_placements_sha256"] == common.placement_entries_sha256(placement)
    entry["rationale"] += " Modification postérieure à la revue."
    common.write_json(placement_path, placement)
    with pytest.raises(common.CorpusBuildError, match="placements conservés a changé"):
        promote.promote(project, "debat_test", finalized["review_sha256"])


def test_preservation_rejects_divergent_published_links(tmp_path: Path):
    _, build = make_project(tmp_path)
    from wikidebia_translation_source import verify_imported_graph

    registry = common.load_json(build / "data/registre_debat.json")
    verify_imported_graph(build, registry)
    edge = registry["graph"]["edges"][0]
    edge["relation"] = "objection" if edge["relation"] == "justification" else "justification"
    with pytest.raises(common.CorpusBuildError, match="Liens publiés ou ordre divergents"):
        verify_imported_graph(build, registry)


def test_finalize_rejects_approved_review_with_unapplied_graph_action(tmp_path: Path):
    project, build = make_project(tmp_path)
    review.make_review_template(build, "debat_test", overwrite=False)
    complete_reviews(build)
    placement_path = build / common.PLACEMENT_REVIEW
    placement = json.loads(placement_path.read_text(encoding="utf-8"))
    placement["entries"][0]["correction"] = {
        "action": "merge_redirect",
        "target_node_id": placement["entries"][1]["node_id"],
        "reason": "Ce doublon doit être fusionné avant que le graphe puisse être approuvé.",
    }
    common.write_json(placement_path, placement)

    try:
        review.finalize_review(project, build, "debat_test")
    except common.CorpusBuildError as exc:
        assert "Revue incomplète" in str(exc)
    else:
        raise AssertionError("action structurelle non appliquée acceptée dans une revue approuvée")
    report = json.loads((build / common.REVIEW_REPORT_JSON).read_text(encoding="utf-8"))
    assert any(row["reason"] == "unapplied_graph_action" for row in report["placement_issues"])


def test_graph_review_fingerprint_is_portable_across_sanitized_execution_paths(tmp_path: Path):
    project, build = make_project(tmp_path)
    execution_path = build / "reports/initial_validation_execution.json"
    common.write_json(execution_path, {
        "status": "passed",
        "returncode": 0,
        "stdout": "ok",
        "stderr": "",
        "report_json": str((build / "reports/initial_validation.json").resolve()),
        "report_text": str((build / "reports/initial_validation.txt").resolve()),
    })
    portable_before = common.build_payload_sha256(build)
    legacy_sha = next(
        value for value in common.compatible_legacy_build_payload_sha256s(build)
        if value != portable_before
    )

    review.make_review_template(build, "debat_test", overwrite=False)
    complete_reviews(build)
    envelope_path = build / common.REVIEW_ENVELOPE
    envelope = json.loads(envelope_path.read_text(encoding="utf-8"))
    envelope["source_build_sha256"] = legacy_sha
    common.write_json(envelope_path, envelope)

    execution = json.loads(execution_path.read_text(encoding="utf-8"))
    execution["report_json"] = "reports/initial_validation.json"
    execution["report_text"] = "reports/initial_validation.txt"
    common.write_json(execution_path, execution)
    assert common.build_payload_sha256(build) == portable_before

    result = review.finalize_review(project, build, "debat_test")
    assert result["status"] == "approved"


def test_finalize_rejects_graph_changed_after_prepare(tmp_path: Path):
    project, build = make_project(tmp_path)
    review.make_review_template(build, "debat_test", overwrite=False)
    complete_reviews(build)
    scope = json.loads((build / "scope.json").read_text(encoding="utf-8"))
    scope["scope_summary_fr"] = "Modification postérieure non revue."
    common.write_json(build / "scope.json", scope)
    try:
        review.finalize_review(project, build, "debat_test")
    except common.CorpusBuildError as exc:
        assert "Revue incomplète" in str(exc)
    else:
        raise AssertionError("build modifié après préparation accepté")


def test_rejected_review_stays_graph_draft_and_cannot_promote(tmp_path: Path):
    project, build = make_project(tmp_path)
    review.make_review_template(build, "debat_test", overwrite=False)
    complete_reviews(build, decision="rejected")
    result = review.finalize_review(project, build, "debat_test")
    assert result["status"] == "rejected"
    assert json.loads((build / "manifest.json").read_text())["global_status"] == "graph_draft"
    try:
        promote.promote(project, "debat_test", "0" * 64)
    except common.CorpusBuildError as exc:
        assert "graph_validated" in str(exc)
    else:
        raise AssertionError("build rejeté promu")


def test_atomic_promotion_moves_build_and_writes_external_receipt(tmp_path: Path):
    project, build = make_project(tmp_path)
    review.make_review_template(build, "debat_test", overwrite=False)
    complete_reviews(build)
    review.finalize_review(project, build, "debat_test")
    envelope = json.loads((build / common.REVIEW_ENVELOPE).read_text(encoding="utf-8"))
    result = promote.promote(project, "debat_test", envelope["review_sha256"])
    target = project / "corpus" / "debat_test"
    assert result["status"] == "promoted"
    assert not build.exists()
    assert target.is_dir()
    assert json.loads((target / "manifest.json").read_text())["global_status"] == "graph_validated"
    assert not (target / "output").exists()
    receipt = project / result["receipt"]
    assert receipt.is_file()
    receipt_data = json.loads(receipt.read_text())
    assert receipt_data["atomic_rename"] is True
    assert receipt_data["final_pages_generated"] is False


def test_promotion_refuses_existing_target_and_wrong_confirmation(tmp_path: Path):
    project, build = make_project(tmp_path)
    review.make_review_template(build, "debat_test", overwrite=False)
    complete_reviews(build)
    review.finalize_review(project, build, "debat_test")
    envelope = json.loads((build / common.REVIEW_ENVELOPE).read_text(encoding="utf-8"))
    try:
        promote.promote(project, "debat_test", "0" * 64)
    except common.CorpusBuildError as exc:
        assert "empreinte confirmée" in str(exc)
    else:
        raise AssertionError("mauvaise confirmation acceptée")
    target = project / "corpus" / "debat_test"
    target.mkdir(parents=True)
    try:
        promote.promote(project, "debat_test", envelope["review_sha256"])
    except common.CorpusBuildError as exc:
        assert "existe déjà" in str(exc)
    else:
        raise AssertionError("cible existante remplacée")


def test_prepare_rejects_any_final_output_file(tmp_path: Path):
    project, build = make_project(tmp_path)
    output = build / "output/fr/debate"
    output.mkdir(parents=True)
    (output / "debate.wiki").write_text("{{Débat}}", encoding="utf-8")
    try:
        review.make_review_template(build, "debat_test", overwrite=False)
    except common.CorpusBuildError as exc:
        assert "sorties finales" in str(exc)
    else:
        raise AssertionError("sortie finale acceptée dans graph_draft")


def test_build_symlink_is_rejected(tmp_path: Path):
    project, build = make_project(tmp_path)
    (build / "imports/fr/link").symlink_to(build / "manifest.json")
    try:
        common.resolve_build(project, "debat_test")
    except common.CorpusBuildError as exc:
        assert "Lien symbolique" in str(exc)
    else:
        raise AssertionError("lien symbolique accepté")


def test_promotion_rejects_post_approval_tampering(tmp_path: Path):
    project, build = make_project(tmp_path)
    review.make_review_template(build, "debat_test", overwrite=False)
    complete_reviews(build)
    review.finalize_review(project, build, "debat_test")
    envelope = json.loads((build / common.REVIEW_ENVELOPE).read_text(encoding="utf-8"))
    scope = json.loads((build / "scope.json").read_text(encoding="utf-8"))
    scope["residual_ambiguities"].append("Altération après approbation")
    common.write_json(build / "scope.json", scope)
    try:
        promote.promote(project, "debat_test", envelope["review_sha256"])
    except common.CorpusBuildError as exc:
        assert "changé depuis l'approbation" in str(exc)
    else:
        raise AssertionError("build altéré après approbation promu")


def test_exclusive_lock_blocks_concurrent_corpus_operation(tmp_path: Path):
    project, _ = make_project(tmp_path)
    with common.exclusive_lock(project, "debat_test", "first") as path:
        with pytest.raises(common.CorpusBuildError, match="déjà en cours"):
            with common.exclusive_lock(project, "debat_test", "second"):
                pass
    assert not path.exists()

    # Real abrupt process exit: no Python finally block runs, but the
    # operating system releases the advisory lock.
    program = (
        "import os, sys; from pathlib import Path; "
        "from wikidebia_corpus_build import exclusive_lock; "
        "lock = exclusive_lock(Path(sys.argv[1]), 'debat_test', 'interrupted'); "
        "lock.__enter__(); os._exit(0)"
    )
    child = subprocess.run(
        [sys.executable, "-c", program, str(project)], cwd=SCRIPTS,
        check=True, timeout=30,
    )
    assert child.returncode == 0 and path.is_file()
    abandoned = json.loads(path.read_text(encoding="utf-8"))
    assert abandoned["protocol"] == "flock"
    with common.exclusive_lock(project, "debat_test", "resume"):
        assert json.loads(path.read_text(encoding="utf-8"))["pid"] == os.getpid()
    assert not path.exists()

    # Old kits used exclusive creation without flock. A live legacy owner
    # must still block, whereas a terminated local owner can be recovered.
    legacy = {key: value for key, value in abandoned.items() if key != "protocol"}
    common.write_json(path, {**legacy, "pid": os.getpid()})
    with pytest.raises(common.CorpusBuildError, match="déjà en cours"):
        with common.exclusive_lock(project, "debat_test", "resume"):
            pass
    common.write_json(path, legacy)
    with common.exclusive_lock(project, "debat_test", "resume"):
        assert path.is_file()
    assert not path.exists()

    # The absence of a readable owner is not evidence that a legacy
    # operation has stopped.
    path.write_text("", encoding="utf-8")
    with pytest.raises(common.CorpusBuildError, match="propriétaire non établi"):
        with common.exclusive_lock(project, "debat_test", "resume"):
            pass
    assert path.is_file()
