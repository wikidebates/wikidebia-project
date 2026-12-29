from wikidebia_validator.keyword_changes import removal_issues, restoration_issues
from wikidebia_validator.validator import validate_package
from .helpers import dump
from .test_norm_1238_keyword_decomposition import _activate_1238_package
import json

def test_missing_wiki_terms_need_individual_decisions():
    old = ["l'emploi", "A", "B", "C", "D"]
    assert removal_issues(old, ["l’emploi", "a", "C", "D"], {}) == {"B": "missing_or_conflicting_decision"}
    removal = {"reason": "quota", "rationale": "Le nombre de mots-clés dépasserait la cible."}
    decisions = {"removed_preexisting_keywords": {"B": removal}}
    assert removal_issues(["B"], ["X"], decisions)
    removal.update(reason="clearly_irrelevant", rationale="Le lieu mentionné est celui de l'éditeur et non du sujet étudié.")
    assert not removal_issues(["B"], ["X"], decisions)
    spec = {"reason":"orthography", "rationale":"Le titre emploie la graphie officielle du nom.", "replacements":["Y"]}
    decisions = {"preexisting_keyword_corrections":{"B":spec}}
    assert removal_issues(["B"], ["X"], decisions)
    spec["replacements"] = ["X"]
    assert not removal_issues(["B"], ["X"], decisions)
    spec["rationale"] = ""
    assert removal_issues(["B"], ["X"], decisions)

def test_pending_and_unattested_changes_are_blocked():
    assert restoration_issues(["guerre"], ["conflit"], ["guerre"], {}, {}, {})
    assert restoration_issues(["guerre"], [], ["guerre"], {"guerre":"titre"}, {}, {})
    assert not restoration_issues(["guerre"], [], ["guerre"], {"guerre":"titre"}, {},
                                  {"guerre":{"atomic_concept":True,"compositional_intersection":False,"multiword_exception":False}})
    assert restoration_issues(["guerre"], ["guerre"], ["conflit"], {}, {}, {})

def test_empty_vocabulary_is_not_a_pass(tmp_path):
    root = _activate_1238_package(tmp_path)
    path = json.loads((root / 'manifest.json').read_text())['editorial_controls']['keyword_vocabulary_path']
    dump(root / path, {'entries':[]})
    report = validate_package(root,scopes=['editorial'])
    assert any(x.code == 'WDV-EDT-008' and 'absent ou vide' in x.message for x in report.findings)

def test_imported_terms_checked_even_before_page_generation(tmp_path):
    from .helpers import text, sha
    root = _activate_1238_package(tmp_path)
    node = json.loads((root / 'data/registre_debat.json').read_text())['graph']['nodes'][0]
    path = 'imports/fr/arguments/source.wiki'
    text(root / path, '{{Argument\n|mots-clés=psychologie, religion\n}}')
    dump(root / 'data/import_provenance.json', {'schema':'wikidebia-import-provenance-1.0','pages':[{
        'kind':'argument','page_id':node['id'],'revision_id':12,'import_path':path,'sha256':sha(root / path)}]})
    report = validate_package(root,scopes=['editorial'])
    assert any((f.details or {}).get('issues') == {'psychologie':'missing_or_conflicting_decision'} for f in report.findings)
