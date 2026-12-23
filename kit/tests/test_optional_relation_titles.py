"""Run in the patched kit repository, or with the isolated excerpt harness."""
from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path
import sys

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / 'scripts'
sys.path.insert(0, str(SCRIPTS))
import wikidebia_graph_extract as graph
import wikidebia_render as render
import wikidebia_translation_source as source
import wikidebia_update as update


ROLES = [('pro', 'root:P1'), ('con', 'root:C1'), ('justification', 'edge:E1'), ('objection', 'edge:E2')]


def registry(page='Titre canonique', label='Titre canonique'):
	return {'graph': {'nodes': [
		{'id':'A1', 'status':'active', 'fr':{'canonical_title':'Parent', 'displayed_title':'Parent'}, 'en':{'canonical_title':'Parent', 'displayed_title':'Parent'}},
		{'id':'A2', 'status':'active', 'fr':{'canonical_title':page, 'displayed_title':label}, 'en':{'canonical_title':page, 'displayed_title':label}},
	], 'edges': [
		{'id':'E1','status':'active','parent_node_id':'A1','child_node_id':'A2','relation':'justification','order':1},
		{'id':'E2','status':'active','parent_node_id':'A1','child_node_id':'A2','relation':'objection','order':1},
	], 'occurrences': [
		{'id':'P1','node_id':'A2','branch':'pro','depth':1,'order':1},
		{'id':'C1','node_id':'A2','branch':'con','depth':1,'order':1},
	]}}


def render_relation(reg, role, lang, labels=(), strict=False, verified=frozenset()):
	if role in {'pro','con'}:
		return render._main_arguments(reg, role, lang, labels, require_contextual_labels=strict,
			verified_direct_english=verified)
	return render._relations(reg, 'A1', role, lang, labels, require_contextual_labels=strict,
		verified_direct_english=verified)


@pytest.mark.parametrize('lang', ['fr','en'])
@pytest.mark.parametrize('role,label_id', ROLES)
@pytest.mark.parametrize('page,label,omit', [
	('Titre canonique', 'Titre canonique', True),
	('Title 0', 'Title 0', True),
	('0', '0', True),
	('Title', 'title', False),
	('Titre', 'Titre.', False),
	('Titre', ' Titre', False),
	('Égalité', 'Egalité', False),
	('Title', 'Other wording', False),
	('Title_2', 'Title_2', False),
	('Title & text', 'Title & text', False),
	('Title: text', 'Title: text', False),
	('Title#Section', 'Title#Section', False),
	('Title\u00a0text', 'Title\u00a0text', False),
	("A ''title''", "A ''title''", False),
	('Title {{x}}', 'Title {{x}}', False),
])
def test_new_relation_rendering(lang, role, label_id, page, label, omit):
	reg = registry(page,label)
	before = copy.deepcopy(reg)
	result = render_relation(reg,role,lang)
	param = 'titre-affiché' if lang == 'fr' else 'displayed-title'
	assert (f'|{param}=' not in result) is omit
	assert f'|page={page}' in result
	assert reg == before


@pytest.mark.parametrize('role,label_id', ROLES)
@pytest.mark.parametrize('marker,label,omit', [(False,'Titre canonique',False),(False,'Ancien titre',False),(True,'Titre canonique',True)])
def test_historical_mode_preserved(role,label_id,marker,label,omit):
	row = {'id':label_id,'source_text':label}
	if marker:
		row['source_title_automatic'] = True
	result = render_relation(registry(),role,'fr',[row],strict=True)
	assert ('|titre-affiché=' not in result) is omit
	if not omit:
		assert '|titre-affiché='+label in result


@pytest.mark.parametrize('role,label_id', ROLES)
def test_automatic_locked_source_mismatch_fails(role,label_id):
	with pytest.raises(render.RenderError, match='à revalider'):
		render_relation(registry(),role,'fr',[{'id':label_id,'source_text':'Ancien titre','source_title_automatic':True}],strict=True)


