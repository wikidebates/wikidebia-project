"""Freeze a published import for translation without editing its French pages.

This is a preservation receipt, not a documentary re-verification. New French
content still follows the editorial content-review workflow.
"""
from __future__ import annotations
import copy
import collections
from decimal import Decimal
import hashlib
import os
from pathlib import Path
import shutil
import tempfile
import re
from typing import Any, Mapping

from wikidebia_corpus_build import (
    PLACEMENT_REVIEW, REVIEW_ENVELOPE, CorpusBuildError, active_graph, canonical_json, full_tree_sha256,
    load_json, now_iso, placement_entries_sha256, placement_review_issues, review_sha256, write_json,
)
from wikidebia_content_review import _outer_template, _source_imports, _assert_reviewed_copy
from wikidebia_editorial_review import _assert_source_unchanged, _load_workspace
from wikidebia_editorial_workspace import workspace_receipt_hash
from wikidebia_graph_extract import _strip_markup, iter_templates, normalize_key

POLICY = "published-french-import-preserved-for-translation-1.0"


def verify_imported_graph(source: Path, registry: Mapping[str, Any]) -> None:
    """Check the full published adjacency lists and exact source bytes."""
    provenance = load_json(source / 'data/import_provenance.json', 'provenance française')
    nodes, edges, occurrences = active_graph(registry)
    titles = {node['id']: node['fr']['canonical_title'] for node in nodes}
    reused = {node['id']: node['pages']['en']['wiki'] for node in nodes
              if ((node.get('pages') or {}).get('en') or {}).get('wiki', {}).get('decision') == 'reuse_existing'}
    titles['debate'] = registry['debate']['pages']['fr']['canonical_title']
    paths = {}
    aliases = {}
    for row in provenance['pages']:
        key = 'debate' if row.get('kind') == 'debate' else row.get('page_id')
        relative = Path(row.get('import_path') or '')
        path = source / relative
        revision = row.get('revision_id')
        if (
            key not in titles or key in paths or row.get('canonical_title') != titles[key]
            or relative.parts[:2] != ('imports', 'fr') or '..' in relative.parts
            or not path.is_file() or not path.resolve().is_relative_to(source.resolve())
            or type(revision) is not int or revision <= 0
            or hashlib.sha256(path.read_bytes()).hexdigest() != row.get('sha256')
        ):
            raise CorpusBuildError(f'Import publié ou titre canonique divergent : {titles.get(key, key)}')
        paths[key] = path
        if key != 'debate':
            for alias in (titles[key], row.get('requested_title'), row.get('source_graph_title'), *(row.get('redirect_chain') or [])):
                if alias and aliases.setdefault(_strip_markup(alias), key) != key:
                    raise CorpusBuildError(f'Alias ambigu dans les révisions importées : {alias}')
    if set(paths) != set(titles):
        raise CorpusBuildError('Les révisions importées ne couvrent pas le graphe publié')

    expected = collections.defaultdict(list)
    for edge in sorted(edges, key=lambda item: item['order']):
        expected[edge['parent_node_id'], edge['relation']].append(edge['child_node_id'])
    for occ in sorted(occurrences, key=lambda item: item['order']):
        if occ['depth'] == 1:
            expected['debate', occ['branch']].append(occ['node_id'])
    for key, path in paths.items():
        is_debate = key == 'debate'
        template = _outer_template(path, {'debat'} if is_debate else {'argument'})
        if key in reused:
            remote = reused[key]
            targets = [call.get('page') for call in iter_templates(template.get('interlangue'))
                       if call.get('langue') == 'en']
            if (remote.get('check_status') != 'equivalent_existing'
                or not remote.get('remote_revision_id') or targets != [remote.get('remote_title')]
                or expected[key, 'justification'] or expected[key, 'objection']):
                raise CorpusBuildError(f'Frontière interlangue divergente pour « {titles[key]} »')
            continue
        groups = (
            [('pro', 'arguments-pour', 'argument pour'), ('con', 'arguments-contre', 'argument contre')]
            if is_debate else [('justification', 'justifications', 'justification'), ('objection', 'objections', 'objection')]
        )
        for role, parameter, model in groups:
            actual = [aliases.get(_strip_markup(call.get('page'))) for call in iter_templates(template.get(parameter))
                      if normalize_key(call.name) == model]
            if actual != expected[key, role]:
                raise CorpusBuildError(f'Liens publiés ou ordre divergents pour « {titles[key]} » ({parameter})')


def verify_preserved_placement_review(source: Path, registry: Mapping[str, Any]) -> str | None:
    envelope_path = source / REVIEW_ENVELOPE
    if not envelope_path.is_file():
        return None
    envelope = load_json(envelope_path, 'revue globale du graphe')
    digest = envelope.get('preserved_placements_sha256')
    if digest is None:
        return None
    placement = load_json(source / PLACEMENT_REVIEW, 'revue des placements conservés')
    if (
        envelope.get('decision') != 'approved'
        or envelope.get('review_sha256') != review_sha256(envelope)
        or placement_entries_sha256(placement) != digest
        or placement_review_issues(placement, registry, preserve_imported_source=True)
    ):
        raise CorpusBuildError('La revue scellée des placements conservés a changé')
    verify_imported_graph(source, registry)
    return digest


def _signed_object_sha(value: Mapping[str, Any], signature_key: str) -> str:
    body = copy.deepcopy(dict(value))
    body.pop(signature_key, None)
    return hashlib.sha256(canonical_json(body)).hexdigest()


