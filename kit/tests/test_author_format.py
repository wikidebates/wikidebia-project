from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from wikidebia_author_format import author_entry_issues


def test_author_entry_rejects_credit_phrase_and_combined_metadata():
    assert author_entry_issues("Pablo Servigne et Raphaël Stevens (dir.), avec Hugues Dorzée")
    assert author_entry_issues("Raphaël Stevens (dir.)") == ["editorial_role_annotation"]
    assert author_entry_issues("avec Hugues Dorzée") == ["credit_phrase_instead_of_name"]
    assert author_entry_issues("Pablo Servigne, Raphaël Stevens") == ["embedded_list_separator"]
    assert author_entry_issues("Jane Smith (ed.)") == ["editorial_role_annotation"]


def test_author_entry_accepts_names_and_organisation_conjunctions():
    for value in ("Pablo Servigne", "Raphaël Stevens", "Hugues Dorzée",
                  "Organisation des Nations unies pour l'alimentation et l'agriculture",
                  "Food and Agriculture Organization", "Jean-Pierre Dupont"):
        assert author_entry_issues(value) == []