def test_reused_english_target_keeps_explicit_label():
	reg = registry()
	node = reg['graph']['nodes'][1]
	node['en']['title_status']='locked'
	node['pages']={'en':{'wiki':{'decision':'reuse_existing','check_status':'equivalent_existing'}}}
	assert '|displayed-title=Titre canonique' in render_relation(reg,'pro','en')


@pytest.mark.parametrize('raw,expected', [
	('{{Objection|page=Direct}}', ('Direct',True)),
	('{{Objection|page=Direct|titre-affiché=}}', ('Direct',True)),
	('{{Objection|page=Direct|titre-affiché=Direct}}', ('Direct',False)),
	('{{Objection|page=Direct|titre-affiché=0}}', ('0',False)),
	('{{Objection|page=Alias|titre-affiché=Alias}}', ('Alias',False)),
	('{{Objection|page=Alias}}', ('Alias',False)),
	('{{Objection|page=Ambiguous}}', ('Ambiguous',False)),
	('{{Objection|page=Direct|page=Direct}}', ('Direct',False)),
	('{{Objection|page=Direct|titre-affiché=First|titre-affiché=}}', ('Direct',False)),
	('{{Objection|titre-affiché=Legacy}}', ('Legacy',False)),
	('{{Objection|page=|titre-affiché=Legacy}}', ('Legacy',False)),
])
def test_source_mode(raw,expected):
	call = graph.parse_template(raw)
	assert source._source_relation_label(call,{'Direct':{'Direct'},'Ambiguous':{'A','B'}}) == expected


def test_source_snapshot_integrity_and_mode(tmp_path,monkeypatch):
	# Exercise the actual occurrence extraction and review protection;
	# only replace the complex editorial import service with a tiny fixture.
	reg = registry('Direct','Global title')
	tmp_path.joinpath('data').mkdir()
	tmp_path.joinpath('imports').mkdir()
	provenance = []
	imports = {
		'debate': '{{Débat|arguments-pour={{Argument pour|page=Direct}}|arguments-contre={{Argument contre|page=Direct|titre-affiché=Direct}}}}',
		'A1': '{{Argument|justifications={{Justification|page=Direct}}|objections={{Objection|page=Alias|titre-affiché=Alias}}}}',
		'A2': '{{Argument|résumé=Source}}',
	}
	for key,text in imports.items():
		rel='imports/'+key+'.wiki'
		data=text.encode()
		(tmp_path/rel).write_bytes(data)
		provenance.append({'kind':'debate' if key=='debate' else 'argument','page_id':key,
			'canonical_title':{'debate':'Debate','A1':'Parent','A2':'Direct'}[key],
			'revision_id':12,'sha256':hashlib.sha256(data).hexdigest(),'import_path':rel,
			'redirect_chain':['Alias'] if key=='A2' else []})
	(tmp_path/'data/import_provenance.json').write_text(json.dumps({'pages':provenance}),encoding='utf-8')
	(tmp_path/'data/registre_debat.json').write_text(json.dumps(reg),encoding='utf-8')
	rows=[{'id':r['page_id'],'import_path':r['import_path'],'import_sha256':r['sha256']} for r in provenance]
	monkeypatch.setattr(source,'_source_imports',lambda _: (reg,rows[0],rows[1:]))
	result=source.relation_labels_from_source(tmp_path)
	by_id={r['id']:r for r in result}
	assert by_id['root:P1']['source_title_automatic'] is True
	assert 'source_title_automatic' not in by_id['root:C1']
	assert by_id['edge:E1']['source_text']=='Direct' and by_id['edge:E1']['source_title_automatic'] is True
	assert by_id['edge:E2']['source_text']=='Alias' and 'source_title_automatic' not in by_id['edge:E2']

	# A reviewed historical label change and an automatic title can coexist
	# in the same graph checkpoint, without rewriting the automatic relation.
	edits = {}
	changes = [{'id': 'root:C1', 'source_text': 'Direct',
		'proposed_text': 'Libellé corrigé', 'rationale': 'Préciser le sens.'}]
	reviewed = source.relation_labels_from_source(tmp_path,
		relation_label_changes=changes, label_edits=edits)
	by_review = {r['id']: r for r in reviewed}
	assert by_review['root:P1']['source_title_automatic'] is True
	assert by_review['root:C1']['source_text'] == 'Libellé corrigé'
	assert 'source_title_automatic' not in by_review['root:C1']
	assert edits == {'debate': [('arguments-contre', 'Direct', 'Direct', 'Libellé corrigé', 'Direct')]}
	assert '|titre-affiché=' not in render_relation(reg, 'pro', 'fr', reviewed, strict=True)
	assert '|titre-affiché=Libellé corrigé' in render_relation(reg, 'con', 'fr', reviewed, strict=True)
	for r in result:
		r.update(translated_text='Translated',equivalent_to_french=True,review_note='Reviewed each label carefully.')
	accepted,errors=source.partition_relation_labels(result,tmp_path)
	assert not errors and accepted==result
	forged=copy.deepcopy(result)
	next(r for r in forged if r['id']=='root:C1')['source_title_automatic']=True
	assert source.partition_relation_labels(forged,tmp_path)[1]
	missing=copy.deepcopy(result)
	next(r for r in missing if r['id']=='root:P1').pop('source_title_automatic')
	assert source.partition_relation_labels(missing,tmp_path)[1]
	(tmp_path/'imports/A2.wiki').write_text('{{Argument|résumé=Changed}}',encoding='utf-8')
	assert not any(r.get('source_title_automatic') for r in source.relation_labels_from_source(tmp_path))