def _rebase_imports_on_published_graph(
    project_root: Path, debate_id: str, work_id: str, frozen_source: Path,
) -> dict[str, Any] | None:
    """Use checkpoint 1's exact effective pages as the translation source.

    The graph planner can preserve lifecycle or classification metadata that
    appeared concurrently on the wiki. Its effective files are sealed in the
    signed plan and attested in the signed published state. A later source freeze
    must inherit those bytes, or checkpoint 2 would try to remove the preserved
    metadata and English would be translated from stale input.
    """
    graph_state = project_root / ".state/fr-publication" / debate_id / work_id / "graph"
    receipt_path = graph_state / "publication-receipt.json"
    if not receipt_path.is_file():
        return None
    receipt = load_json(receipt_path, "reçu du checkpoint français du graphe")
    if (
        receipt.get("debate_id") != debate_id
        or receipt.get("work_id") != work_id
        or receipt.get("stage") != "graph"
        or receipt.get("status") not in {"published", "verified_no_changes"}
        or receipt.get("receipt_sha256") != _signed_object_sha(receipt, "receipt_sha256")
    ):
        raise RuntimeError("Reçu du checkpoint français du graphe invalide")

    plan_path = (project_root / str(receipt.get("plan_path") or "")).resolve()
    if not plan_path.is_relative_to(project_root.resolve()) or not plan_path.is_file() or plan_path.is_symlink():
        raise RuntimeError("Plan effectif du checkpoint français absent ou non sûr")
    plan = load_json(plan_path, "plan effectif du checkpoint français")
    plan_sha = str(plan.get("plan_sha256") or "")
    if (
        plan.get("debate_id") != debate_id
        or plan_sha != receipt.get("plan_sha256")
        or plan_sha != _signed_object_sha(plan, "plan_sha256")
    ):
        raise RuntimeError("Empreinte du plan effectif du checkpoint français divergente")

    published_path = project_root / ".state/published" / debate_id / "fr/latest.json"
    if not published_path.is_file() or published_path.is_symlink():
        raise RuntimeError("État français publié absent après le checkpoint du graphe")
    published = load_json(published_path, "état français publié")
    state_sha = str(published.get("state_sha256") or "")
    receipt_state = receipt.get("published_state") or {}
    receipt_state_sha = str(receipt_state.get("state_sha256") or "")
    # Graph receipts produced before 2.16.47 did not embed the published-state
    # digest.  Their signed published state still provides an unambiguous link
    # when it names the exact same signed plan.  Do not weaken the current
    # format: when the receipt carries a state digest, it must match exactly.
    legacy_plan_link = (
        not receipt_state_sha
        and str(published.get("plan_sha256") or "") == plan_sha
    )
    if (
        published.get("debate_id") != debate_id
        or published.get("language") != "fr"
        or state_sha != _signed_object_sha(published, "state_sha256")
        or (receipt_state_sha and state_sha != receipt_state_sha)
        or (not receipt_state_sha and not legacy_plan_link)
    ):
        raise RuntimeError("État français publié non attesté par le checkpoint du graphe")

    operation_groups: dict[str, list[Mapping[str, Any]]] = plan.get("operations") or {}
    effective_rows: dict[str, Mapping[str, Any]] = {}
    for operation_name in ("create", "update", "move", "skip"):
        for row in operation_groups.get(operation_name) or []:
            if row.get("language") != "fr":
                continue
            page_id = str(row.get("page_id") or "")
            if not page_id or page_id in effective_rows:
                raise RuntimeError("Opération effective française absente ou dupliquée")
            effective_rows[page_id] = row
    published_rows = {
        str(row.get("page_id") or ""): row
        for row in published.get("pages") or []
        if row.get("status") == "published"
    }

    provenance_path = frozen_source / "data/import_provenance.json"
    provenance = load_json(provenance_path, "provenance française gelée")
    rebased = 0
    covered: set[str] = set()
    for row in provenance.get("pages") or []:
        if row.get("status") in {
            "retired_redirect", "retired_deleted", "pending_redirect", "pending_delete",
        }:
            continue
        page_id = debate_id if row.get("kind") == "debate" else str(row.get("page_id") or "")
        operation = effective_rows.get(page_id)
        remote = published_rows.get(page_id)
        if operation is None or remote is None:
            raise RuntimeError("Le checkpoint du graphe ne couvre pas exactement les imports français actifs")
        final_title = str(operation.get("new_title") if operation.get("phase") == 4 else operation.get("title") or "")
        effective_sha = str(operation.get("new_sha256") or "")
        source_path = (project_root / str(operation.get("source_path") or "")).resolve()
        if (
            not source_path.is_relative_to(project_root.resolve())
            or not source_path.is_file()
            or source_path.is_symlink()
            or hashlib.sha256(source_path.read_bytes()).hexdigest() != operation.get("local_file_sha256")
            or effective_sha != operation.get("local_file_sha256")
            or remote.get("content_sha256") != effective_sha
            or remote.get("canonical_title") != final_title
        ):
            raise RuntimeError("Source effective française non conforme au plan et à l’état publié")
        target = (frozen_source / str(row.get("import_path") or "")).resolve()
        if not target.is_relative_to(frozen_source.resolve()) or not target.is_file() or target.is_symlink():
            raise RuntimeError("Import français à rebaser absent ou non sûr")
        payload = source_path.read_bytes()
        if target.read_bytes() != payload:
            target.write_bytes(payload)
            rebased += 1
        row["sha256"] = hashlib.sha256(payload).hexdigest()
        row["size_bytes"] = len(payload)
        row["revision_id"] = int(remote["revision_id"])
        row["canonical_title"] = final_title
        covered.add(page_id)
    if covered != set(published_rows) or covered != set(effective_rows):
        raise RuntimeError("Couverture effective française divergente pendant le gel de source")
    write_json(provenance_path, provenance)
    return {
        "policy": "signed-graph-publication-effective-pages-1.0",
        "graph_publication_receipt_sha256": receipt["receipt_sha256"],
        "graph_plan_sha256": plan_sha,
        "published_state_sha256": state_sha,
        "pages": len(covered),
        "pages_rebased": rebased,
    }

