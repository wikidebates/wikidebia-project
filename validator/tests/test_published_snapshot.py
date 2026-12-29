import json
from hashlib import sha256
from pathlib import Path

from wikidebia_validator.editorial import keyword_form_issues
from wikidebia_validator.graph import contextual_title_issues
from wikidebia_validator.package import PackageContext
from wikidebia_validator.report import Report
from wikidebia_validator.validator import validate_package
from wikidebia_validator.wikicode import parse_template, validate_template_shape


def test_lexicalized_name_preserves_other_keyword_rules():
    term = 'sophisme de la double faute'
    assert keyword_form_issues([term, 'argumentation']) == []
    assert keyword_form_issues(['socialisme dans un seul pays', 'stalinisme']) == []
    assert keyword_form_issues([term, term]) == ['duplicates']
    assert keyword_form_issues([term.upper(), 'argumentation']) == ['too_many_words']
    assert keyword_form_issues(['un autre groupe de mots', 'argumentation']) == ['too_many_words']


def test_impersonal_and_cleft_titles_have_no_external_referent():
    assert not contextual_title_issues("Il était dans l'intérêt de Lénine de minimiser la mort du tsar", 'fr')
    assert not contextual_title_issues("Il était peut-être dans l'intérêt en Angleterre de croire en la mort de la tsarine", 'fr')
    assert not contextual_title_issues('Ce furent les États-Unis qui soutinrent les opposants afghans', 'fr')
    assert not contextual_title_issues('It is easy to imagine a better world', 'en')
    assert not contextual_title_issues("It is evil, not God's existence, that is a mystery", 'en')
    assert not contextual_title_issues('It is precisely through his omnipotence that God can make us free', 'en')
    assert not contextual_title_issues('That an outcome follows a prayer does not prove that the prayer caused it', 'en')
    assert not contextual_title_issues('Those who speak of creation from nothing are playing with words', 'en')
    assert contextual_title_issues('It is precisely this study that explains the result', 'en')
    assert contextual_title_issues('That study does not prove the result', 'en')
    assert contextual_title_issues('Il était contre la réforme', 'fr')


def _extraction(root: Path, *, bad_link=False, historical_warning=False, interwiki=None):
    def write(path, obj):
        file = root / path
        file.parent.mkdir(parents=True, exist_ok=True)
        content = obj if isinstance(obj, str) else json.dumps(obj) + '\n'
        payload = content.encode('utf-8')
        file.write_bytes(payload)
        return {'path': path, 'size_bytes': len(payload), 'sha256': sha256(payload).hexdigest()}

    title = 'Can discussion help?'
    pro = 'Discussion can clarify assumptions'
    con = 'Discussion takes time'
    introduction = (
        '|introduction={{Subsection\n|title=Early examples\n'
        '|content=An existing introduction.\n|warnings=To be expanded\n}}\n'
        if historical_warning else ''
    )
    debate = (
        '{{Debate\n|topic=Discussion\n|expanded-topic=the value of discussion\n|progress=Debate under construction\n'
        + introduction
        + '|pro-arguments={{Pro argument\n|page=' + ('A missing argument' if bad_link else pro)
        + '\n|displayed-title=' + pro + '\n}}\n'
        + '|con-arguments={{Con argument\n|page=' + con + '\n|displayed-title=' + con + '\n}}\n'
        + '|sections=Philosophy\n|keywords=discussion, argumentation\n}}'
    )
    argument = '{{Argument\n|sections=Philosophy\n|keywords=discussion, argumentation\n}}'
    pro_argument = argument
    if interwiki is not None:
        pro_argument = argument.replace('|sections=', '|justifications={{Justification\n'
                                        '|page=:fr:Argument français\n'
                                        '|displayed-title=A related argument in French\n}}\n|sections=')
    files = []
    records = []
    for i, (canonical, text) in enumerate([(title, debate), (pro, pro_argument), (con, argument)], 1):
        relative = f'pages/{i}.wiki'
        entry = write(f'snapshot/{relative}', text)
        files.append(entry)
        records.append({'canonical_title': canonical, 'relative_path': relative, 'revision_id': i,
                        'url': f'https://en.wikidebates.org/wiki/{i}', 'sha256': entry['sha256'], 'size_bytes': entry['size_bytes']})
    files.append(write('snapshot/snapshot_manifest.json', {
        'schema': 'wikidebia-graph-snapshot-1.0', 'debate': records[0], 'arguments': records[1:],
        'counts': {'debate_pages': 1, 'argument_pages': 2, 'total_pages': 3},
    }))
    files.append(write('example_graphe_recursif_test.json', {
        'metadata': {'débat': title}, 'noeuds': [{'titre': pro, 'revision_id': 2}, {'titre': con, 'revision_id': 3}],
        'arguments_pour_niveau_1': [pro], 'arguments_contre_niveau_1': [con], 'relations': [],
        'liens_interwiki_verifies': ([{'source': pro, 'relation': 'justification', 'cible': ':fr:Argument français',
                                       'titre_canonique': 'Argument français', 'url': interwiki, 'revision_id': 42}]
                                     if interwiki else []),
    }))
    write('example_manifest_sha256_test.json', {
        'schema': 'wikidebia-graph-extraction-package-1.0', 'debate': title, 'audit_status': 'passed',
        'declared_file_count': len(files), 'files': files,
    })


