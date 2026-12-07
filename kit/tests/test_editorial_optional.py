"""Real producer and independent validator; no remote reads or writes."""
import sys
from pathlib import Path

import pytest
import wikidebia_remote_compare as remote

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'validator' / 'src'))
from wikidebia_validator import wikicode as validator


@pytest.mark.parametrize('kind,fr_field,en_field,fr_model,en_model', [
	('debate', 'arguments-pour', 'pro-arguments', 'Argument pour', 'Pro argument'),
	('debate', 'arguments-contre', 'con-arguments', 'Argument contre', 'Con argument'),
	('argument', 'justifications', 'justifications', 'Justification', 'Justification'),
	('argument', 'objections', 'objections', 'Objection', 'Objection'),
])
@pytest.mark.parametrize('operation', ['add', 'relabel'])
def test_reviewed_automatic_title(kind, fr_field, en_field, fr_model, en_model, operation):
	fr_top = 'Débat' if kind == 'debate' else 'Argument'
	en_top = 'Debate' if kind == 'debate' else 'Argument'
	# A second independently worded occurrence must remain byte-identical.
	fr_other = '{{' + fr_model + '|page=Autre|titre-affiché=Autre libellé}}'
	en_other = '{{' + en_model + '|page=Other argument|displayed-title=Independent wording|warnings=Keep other}}'
	fr_old_link = '{{' + fr_model + '|page=Exemple|titre-affiché=Ancien libellé}}'
	fr_new_link = '{{' + fr_model + '|page=Exemple}}'
	en_old_link = '{{' + en_model + '|page=Example argument|displayed-title=Old wording|warnings=Keep warning}}'
	en_new_link = '{{' + en_model + '|page=Example argument' + ('|warnings=Keep warning' if operation == 'relabel' else '') + '}}'
	def outer(model, field, other, link):
		return '{{' + model + '\n|' + field + '=' + other + ('\n' + link if link else '') + '\n}}'
	fr_old = outer(fr_top, fr_field, fr_other, fr_old_link if operation == 'relabel' else '')
	fr_new = outer(fr_top, fr_field, fr_other, fr_new_link)
	en_old = outer(en_top, en_field, en_other, en_old_link if operation == 'relabel' else '')
	en_expected = outer(en_top, en_field, en_other, en_new_link)
	context = remote._relation_delta_context(fr_old, fr_new, en_old, kind, {fr_field}, {'Exemple': 'Example argument', 'Autre': 'Other argument'})
	assert context and len(context['fields']) == 1
	assert [op['kind'] for op in context['fields'][0]['operations']] == [operation]
	decision = {'decision': 'approved', 'note': 'Reviewed automatic wording.', 'labels': {en_field: {'Example argument': ''}}}
	context['review'] = decision
	# Exercise independently the real validator on the exact expected outcome.
	def validate(text, review=context):
		validator._validate_editorial_relation_delta(validator.parse_template(en_old), validator.parse_template(text), validator.parse_template(fr_old), validator.parse_template(fr_new), kind, {en_field}, review)
	validate(en_expected)
	actual = remote._apply_reviewed_relation_edits(en_old, kind, context, decision)
	assert en_new_link in actual and en_other in actual
	validate(actual)
	assert '|displayed-title=Old wording' not in actual
	# Missing review is not the same as an explicitly approved empty label.
	with pytest.raises(remote.RemoteComparisonError):
		remote._apply_reviewed_relation_edits(en_old, kind, context, {'labels': {}})
	for bad in ('{{Bad}}', ' Leading space', 'Line\nbreak'):
		bad_decision = {**decision, 'labels': {en_field: {'Example argument': bad}}}
		with pytest.raises(remote.RemoteComparisonError):
			remote._apply_reviewed_relation_edits(en_old, kind, context, bad_decision)
		bad_context = {**context, 'review': bad_decision}
		with pytest.raises(ValueError):
			validate(actual, bad_context)
	with pytest.raises(ValueError):
		validate(actual.replace('Independent wording', 'Unreviewed wording'))
	with pytest.raises(ValueError):
		validate(actual.replace(en_new_link, en_new_link[:-2] + '|displayed-title=}}'))
	if operation == 'relabel':
		with pytest.raises(ValueError):
			validate(actual.replace('|warnings=Keep warning', ''))


def test_equal_explicit_alias_is_not_silently_ignored():
	# The mapping alone is not proof of a direct target (it includes aliases).
	before = '{{Débat|arguments-pour={{Argument pour|page=Alias|titre-affiché=Alias}}}}'
	after = '{{Débat|arguments-pour={{Argument pour|page=Alias}}}}'
	english = '{{Debate|pro-arguments={{Pro argument|page=English target|displayed-title=Custom wording}}}}'
	context = remote._relation_delta_context(before, after, english, 'debate', {'arguments-pour'}, {'Alias': 'English target'})
	assert context['review']['decision'] == 'pending'
	assert context['fields'][0]['operations'][0]['kind'] == 'relabel'