def old_relation(page='Direct', label=None):
	return '{{Argument|objections={{Objection|page='+page+((' |titre-affiché='+label) if label is not None else '')+'}}}}'


def test_update_guard_does_not_turn_historical_label_into_automatic():
	with pytest.raises(update.UpdateError,match='Modification silencieuse'):
		update.assert_relation_rendering_safe(old_relation('Alias','Alias'),old_relation('Alias'), 'fr','argument')
	with pytest.raises(update.UpdateError,match='Modification silencieuse'):
		update.assert_relation_rendering_safe(old_relation('Direct','Direct'),old_relation('Direct'), 'fr','argument')
	update.assert_relation_rendering_safe(old_relation('Alias'),old_relation('Direct'), 'fr','argument')
	update.assert_relation_rendering_safe(old_relation('Alias','Alias'),old_relation('Direct','Alias'), 'fr','argument')
	update.assert_relation_rendering_safe(old_relation('Direct',''),old_relation('Direct'), 'fr','argument')
	with pytest.raises(update.UpdateError,match='Titre affiché vide'):
		update.assert_relation_rendering_safe(None,old_relation('Direct',''), 'fr','argument')


def test_automatic_retarget_has_no_displayed_title_event():
	events=update._relation_title_events(old_relation('Alias'),old_relation('Direct'),'fr','argument',{'Alias':'Direct'})
	assert [r['kind'] for r in events]==['canonical_title']
	assert update._relation_title_events(old_relation('Direct',''),old_relation('Direct'),'fr','argument',{})==[]
	events=update._relation_title_events(old_relation('Alias','Alias'),old_relation('Direct','Alias'),'fr','argument',{'Alias':'Direct'})
	assert [r['kind'] for r in events]==['canonical_title']


