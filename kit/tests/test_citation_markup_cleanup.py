from pathlib import Path

import pytest

from wikidebia_citation_markup import normalize_citation_markup
from wikidebia_render import normalize_french_citation_markup
from wikidebia_update import assert_citation_change_authorized, UpdateError


@pytest.mark.parametrize("before,after", [
    ("<div>Première phrase.</div><div>Deuxième phrase.</div>", "Première phrase.<br />Deuxième phrase."),
    ("<div>Un.</div><div><br /></div><div>Deux.</div>", "Un.<br /><br />Deux."),
    ("<div><nowiki>Une phrase.</nowiki></div>", "Une phrase."),
    ("<span>Une phrase.</span>", "Une phrase."),
    ("<nowiki>Une phrase.</nowiki>", "Une phrase."),
    (" <div>Un.</div> ", " Un. "),
])
def test_safe_cleanup(before, after):
    assert normalize_citation_markup(before) == after
    assert normalize_citation_markup(after) == after


@pytest.mark.parametrize("before", [
    "<nowiki>[[Lien|texte]]</nowiki>",
    "<nowiki>{{Modèle}}</nowiki>",
    "<div class=\"poem\">Premier vers.</div>",
    "<div>Un.<div>Deux.</div></div>",
    "<div>Un.</div>Deux.",
    "<div>Un. ''Important.''</div>",
    "<nowiki>__TOC__</nowiki>",
    "<nowiki>https://example.org</nowiki>",
    "<span style=\"font-style:italic\">Texte.</span>",
    "<div>Une phrase &amp; suite.</div>",
    "<nowiki>:</nowiki> élément",
    "<nowiki>~~~~</nowiki>",
    "<nowiki>----</nowiki>",
    "<nowiki>  preformatted</nowiki>",
    "<div>Un.</div><div>* élément</div>",
    "<nowiki>mailto:foo@example.org</nowiki>",
])
def test_ambiguous_or_literal_markup_is_preserved(before):
    assert normalize_citation_markup(before) == before


def test_only_citation_body_changes_and_no_new_authorization_needed():
    before = "{{Argument|résumé=<div>Résumé.</div>|citations={{Citation|citation=<div>Un.</div><div>Deux.</div>|auteurs=Nom|titre=<div>Ouvrage</div>}}}}"
    after = before.replace("<div>Un.</div><div>Deux.</div>", "Un.<br />Deux.")
    assert normalize_french_citation_markup(before) == after
    assert_citation_change_authorized(before, after)
    with pytest.raises(UpdateError):
        assert_citation_change_authorized(before, after.replace("Deux.", "Trois."))
    with pytest.raises(UpdateError):
        assert_citation_change_authorized(before, after.replace("auteurs=Nom", "auteurs=Autre"))


def test_english_cleanup_is_permitted_only_if_exact():
    before = "{{Argument|quotes={{Quote|quote=<div>One.</div><div>Two.</div>|authors=Name}}}}"
    after = before.replace("<div>One.</div><div>Two.</div>", "One.<br />Two.")
    assert_citation_change_authorized(before, after)
    with pytest.raises(UpdateError):
        assert_citation_change_authorized(before, after.replace("Two.", "Three."))


def test_validator_and_kit_use_same_cleanup_implementation():
    root = Path(__file__).resolve().parents[2]
    validator = root / "validator/src/wikidebia_validator/citation_markup.py"
    if not validator.exists():
        pytest.skip("standalone kit; independent validator distribution absent")
    assert validator.read_bytes() == (root / "kit/scripts/wikidebia_citation_markup.py").read_bytes()


def test_literal_template_is_not_a_citation_occurrence():
    before = "<nowiki>{{Citation|citation=<div>Un.</div>}}</nowiki>"
    assert normalize_french_citation_markup(before) == before


def test_legacy_warning_fix_does_not_require_new_markup_cleanup():
    before = "{{Argument|citations={{Citation|citation=<div>Un.</div>|avertissements-citation=Note}}}}"
    after = before.replace("avertissements-citation=", "avertissements=")
    assert_citation_change_authorized(before, after)
    with pytest.raises(UpdateError):
        assert_citation_change_authorized(after.replace("<div>Un.</div>", "Un."), after)


def test_cleanup_edit_summary_reports_actual_motive():
    from wikidebia_update import sectioned_content_diff_edit_summary
    before = "{{Argument|citations={{Citation|citation=<div>Un.</div>}}}}"
    after = before.replace("<div>Un.</div>", "Un.")
    assert sectioned_content_diff_edit_summary(before, after, "fr", "argument") == (
        "/* Citations */ Nettoyage du wikicode de l’éditeur visuel, sans modification du texte cité"
    )