def test_validate_audited_english_snapshot_through_standard_entry_point(tmp_path):
    _extraction(tmp_path)
    report = validate_package(tmp_path, ['all'])
    assert not report.findings, report.to_text()
    assert len(report.scopes) == 7
    assert report.metrics['published_snapshot'] == {
        'language': 'en', 'inapplicable_scopes': ['batches', 'bilingual', 'workflow'],
        'historically_absent_prose': 3, 'pages': 3,
    }
    assert validate_package(tmp_path, ['bilingual']).errors == 1
    assert validate_package(tmp_path, ['all'], previous_status='published').errors == 1


def test_snapshot_validation_detects_a_missing_link_and_tampered_file(tmp_path):
    _extraction(tmp_path, bad_link=True)
    report = validate_package(tmp_path)
    assert [(f.code, f.details['absent_from_graph']) for f in report.findings] == [
        ('WDV-GRA-014', [('pour', 'A missing argument')]),
    ]
    (tmp_path / 'snapshot/pages/2.wiki').write_text('{{Argument}}', encoding='utf-8')
    assert any(f.code == 'WDV-FS-003' for f in validate_package(tmp_path).findings)


def test_snapshot_requires_evidence_for_french_interwiki_target(tmp_path):
    url = 'https://fr.wikidebates.org/wiki/Argument_fran%C3%A7ais'
    _extraction(tmp_path, interwiki=url)
    assert validate_package(tmp_path).errors == 0

    _extraction(tmp_path, interwiki='')
    assert any(f.code == 'WDV-GRA-014' and 'absent_from_graph' in f.details
               for f in validate_package(tmp_path).findings)

    _extraction(tmp_path, interwiki=url.replace('fr.wikidebates.org', 'example.org'))
    assert any('Lien interwiki non vérifié' in f.message for f in validate_package(tmp_path).findings)


def test_snapshot_preserves_existing_subsection_warning(tmp_path):
    _extraction(tmp_path, historical_warning=True)
    report = validate_package(tmp_path, ['all'])
    assert report.errors == 0, report.to_text()
    assert len(report.findings) == 1
    assert report.findings[0].code == 'WDV-MWK-003'

    raw = (tmp_path / 'snapshot/pages/1.wiki').read_text(encoding='utf-8')
    production = Report(report.validator_version, str(tmp_path), ['wikicode'])
    context = PackageContext(tmp_path, production, {'manifest.json': {}, 'data/registre_debat.json': {}})
    validate_template_shape(context, parse_template(raw), 'en', 'debate', 'debate.wiki',
                            {'page_origin': 'new'})
    assert any(f.code == 'WDV-MWK-003' and 'Subsection.warnings' in f.message
               for f in production.findings)


def test_snapshot_detects_missing_classification_without_imposing_new_page_quota():
    from wikidebia_validator.published_snapshot import _check_editorial

    report = Report('test', '.', ['editorial'])
    title = 'Discussion can clarify assumptions'
    _check_editorial(report, title, parse_template('{{Argument}}'), 'argument')
    assert report.errors == 1
    assert report.findings[0].details['missing_sections']
    assert 'empty_list' in report.findings[0].details['keyword_issues']
    _check_editorial(report, title, parse_template('{{Argument|keywords=discussion|sections=Philosophy}}'), 'argument')
    assert report.errors == 1