@pytest.mark.parametrize('role,label_id', ROLES)
@pytest.mark.parametrize('case,omit', [
	('direct',True), ('custom',False), ('alias',False),
	('redirect-chain',False), ('revision-mismatch',False),
	('content-changed',False), ('nonargument',False),
	('redirect-text',False), ('duplicate',False),
	('missing-proof',False), ('title-changed',False),
])
def test_reused_english_requires_exact_canonical_import(tmp_path, role, label_id, case, omit):
	reg = registry('Direct','Direct')
	node = reg['graph']['nodes'][1]
	node['en']['title_status']='locked'
	node['pages']={'en':{'wiki':{'decision':'reuse_existing','check_status':'equivalent_existing',
		'remote_title':'Direct','remote_revision_id':12}}}
	relative = 'imports/en/arguments/A2.wiki'
	path = tmp_path / relative
	path.parent.mkdir(parents=True)
	raw = b'{{Argument|summary=Verified argument}}'
	if case == 'nonargument':
		raw = b'{{Debate|topic=Not an argument}}'
	elif case == 'redirect-text':
		raw = b'#REDIRECT [[Elsewhere]]'
	path.write_bytes(raw)
	row = {'kind':'argument','page_id':'A2','canonical_title':'Direct','requested_title':'Direct',
		'redirect_chain':[],'revision_id':12,'import_path':relative,'sha256':hashlib.sha256(raw).hexdigest()}
	if case == 'alias':
		row['requested_title'] = 'Alias'
	elif case == 'redirect-chain':
		row['redirect_chain'] = ['Alias']
	elif case == 'revision-mismatch':
		row['revision_id'] = 13
	elif case == 'content-changed':
		path.write_bytes(b'{{Argument|summary=Changed source}}')
	elif case == 'title-changed':
		node['en'].update(canonical_title='New title',displayed_title='New title')
	elif case == 'custom':
		node['en']['displayed_title'] = 'Different label'
	provenance = {'existing_english_pages': [] if case == 'missing-proof' else
		[row, copy.deepcopy(row)] if case == 'duplicate' else [row]}
	provenance_path = tmp_path / 'data/import_provenance.json'
	provenance_path.parent.mkdir()
	provenance_path.write_text(json.dumps(provenance),encoding='utf-8')
	before = copy.deepcopy(reg)
	verified = render._verified_direct_reused_english(tmp_path, reg)
	fr = render_relation(reg, role, 'fr', [
		{'id':label_id,'source_text':'Direct','source_title_automatic':True}], strict=True)
	assert '|titre-affiché=' not in fr
	result = render_relation(reg,role,'en',verified=verified)
	assert ('|displayed-title=' not in result) is omit
	assert reg == before
	assert json.loads(provenance_path.read_text(encoding='utf-8')) == provenance