def historical_numbers_preserved(french: str, english: str) -> bool:
    """Check digit values, allowing an English spelling of a source number.

    This is transfer fidelity, never verification of the historical claim.
    Scope, units and words still require the semantic review.
    """
    def plain(s: str) -> str:
        s=re.sub(r'<ref\b[^>]*>.*?</ref\s*>',' ',s,flags=re.S|re.I)
        return re.sub(r'\[https?://\S+\s+([^\]]*)\]',r'\1',s)
    def digits(s: str, lang: str) -> list[Decimal] | None:
        text = plain(s)
        # Grouping conventions belong to the language, not the claim. In
        # particular, 5 M. 100.000 and 5,100,000 denote the same source value.
        numeric = (r'[+−-]?\d+(?:[, \u00a0\u202f]\d{3})*(?:\.\d+)?' if lang == 'en'
                   else r'[+−-]?\d+(?:[. \u00a0\u202f]\d{3})*(?:,\d+)?(?:\.\d+)?')
        def decimal(raw: str) -> Decimal:
            value = re.sub(r'[ \u00a0\u202f]', '', raw).replace('−', '-')
            if lang == 'en':
                value = value.replace(',', '')
            else:
                # A grouped French integer uses periods; other periods remain
                # decimal marks (e.g. a historical mathematical notation).
                if re.fullmatch(r'[+-]?\d{1,3}(?:\.\d{3})+(?:,\d+)?', value):
                    value = value.replace('.', '')
                value = value.replace(',', '.')
            return Decimal(value)
        # Only the explicit French abbreviation permits a compound remainder.
        # A year after "million" is not silently folded into the quantity.
        scale = r'(?:millions?|(?P<abbr>M\.))' if lang == 'fr' else r'millions?'
        remainder_pattern = r'(?(abbr)(?:\s+(' + numeric + r'))?)' if lang == 'fr' else ''
        pattern = re.compile(r'(?<!\w)(' + numeric + r')(?:\s*(' + scale + r')(?=\W|$)' + remainder_pattern + r')?', re.I)
        values = []
        for match in pattern.finditer(text):
            try:
                value = decimal(match[1])
            except ArithmeticError:
                return None
            if match[2]:
                value *= 1_000_000
                if lang == 'fr' and match[4]:
                    try:
                        remainder = decimal(match[4])
                    except ArithmeticError:
                        return None
                    if not 0 <= remainder < 1_000_000:
                        return None
                    value += -remainder if value.is_signed() else remainder
            values.append(value)
        return values
    source_values, target_values = digits(french, 'fr'), digits(english, 'en')
    if source_values is None or target_values is None:
        return False
    source=collections.Counter(source_values);target=collections.Counter(target_values)
    # No invented digit value, and no lost repeated digit occurrence.
    if target-source:return False
    missing=source-target
    words={w:Decimal(i) for i,w in enumerate(['zero','one','two','three','four','five','six','seven','eight','nine','ten','eleven','twelve','thirteen','fourteen','fifteen','sixteen','seventeen','eighteen','nineteen','twenty'])}
    spelled=collections.Counter(words[w] for w in re.findall(r'\b[a-z]+\b',plain(english).lower()) if w in words)
    return not (missing-spelled)

def _sha_text(text: str) -> str:
    return hashlib.sha256(text.encode('utf-8')).hexdigest()

def _csv(value: str) -> list[str]:
    return [v.strip() for v in value.split(',') if v.strip()]

def _verified_relation_import(source: Path, relative: Any, digest: Any) -> bool:
    if not isinstance(relative, str) or not re.fullmatch(r'[0-9a-f]{64}', str(digest or '')):
        return False
    try:
        path = source / relative
        return (not path.is_symlink() and path.is_file()
                and path.resolve().is_relative_to(source.resolve())
                and hashlib.sha256(path.read_bytes()).hexdigest() == digest)
    except (OSError, ValueError):
        return False


def _source_relation_label(call, canonical_by_alias: Mapping[str, set[str]]) -> tuple[str, bool]:
    """Preserve explicit source labels; infer automatic mode only from a proved import."""
    page = call.get('page').strip()
    explicit = call.get('titre-affiché').strip()
    if explicit:
        return explicit, False
    from wikidebia_graph_extract import _split_top_level, literal_relation_title
    # The tolerant import parser collapses duplicate keys. Certify the mode
    # only for literal, unambiguous original parameters.
    raw_params = []
    for segment in _split_top_level(call.raw[2:-2], '|')[1:]:
        pair = _split_top_level(segment, '=', maxsplit=1)
        if len(pair) == 2:
            raw_params.append((pair[0].strip(), pair[1].strip()))
    pages = [value for name, value in raw_params if normalize_key(name) == 'page']
    labels = [(name, value) for name, value in raw_params if normalize_key(name) == 'titre affiche']
    if pages != [page] or sum(name == 'page' for name, _ in raw_params) != 1:
        return page, False
    if labels and (len(labels) != 1 or labels[0] != ('titre-affiché', '')):
        return page, False
    destinations = canonical_by_alias.get(page, set())
    if literal_relation_title(page) and len(destinations) == 1:
        canonical = next(iter(destinations))
        if literal_relation_title(canonical):
            return canonical, True
    # Do not claim a canonical target from a planned merge or a fuzzy alias.
    return page, False


def _approved_relation_label_changes(source: Path) -> list[dict[str, Any]]:
    """Read optional occurrence corrections from the existing finalized title review."""
    path = source / "reviews/fr/page_metadata_review.json"
    if not path.is_file():
        return []
    review = load_json(path, "revue française des titres")
    changes = review.get("relation_label_changes", [])
    if changes == []:
        return []
    from wikidebia_editorial_review import review_sha256 as title_review_sha256
    from wikidebia_translation_review import TranslationReviewError
    lock_path = source / "data/fr_page_metadata_lock.json"
    if (not isinstance(changes, list) or review.get("status") != "approved"
            or review.get("review_scope") != "graph_and_titles"
            or review.get("review_sha256") != title_review_sha256(review)
            or not lock_path.is_file()):
        raise TranslationReviewError("Corrections relationnelles sans revue de titres finalisée")
    lock = load_json(lock_path, "verrou français des titres")
    if any(lock.get(key) != review.get(key) for key in ("debate_id", "work_id", "review_sha256")):
        raise TranslationReviewError("Corrections relationnelles divergentes du verrou des titres")
    return changes


