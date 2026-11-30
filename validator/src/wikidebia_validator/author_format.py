"""Checks of the author-list representation, never author identification.

Do not split on a conjunction: it can be part of a single organisation name.
Do not remove roles automatically: whether a credited person is an author
has to be established from the actual publication.
"""
from __future__ import annotations

import re

ROLE_SUFFIX = re.compile(
    r"\(\s*(?:dir(?:s)?\.?|éd(?:s)?\.?|ed(?:s)?\.?|"
    r"directeur(?:s)?|directrice(?:s)?|éditeur(?:s)?|éditrice(?:s)?|"
    r"editor(?:s)?|coord(?:s)?\.?|trad(?:s)?\.?|translator(?:s)?)\s*\)",
    re.IGNORECASE,
)
CREDIT_PREFIX = re.compile(r"^(?:avec|with|sous la direction de|edited by|translated by)\s+")


def author_entry_issues(name: str) -> list[str]:
    """Certain representation defects in one supposed author-list element."""
    issues = []
    if re.search(r"[,;，\r\n]", name):
        issues.append("embedded_list_separator")
    if ROLE_SUFFIX.search(name):
        issues.append("editorial_role_annotation")
    if CREDIT_PREFIX.search(name.strip()):
        issues.append("credit_phrase_instead_of_name")
    return issues


# These are review signals, not a name recognizer. Organisations and legitimate
# attributions can match. Do not use them to reject or rewrite text automatically.
_NAME = r"[A-ZÀ-ÖØ-Þ][a-zà-öø-ÿ]+(?:[-'’][A-ZÀ-ÖØ-Þa-zà-öø-ÿ]+)?"
_JOINED_NAMES = re.compile(
    rf"\b{_NAME}\s+{_NAME}\s+(?:et|and|&)\s+{_NAME}\s+{_NAME}\b"
)
_ATTRIBUTION = {
    "fr": re.compile(
        rf"\b(?:[Ss]elon|[Dd]['’]après)\s+(?:{_NAME}|lui\b|elle\b|eux\b|elles\b)"
        rf"|\b{_NAME}(?:\s+{_NAME})?\s+(?:y\s+voit|voit\s+dans|"
        r"estime\s+que|considère\s+que|affirme\s+que|soutient\s+que|"
        r"pense\s+que|explique\s+que|conclut\s+que)\b"
    ),
    "en": re.compile(
        rf"\b[Aa]ccording\s+to\s+(?:{_NAME}|him\b|her\b|them\b)"
        rf"|\b{_NAME}(?:\s+{_NAME})?\s+(?:argues|believes|claims|"
        r"maintains|considers|concludes|suggests)\s+that\b"
    ),
}


def possible_joined_author_names(name: str) -> bool:
    return bool(_JOINED_NAMES.search(name))


def summary_attribution_signals(text: str, language: str) -> list[str]:
    pattern = _ATTRIBUTION.get(language)
    return list(dict.fromkeys(m.group() for m in pattern.finditer(text))) if pattern else []
