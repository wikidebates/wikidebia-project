"""Audit per-term changes against the imported wiki text, independently of order."""
from __future__ import annotations

from .wikicode import parse_template, split_list, WikiParseError


def normalized(term: str) -> str:
    return ' '.join(term.casefold().replace('’', "'").split())


def removal_issues(before, after, decisions):
    """Require a reason for each dropped source term, even if the quota is met."""
    remaining = {normalized(x) for x in after}
    decisions = decisions if isinstance(decisions, dict) else {}
    corrections = decisions.get('preexisting_keyword_corrections') or {}
    removals = decisions.get('removed_preexisting_keywords') or {}
    issues = {}
    for term in before:
        if normalized(term) in remaining:
            continue
        change = corrections.get(term) if isinstance(corrections, dict) else None
        removal = removals.get(term) if isinstance(removals, dict) else None
        record = change or removal
        if not isinstance(record, dict) or (change and removal):
            issues[term] = 'missing_or_conflicting_decision'
            continue
        rationale = record.get('rationale')
        if not isinstance(rationale, str) or len(rationale.strip()) < 20:
            issues[term] = 'missing_reason'
        elif not change:
            if record.get('reason') != 'clearly_irrelevant':
                issues[term] = 'irrelevance_not_established'
        else:
            replacements = record.get('replacements', [record.get('replacement')])
            if not isinstance(replacements, list) or not replacements or any(
                not isinstance(x, str) or x not in after for x in replacements
            ) or len(set(map(normalized, replacements))) != len(replacements):
                issues[term] = 'invalid_replacements'
            elif record.get('reason') not in (
                'capitalization', 'orthography', 'typography', 'canonical_spelling',
                'atomicity', 'non_atomic', 'canonical_form', 'lexicalization',
                'length', 'quality_rule'
            ):
                issues[term] = 'missing_source_defect'
    return issues


def imported_terms(ctx):
    """Read the actual French source instead of trusting a proposed final list."""
    path = 'data/import_provenance.json'
    data = ctx.load_json(path) if ctx.exists(path) else None
    if not isinstance(data, dict) or data.get('schema') != 'wikidebia-import-provenance-1.0':
        return {}
    result = {}
    for page in data.get('pages') or []:
        if not isinstance(page, dict) or page.get('kind') != 'argument':
            continue
        file = page.get('import_path')
        node = page.get('page_id')
        if not isinstance(node, str) or not isinstance(file, str) or not file.startswith('imports/fr/arguments/'):
            continue
        revision = page.get('revision_id')
        if (type(revision) is not int or revision <= 0 or node in result
                or not page.get('sha256') or ctx.sha256(file) != page['sha256']):
            ctx.report.error('WDV-EDT-008', 'Source des mots-clés non vérifiable', path=file)
            continue
        try:
            doc = parse_template((ctx.read_bytes(file) or b'').decode('utf-8'))
            if len(doc.values('mots-clés')) > 1:
                raise ValueError('duplicate field')
            result[node] = split_list(doc.one('mots-clés') or '')
        except (UnicodeError, ValueError, WikiParseError):
            ctx.report.error('WDV-EDT-008', 'Mots-clés historiques illisibles', path=file)
    return result


def restoration_issues(original, current, proposed, approved, removed, evidence, *, additions=None):
    """Check a corrective edit. Pending terms must not reappear in the published field."""
    from .editorial import keyword_atomicity_issues, keyword_form_issues
    allowed = {term for term, entry in evidence.items() if isinstance(entry, dict) and not keyword_atomicity_issues(
        term, entry, 'fr', require_composition_attestation=True
    )}
    issues = keyword_form_issues(proposed, enforce_count=False, allowed_long_keywords=allowed, language="fr")
    if not proposed:
        issues.append('empty_list')
    old, live, final = ({normalized(t) for t in seq} for seq in (original, current, proposed))
    if len(final) != len(proposed):
        issues.append('duplicate_spelling')
    if not (old & live) <= final:
        issues.append('lost_historical_term')
    if live - final != {normalized(t) for t in removed} or not all(
        isinstance(reason, str) and reason.strip() for reason in removed.values()
    ):
        issues.append('unreviewed_removal')
    for term in proposed:
        key = normalized(term)
        if key in live:
            continue
        if key in old:
            if not isinstance(approved.get(term), str) or not approved[term].strip():
                issues.append('unconfirmed_restore:' + term)
        elif not (additions or {}).get(term):
            issues.append('unconfirmed_addition:' + term)
        entry = evidence.get(term)
        for error in keyword_atomicity_issues(term, entry, 'fr', require_composition_attestation=True):
            issues.append(error + ':' + term)
    return issues