def approved_relation_label_edits(source: Path) -> dict[str, list[tuple[str, str, str, str, str]]]:
    """Resolve approved source/target labels once for the graph checkpoint."""
    changes = _approved_relation_label_changes(source)
    edits: dict[str, list[tuple[str, str, str, str, str]]] = {}
    if changes:
        relation_labels_from_source(source, relation_label_changes=changes, label_edits=edits)
    return edits


def relation_labels_from_source(
    source: Path,
    *,
    exclude_target_node_ids: set[str] | None = None,
    correct_title_typography: bool = False,
    correct_title_ligatures: bool = False,
    relation_label_changes: Any = None,
    label_edits: dict[str, list[tuple[str, str, str, str, str]]] | None = None,
) -> list[dict[str,Any]]:
    from wikidebia_translation_review import TranslationReviewError
    changes = (_approved_relation_label_changes(source)
               if relation_label_changes is None else relation_label_changes)
    if not isinstance(changes, list):
        raise TranslationReviewError("Corrections relationnelles : liste attendue")
    registry,debate,arguments=_source_imports(source)
    provenance=load_json(source/'data/import_provenance.json','provenance française')
    nodes={str(node.get('id')):node for node in (registry.get('graph') or {}).get('nodes') or [] if node.get('status')=='active'}
    title_to_id={}
    canonical_by_alias: dict[str, set[str]] = {}
    for row in provenance.get('pages') or []:
        if not isinstance(row,Mapping) or row.get('kind')!='argument' or not row.get('page_id'):
            continue
        canonical = row.get('canonical_title')
        if (str(row.get('page_id')) in nodes and row.get('status') not in
                {'pending_redirect', 'pending_delete', 'retired_redirect', 'retired_deleted'}
                and isinstance(canonical, str)
                and type(row.get('revision_id')) is int and row['revision_id'] > 0
                and _verified_relation_import(source, row.get('import_path'), row.get('sha256'))):
            # Pywikibot's old redirect_chain discards section information.
            # Only certify the actual imported canonical name, not aliases.
            canonical_by_alias.setdefault(canonical, set()).add(canonical)
        node_id=str(row['page_id'])
        if row.get('status')=='pending_redirect' and row.get('pending_redirect_target_node_id') in nodes:
            node_id=str(row['pending_redirect_target_node_id'])
        for alias in (row.get('canonical_title'), row.get('requested_title'), row.get('source_graph_title'), *(row.get('redirect_chain') or [])):
            title=_strip_markup(str(alias or ''), page_title=True)
            if title:title_to_id[title]=node_id
    for node_id,node in nodes.items():
        title=_strip_markup(str((node.get('fr') or {}).get('canonical_title') or ''), page_title=True)
        if title:title_to_id[title]=node_id
    # Keep one value per occurrence.  A dict keyed only by target used to
    # overwrite the first label when the same page appeared twice with two
    # contextual labels; the later render then rewrote both occurrences with
    # the last value.  Ordered queues preserve every imported occurrence.
    historical_roots: dict[tuple[str, str], collections.deque[tuple[str, str, bool, bool]]] = {}
    debate_template=_outer_template(source/debate['import_path'],{'debat'})
    debate_aliases = canonical_by_alias if _verified_relation_import(source, debate.get('import_path'), debate.get('import_sha256')) else {}
    for branch,param,name in [('pro','arguments-pour','argument pour'),('con','arguments-contre','argument contre')]:
        calls=[c for c in iter_templates(debate_template.get(param)) if normalize_key(c.name)==name]
        for call in calls:
            page=call.get('page').strip();node_id=title_to_id.get(_strip_markup(page, page_title=True))
            if node_id:
                label = call.get('titre-affiché').strip()
                source_text, automatic = _source_relation_label(call, debate_aliases)
                historical_roots.setdefault((branch,node_id),collections.deque()).append(
                    (source_text, page, bool(label), automatic)
                )
    historical_edges: dict[tuple[str, str, str], collections.deque[tuple[str, str, bool, bool]]] = {}
    for arg in arguments:
        template=_outer_template(source/arg['import_path'],{'argument'})
        argument_aliases = canonical_by_alias if _verified_relation_import(source, arg.get('import_path'), arg.get('import_sha256')) else {}
        for relation,param in [('justification','justifications'),('objection','objections')]:
            calls=[c for c in iter_templates(template.get(param)) if normalize_key(c.name)==relation]
            for call in calls:
                page=call.get('page').strip();child_id=title_to_id.get(_strip_markup(page, page_title=True))
                if child_id:
                    label = call.get('titre-affiché').strip()
                    source_text, automatic = _source_relation_label(call, argument_aliases)
                    historical_edges.setdefault(
                        (arg['id'],relation,child_id),collections.deque()
                    ).append((source_text, page, bool(label), automatic))
    result=[]
    locations: dict[str, tuple[str, str, str]] = {}
    for branch in ('pro','con'):
        occs=sorted([o for o in registry['graph']['occurrences'] if o.get('depth')==1 and o.get('branch')==branch],key=lambda o:(int(o.get('order') or 0),str(o.get('id') or '')))
        for occ in occs:
            node_id=str(occ['node_id'])
            labels=historical_roots.get((branch,node_id))
            automatic = False
            if labels:
                source_text, literal_target, explicit, automatic = labels.popleft()
                if explicit:
                    locations['root:'+occ['id']] = ('debate', 'arguments-pour' if branch == 'pro' else 'arguments-contre', literal_target)
            else:
                # A reviewed graph edit may introduce a genuinely new
                # occurrence that has no imported historical counterpart.
                # Its reviewed node label is the source label for that new
                # occurrence.  Publication compares existing remote labels
                # independently and blocks this fallback for retained rows.
                source_text=str((nodes.get(node_id,{}).get('fr') or {}).get('displayed_title') or '')
            if not source_text:raise TranslationReviewError('Titre affiché français principal absent : '+node_id)
            result.append(dict(id='root:'+occ['id'],source_page_id='debate',target_node_id=node_id,relation=branch,source_text=source_text))
            if automatic:
                result[-1]['source_title_automatic'] = True
    edges=sorted([e for e in registry['graph']['edges'] if e.get('status')=='active'],key=lambda e:(str(e.get('parent_node_id') or ''),str(e.get('relation') or ''),int(e.get('order') or 0),str(e.get('id') or '')))
    for edge in edges:
        parent_id=str(edge['parent_node_id']);child_id=str(edge['child_node_id']);relation=str(edge['relation'])
        labels=historical_edges.get((parent_id,relation,child_id))
        automatic = False
        if labels:
            source_text, literal_target, explicit, automatic = labels.popleft()
            if explicit:
                locations['edge:'+str(edge['id'])] = (parent_id, 'justifications' if relation == 'justification' else 'objections', literal_target)
        else:
            previous = [
                label for (parent,_,child),values in historical_edges.items()
                if parent==parent_id and child==child_id for label in values
            ]
            previous_labels = {label[0] for label in previous}
            if len(previous_labels) == 1:
                source_text = next(iter(previous_labels))
                automatic = all(label[3] for label in previous)
            else:
                source_text = str((nodes.get(child_id,{}).get('fr') or {}).get('displayed_title') or '')
        if not source_text:raise TranslationReviewError('Titre affiché français relationnel absent : '+str(edge.get('id')))
        result.append(dict(id='edge:'+str(edge['id']),source_page_id=parent_id,target_node_id=child_id,relation=relation,source_text=source_text))
        if automatic:
            result[-1]['source_title_automatic'] = True
    if changes:
        from wikidebia_title_structure import normalize_french_title_typography
        from wikidebia_update import relabel_argument_links, UpdateError
        by_id = {row['id']: row for row in result}
        edits: dict[str, list[tuple[str, str, str, str, str]]] = {}
        selected = set()
        for change in changes:
            if (not isinstance(change, dict)
                    or set(change) != {"id", "source_text", "proposed_text", "rationale"}):
                raise TranslationReviewError("Correction relationnelle : id, source_text, proposed_text et rationale attendus")
            oid = change.get("id")
            if not isinstance(oid, str) or oid not in locations or oid in selected:
                raise TranslationReviewError(f"Occurrence relationnelle non historique, absente ou ambiguë : {oid}")
            row = by_id[oid]
            before, after = change.get("source_text"), change.get("proposed_text")
            rationale = change.get("rationale")
            if (before != row["source_text"] or not isinstance(after, str) or not after
                    or after != after.strip() or before == after
                    or normalize_french_title_typography(after) != after
                    or not isinstance(rationale, str) or not rationale.strip()):
                raise TranslationReviewError(f"Correction relationnelle non justifiée ou divergente : {oid}")
            parent, field, literal_target = locations[oid]
            canonical_target = str((nodes[row["target_node_id"]].get("fr") or {}).get("canonical_title") or "")
            if not canonical_target:
                raise TranslationReviewError(f"Cible canonique absente : {oid}")
            edits.setdefault(parent, []).append((field, literal_target, before, after, canonical_target))
            row["source_text"] = after
            row.pop("source_title_automatic", None)
            selected.add(oid)
        imports = {"debate": debate, **{arg["id"]: arg for arg in arguments}}
        for parent, planned in edits.items():
            row = imports[parent]
            raw = (source / row["import_path"]).read_bytes()
            if hashlib.sha256(raw).hexdigest() != row["import_sha256"]:
                raise TranslationReviewError(f"Import historique divergent : {parent}")
            kind = "debate" if parent == "debate" else "argument"
            try:
                # Require a unique explicit literal occurrence on the real source.
                relabel_argument_links(raw.decode("utf-8"), "fr", kind, [edit[:4] for edit in planned])
            except (UpdateError, UnicodeDecodeError) as exc:
                raise TranslationReviewError(f"Correction relationnelle impossible pour {parent} : {exc}") from exc
        if label_edits is not None:
            label_edits.update(edits)
    if correct_title_typography or correct_title_ligatures:
        from wikidebia_title_structure import normalize_french_title_typography, split_title_ligatures
        correct_title = normalize_french_title_typography if correct_title_typography else split_title_ligatures
        for row in result:
            row['source_text'] = correct_title(row['source_text'])
    excluded = exclude_target_node_ids or set()
    return [row for row in result if str(row.get('target_node_id') or '') not in excluded]

