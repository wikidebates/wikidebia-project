import pytest

from wikidebia_validator.package import PackageContext
from wikidebia_validator.report import Report
from wikidebia_validator.wikicode import parse_template, validate_template_shape


@pytest.mark.parametrize(
    ("lang", "parameter", "quote", "content", "issue"),
    [
        ("fr", "citations", "Citation", "citation", "numéro"),
        ("en", "quotes", "Quote", "quote", "issue"),
    ],
)
@pytest.mark.parametrize(
    ("value", "accepted"),
    [("7", True), ("7-8", True), ("7–8", True), ("7-", False),
     ("7-8-9", False), ("7,8", False), ("pp. 7-8", False)],
)
def test_journal_issue_number(tmp_path, lang, parameter, quote, content, issue, value, accepted):
    report = Report("test", str(tmp_path), ["wikicode"])
    context = PackageContext(tmp_path, report, {"manifest.json": {}})
    source = (
        "{{Argument\n"
        f"|{parameter}={{{{{quote}\n|{content}=Text\n|{issue}={value}\n}}}}\n"
        "}}"
    )

    validate_template_shape(context, parse_template(source), lang, "argument", "page.wiki")

    findings = [finding for finding in report.findings if finding.code == "WDV-MWK-012"]
    assert bool(findings) is not accepted
