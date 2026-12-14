"""Validate an audited extraction of a published English debate."""

from collections import Counter, defaultdict
from graphlib import CycleError, TopologicalSorter
from hashlib import sha256
from pathlib import Path
from urllib.parse import unquote

from . import __version__
from .editorial import displayed_title_issues, keyword_form_issues
from .graph import contextual_title_issues
from .package import PackageContext
from .report import Report, finding_layer, portable_display_path
from .wikicode import (
    EN_SECTIONS,
    _protected_page_parameters_for_manifest,
    Template,
    WikiParseError,
    get_subs,
    parse_template,
    relation_pairs,
    split_list,
    validate_template_shape,
)

SNAPSHOT = 'snapshot/snapshot_manifest.json'
PUBLISHED_SCOPES = ['schema', 'coherence', 'graph', 'sources', 'files', 'wikicode', 'editorial']
CORPUS_ONLY_SCOPES = ['batches', 'bilingual', 'workflow']


def _index(rows, key, report, path):
    if not isinstance(rows, list) or not all(
        isinstance(row, dict) and isinstance(row.get(key), str) and row[key].strip() for row in rows
    ):
        report.error('WDV-SCH-001', f'Liste invalide ou champ {key} absent', path=path)
        return {}
    result = {row[key]: row for row in rows}
    if len(result) != len(rows):
        report.error('WDV-GRA-001', f'Valeurs dupliquées pour {key}', path=path)
    return result


def _read_verified(ctx, rel, row, check_hashes):
    payload = ctx.read_bytes(rel, required=True)
    if payload is not None and check_hashes and (
        row.get('size_bytes') != len(payload) or row.get('sha256') != sha256(payload).hexdigest()
    ):
        ctx.report.error('WDV-FS-003', 'Taille ou empreinte SHA-256 divergente', path=rel)
        return None
    return payload


def _check_graph(report, path, graph, pages, root, templates):
    nodes = _index(graph.get('noeuds'), 'titre', report, path)
    expected_nodes = set(pages) - {root}
    if set(nodes) != expected_nodes:
        report.error('WDV-GRA-014', 'Nœuds du graphe et pages du snapshot divergents', path=path, details={
            'missing_pages': sorted(set(nodes) - expected_nodes), 'missing_nodes': sorted(expected_nodes - set(nodes)),
        })
    for title in nodes.keys() & expected_nodes:
        if nodes[title].get('revision_id') != pages[title].get('revision_id'):
            report.error('WDV-GRA-014', 'Révision du nœud divergente', path=title)

    aliases = graph.get('aliases_et_redirections_observés', {})
    if not isinstance(aliases, dict) or not all(isinstance(v, str) and v in pages for v in aliases.values()):
        report.error('WDV-GRA-003', 'Cible de redirection absente du snapshot', path=path)
        aliases = {}
    arcs = []
    for branch in ('pour', 'contre'):
        roots = graph.get(f'arguments_{branch}_niveau_1')
        if not isinstance(roots, list) or not roots or not all(isinstance(t, str) for t in roots):
            report.error('WDV-GRA-017', f'Branche {branch} absente ou invalide', path=path)
            continue
        arcs.extend((root, branch, title) for title in roots)
    relations = graph.get('relations')
    if not isinstance(relations, list):
        report.error('WDV-SCH-001', 'Liste des relations invalide', path=path)
        return
    for row in relations:
        if not isinstance(row, dict) or row.get('relation') not in ('justification', 'objection') or not all(
            isinstance(row.get(k), str) for k in ('source', 'cible')
        ):
            report.error('WDV-GRA-004', 'Relation argumentative invalide', path=path)
            continue
        arcs.append((row['source'], row['relation'], row['cible']))

    sorter = TopologicalSorter({title: [] for title in pages})
    forward = defaultdict(set)
    declared = defaultdict(Counter)
    for parent, kind, child in arcs:
        if parent not in pages or child not in expected_nodes:
            report.error('WDV-GRA-003', 'Cible ou page parente absente', path=parent, details={'target': child})
            continue
        declared[parent][kind, child] += 1
        if declared[parent][kind, child] > 1:
            report.error('WDV-GRA-007', 'Relation directe dupliquée', path=parent, details={'target': child, 'kind': kind})
        forward[parent].add(child)
        sorter.add(child, parent)
    try:
        ordered = tuple(sorter.static_order())
    except CycleError as exc:
        report.error('WDV-GRA-005', 'Cycle dans le graphe argumentatif', path=path, details={'cycle': exc.args[1]})
    else:
        reached = {root}
        for title in ordered:
            if title in reached:
                reached.update(forward[title])
        if pages.keys() - reached:
            report.error('WDV-GRA-012', 'Pages inaccessibles depuis le débat', path=path,
                         details={'titles': sorted(pages.keys() - reached)})

    external = graph.get('liens_interwiki_verifies', [])
    if not isinstance(external, list):
        report.error('WDV-GRA-014', 'Liste des liens interwiki vérifiés invalide', path=path)
        external = []
    interwiki_counts = defaultdict(Counter)
    for link in external:
        if not isinstance(link, dict) or not all(isinstance(link.get(k), str) for k in (
            'source', 'relation', 'cible', 'titre_canonique', 'url',
        )):
            report.error('WDV-GRA-014', 'Lien interwiki mal formé', path=path)
            continue
        parent, kind, target = link['source'], link['relation'], link['cible']
        url = link['url']
        prefix = 'https://fr.wikidebates.org/wiki/'
        destination = unquote(url.removeprefix(prefix)).replace('_', ' ')
        revision = link.get('revision_id')
        if (parent not in expected_nodes or parent not in templates or kind not in ('justification', 'objection')
                or not target.startswith(':fr:') or not target[4:].strip() or target in pages
                or not url.startswith(prefix) or '?' in url or '#' in url
                or not destination or destination != link['titre_canonique']
                or type(revision) is not int or revision <= 0):
            report.error('WDV-GRA-014', 'Lien interwiki non vérifié', path=parent, details={'target': target})
            continue
        interwiki_counts[parent][kind, target] += 1
        if interwiki_counts[parent][kind, target] > 1:
            report.error('WDV-GRA-007', 'Relation interwiki directe dupliquée', path=parent, details={'target': target, 'kind': kind})
    root_parameters = {'pro-arguments': 'pour', 'con-arguments': 'contre'}
    child_parameters = {'justifications': 'justification', 'objections': 'objection'}
    for title, template in templates.items():
        parameters = root_parameters if title == root else child_parameters
        observed = Counter()
        for parameter, kind in parameters.items():
            for target, _ in relation_pairs(get_subs(template, parameter), 'en'):
                if target:
                    target = target.replace('_', ' ').strip()
                    observed[kind, aliases.get(target, target)] += 1
        linked = interwiki_counts[title]
        if linked - observed:
            report.error('WDV-GRA-014', 'Lien interwiki vérifié absent du wikicode', path=title,
                         details={'links': list((linked - observed).elements())})
        observed -= linked
        node = nodes.get(title, {})
        if node.get('statut') in ('frontière_débat_détaillé', 'frontière_traduction_anglaise_existante', 'frontière_profondeur'):
            # The extractor can deliberately omit links at a crawl boundary.
            if not (declared[title] - observed):
                continue
        if observed != declared[title]:
            report.error('WDV-GRA-014', 'Relations du wikicode et du graphe divergentes', path=title, details={
                'absent_from_graph': list((observed - declared[title]).elements()),
                'absent_from_page': list((declared[title] - observed).elements()),
            })