def validate_relation_labels(
    rows: Any,
    source: Path,
    *,
    exclude_target_node_ids: set[str] | None = None,
) -> list[dict[str,Any]]:
    from wikidebia_translation_review import TranslationReviewError
    result, errors = partition_relation_labels(
        rows, source, exclude_target_node_ids=exclude_target_node_ids)
    if errors:
        raise TranslationReviewError(next(iter(errors.values()))[0])
    return result


def partition_relation_labels(
    rows: Any, source: Path, *, exclude_target_node_ids: set[str] | None = None,
) -> tuple[list[dict[str, Any]], dict[str | None, list[str]]]:
    """Assign label errors to the parent from the authoritative French graph."""
    expected = relation_labels_from_source(source, exclude_target_node_ids=exclude_target_node_ids)
    return partition_expected_relation_labels(rows, expected)


def partition_expected_relation_labels(rows: Any, expected: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], dict[str | None, list[str]]]:
    """Reuse the occurrence review contract for a checkpoint-derived subset."""
    by_id = collections.defaultdict(list)
    errors = collections.defaultdict(list)
    if not isinstance(rows, list):
        errors[None].append("Couverture des libellés contextuels incomplète")
        rows = []
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("id"), str):
            errors[None].append("Libellé contextuel sans identifiant valide")
        else:
            by_id[row["id"]].append(row)
    result = []
    for original in expected:
        label_id = original["id"]
        owner = original["source_page_id"]
        matches = by_id.pop(label_id, [])
        if len(matches) != 1:
            errors[owner].append("Couverture des libellés contextuels incomplète ou dupliquée : " + label_id)
            continue
        row = matches[0]
        if (any(row.get(k) != v for k, v in original.items())
                or (row.get('source_title_automatic') is True) != (original.get('source_title_automatic') is True)):
            errors[owner].append("Source d’un libellé contextuel modifiée : " + label_id)
            continue
        if not str(row.get("translated_text") or "").strip() or row.get("equivalent_to_french") is not True or len(str(row.get("review_note") or "").strip()) < 12:
            errors[owner].append("Libellé contextuel non traduit ou non revu : " + label_id)
            continue
        result.append(copy.deepcopy(row))
    if by_id:
        errors[None].append("Libellés contextuels inconnus : " + ", ".join(sorted(by_id)))
    return result, dict(errors)


