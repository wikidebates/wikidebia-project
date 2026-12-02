from pathlib import Path
import json

import pytest

from wikidebia_validator.validator import validate_package
from wikidebia_validator.wikicode import expected_relations
from .helpers import create_fr_package


def test_contextual_relation_labels_use_source_in_french_and_translation_in_english():
    registry = {
        "graph": {
            "nodes": [
                {"id": "A0001", "status": "active", "fr": {}, "en": {}},
                {
                    "id": "A0002",
                    "status": "active",
                    "fr": {"canonical_title": "Cible", "displayed_title": "Titre global"},
                    "en": {"canonical_title": "Target", "displayed_title": "Global title"},
                },
            ],
            "edges": [
                {
                    "id": "E00001",
                    "status": "active",
                    "parent_node_id": "A0001",
                    "child_node_id": "A0002",
                    "relation": "objection",
                    "order": 1,
                }
            ],
        }
    }
    labels = [{
        "id": "edge:E00001",
        "target_node_id": "A0002",
        "source_text": "Titre français historique",
        "translated_text": "Historical English title",
    }]
    assert expected_relations(registry, "A0001", "fr", "objection", labels) == [("Cible", "Titre français historique")]
    assert expected_relations(registry, "A0001", "en", "objection", labels) == [("Target", "Historical English title")]


def test_old_minimal_fr_fixture_is_subject_to_current_cumulative_rules(tmp_path: Path):
    create_fr_package(tmp_path)
    report = validate_package(tmp_path)
    codes = {f.code for f in report.findings if f.level == "ERROR"}
    assert "WDV-EDT-032" in codes
    assert "WDV-WF-005" in codes


def test_unknown_empty_and_wrong_relation_detected(tmp_path: Path):
    create_fr_package(tmp_path)
    p = tmp_path / "output/fr/arguments/A0001.wiki"
    content = p.read_text()
    content = content.replace("|résumé=", "|paramètre-inconnu=x\n|résumé=\n|objections={{Objection\n|page=Page fantôme\n|titre-affiché=Fantôme\n}}\n|résumé-bis=")
    p.write_text(content, encoding="utf-8")
    report = validate_package(tmp_path, scopes=["wikicode"])
    codes = {f.code for f in report.findings if f.level == "ERROR"}
    assert "WDV-MWK-003" in codes
    assert "WDV-MWK-005" in codes
    assert "WDV-MWK-008" in codes


def test_premature_interlanguage_detected(tmp_path: Path):
    create_fr_package(tmp_path)
    p = tmp_path / "output/fr/arguments/A0001.wiki"
    content = p.read_text().replace("|date-création=", "|interlangue={{Lien interlangue\n|langue=en\n|page=English title\n}}\n|date-création=")
    p.write_text(content, encoding="utf-8")
    report = validate_package(tmp_path, scopes=["wikicode"])
    assert any(f.code == "WDV-MWK-011" for f in report.findings)


def test_video_author_may_be_omitted_in_wikicode(tmp_path: Path):
    create_fr_package(tmp_path)
    p = tmp_path / "output/fr/debate/debate.wiki"
    content = p.read_text(encoding="utf-8").replace(
        "|débats-connexes=",
        "|vidéographie-ni-pour-ni-contre={{Référence vidéographique\n"
        "|titre=Vidéo dont le responsable éditorial n'est pas identifié\n"
        "|lien=https://example.org/video\n"
        "}}\n|débats-connexes=",
    ) if "|débats-connexes=" in p.read_text(encoding="utf-8") else p.read_text(encoding="utf-8").replace(
        "|rubriques=",
        "|vidéographie-ni-pour-ni-contre={{Référence vidéographique\n"
        "|titre=Vidéo dont le responsable éditorial n'est pas identifié\n"
        "|lien=https://example.org/video\n"
        "}}\n|rubriques=",
    )
    p.write_text(content, encoding="utf-8")
    report = validate_package(tmp_path, scopes=["wikicode"])
    assert not any(f.code == "WDV-MWK-012" and "auteurs" in f.message for f in report.findings), report.to_text()


def test_french_reference_typography_and_date_language_detected(tmp_path: Path):
    create_fr_package(tmp_path)
    p = tmp_path / "output/fr/debate/debate.wiki"
    content = p.read_text(encoding="utf-8").replace(
        "La mesure X est une mesure pilote.",
        "La mesure X est une mesure pilote.<ref>[https://example.org Source], April 3, 2026.</ref>",
    )
    p.write_text(content, encoding="utf-8")
    report = validate_package(tmp_path, scopes=["wikicode"])
    assert any(f.code == "WDV-MWK-014" for f in report.findings), report.to_text()


def test_french_debate_constructed_value_is_active(tmp_path):
    from .helpers import create_fr_package
    from wikidebia_validator.validator import validate_package

    root = create_fr_package(tmp_path)
    debate = root / "output/fr/debate/debate.wiki"
    assert "|avancement=Débat construit" in debate.read_text(encoding="utf-8")
    report = validate_package(root, scopes=["wikicode"])
    assert not any(f.code == "WDV-MWK-003" and "avancement" in f.message for f in report.findings), report.to_text()



