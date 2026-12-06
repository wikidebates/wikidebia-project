from __future__ import annotations

import pytest
from wikidebia_validator.wikicode import ACTIVE_SUB, SUB, Template, relation_pairs


@pytest.mark.parametrize('lang,model,param', [
	('fr','Argument pour','titre-affiché'),('fr','Argument contre','titre-affiché'),
	('fr','Justification','titre-affiché'),('fr','Objection','titre-affiché'),
	('en','Pro argument','displayed-title'),('en','Con argument','displayed-title'),
	('en','Justification','displayed-title'),('en','Objection','displayed-title'),
])
def test_optional_title_contract(lang,model,param):
	assert ACTIVE_SUB[model][1] == ['page']
	assert param in ACTIVE_SUB[model][0]
	assert ACTIVE_SUB[model][0] == SUB[model][0]
	assert SUB[model][1] == (['page'] if model in {'Justification', 'Objection'} else ['page', param])
	variants=[([('page','Title')],('Title','Title')),
			  ([('page','Title'),(param,'Custom')],('Title','Custom')),
			  ([('page','Title'),(param,'')],('Title','')),
			  ([('page','Title'),(param,'0')],('Title','0')),
			  ([(param,'Legacy')],(None,'Legacy')),
			  ([('page',''),(param,'Legacy')],('','Legacy'))]
	for params,expected in variants:
		assert relation_pairs([Template(model,params,'')],lang)==[expected]