def freeze_imported_source(project_root: Path, debate_id: str, work_id: str, *, reviewer: str, note: str,
                           translation_only: bool = False) -> dict[str, Any]:
    from wikidebia_translation_review import TranslationReviewError
    if not translation_only:
        raise TranslationReviewError(
            "Le gel français est réservé à une demande explicite du propriétaire de traduction seule "
            "(--translation-only). Pour une édition-traduction ordinaire, terminer la revue de contenu français "
            "et publier ses corrections, notamment les rubriques et mots-clés.")
    if len(reviewer.strip()) < 3 or len(note.strip()) < 30:
        raise TranslationReviewError("Le gel de source exige un relecteur et une justification explicite de préservation")
    workspace, meta = _load_workspace(project_root, debate_id, work_id)
    # The dedicated translation-only route is not an escape hatch from a
    # standard orchestrated editorial Work. The latter must finish its review.
    workflow_path = project_root / ".state/workflows" / debate_id / "workflow.json"
    if workflow_path.is_file():
        workflow = load_json(workflow_path, "workflow éditorial")
        if (workflow.get("work_id") == work_id
                and workflow.get("phase") not in {"published", "already_translated"}
                and not workflow.get("preserved_publication_release_sha256")):
            raise TranslationReviewError(
                "Un workflow éditorial ordinaire est déjà ouvert : conserver et terminer la revue "
                "française existante. Le gel ne peut pas la remplacer.")
    if meta.get('status') not in {'fr_titles_applied', 'fr_metadata_applied', 'fr_content_review_ready'}:
        raise TranslationReviewError("Le gel historique exige des titres français déjà revus et appliqués")
    _assert_source_unchanged(project_root, debate_id, meta)
    source = _assert_reviewed_copy(workspace, meta)
    target = workspace/'content-reviewed-copy'
    if target.exists():
        raise TranslationReviewError('Une base française existe déjà ; elle ne peut pas être écrasée')
    temporary=Path(tempfile.mkdtemp(prefix='.translation-source-',dir=workspace))
    shutil.copytree(source,temporary,dirs_exist_ok=True)
    graph_rebase = _rebase_imports_on_published_graph(
        project_root.resolve(), debate_id, work_id, temporary,
    )
    frozen_source = temporary
    title_lock = load_json(frozen_source/'data/fr_page_metadata_lock.json', 'titres français verrouillés')
    registry, debate, arguments = _source_imports(frozen_source)
    preserved_placements = verify_preserved_placement_review(frozen_source, registry)
    provenance = load_json(frozen_source/'data/import_provenance.json', 'provenance française')
    imported = provenance.get('pages') or []
    if not imported or any(not r.get('revision_id') or not r.get('sha256') for r in imported):
        raise TranslationReviewError('Le gel exige des révisions distantes et empreintes attestées pour toutes les pages')
    for row in imported:
        path = frozen_source/row['import_path']
        if path.is_symlink() or not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != row['sha256']:
            raise TranslationReviewError('Import français divergent : '+str(row.get('import_path')))
    if any(s.get('page_origin') != 'preexisting' for s in [debate,*arguments]):
        raise TranslationReviewError('Les pages françaises nouvelles doivent suivre la revue de création')
    if (source/'output').exists():
        raise TranslationReviewError('Le gel ne reprend pas de pages finales')
    labels = relation_labels_from_source(frozen_source)
    from wikidebia_title_structure import normalize_french_title_typography
    invalid = [row['id'] for row in labels if normalize_french_title_typography(row['source_text']) != row['source_text']]
    if invalid:
        shutil.rmtree(temporary)
        raise TranslationReviewError("Libellés français avec ligatures ou apostrophes typographiques : corriger au checkpoint graphe/titres avant traduction : " + ", ".join(invalid[:10]))
    metadata = copy.deepcopy(title_lock)
    by_id = {r['entity_id']:r for r in metadata['arguments']}
    stamp = now_iso()
    pages = [('debate',debate,metadata['debate']), *[(r['id'],r,by_id[r['id']]) for r in arguments]]
    usages: dict[str,list[dict[str,str]]] = {}
    for page_id, content, page_meta in pages:
        template = _outer_template(frozen_source/content['import_path'], {'debat'} if page_id=='debate' else {'argument'})
        # Read actual imported parameters, never the importer's classification defaults.
        page_meta.update(id=page_id, rubriques=_csv(template.get('rubriques')),
                         keywords=_csv(template.get('mots-clés')),
                         source_parameter_presence=copy.deepcopy(content['source_parameter_presence']),
                         source_import_sha256=content['import_sha256'], source_preservation_policy=POLICY)
        for term in page_meta['keywords']:
            usages.setdefault(term,[]).append(dict(page_type='debate' if page_id=='debate' else 'argument',page_id=page_id))
    nodes_by_id = {
        str(node.get('id')): node
        for node in (registry.get('graph') or {}).get('nodes') or []
    }
    for page_id, _content, page_meta in pages:
        if page_id == 'debate':
            continue
        node = nodes_by_id.get(page_id)
        if node is None:
            raise TranslationReviewError('Nœud français absent pendant le gel : '+page_id)
        node.setdefault('fr', {})['rubriques'] = copy.deepcopy(page_meta['rubriques'])
        node['fr']['keywords'] = copy.deepcopy(page_meta['keywords'])
    write_json(frozen_source/'data/registre_debat.json', registry)
    projection_path = frozen_source/'graph/graphe_argumentatif.json'
    if projection_path.is_file():
        projection = load_json(projection_path, 'projection du graphe')
        projection['nodes'] = copy.deepcopy((registry.get('graph') or {}).get('nodes') or [])
        write_json(projection_path, projection)
    final_debate = copy.deepcopy(debate)
    final_debate.update(documentation={k:[] for k in debate['documentation_raw']},
        introduction_provenance='historical_existing' if debate['introduction'] else 'historical_absent',
        historical_introduction_present=bool(debate['introduction']), historical_introduction_sha256=_sha_text(debate['introduction']),
        historical_text_decision='preserved',historical_content_preserved=True,
        documentary_review_status='historical_references_preserved_not_reverified',source_preservation_policy=POLICY)
    final_arguments=[]
    for arg in arguments:
        row=copy.deepcopy(arg)
        row.update(sources={k:[] for k in arg['documentation_raw']},summary_provenance='historical_existing' if arg['summary'] else 'historical_absent',
            historical_summary_present=bool(arg['summary']),historical_summary_sha256=_sha_text(arg['summary']),
            historical_text_decision='preserved',historical_content_preserved=True,
            quantitative_claims_verified=False,documentary_review_status='historical_references_preserved_not_reverified',source_preservation_policy=POLICY)
        final_arguments.append(row)
    receipt=dict(schema='wikidebia-translation-source-preservation-1.0',policy=POLICY,debate_id=debate_id,work_id=work_id,
        status='frozen_as_imported',reviewer=reviewer,reviewed_at=stamp,note=note,
        documentary_reverification_claimed=False,french_pages_changed=False,pages=copy.deepcopy(imported))
    if preserved_placements is not None:
        receipt['preserved_placements_sha256'] = preserved_placements
    receipt['receipt_sha256']=hashlib.sha256(canonical_json(receipt)).hexdigest()
    metadata.update(source_preservation_policy=POLICY,source_preservation_receipt_sha256=receipt['receipt_sha256'])
    content=dict(schema='wikidebia-fr-content-lock-1.0',debate_id=debate_id,work_id=work_id,status='frozen_as_imported',
        review_sha256=receipt['receipt_sha256'],source_preservation_policy=POLICY,source_preservation_receipt_sha256=receipt['receipt_sha256'],
        debate=final_debate,arguments=final_arguments)
    # Vocabulary preserves source spellings and relevance order; no keyword quota or cleanup.
    lexical=load_json(workspace/'data/keyword_vocabulary_working.json','formes lexicales françaises')
    lexical_by_fr={r.get('fr'):r for r in lexical.get('entries') or []}
    common_forms = {term.casefold(): row for term, row in lexical_by_fr.items()
                    if isinstance(term, str) and row.get('kind') in {'noun', 'noun_phrase'}}
    entries=[]
    for term,term_usages in sorted(usages.items()):
        form = lexical_by_fr.get(term) or common_forms.get(term.casefold(), {})
        if not form and graph_rebase is not None:
            letters = [char for char in term if char.isalpha()]
            kind = (
                'acronym' if len(letters) >= 2 and all(char.isupper() for char in letters)
                else ('noun_phrase' if len(term.split()) > 1 else 'noun')
            )
            form = {
                'kind': kind,
                'capitalization_policy': 'canonical_acronym' if kind == 'acronym' else 'lowercase_common',
                'lexical_form_reviewed': True,
            }
        if form.get('kind') not in {'noun','noun_phrase','proper_name','acronym'} or not form.get('capitalization_policy') or form.get('lexical_form_reviewed') is not True:
            raise TranslationReviewError('Forme lexicale source à revoir avant gel : '+term)
        tokens = re.findall(r"[A-Za-zÀ-ÿ0-9]+(?:[’'-][A-Za-zÀ-ÿ0-9]+)*", term)
        multiword_exception = len(tokens) > 2 or bool(re.search(r"\b(?:de|du|des|la|le|et)\b|\bd[’']", term, re.I))
        entries.append(dict(concept_id='KWD-'+_sha_text(term)[:12].upper(),fr=term,en=None,
            kind=form['kind'],capitalization_policy=form['capitalization_policy'],
            atomic_concept=True,compositional_intersection=False,
            multiword_exception=multiword_exception,
            **({'multiword_exception_rationale': (
                f'Locution conceptuelle historique « {term} » conservée comme catégorie de navigation atomique.'
            )} if multiword_exception else {}),
            scope='site_navigation',cross_debate_reusable=True,
            local_frequency_is_validity_criterion=False,
            usage_count_in_debate=sum(1 for usage in term_usages if usage.get('page_type')=='argument'),
            usages=term_usages,status='source_preserved'))
    write_json(temporary/'data/fr_page_metadata_lock.json',metadata)
    write_json(temporary/'data/fr_content_lock.json',content)
    write_json(temporary/'data/keyword_vocabulary.json',dict(debate_id=debate_id,entries=entries,status='source_preserved'))
    write_json(temporary/'data/source_preservation_receipt.json',receipt)
    verify_frozen_source(temporary,metadata,content)
    os.replace(temporary,target)
    tree_sha=full_tree_sha256(target)
    meta.update(status='fr_source_preserved',content_reviewed_copy=dict(tree_sha256=tree_sha,mode=POLICY),
                source_preservation=dict(policy=POLICY,receipt_sha256=receipt['receipt_sha256']))
    meta['workspace_sha256']=None
    meta['workspace_sha256']=workspace_receipt_hash(meta)
    write_json(workspace/'workspace.json',meta)
    readiness=load_json(workspace/'reviews/en/translation_readiness.json','préparation anglaise')
    readiness.update(status='ready_for_translation',source_preservation_policy=POLICY)
    write_json(workspace/'reviews/en/translation_readiness.json',readiness)
    return dict(status='fr_source_preserved',pages=len(imported),receipt_sha256=receipt['receipt_sha256'],french_pages_changed=False,documentary_reverification_claimed=False)