def _make_preexisting_empty_objections_fixture(tmp_path: Path, *, present: bool) -> Path:
    root = create_fr_package(tmp_path)
    argument_path = root / "output/fr/arguments/A0001.wiki"
    argument = argument_path.read_text(encoding="utf-8").replace(
        "|rubriques=",
        "|objections=\n|rubriques=",
        1,
    )
    argument_path.write_text(argument, encoding="utf-8")

    manifest_path = root / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    page = next(row for row in manifest["pages"] if row.get("page_id") == "A0001")
    page["page_origin"] = "preexisting"
    import hashlib
    page["sha256"] = hashlib.sha256(argument_path.read_bytes()).hexdigest()
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    lock = {
        "schema": "wikidebia-fr-content-lock-1.0",
        "schema_version": "1.1",
        "debate_id": "exemple",
        "debate": {"page_origin": "new", "source_parameter_presence": {}},
        "arguments": [
            {
                "id": "A0001",
                "page_origin": "preexisting",
                "source_parameter_presence": {
                    "objections": {"present": present}
                },
            }
        ],
    }
    lock_path = root / "data/fr_content_lock.json"
    lock_path.write_text(json.dumps(lock, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return root


def test_historical_present_empty_top_level_parameter_is_rejected(tmp_path: Path):
    root = _make_preexisting_empty_objections_fixture(tmp_path, present=True)
    report = validate_package(root, scopes=["wikicode"])
    assert any(
        f.code == "WDV-MWK-005" and "objections" in f.message
        for f in report.findings
    ), report.to_text()


def test_empty_top_level_parameter_without_historical_presence_remains_blocked(tmp_path: Path):
    root = _make_preexisting_empty_objections_fixture(tmp_path, present=False)
    report = validate_package(root, scopes=["wikicode"])
    assert any(
        f.code == "WDV-MWK-005" and "objections" in f.message
        for f in report.findings
    ), report.to_text()


def test_local_checks_reuse_unchanged_pages_and_keep_context_checks_live(tmp_path, monkeypatch):
    from wikidebia_validator import wikicode as wiki
    from wikidebia_validator import local_page_checks as local

    root = create_fr_package(tmp_path / "corpus")
    directory = tmp_path / "cache"
    directory.mkdir(mode=0o700)
    path = directory / "local-page-checks.json"
    monkeypatch.delenv(local.ENV, raising=False)
    baseline = validate_package(root, scopes=["wikicode"]).to_dict()
    monkeypatch.setenv(local.ENV, str(path))

    calls = []
    for name in ("_validate_french_title_ligatures", "_check_reference_language_and_typography",
                 "_validate_wikipedia_hover_links"):
        original = getattr(wiki, name)
        def counted(*args, _name=name, _original=original, **kwargs):
            calls.append(_name)
            return _original(*args, **kwargs)
        monkeypatch.setattr(wiki, name, counted)

    assert validate_package(root, scopes=["wikicode"]).to_dict() == baseline
    assert len(calls) == 9
    assert path.is_file()
    assert len(json.loads(path.read_text())["keys"]) == 9
    calls.clear()
    assert validate_package(root, scopes=["wikicode"]).to_dict() == baseline
    assert not calls

    page = root / "output/fr/arguments/A0001.wiki"
    page.write_text(page.read_text().replace("collectifs.", "collectifs. <ref>Note</ref>"), encoding="utf-8")
    report = validate_package(root, scopes=["wikicode"])
    assert any(f.code == "WDV-MWK-014" for f in report.findings)
    assert len(calls) == 3
    calls.clear()
    assert validate_package(root, scopes=["wikicode"]).to_dict() == report.to_dict()
    assert calls == ["_check_reference_language_and_typography"]

    # A graph edit cannot be hidden behind a positive independent check.
    registry = root / "data/registre_debat.json"
    data = json.loads(registry.read_text())
    data["graph"]["nodes"][0]["fr"]["rubriques"] = ["Économie"]
    registry.write_text(json.dumps(data, ensure_ascii=False) + "\n", encoding="utf-8")
    report = validate_package(root, scopes=["wikicode"])
    assert any(f.code == "WDV-MWK-009" and "rubriques" in f.message for f in report.findings)
    monkeypatch.delenv(local.ENV)
    assert validate_package(root, scopes=["wikicode"]).to_dict() == report.to_dict()


@pytest.mark.parametrize("damage", ["json", "symlink", "directory", "identity"])
def test_optional_local_check_cache_failure_or_code_change_recomputes(tmp_path, monkeypatch, damage):
    from wikidebia_validator.local_page_checks import LocalPageChecks, ENV
    from wikidebia_validator import local_page_checks as local
    from wikidebia_validator.report import Report

    root = tmp_path / "corpus"
    root.mkdir()
    directory = tmp_path / "cache"
    directory.mkdir(mode=0o700)
    path = directory / "local-page-checks.json"
    monkeypatch.setenv(ENV, str(path))
    report = Report("test", "corpus", ["wikicode"])
    calls = []
    def run():
        cache = LocalPageChecks.from_environment(root)
        if cache is None:
            calls.append("check")
        else:
            cache.run(report, "pure_check", ["inputs"], lambda: calls.append("check"))
            cache.flush()
    run()
    run()
    assert calls == ["check"]
    if damage == "json":
        path.write_text("invalid json", encoding="utf-8")
    elif damage == "identity":
        monkeypatch.setattr(local, "_validator_identity", lambda: "different implementation")
    else:
        path.unlink()
        if damage == "symlink":
            target = tmp_path / "untouched"
            target.write_text("sentinel", encoding="utf-8")
            path.symlink_to(target)
        else:
            path.mkdir()
    run()
    assert calls == ["check", "check"]
    if damage == "symlink":
        assert path.is_symlink() and target.read_text() == "sentinel"
    elif damage == "directory":
        assert path.is_dir()
    else:
        run()
        assert calls == ["check", "check"]


def test_local_check_cache_never_writes_inside_the_corpus(tmp_path, monkeypatch):
    from wikidebia_validator.local_page_checks import LocalPageChecks, ENV
    path = tmp_path / "cache.json"
    monkeypatch.setenv(ENV, str(path))
    assert LocalPageChecks.from_environment(tmp_path) is None
    assert not path.exists()
