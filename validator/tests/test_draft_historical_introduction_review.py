import json
from hashlib import sha256

import pytest

from wikidebia_validator.editorial import _validate_introduction_review
from wikidebia_validator.package import PackageContext
from wikidebia_validator.report import Report


@pytest.mark.parametrize('has_introduction', [True, False])
def test_draft_historical_introduction_uses_the_verified_import(tmp_path, has_introduction):
    path = 'imports/fr/debate/debate.wiki'
    target = tmp_path / path
    target.parent.mkdir(parents=True)
    introduction = '{{Sous-partie\n|titre=Familles d\'arguments\n|contenu=Les arguments opposent deux façons de débattre.\n}}' if has_introduction else ''
    raw = ('{{Débat\n|sujet=Débat\n' + (f'|introduction={introduction}\n' if introduction else '') + '}}').encode('utf-8')
    target.write_bytes(raw)
    provenance = {
        'schema': 'wikidebia-import-provenance-1.0', 'debate_id': 'debat',
        'pages': [{'kind': 'debate', 'canonical_title': 'Faut-il débattre ?', 'import_path': path,
                   'revision_id': 123, 'sha256': sha256(raw).hexdigest(), 'size_bytes': len(raw)}],
    }
    review = {'entries': [{
        'language': 'fr', 'status': 'historical_existing' if has_introduction else 'historical_absent',
        'source_revision_id': 123, 'historical_content_preserved': True,
        'historical_absence_verified': not has_introduction,
        'historical_source_sha256': sha256(introduction.encode('utf-8')).hexdigest(),
        'note': 'Révision importée, texte laissé à l’identique.',
        'subsections': [{'title': "Familles d'arguments"}] if has_introduction else [],
    }]}
    controls = {'introduction_review_path': 'reviews/introduction_review.json'}
    registry = {'debate': {'pages': {'fr': {'canonical_title': 'Faut-il débattre ?'}}}}
    manifest = {'global_status': 'graph_draft', 'debate_id': 'debat', 'pages': [], 'translation_status': {'en': 'deferred'}}
    for name in ['data/import_provenance.json', 'reviews/introduction_review.json']:
        f = tmp_path / name
        f.parent.mkdir(exist_ok=True)
        f.write_text(json.dumps(provenance if name.startswith('data') else review) + '\n')

    report = Report('test', 'test', ['editorial'])
    ctx = PackageContext(tmp_path, report, {'manifest.json': manifest, 'data/registre_debat.json': registry})
    result = _validate_introduction_review(ctx, manifest, controls, None)
    assert result['languages'] == ['fr']
    assert report.errors == 0

    target.write_bytes(raw + b'\n')
    rejected = _validate_introduction_review(ctx, manifest, controls, None)
    assert rejected['languages'] == []
    assert any(f.code == 'WDV-EDT-034' for f in report.findings)
