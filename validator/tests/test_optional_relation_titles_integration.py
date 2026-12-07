"""Full-package test; run only in the actual validator checkout."""
from wikidebia_validator.validator import validate_package
from .helpers import create_fr_package


def test_absence_does_not_remove_editorial_graph_validation(tmp_path):
	create_fr_package(tmp_path)
	page=tmp_path/'output/fr/debate/debate.wiki'
	text=page.read_text(encoding='utf-8')
	assert '|titre-affiché=Un bénéfice collectif\n' in text
	page.write_text(text.replace('|titre-affiché=Un bénéfice collectif\n','',1),encoding='utf-8')
	report=validate_package(tmp_path,scopes=['wikicode'])
	# The stored graph still requires a different, reviewed label. Omitting it
	# must remain a real semantic divergence, not a way around WDV-MWK-008.
	assert any(f.code=='WDV-MWK-008' for f in report.findings)
	assert not any(f.code=='WDV-MWK-012' and 'Paramètre obligatoire titre-affiché' in f.message for f in report.findings)