def restore_pending_content_review(workspace: Path, meta: Mapping[str, Any]) -> None:
    """Recover a legacy freeze before translation, retaining its exact copy."""
    from wikidebia_translation_review import TranslationReviewError
    source = workspace / "content-reviewed-copy"
    review_path = workspace / "reviews/fr/content_review.json"
    readiness_path = workspace / "reviews/en/translation_readiness.json"
    meta_path = workspace / "workspace.json"
    expected = (meta.get("content_reviewed_copy") or {}).get("tree_sha256")
    if (meta.get("status") != "fr_source_preserved"
            or (meta.get("french_content_review") or {}).get("status") != "prepared"
            or not review_path.is_file()
            or (workspace / "reviews/en/translation_review.json").exists()
            or any((workspace / name).exists() for name in ("translated-copy", "rendered-copy", "release-copy"))
            or not expected):
        raise TranslationReviewError(
            "Source française gelée sans revue de contenu : conserver les traductions et publications "
            "déjà acquises et reprendre la correction française sur un périmètre éditorial distinct.")
    archive = workspace / "reviews/fr/history" / ("content-reviewed-copy.preserved." + expected)
    # The immutable copy may already have been archived before an interruption.
    if source.is_dir():
        if archive.exists() or full_tree_sha256(source) != expected:
            raise TranslationReviewError("La copie française gelée diverge ou son archive est déjà occupée")
    elif not archive.is_dir() or full_tree_sha256(archive) != expected:
        raise TranslationReviewError("Copie française gelée introuvable pour la reprise de la revue")
    frozen = source if source.is_dir() else archive
    receipt = load_json(frozen / "data/source_preservation_receipt.json", "reçu de préservation")
    if (receipt.get("receipt_sha256") != (meta.get("source_preservation") or {}).get("receipt_sha256")
            or receipt.get("receipt_sha256") != _signed_object_sha(receipt, "receipt_sha256")
            or receipt.get("policy") != POLICY
            or receipt.get("debate_id") != meta.get("debate_id")
            or receipt.get("work_id") != meta.get("work_id")):
        raise TranslationReviewError("Le reçu de préservation française diverge du workspace")
    readiness = load_json(readiness_path, "préparation anglaise")
    readiness.pop("source_preservation_policy", None)
    readiness["status"] = "blocked_by_french_content_review"
    for item in readiness.get("items") or []:
        item["translation_status"] = "blocked_by_french_content_review"
    updated = copy.deepcopy(meta)
    updated.pop("source_preservation", None)
    updated.pop("content_reviewed_copy", None)
    updated["status"] = "fr_content_review_ready"
    updated["workspace_sha256"] = None
    updated["workspace_sha256"] = workspace_receipt_hash(updated)
    if source.is_dir():
        archive.parent.mkdir(parents=True, exist_ok=True)
        os.replace(source, archive)
    write_json(readiness_path, readiness)
    write_json(meta_path, updated)


