"""Publication places in imported Citation→Quote projections are localized."""

from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from wikidebia_content_review import _citation_records
import wikidebia_translation_review as translation


def reviewed_place(source_place: str, target_place: str, **changes):
    original = _citation_records(
        "{{Citation|citation=Une citation de test complète.|lieu=" + source_place + "|date=1775}}",
        "A0001",
    )[0]
    row = translation._blank_citation(original)
    row.update(
        status="approved",
        translated_citation="A complete test quotation.",
        translated_date="1775",
        translated_place=target_place,
        citation_translated=True,
        date_translated_or_language_neutral=True,
        place_translated_or_language_neutral=True,
        preserved_parameters_unchanged=True,
        translation_warning_appended=True,
        quote_completeness_reviewed=True,
        quote_completeness_note="The complete source quotation was checked against its English translation.",
        reviewer="Reviewer",
        reviewed_at="2026-11-13",
        note="Quotation, date, and publication place localization reviewed.",
    )
    row.update(changes)
    for name in ("translated_place", "place_translated_or_language_neutral"):
        if row[name] is None:
            del row[name]
    return translation._validate_citations([row], [original], "A0001")[0]


def test_french_publication_place_is_localized_in_english_quote():
    citation = reviewed_place("Genève", "Geneva")
    assert citation["place"] == "Geneva"
    assert next(row["value"] for row in citation["parameters"] if row["name"] == "place") == "Geneva"


def test_language_neutral_publication_place_may_remain_identical():
    citation = reviewed_place("Paris", "Paris")
    assert citation["place"] == "Paris"


def test_known_french_publication_place_cannot_remain_untranslated():
    with pytest.raises(translation.TranslationReviewError, match="doit être localisé"):
        reviewed_place("Genève", "Genève")



@pytest.mark.parametrize("source,target", [("Lisbonne", "Lisbon"), ("GENÈVE", "Geneva"), ("Gand", "Ghent")])
def test_more_established_place_forms(source, target):
    assert reviewed_place(source, target)["place"] == target


def test_missing_fields_cannot_downgrade_new_finalization():
    with pytest.raises(translation.TranslationReviewError, match="non attestée"):
        reviewed_place("Genève", "Genève", translated_place=None, place_translated_or_language_neutral=None)


def test_neutral_place_cannot_be_replaced_by_another_city():
    with pytest.raises(translation.TranslationReviewError, match="Paris"):
        reviewed_place("Paris", "London")


def test_unlisted_place_requires_documented_equivalence_if_changed():
    with pytest.raises(translation.TranslationReviewError, match="note d’équivalence"):
        reviewed_place("Saint-Jacques-de-Compostelle", "Santiago de Compostela")
    locked = reviewed_place("Saint-Jacques-de-Compostelle", "Santiago de Compostela",
                            place_review_note="Same city in Galicia; the established Spanish name is used in English bibliographies.")
    assert locked["place"] == "Santiago de Compostela"
    assert locked["place_review_note"]