@pytest.mark.parametrize('lang,kind,field,model,label', [
	('fr','debate','arguments-pour','Argument pour','titre-affiché'),
	('fr','debate','arguments-contre','Argument contre','titre-affiché'),
	('fr','argument','justifications','Justification','titre-affiché'),
	('fr','argument','objections','Objection','titre-affiché'),
	('en','debate','pro-arguments','Pro argument','displayed-title'),
	('en','debate','con-arguments','Con argument','displayed-title'),
	('en','argument','justifications','Justification','displayed-title'),
	('en','argument','objections','Objection','displayed-title'),
])
def test_migration_publication_refuses_reintroduced_equal_label(lang,kind,field,model,label):
	root = 'Débat' if (lang,kind)==('fr','debate') else kind.capitalize()
	def link(target,shown=None):
		return '{{'+model+'|page='+target+('' if shown is None else '|'+label+'='+shown)+'}}'
	def parent(*links):
		return '{{'+root+'|'+field+'='+'\n'.join(links)+'}}'
	auto, equal, custom = link('Direct'),link('Direct','Direct'),link('Direct','Custom')
	for before, after in [
		(parent(auto),parent(equal)),
		(parent(link('Direct','')),parent(equal)),
		(parent(auto,custom),parent(custom,equal)),
		(parent(auto,equal),parent(equal,equal)),
	]:
		with pytest.raises(update.UpdateError,match='réintroduction'):
			update.assert_no_reintroduced_relation_titles(before,after,lang,kind)
		with pytest.raises(update.UpdateError,match='réintroduction'):
			update.assert_relation_rendering_safe(before,after,lang,kind)
	# Core's byte-preserving migration accepts a native warning parameter.
	# Reintroducing the removed label is equally forbidden in that case.
	warning = 'avertissements' if lang == 'fr' else 'warnings'
	warned_auto = auto[:-2] + '|' + warning + '=Keep warning}}'
	warned_equal = equal[:-2] + '|' + warning + '=Keep warning}}'
	warned_custom = custom[:-2] + '|' + warning + '=Keep warning}}'
	with pytest.raises(update.UpdateError,match='réintroduction'):
		update.assert_no_reintroduced_relation_titles(parent(warned_auto),parent(warned_equal),lang,kind)
	update.assert_no_reintroduced_relation_titles(parent(warned_equal),parent(warned_equal),lang,kind)
	update.assert_no_reintroduced_relation_titles(parent(warned_auto),parent(warned_custom),lang,kind)
	# Existing labels, genuinely new links, distinct custom labels, removed
	# occurrences and changes of target are not auto-normalized by this guard.
	for before, after in [
		(parent(equal),parent(equal)),
		(parent(auto),parent(auto,link('Other','Other'))),
		(parent(auto),parent(auto,equal)),
		(parent(auto),parent(custom)),
		(parent(auto),parent(link('Other','Other'))),
		(parent(auto,equal),parent(equal)),
		(parent(auto),parent(auto)+'\n<!-- '+equal+' -->'),
		(parent(auto),parent(auto)+'\n<nowiki>'+equal+'</nowiki>'),
	]:
		update.assert_no_reintroduced_relation_titles(before,after,lang,kind)

def test_english_update_guard_keeps_distinct_and_historical_labels():
	auto = '{{Argument|objections={{Objection|page=Direct}}}}'
	custom = '{{Argument|objections={{Objection|page=Direct|displayed-title=Context}}}}'
	historical = '{{Argument|objections={{Objection|page=Direct|displayed-title=Direct}}}}'
	update.assert_relation_rendering_safe(auto,custom,'en','argument')
	update.assert_relation_rendering_safe(historical,historical,'en','argument')


@pytest.mark.parametrize('lang,label', [('fr','titre-affiché'),('en','displayed-title')])
def test_generic_publisher_replay_and_existing_title_guard(tmp_path, lang, label):
	from wikidebia_publish import GenericPublisher, PageRevisionConflict, sha_file, sha_text
	auto = '{{Argument|objections={{Objection|page=Direct}}}}'
	equal = '{{Argument|objections={{Objection|page=Direct|'+label+'=Direct}}}}'
	custom = '{{Argument|objections={{Objection|page=Direct|'+label+'=Custom}}}}'
	path = tmp_path / 'argument.wiki'
	publisher = GenericPublisher.__new__(GenericPublisher)
	publisher.root = tmp_path
	publisher.manifest = {'pages':[{'language':lang,'page_id':'A1','page_type':'argument'}]}
	publisher.operation = {}
	publisher._publication_text = lambda row,text: text
	publisher._remote_content_text = lambda language,text: text
	def action(text):
		path.write_text(text,encoding='utf-8')
		return {'language':lang,'page_id':'A1','page_type':'argument',
			'source_path':path.name,'local_file_sha256':sha_file(path),
			'local_target_sha256':sha_text(text)}
	# Exact progressive reconstruction: no prior page is being compared.
	replay = action(equal)
	assert publisher._desired_text(replay,'') == (equal,equal)
	assert publisher._desired_text(replay,equal) == (equal,equal)
	with pytest.raises(PageRevisionConflict,match='réintroduction'):
		publisher._desired_text(replay,auto)
	assert publisher._desired_text(action(custom),auto) == (custom,custom)
	assert publisher._desired_text(action(auto),auto) == (auto,auto)