def _check_editorial(report, title, template, kind):
    terms = split_list(template.one('keywords') or '')
    errors = keyword_form_issues(terms, enforce_count=False)
    sections = split_list(template.one('sections') or '')
    unknown = sorted(set(sections) - set(EN_SECTIONS))
    if not terms:
        errors.append('empty_list')
    if errors or unknown or not sections:
        report.error('WDV-EDT-008', 'Classification anglaise mal formée', path=title, details={
            'keyword_issues': errors, 'unknown_sections': unknown, 'missing_sections': not sections,
        })
    if kind == 'argument' and (reasons := contextual_title_issues(title, 'en')):
        report.warning('WDV-EDT-016', 'Référent du titre canonique à vérifier', path=title, details={'reasons': reasons})
    for param in ('pro-arguments', 'con-arguments', 'justifications', 'objections'):
        for target, label in relation_pairs(get_subs(template, param), 'en'):
            if label and (reasons := set(displayed_title_issues(label, 'en')) - {'too_short', 'lowercase_initial', 'ellipsis'}):
                report.error('WDV-EDT-007', 'Titre affiché mal formé', path=title,
                             details={'target': target, 'title': label, 'reasons': sorted(reasons)})


def validate_published_snapshot(root, scopes=None):
    selected = PUBLISHED_SCOPES if not scopes or 'all' in scopes else scopes
    report = Report(__version__, portable_display_path(root), selected)
    report.metrics['published_snapshot'] = {'language': 'en', 'inapplicable_scopes': CORPUS_ONLY_SCOPES}
    if set(selected) - set(PUBLISHED_SCOPES):
        report.error('WDV-SCH-001', 'Portée réservée au corpus de production',
                     details={'scopes': sorted(set(selected) - set(PUBLISHED_SCOPES))})
        return report
    # Reuse the page checks without introducing a production corpus manifest.
    ctx = PackageContext(Path(root), report, {'manifest.json': {}, 'data/registre_debat.json': {}})
    manifests = sorted(ctx.root.glob('*_manifest_sha256_*.json'))
    if len(manifests) != 1:
        report.error('WDV-FS-001', 'Un manifeste de paquet d’extraction audité est requis')
        return report
    manifest = ctx.load_json(manifests[0].name, required=True)
    if not isinstance(manifest, dict) or manifest.get('schema') != 'wikidebia-graph-extraction-package-1.0':
        report.error('WDV-SCH-001', 'Manifeste de paquet d’extraction invalide', path=manifests[0].name)
        return report
    entries = _index(manifest.get('files'), 'path', report, manifests[0].name)
    graph_files = [name for name in entries if '_graphe_recursif_' in name and name.endswith('.json')]
    if manifest.get('declared_file_count') != len(entries) or len(graph_files) != 1 or SNAPSHOT not in entries:
        report.error('WDV-SCH-001', 'Inventaire du paquet incomplet ou incohérent', path=manifests[0].name)
        return report
    if manifest.get('audit_status') != 'passed':
        report.error('WDV-GRA-014', 'Le paquet d’extraction n’a pas réussi son audit', path=manifests[0].name)
    if 'files' in selected:
        for name, row in entries.items():
            _read_verified(ctx, name, row, True)
    snapshot = ctx.load_json(SNAPSHOT, required=True)
    if not isinstance(snapshot, dict) or snapshot.get('schema') != 'wikidebia-graph-snapshot-1.0':
        report.error('WDV-SCH-001', 'Manifeste de snapshot invalide', path=SNAPSHOT)
        return report
    debate = snapshot.get('debate')
    args = snapshot.get('arguments')
    if not isinstance(debate, dict) or not isinstance(args, list):
        report.error('WDV-SCH-001', 'Le débat et sa liste d’arguments sont requis', path=SNAPSHOT)
        return report
    rows = [debate, *args]
    pages = _index(rows, 'canonical_title', report, SNAPSHOT)
    _index(rows, 'relative_path', report, SNAPSHOT)
    root_title = debate.get('canonical_title')
    if not pages or not all(str(row.get('url', '')).startswith('https://en.wikidebates.org/wiki/') for row in pages.values()):
        report.error('WDV-SCH-001', 'Le snapshot doit contenir des pages du wiki anglais', path=SNAPSHOT)
        return report
    if 'coherence' in selected and (manifest.get('debate') != root_title or snapshot.get('counts') != {
        'debate_pages': 1, 'argument_pages': len(args), 'total_pages': len(pages),
    }):
        report.error('WDV-GRA-013', 'Titre ou compteurs du snapshot divergents', path=SNAPSHOT)
    report.metrics['published_snapshot'].update({'pages': len(pages), 'historically_absent_prose': 0})

    templates = {}
    for title, row in pages.items():
        relative = row.get('relative_path')
        if not isinstance(relative, str) or f'snapshot/{relative}' not in entries or type(row.get('revision_id')) is not int or row['revision_id'] <= 0:
            report.error('WDV-SCH-001', 'Chemin ou révision de page absent du snapshot', path=title)
            continue
        payload = _read_verified(ctx, f'snapshot/{relative}', row, 'files' in selected)
        if payload is None:
            continue
        try:
            template = parse_template(payload.decode('utf-8'))
        except (UnicodeDecodeError, WikiParseError) as exc:
            report.error('WDV-MWK-001', f'Wikicode illisible : {exc}', path=title)
            continue
        templates[title] = template
        kind = 'debate' if title == root_title else 'argument'
        if template.one('introduction' if kind == 'debate' else 'summary') is None:
            report.metrics['published_snapshot']['historically_absent_prose'] += 1
        if 'wikicode' in selected or 'sources' in selected:
            _check_page(ctx, title, template, kind, include_wikicode='wikicode' in selected)
        if 'editorial' in selected:
            _check_editorial(report, title, template, kind)
    if 'graph' in selected or 'coherence' in selected:
        graph = ctx.load_json(graph_files[0], required=True)
        if isinstance(graph, dict) and isinstance(graph.get('metadata'), dict):
            if graph['metadata'].get('débat') != root_title:
                report.error('WDV-GRA-014', 'Titre du graphe divergent', path=graph_files[0])
            _check_graph(report, graph_files[0], graph, pages, root_title, templates)
        else:
            report.error('WDV-SCH-001', 'Graphe du snapshot invalide', path=graph_files[0])
    return report


def _check_page(ctx, title, template, kind, *, include_wikicode):
    preservation = {}
    page = {'page_origin': 'preexisting', 'page_id': title, 'creation_date': template.one('creation-date')}
    for field in _protected_page_parameters_for_manifest(ctx, 'en', kind, page):
        value = template.one(field)
        preservation[field] = {'present': True, 'value': value} if value else {'present': False}
    mark = len(ctx.report.findings)
    validate_template_shape(ctx, template, 'en', kind, title, {
        **page, 'preserved_parameters': preservation,
    }, published_snapshot=True)
    if not include_wikicode:
        ctx.report.findings[mark:] = [f for f in ctx.report.findings[mark:] if finding_layer(f.code) == 'documentary']