def verify_frozen_source(source: Path, metadata: Mapping[str, Any], content: Mapping[str, Any]) -> None:
    from wikidebia_translation_review import TranslationReviewError
    if not content.get('source_preservation_policy'):
        return
    if content.get('source_preservation_policy') != POLICY:
        raise TranslationReviewError('Politique de préservation historique inconnue')
    receipt=load_json(source/'data/source_preservation_receipt.json','reçu de préservation')
    body=copy.deepcopy(receipt);sha=body.pop('receipt_sha256',None)
    if sha!=hashlib.sha256(canonical_json(body)).hexdigest() or content.get('source_preservation_receipt_sha256')!=sha or metadata.get('source_preservation_receipt_sha256')!=sha:
        raise TranslationReviewError('Empreinte du reçu de source historique divergente')
    registry,debate,arguments=_source_imports(source)
    if receipt.get('preserved_placements_sha256') != verify_preserved_placement_review(source, registry):
        raise TranslationReviewError('La revue du graphe conservé ne correspond plus au reçu de gel')
    locked={r['id']:r for r in content['arguments']};meta_by_id={r.get('id') or r.get('entity_id'):r for r in metadata['arguments']}
    for row in receipt['pages']:
        p=source/row['import_path']
        if p.is_symlink() or not p.is_file() or hashlib.sha256(p.read_bytes()).hexdigest()!=row['sha256']:
            raise TranslationReviewError('Page historique modifiée après gel : '+row['import_path'])
    for page_id,original,frozen,page_meta in [('debate',debate,content['debate'],metadata['debate']), *[(r['id'],r,locked[r['id']],meta_by_id[r['id']]) for r in arguments]]:
        for field in ('introduction','summary','citations','citation_passages','documentation_raw','preserved_parameters','source_parameter_presence','import_sha256'):
            if original.get(field)!=frozen.get(field):
                raise TranslationReviewError(f'Champ français historique modifié : {page_id}/{field}')
        template=_outer_template(source/original['import_path'],{'debat'} if page_id=='debate' else {'argument'})
        if page_meta.get('rubriques')!=_csv(template.get('rubriques')) or page_meta.get('keywords')!=_csv(template.get('mots-clés')):
            raise TranslationReviewError('Classification historique non fidèle : '+page_id)
