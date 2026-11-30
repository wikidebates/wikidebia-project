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
