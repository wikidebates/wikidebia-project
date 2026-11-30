from wikidebia_validator.author_format import (
    author_entry_issues, possible_joined_author_names, summary_attribution_signals,
)
from wikidebia_validator.validator import validate_package
from .helpers import create_fr_package


def test_author_entry_canonical_representation():
    assert author_entry_issues("Pablo Servigne, Raphaël Stevens")
    assert author_entry_issues("Raphaël Stevens (dir.)")
    assert author_entry_issues("with John Smith")
    assert not author_entry_issues("Pablo Servigne")
    assert not author_entry_issues("Food and Agriculture Organization")
    assert possible_joined_author_names("Pablo Servigne et Raphaël Stevens")
    assert not possible_joined_author_names("Organisation des Nations unies pour l'alimentation et l'agriculture")


def test_reference_roles_are_detected_in_rendered_wikicode(tmp_path):
    root = create_fr_package(tmp_path)
    page = root / "output/fr/arguments/A0001.wiki"
    original = page.read_text(encoding="utf-8")
    for authors, expect_error in (
        ("Pablo Servigne et Raphaël Stevens (dir.), avec Hugues Dorzée", True),
        ("Pablo Servigne, Raphaël Stevens", False),
        ("Food and Agriculture Organization", False),
    ):
        page.write_text(original.replace("|rubriques=", (
            "|références-bibliographiques={{Référence bibliographique\n"
            f"|auteurs={authors}\n|ouvrage=Ouvrage\n}}}}\n|rubriques="
        ), 1), encoding="utf-8")
        report = validate_package(root, scopes=["wikicode"])
        assert any(f.code == "WDV-DOC-007" and f.level == "ERROR" for f in report.findings) == expect_error, report.to_text()


def test_summary_reporting_voice_is_a_review_signal_not_a_verdict():
    bad = ("Quand quelques grands groupes contrôlent les décisions de production. "
           "Samir Amin voit dans cette concentration un trait du capitalisme sénile. "
           "Selon lui, les groupes privilégient les placements financiers. "
           "Amin y voit une raison de changer les règles.")
    assert len(summary_attribution_signals(bad, "fr")) >= 3
    direct = ("Quand quelques grands groupes contrôlent les décisions de production et "
              "de financement, leur position dominante favorise les placements financiers "
              "au détriment des investissements productifs.")
    assert summary_attribution_signals(direct, "fr") == []
    assert summary_attribution_signals("According to Samir Amin, the system is fragile.", "en")
    assert summary_attribution_signals("Darwin published his theory in 1859.", "en") == []
