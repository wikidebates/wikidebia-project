from __future__ import annotations

import importlib.util
import json
import os
import socket
import sys
import time
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))
SCRIPT = SCRIPTS / "wikidebia_update.py"
spec = importlib.util.spec_from_file_location("wikidebia_update_test", SCRIPT)
module = importlib.util.module_from_spec(spec)
assert spec and spec.loader
sys.modules[spec.name] = module
spec.loader.exec_module(module)

TEST_VALIDATOR_PYTHON = "/usr/bin/python3" if Path("/usr/bin/python3").is_file() else sys.executable

MARKER = "|avertissements-argument=Argument généré par IA\n"


def test_relation_rendering_guard_rejects_empty_parameters():
    with pytest.raises(module.UpdateError, match="Paramètre relationnel vide interdit"):
        module.assert_relation_rendering_safe(
            None,
            "{{Argument\n|résumé=Texte.\n|justifications=\n}}\n",
            "fr",
            "argument",
        )


def test_relation_rendering_guard_allows_removing_legacy_empty_parameter():
    module.assert_relation_rendering_safe(
        "{{Argument\n|résumé=Texte.\n|objections=\n}}\n",
        "{{Argument\n|résumé=Texte.\n}}\n",
        "fr",
        "argument",
    )


def test_relation_rendering_guard_rejects_silent_displayed_title_rewrite():
    old = (
        "{{Argument\n|objections={{Objection|page=Ancienne cible"
        "|titre-affiché=Libellé historique}}\n}}\n"
    )
    rewritten = (
        "{{Argument\n|objections={{Objection|page=Nouvelle cible"
        "|titre-affiché=Titre global}}\n}}\n"
    )
    with pytest.raises(module.UpdateError, match="Modification silencieuse de titre-affiché"):
        module.assert_relation_rendering_safe(old, rewritten, "fr", "argument")


def test_relation_rendering_guard_allows_target_change_with_preserved_label():
    old = (
        "{{Argument\n|objections={{Objection|page=Ancienne cible"
        "|titre-affiché=Libellé historique}}\n}}\n"
    )
    moved = (
        "{{Argument\n|objections={{Objection|page=Nouvelle cible"
        "|titre-affiché=Libellé historique}}\n}}\n"
    )
    module.assert_relation_rendering_safe(old, moved, "fr", "argument")


def test_only_explicit_reviewed_occurrence_can_change_its_label():
    before = (
        "{{Argument\n|résumé=Libellé historique\n"
        "|objections={{Objection|page=Cible|titre-affiché= Libellé historique }}\n"
        "<!-- {{Objection|page=Cible|titre-affiché=Libellé historique}} -->"
        "{{Objection|page=Page extérieure|titre-affiché=Libellé historique}}\n}}\n"
    )
    changes = [("objections", "Cible", "Libellé historique", "Libellé corrigé")]
    after = before.replace("titre-affiché= Libellé historique ", "titre-affiché= Libellé corrigé ")
    assert module.relabel_argument_links(before, "fr", "argument", changes) == after
    module.assert_relation_rendering_safe(before, after, "fr", "argument", reviewed_labels=changes)
    with pytest.raises(module.UpdateError, match="des seuls libellés explicitement revus"):
        module.assert_relation_rendering_safe(
            before, after.replace("page=Page extérieure", "page=Autre page"),
            "fr", "argument", reviewed_labels=changes,
        )
    with pytest.raises(module.UpdateError, match="Libellé source divergent"):
        module.relabel_argument_links(after, "fr", "argument", changes)


def test_scoped_relation_guard_preserves_external_templates_without_normalizing_them():
    external = "{{Objection|page=Page extérieure œ|titre-affiché=Texte œ<!-- historique -->}}"
    before = ("{{Argument\n|objections={{Objection|page=Cible|titre-affiché=Libellé}}"
              + external + "\n}}")
    after = before.replace("page=Cible|", "page=Cible corrigée|")
    scope = ({"Cible"}, {"Cible", "Cible corrigée"})
    module.assert_relation_rendering_safe(before, after, "fr", "argument", editorial_titles=scope)
    with pytest.raises(module.UpdateError, match="Relations extérieures"):
        module.assert_relation_rendering_safe(
            before, after.replace("<!-- historique -->", "<!-- changé -->"),
            "fr", "argument", editorial_titles=scope,
        )
    with pytest.raises(module.UpdateError, match="Modification silencieuse"):
        module.assert_relation_rendering_safe(
            before, after.replace("titre-affiché=Libellé", "titre-affiché=Autre libellé"),
            "fr", "argument", editorial_titles=scope,
        )
    with pytest.raises(module.UpdateError, match="Relations extérieures"):
        module.assert_relation_rendering_safe(
            before, after.replace(external, ""),
            "fr", "argument", editorial_titles=scope,
        )


def test_graph_checkpoint_label_correction_allows_rename_but_not_unreviewed_external_edits():
    external = "{{Objection|page=Externe œ|titre-affiché=Historique œ}}"
    before = ("{{Argument|date-création=1 janvier 2020|objections="
              "{{Objection|page=Cible|titre-affiché=Libellé ancien}}" + external + "}}")
    after = before.replace("|date-création=1 janvier 2020", "").replace(
        "page=Cible|titre-affiché=Libellé ancien", "page=Cible renommée|titre-affiché=Libellé corrigé")
    edits = [("objections", "Cible", "Libellé ancien", "Libellé corrigé", "Cible renommée")]
    scope = ({"Cible"}, {"Cible", "Cible renommée"})
    module.assert_relation_rendering_safe(before, after, "fr", "argument",
                                          editorial_titles=scope, checkpoint_labels=edits)
    module.assert_relation_rendering_safe(after, after, "fr", "argument",
                                          editorial_titles=scope, checkpoint_labels=edits)
    with pytest.raises(module.UpdateError):
        module.assert_relation_rendering_safe(before, after.replace("Libellé corrigé", "Autre texte"),
                                              "fr", "argument", editorial_titles=scope, checkpoint_labels=edits)
    with pytest.raises(module.UpdateError, match="Relations extérieures"):
        module.assert_relation_rendering_safe(before, after.replace("Historique œ", "Réécrit"),
                                              "fr", "argument", editorial_titles=scope, checkpoint_labels=edits)
    with pytest.raises(module.UpdateError, match="Modification silencieuse"):
        module.assert_relation_rendering_safe(before, after, "fr", "argument", editorial_titles=scope)


def test_relation_retarget_preserves_current_wikitext():
    remote = (
        "{{Argument\n|summary=Human edit {{Objection|page=Old title}}\n"
        "|quotes={{Quote|quote=Old title|page=Old title}}\n"
        "|justifications=Human annotation {{Other model|page=Old title}}\n"
        "{{Justification |page= Old title  <!-- keep -->\n"
        "|displayed-title=Old title}}<!-- {{Justification|page=Old title}} -->"
        "{{Justification|page=Other title|displayed-title=Other}}\n"
        "Another human annotation\n"
        "|objections={{Objection|page=Second title|displayed-title=Unchanged}}\n"
        "|historical=keep\n}}\n[[Category:Old title]]\n"
    )
    expected = remote.replace("|page= Old title  <!-- keep -->",
                              "|page= New title  <!-- keep -->").replace(
        "|page=Second title|displayed-title=Unchanged",
        "|page=Final title|displayed-title=Unchanged")
    changes = {"Old title": "New title", "Second title": "Final title"}
    assert module.retarget_argument_links(remote, "en", "argument", changes) == expected
    assert module.retarget_argument_links(expected, "en", "argument", changes) == expected


def test_relation_retarget_rejects_duplicate_page_parameter():
    remote = "{{Argument|objections={{Objection|page=Old|page=Other}}}}"
    with pytest.raises(module.UpdateError, match="Paramètre page absent ou ambigu"):
        module.retarget_argument_links(remote, "en", "argument", {"Old": "New"})


class FakeAdapter:
    def __init__(self, pages=None, rights=None):
        self.pages = dict(pages or {})
        self.rights = set(rights or {"edit", "createpage", "move", "delete", "browsearchive"})
        self.language = None
        self.next_revision = 100
        self.events = []
        self.fail_after_writes = None
        self.write_count = 0
        self.revisions = {}

    def open_language(self, language, expected_user):
        assert self.language is None
        self.language = language
        self.events.append(("open", language))

    def close_language(self):
        self.events.append(("close", self.language))
        self.language = None

    def assert_identity(self, expected_user):
        return None

    def user_rights(self):
        return set(self.rights)

    def read_page(self, title):
        row = self.pages.get((self.language, title))
        return (False, None, "") if row is None else (True, row[0], row[1])

    def read_pages(self, titles):
        self.events.append(("read_pages", self.language, tuple(titles)))
        return {title: self.read_page(title) for title in titles}

    def write_page(self, *, title, text, summary, tags, expected_user, create_only, base_revision_id):
        if self.fail_after_writes is not None and self.write_count >= self.fail_after_writes:
            raise RuntimeError("interruption")
        key = (self.language, title)
        if create_only and key in self.pages:
            raise RuntimeError("create collision")
        if not create_only and (key not in self.pages or self.pages[key][0] != base_revision_id):
            raise RuntimeError("revision collision")
        self.next_revision += 1
        self.write_count += 1
        self.pages[key] = (self.next_revision, text)
        self.revisions[(self.language, title, self.next_revision)] = {
            "revision_id": self.next_revision, "parent_id": int(base_revision_id or 0),
            "user": expected_user, "text": text, "summary": summary, "tags": list(tags)
        }
        self.events.append(("write", self.language, title, summary))
        return self.next_revision

    def read_revision(self, title, revision_id):
        return self.revisions.get((self.language, title, revision_id))

    def move_page(self, *, old_title, new_title, reason, expected_user, leave_redirect):
        old = (self.language, old_title)
        new = (self.language, new_title)
        rev, text = self.pages.pop(old)
        self.next_revision += 1
        self.pages[new] = (self.next_revision, text)
        if leave_redirect:
            self.next_revision += 1
            self.pages[old] = (self.next_revision, module.redirect_text(self.language, new_title))
        self.events.append(("move", self.language, old_title, new_title))
        return self.next_revision

    def delete_page(self, *, title, reason, expected_user):
        self.pages.pop((self.language, title), None)
        self.events.append(("delete", self.language, title))

    def backlinks(self, title):
        return ["Page entrante"]


def argument(text: str) -> str:
    return "{{Argument\n" + MARKER + f"|résumé={text}\n|rubriques=Société\n}}}}\n"


def make_fixture(tmp_path: Path, *, languages=("fr",), old_pages=None, new_pages=None, migrations=None, remote_adoptions=None, authorize_summary_changes=True):
    root = tmp_path
    corpus = root / "corpus" / "demo"
    corpus.mkdir(parents=True)
    manifest_pages = []
    for language in languages:
        (corpus / "output" / language).mkdir(parents=True)
    for row in new_pages or []:
        language, page_id, title, text = row[:4]
        page_type = row[4] if len(row) > 4 else "argument"
        path = corpus / "output" / language / f"{page_id}.wiki"
        path.write_text(text, encoding="utf-8")
        manifest_pages.append({
            "language": language,
            "page_id": page_id,
            "page_type": page_type,
            "canonical_title": title,
            "file_path": path.relative_to(corpus).as_posix(),
            "sha256": module.sha_file(path),
        })
        if authorize_summary_changes:
            # Existing update tests deliberately change their argument prose.
            # Scope regressions below explicitly omit this permission.
            manifest_pages[-1]["summary_change_authorization"] = {
                "decision": "explicit_user_request", "action": "edit",
                "instruction": "Réécris le résumé de cet argument pour ce scénario de test.",
            }
    manifest = {"debate_id": "demo", "release_version": "2026-07-31", "pages": manifest_pages}
    if remote_adoptions:
        manifest["editorial_controls"] = {
            "manual_remote_adoption_revision": "1.2.48",
            "manual_remote_adoption_path": "data/manual_remote_adoptions.json",
        }
    (corpus / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    if migrations:
        (corpus / "data").mkdir(exist_ok=True)
        (corpus / "data" / "remote_migrations.json").write_text(json.dumps({"version":"1.0","debate_id":"demo","entries":migrations}), encoding="utf-8")
    if remote_adoptions:
        (corpus / "data").mkdir(exist_ok=True)
        (corpus / "data" / "manual_remote_adoptions.json").write_text(json.dumps({"version":"1.0","debate_id":"demo","decision":"Décision explicite du propriétaire", "entries":remote_adoptions}), encoding="utf-8")
    for language in languages:
        pages = []
        for row in old_pages or []:
            if row[0] != language:
                continue
            _, page_id, title, text = row[:4]
            page_type = row[4] if len(row) > 4 else "argument"
            revision = row[5] if len(row) > 5 else 10
            pages.append({"page_id": page_id, "page_type": page_type, "canonical_title": title, "content_sha256": module.sha_text(text), "revision_id": revision, "status":"published"})
        state = {"state_version":module.STATE_VERSION,"debate_id":"demo","language":language,"corpus_version":"old","publication_date":"2026-07-30T00:00:00Z","source_manifest_sha256":"0"*64,"plan_sha256":"1"*64,"pages":pages}
        state["state_sha256"] = module.sha_object(state)
        path = root / ".state" / "published" / "demo" / language / "latest.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(state), encoding="utf-8")
    validator = root / "validator.py"
    validator.write_text("import json; print(json.dumps({'validator_version':'0.4.73','result':'passed','summary':{'errors':0,'warnings':0}}))", encoding="utf-8")
    config = {
        "kit_version":"2.15.54","project_root":str(root),"debate_id":"demo","corpus_root":"corpus/demo","languages":list(languages),
        "family":"wikidebates","pywikibot_dir":"private/pywikibot","sites":{lang:{"code":lang,"expected_user":"ChatGPT"} for lang in languages},
        "validator":{"command":[TEST_VALIDATOR_PYTHON,str(validator),"validate"],"required_version":"0.4.73","scopes":[]},
        "published_state_dir":".state/published","receipts_dir":".state/receipts","logs_dir":"logs",
    }
    config_path = root / "config.json"
    config_path.write_text(json.dumps(config), encoding="utf-8")
    return config, config_path


def plan(tmp_path, *, remote_pages=None, remote_revisions=None, rights=None, **fixture):
    config, path = make_fixture(tmp_path, **fixture)
    adapter = FakeAdapter(remote_pages, rights)
    adapter.revisions.update(remote_revisions or {})
    planner = module.RemoteUpdatePlanner(config, adapter, path)
    return planner.build_plan(), config, path, adapter


def test_01_new_page_is_create(tmp_path):
    p, *_ = plan(tmp_path, old_pages=[], new_pages=[("fr","A1","Titre",argument("Nouveau"))])
    assert p["counts"]["create"] == 1
    row = p["operations"]["create"][0]
    assert row["edit_summary_policy"] == "corpus_page_creation"
    assert row["edit_summary"] == "Création de l'argument à partir du corpus validé"


def test_02_unchanged_page_is_skip(tmp_path):
    text = argument("Même")
    p, *_ = plan(tmp_path, old_pages=[("fr","A1","Titre",text)], new_pages=[("fr","A1","Titre",text)], remote_pages={("fr","Titre"):(10,text)})
    assert p["counts"]["skip"] == 1


def test_03_published_page_changed_in_corpus_is_update(tmp_path):
    old, new = argument("Ancien"), argument("Nouveau")
    p, *_ = plan(tmp_path, old_pages=[("fr","A1","Titre",old)], new_pages=[("fr","A1","Titre",new)], remote_pages={("fr","Titre"):(10,old)})
    assert p["counts"]["update"] == 1


def test_04_human_modified_page_is_manual_review(tmp_path):
    old, human, new = argument("Ancien"), argument("Modification humaine"), argument("Nouveau")
    p, *_ = plan(tmp_path, old_pages=[("fr","A1","Titre",old)], new_pages=[("fr","A1","Titre",new)], remote_pages={("fr","Titre"):(11,human)})
    assert p["counts"]["manual_review"] == 1
    assert p["comparisons"]


def test_05_removed_argument_is_delete(tmp_path):
    old = argument("Ancien")
    p, *_ = plan(tmp_path, old_pages=[("fr","A1","Titre",old)], new_pages=[("fr","A2","Conservé",argument("Présent"))], remote_pages={("fr","Titre"):(10,old),("fr","Conservé"):(20,argument("Présent"))})
    assert p["counts"]["delete"] == 1
    row = p["operations"]["delete"][0]
    assert row["edit_summary_policy"] == "retirement_v1"
    assert row["edit_summary"].startswith("Suppression de la page retirée du corpus")


def test_06_already_deleted_is_idempotent_skip(tmp_path):
    p, *_ = plan(tmp_path, old_pages=[("fr","A1","Titre",argument("Ancien"))], new_pages=[("fr","A2","Conservé",argument("Présent"))], remote_pages={("fr","Conservé"):(20,argument("Présent"))})
    assert any(row["page_id"] == "A1" for row in p["operations"]["skip"])


def test_07_renamed_argument_is_move(tmp_path):
    old, new = argument("Ancien"), argument("Nouveau")
    p, *_ = plan(tmp_path, old_pages=[("fr","A1","Ancien titre",old)], new_pages=[("fr","A1","Nouveau titre",new)], remote_pages={("fr","Ancien titre"):(10,old)})
    assert p["counts"]["move"] == 1
    row = p["operations"]["move"][0]
    assert row["edit_summary_policy"] == "canonical_title_move_titles_v3"
    assert row["edit_summary"] == "Renommage du titre canonique (motif non documenté); Mise à jour du résumé"


def test_08_merged_argument_can_redirect(tmp_path):
    old, target = argument("Fusionné"), argument("Cible")
    migrations=[{"language":"fr","old_page_id":"A1","kind":"merge","target_page_id":"A2","policy":"redirect"}]
    p, *_ = plan(tmp_path, old_pages=[("fr","A1","Ancien",old),("fr","A2","Cible",target)], new_pages=[("fr","A2","Cible",target)], migrations=migrations, remote_pages={("fr","Ancien"):(10,old),("fr","Cible"):(20,target)})
    assert p["counts"]["redirect"] == 1
    row = p["operations"]["redirect"][0]
    assert row["backlinks"] == ["Page entrante"]
    assert row["edit_summary_policy"] == "merge_redirect_v1"
    assert row["edit_summary"] == "Fusion en redirection vers [[Cible]]"


def test_09_never_published_page_is_not_deleted(tmp_path):
    p, *_ = plan(tmp_path, old_pages=[], new_pages=[("fr","A2","Conservé",argument("Présent"))], remote_pages={("fr","Étrangère"):(9,argument("Autre"))})
    assert p["counts"]["delete"] == 0


def test_10_page_owned_by_other_debate_is_blocked(tmp_path):
    old = argument("Ancien")
    p, config, path, adapter = plan(tmp_path, old_pages=[("fr","A1","Partagé",old)], new_pages=[("fr","A2","Conservé",argument("Présent"))], remote_pages={("fr","Partagé"):(10,old),("fr","Conservé"):(20,argument("Présent"))})
    other = {"state_version":module.STATE_VERSION,"debate_id":"autre","language":"fr","corpus_version":"x","publication_date":"x","source_manifest_sha256":"0"*64,"plan_sha256":"1"*64,"pages":[{"page_id":"Z","page_type":"argument","canonical_title":"Partagé","content_sha256":module.sha_text(old),"revision_id":10,"status":"published"}]}
    other["state_sha256"] = module.sha_object(other)
    op = tmp_path / ".state/published/autre/fr/latest.json"; op.parent.mkdir(parents=True); op.write_text(json.dumps(other),encoding="utf-8")
    p = module.RemoteUpdatePlanner(config, adapter, path).build_plan()
    assert p["counts"]["blocked"] == 1


def test_11_missing_delete_right_stops_before_write(tmp_path):
    old, kept = argument("Ancien"), argument("Présent")
    p, config, path, adapter = plan(tmp_path, rights={"edit","createpage"}, old_pages=[("fr","A1","Retiré",old),("fr","A2","Conservé",kept)], new_pages=[("fr","A2","Conservé",kept)], remote_pages={("fr","Retiré"):(10,old),("fr","Conservé"):(20,kept)})
    executor = module.PlanExecutor(config, adapter, path)
    try:
        executor.execute(p, p["plan_sha256"], only_delete=True)
    except module.PermissionDenied:
        pass
    else:
        raise AssertionError("delete sans droit accepté")
    assert not any(event[0] in {"write","delete","move"} for event in adapter.events)


def test_live_legacy_update_lock_is_never_stolen(tmp_path):
    config, config_path = make_fixture(tmp_path, old_pages=[], new_pages=[])
    lock_path = tmp_path / ".state" / "locks" / "demo.lock"
    lock_path.parent.mkdir(parents=True)
    lock_path.write_text(str(os.getpid()), encoding="utf-8")

    executor = module.PlanExecutor(config, FakeAdapter(), config_path)
    with pytest.raises(module.UpdateError, match="déjà verrouillée"):
        executor._acquire_lock()

    assert lock_path.read_text(encoding="utf-8") == str(os.getpid())


def test_dead_update_lock_is_recovered_and_audited(tmp_path):
    config, config_path = make_fixture(tmp_path, old_pages=[], new_pages=[])
    lock_path = tmp_path / ".state" / "locks" / "demo.lock"
    lock_path.parent.mkdir(parents=True)
    stale = {
        "schema": module.UPDATE_LOCK_SCHEMA,
        "debate_id": "demo",
        "owner_token": "stale-owner",
        "pid": 2147483647,
        "hostname": socket.gethostname(),
        "process_start_marker": "1",
        "created_at": "2026-01-01T00:00:00Z",
    }
    lock_path.write_text(json.dumps(stale), encoding="utf-8")

    executor = module.PlanExecutor(config, FakeAdapter(), config_path)
    lock = executor._acquire_lock()
    current = json.loads(lock_path.read_text(encoding="utf-8"))
    assert current["owner_token"] == lock[1]
    assert current["pid"] == os.getpid()
    recovery = json.loads(lock_path.with_suffix(".recoveries.jsonl").read_text(encoding="utf-8"))
    assert recovery["reason"] == "dead_local_process"
    assert len(recovery["stale_lock_sha256"]) == 64

    executor._release_lock(lock)
    assert not lock_path.exists()


def test_lock_release_does_not_remove_another_owner(tmp_path):
    config, config_path = make_fixture(tmp_path, old_pages=[], new_pages=[])
    executor = module.PlanExecutor(config, FakeAdapter(), config_path)
    lock = executor._acquire_lock()
    lock_path, _ = lock
    replacement = json.loads(lock_path.read_text(encoding="utf-8"))
    replacement["owner_token"] = "replacement-owner"
    lock_path.write_text(json.dumps(replacement), encoding="utf-8")

    executor._release_lock(lock)

    assert json.loads(lock_path.read_text(encoding="utf-8"))["owner_token"] == "replacement-owner"


def test_fresh_malformed_lock_is_not_recovered_but_expired_one_is(tmp_path):
    config, config_path = make_fixture(tmp_path, old_pages=[], new_pages=[])
    config["update_lock_stale_seconds"] = 60
    lock_path = tmp_path / ".state" / "locks" / "demo.lock"
    lock_path.parent.mkdir(parents=True)
    lock_path.write_text("truncated", encoding="utf-8")
    executor = module.PlanExecutor(config, FakeAdapter(), config_path)

    with pytest.raises(module.UpdateError, match="déjà verrouillée"):
        executor._acquire_lock()
    old = time.time() - 61
    os.utime(lock_path, (old, old))
    lock = executor._acquire_lock()

    assert json.loads(lock_path.with_suffix(".recoveries.jsonl").read_text(encoding="utf-8"))["reason"] == "expired_malformed_lock"
    executor._release_lock(lock)


def test_12_french_then_english_sessions_are_sequential(tmp_path):
    old_fr, old_en = argument("FR"), argument("EN")
    p, _, _, adapter = plan(tmp_path, languages=("fr","en"), old_pages=[("fr","A1","FR",old_fr),("en","A1","EN",old_en)], new_pages=[("fr","A1","FR",old_fr),("en","A1","EN",old_en)], remote_pages={("fr","FR"):(10,old_fr),("en","EN"):(11,old_en)})
    session_events = [row for row in adapter.events if row[0] in {"open", "close"}]
    assert session_events == [("open","fr"),("close","fr"),("open","en"),("close","en")]


def test_13_interruption_then_resume_is_idempotent(tmp_path):
    one, two = argument("Un"), argument("Deux")
    p, config, path, adapter = plan(tmp_path, old_pages=[], new_pages=[("fr","A1","Un",one),("fr","A2","Deux",two)])
    executor = module.PlanExecutor(config, adapter, path)
    adapter.fail_after_writes = 1
    with pytest.raises(RuntimeError, match="interruption"):
        executor.execute(p, p["plan_sha256"])

    progress_path = tmp_path / "logs" / "update-progress.json"
    progress = json.loads(progress_path.read_text(encoding="utf-8"))
    checkpoint_sha = progress.pop("checkpoint_sha256")
    assert checkpoint_sha == module.sha_object(progress)
    assert progress["status"] == "failed"
    assert progress["phase"] == "execution"
    assert progress["completed_count"] == 1
    assert progress["total_count"] == 2
    assert progress["current"] == {"operation": "create", "language": "fr", "page_id": "A2"}
    assert [(row["operation"], row["page_id"]) for row in progress["completed"]] == [("create", "A1")]
    assert "résumé=Un" not in progress_path.read_text(encoding="utf-8")

    writes_before_resume = [event for event in adapter.events if event[0] == "write"]
    adapter.fail_after_writes = None
    receipt = executor.execute(p, p["plan_sha256"])
    assert receipt["counts"] == {"created": 2}
    assert adapter.write_count == 2
    writes_after_resume = [event for event in adapter.events if event[0] == "write"]
    assert writes_after_resume[len(writes_before_resume):] == [
        ("write", "fr", "Deux", "Création de l'argument à partir du corpus validé")
    ]
    final_progress = json.loads(progress_path.read_text(encoding="utf-8"))
    assert final_progress["status"] == "completed"
    assert final_progress["phase"] == "completed"
    assert final_progress["completed_count"] == final_progress["total_count"] == 2
    assert [row["page_id"] for row in final_progress["completed"]] == ["A1", "A2"]


def test_13b_tampered_matching_checkpoint_blocks_resume(tmp_path):
    one, two = argument("Un"), argument("Deux")
    p, config, path, adapter = plan(
        tmp_path,
        old_pages=[],
        new_pages=[("fr", "A1", "Un", one), ("fr", "A2", "Deux", two)],
    )
    executor = module.PlanExecutor(config, adapter, path)
    adapter.fail_after_writes = 1
    with pytest.raises(RuntimeError, match="interruption"):
        executor.execute(p, p["plan_sha256"])

    progress_path = tmp_path / "logs" / "update-progress.json"
    progress = json.loads(progress_path.read_text(encoding="utf-8"))
    progress["completed"][0]["page_id"] = "A2"
    progress_path.write_text(json.dumps(progress), encoding="utf-8")

    adapter.fail_after_writes = None
    with pytest.raises(module.PlanConflict, match="Checkpoint d.exécution invalide"):
        executor.execute(p, p["plan_sha256"])
    assert adapter.write_count == 1


def test_13c_signed_non_prefix_checkpoint_blocks_resume(tmp_path):
    one, two = argument("Un"), argument("Deux")
    p, config, path, adapter = plan(
        tmp_path,
        old_pages=[],
        new_pages=[("fr", "A1", "Un", one), ("fr", "A2", "Deux", two)],
    )
    executor = module.PlanExecutor(config, adapter, path)
    adapter.fail_after_writes = 1
    with pytest.raises(RuntimeError, match="interruption"):
        executor.execute(p, p["plan_sha256"])

    progress_path = tmp_path / "logs" / "update-progress.json"
    progress = json.loads(progress_path.read_text(encoding="utf-8"))
    progress["completed"][0]["page_id"] = "A2"
    progress.pop("checkpoint_sha256")
    progress["checkpoint_sha256"] = module.sha_object(progress)
    progress_path.write_text(json.dumps(progress), encoding="utf-8")

    adapter.fail_after_writes = None
    with pytest.raises(module.PlanConflict, match="préfixe exact"):
        executor.execute(p, p["plan_sha256"])
    assert adapter.write_count == 1


def test_13d_heartbeat_refreshes_signed_compact_progress(tmp_path, capsys):
    text = argument("Contenu qui ne doit pas apparaître dans le heartbeat")
    p, config, path, adapter = plan(
        tmp_path,
        old_pages=[],
        new_pages=[("fr", "A1", "Titre confidentiel", text)],
    )
    executor = module.PlanExecutor(config, adapter, path)
    executor._write_progress(
        p, "full_update", [], "running",
        phase="preflight", total_count=1,
    )

    executor._refresh_progress_heartbeat(p, "full_update")

    progress_path = tmp_path / "logs" / "update-progress.json"
    progress = json.loads(progress_path.read_text(encoding="utf-8"))
    checkpoint_sha = progress.pop("checkpoint_sha256")
    assert checkpoint_sha == module.sha_object(progress)
    assert progress["heartbeat_count"] == 1
    event = json.loads(capsys.readouterr().err)
    assert event == {
        "completed_count": 0,
        "debate_id": "demo",
        "event": "wikidebia_progress",
        "language": None,
        "operation": None,
        "page_id": None,
        "phase": "preflight",
        "status": "running",
        "total_count": 1,
        "updated_at": progress["updated_at"],
    }
    assert "Titre confidentiel" not in json.dumps(event, ensure_ascii=False)
    assert "Contenu qui ne doit pas apparaître" not in json.dumps(event, ensure_ascii=False)


def test_14_remote_change_after_plan_is_conflict(tmp_path):
    old, new = argument("Ancien"), argument("Nouveau")
    p, config, path, adapter = plan(tmp_path, old_pages=[("fr","A1","Titre",old)], new_pages=[("fr","A1","Titre",new)], remote_pages={("fr","Titre"):(10,old)})
    adapter.pages[("fr","Titre")] = (11,argument("Changé après plan"))
    try:
        module.PlanExecutor(config, adapter, path).execute(p, p["plan_sha256"])
    except module.PlanConflict:
        pass
    else:
        raise AssertionError("conflit distant non détecté")


def test_15_only_delete_after_new_pages_already_published(tmp_path):
    retired, kept = argument("Retiré"), argument("Conservé")
    p, config, path, adapter = plan(tmp_path, old_pages=[("fr","A1","Retiré",retired),("fr","A2","Conservé",kept)], new_pages=[("fr","A2","Conservé",kept)], remote_pages={("fr","Retiré"):(10,retired),("fr","Conservé"):(20,kept)})
    receipt = module.PlanExecutor(config, adapter, path).execute(p, p["plan_sha256"], only_delete=True)
    assert receipt["counts"]["deleted"] == 1
    assert ("fr","Retiré") not in adapter.pages


def test_signed_read_only_remote_inventory_is_last_resort(tmp_path):
    text = argument("Inventorié")
    config, path = make_fixture(tmp_path, old_pages=[], new_pages=[("fr", "A1", "Titre", text)])
    state_path = tmp_path / ".state/published/demo/fr/latest.json"
    state_path.unlink()
    inventory = {
        "inventory_version": "1.0",
        "inventory_mode": "explicit_debate_pages_read_only",
        "debate_id": "demo",
        "language": "fr",
        "generated_at": "2026-07-31T20:00:00Z",
        "pages": [{
            "page_id": "A1",
            "page_type": "argument",
            "canonical_title": "Titre",
            "content_sha256": module.sha_text(text),
            "revision_id": 10,
            "status": "published",
            "content": text,
        }],
    }
    inventory["inventory_sha256"] = module.sha_object(inventory)
    inv_path = tmp_path / ".state/inventories/demo/fr.json"
    inv_path.parent.mkdir(parents=True)
    inv_path.write_text(json.dumps(inventory), encoding="utf-8")
    adapter = FakeAdapter({("fr", "Titre"): (10, text)})
    planner = module.RemoteUpdatePlanner(config, adapter, path)
    plan_data = planner.build_plan()
    assert plan_data["state_source"]["kind"] == "remote_inventory"
    assert plan_data["counts"]["skip"] == 1


def test_default_update_summary_is_concise(tmp_path):
    config, config_path = make_fixture(tmp_path, old_pages=[], new_pages=[])
    executor = module.PlanExecutor(config, FakeAdapter(), config_path)
    assert executor._summary("fr", "update", {"corpus_version":"manifest-deadbeef"}) == "Corrections"
    assert executor._summary("en", "update", {"corpus_version":"manifest-deadbeef"}) == "Corrections"


def test_16_manual_review_plan_cannot_be_executed_or_rewrite_state(tmp_path):
    old, human, new = argument("Ancien"), argument("Modification humaine"), argument("Nouveau")
    p, config, path, adapter = plan(
        tmp_path,
        old_pages=[("fr", "A1", "Titre", old)],
        new_pages=[("fr", "A1", "Titre", new)],
        remote_pages={("fr", "Titre"): (11, human)},
    )
    assert p["counts"]["manual_review"] == 1
    executor = module.PlanExecutor(config, adapter, path)
    try:
        executor.execute(p, p["plan_sha256"])
    except module.PlanConflict as exc:
        assert "révision manuelle" in str(exc)
    else:
        raise AssertionError("un plan manual_review a été exécuté")
    assert not (tmp_path / ".state" / "receipts").exists()
    latest = tmp_path / ".state" / "published" / "demo" / "fr" / "latest.json"
    state = json.loads(latest.read_text(encoding="utf-8"))
    assert state["pages"][0]["content_sha256"] == module.sha_text(old)


def test_17_all_skip_plan_cannot_create_false_success_receipt(tmp_path):
    text = argument("Même")
    p, config, path, adapter = plan(
        tmp_path,
        old_pages=[("fr", "A1", "Titre", text)],
        new_pages=[("fr", "A1", "Titre", text)],
        remote_pages={("fr", "Titre"): (10, text)},
    )
    executor = module.PlanExecutor(config, adapter, path)
    try:
        executor.execute(p, p["plan_sha256"])
    except module.PlanConflict as exc:
        assert "aucune opération exécutable" in str(exc)
    else:
        raise AssertionError("un plan entièrement skip a créé un faux succès")
    assert not (tmp_path / ".state" / "receipts").exists()


def test_18_no_changes_attestation_refreshes_state_for_next_update(tmp_path):
    old = argument("Ancien état")
    current = argument("Déjà présent à distance")
    p, config, path, adapter = plan(
        tmp_path,
        old_pages=[("fr", "A1", "Titre", old)],
        new_pages=[("fr", "A1", "Titre", current)],
        remote_pages={("fr", "Titre"): (20, current)},
    )
    assert p["counts"]["skip"] == 1
    receipt = module.PlanExecutor(config, adapter, path).attest_no_changes(p, p["plan_sha256"])
    assert receipt["status"] == "no_changes"
    assert receipt["counts"] == {"verified_unchanged": 1}
    state_path = tmp_path / ".state" / "published" / "demo" / "fr" / "latest.json"
    state = json.loads(state_path.read_text(encoding="utf-8"))
    assert state["pages"][0]["content_sha256"] == module.sha_text(current)
    assert state["pages"][0]["revision_id"] == 20

    proposed = argument("Modification suivante")
    (tmp_path / "corpus" / "demo" / "output" / "fr" / "A1.wiki").write_text(proposed, encoding="utf-8")
    next_plan = module.RemoteUpdatePlanner(config, adapter, path).build_plan()
    assert next_plan["counts"]["update"] == 1
    assert next_plan["counts"]["manual_review"] == 0


def test_19_no_changes_attestation_detects_remote_change_after_plan(tmp_path):
    text = argument("Même contenu")
    p, config, path, adapter = plan(
        tmp_path,
        old_pages=[("fr", "A1", "Titre", text)],
        new_pages=[("fr", "A1", "Titre", text)],
        remote_pages={("fr", "Titre"): (10, text)},
    )
    adapter.pages[("fr", "Titre")] = (11, argument("Changement concurrent"))
    try:
        module.PlanExecutor(config, adapter, path).attest_no_changes(p, p["plan_sha256"])
    except module.PlanConflict as exc:
        assert "modifié depuis le plan" in str(exc)
    else:
        raise AssertionError("une attestation obsolète a été acceptée")
    assert not (tmp_path / ".state" / "receipts").exists()


def test_19b_matching_execution_receipt_resumes_attestation_without_rewriting(tmp_path):
    text = argument("Contenu publié")
    p, config, path, adapter = plan(
        tmp_path,
        old_pages=[],
        new_pages=[("fr", "A1", "Titre", text)],
        remote_pages={},
    )
    executor = module.PlanExecutor(config, adapter, path)
    original = executor.execute(p, p["plan_sha256"])
    write_count = adapter.write_count
    adapter.events.clear()

    resumed = module.PlanExecutor(config, adapter, path).resume_latest_receipt(
        p,
        p["plan_sha256"],
        expected_execution_mode="full_update",
    )

    assert resumed is not None
    assert resumed["receipt_sha256"] == original["receipt_sha256"]
    assert adapter.write_count == write_count
    assert not any(event[0] in {"write", "move", "delete"} for event in adapter.events)
    assert [event for event in adapter.events if event[0] == "read_pages"] == [
        ("read_pages", "fr", ("Titre",)),
    ]


def test_19c_matching_but_tampered_execution_receipt_is_rejected(tmp_path):
    text = argument("Contenu publié")
    p, config, path, adapter = plan(
        tmp_path,
        old_pages=[],
        new_pages=[("fr", "A1", "Titre", text)],
        remote_pages={},
    )
    executor = module.PlanExecutor(config, adapter, path)
    executor.execute(p, p["plan_sha256"])
    latest = tmp_path / ".state" / "receipts" / "demo" / "latest.json"
    receipt = json.loads(latest.read_text(encoding="utf-8"))
    receipt["counts"] = {"created": 2}
    latest.write_text(json.dumps(receipt), encoding="utf-8")

    with pytest.raises(module.PlanConflict, match="Empreinte du reçu"):
        module.PlanExecutor(config, adapter, path).resume_latest_receipt(
            p,
            p["plan_sha256"],
            expected_execution_mode="full_update",
        )


def test_19d_validly_hashed_but_incomplete_execution_receipt_is_rejected(tmp_path):
    text = argument("Contenu publié")
    p, config, path, adapter = plan(
        tmp_path,
        old_pages=[],
        new_pages=[("fr", "A1", "Titre", text)],
        remote_pages={},
    )
    executor = module.PlanExecutor(config, adapter, path)
    executor.execute(p, p["plan_sha256"])
    latest = tmp_path / ".state" / "receipts" / "demo" / "latest.json"
    receipt = json.loads(latest.read_text(encoding="utf-8"))
    receipt["results"] = []
    receipt["counts"] = {}
    receipt.pop("receipt_sha256")
    receipt["receipt_sha256"] = module.sha_object(receipt)
    latest.write_text(json.dumps(receipt), encoding="utf-8")

    with pytest.raises(module.PlanConflict, match="ne couvre pas exactement"):
        module.PlanExecutor(config, adapter, path).resume_latest_receipt(
            p,
            p["plan_sha256"],
            expected_execution_mode="full_update",
        )


def test_20_no_delete_preserves_pending_pages_for_later_only_delete(tmp_path):
    retired = argument("Retiré")
    old_kept = argument("Ancienne version")
    new_kept = argument("Nouvelle version")
    p, config, path, adapter = plan(
        tmp_path,
        old_pages=[
            ("fr", "A1", "Retiré", retired),
            ("fr", "A2", "Conservé", old_kept),
        ],
        new_pages=[("fr", "A2", "Conservé", new_kept)],
        remote_pages={
            ("fr", "Retiré"): (10, retired),
            ("fr", "Conservé"): (20, old_kept),
        },
    )
    receipt = module.PlanExecutor(config, adapter, path).execute(p, p["plan_sha256"], no_delete=True)
    assert receipt["counts"]["updated"] == 1
    assert ("fr", "Retiré") in adapter.pages
    state_path = tmp_path / ".state" / "published" / "demo" / "fr" / "latest.json"
    state = json.loads(state_path.read_text(encoding="utf-8"))
    statuses = {row["page_id"]: row["status"] for row in state["pages"]}
    assert statuses == {"A1": "pending_delete", "A2": "published"}

    delete_plan = module.RemoteUpdatePlanner(config, adapter, path).build_plan()
    assert delete_plan["counts"]["delete"] == 1
    assert delete_plan["counts"]["manual_review"] == 0
    delete_receipt = module.PlanExecutor(config, adapter, path).execute(
        delete_plan,
        delete_plan["plan_sha256"],
        only_delete=True,
    )
    assert delete_receipt["counts"]["deleted"] == 1
    assert ("fr", "Retiré") not in adapter.pages
    final_state = json.loads(state_path.read_text(encoding="utf-8"))
    assert [row["page_id"] for row in final_state["pages"]] == ["A2"]


def test_no_delete_plan_omits_retired_pages_even_when_the_remote_page_changed(tmp_path):
    retired = argument("Retiré")
    kept = argument("Conservé")
    config, path = make_fixture(
        tmp_path,
        old_pages=[("fr", "A1", "Retiré", retired), ("fr", "A2", "Conservé", kept)],
        new_pages=[("fr", "A2", "Conservé", kept)],
    )
    adapter = FakeAdapter({
        ("fr", "Retiré"): (11, argument("Retiré modifié")),
        ("fr", "Conservé"): (20, kept),
    })
    planned = module.RemoteUpdatePlanner(config, adapter, path).build_plan(mode="no_delete")
    retired_rows = [
        row
        for rows in planned["operations"].values()
        for row in rows
        if row.get("page_id") == "A1"
    ]
    assert retired_rows == []


def test_move_preserves_protected_warning_instead_of_blocking(tmp_path):
    old = argument('Ancien')
    new = argument('Nouveau').replace(MARKER, '')
    p, *_ = plan(
        tmp_path,
        old_pages=[('fr','A1','Ancien titre',old)],
        new_pages=[('fr','A1','Nouveau titre',new)],
        remote_pages={('fr','Ancien titre'):(10,old)},
    )
    assert p['counts']['move'] == 1
    assert p['counts']['blocked'] == 0
    operation = p['operations']['move'][0]
    assert operation['lifecycle_preservation']['effective']['avertissements-argument'] == (True, 'Argument généré par IA')
    effective = tmp_path / operation['source_path']
    assert MARKER.strip() in effective.read_text(encoding='utf-8')


def test_update_preserves_absent_ai_warning_on_historical_page(tmp_path):
    old = argument('Ancien').replace(MARKER, '')
    new = argument('Nouveau')
    p, *_ = plan(
        tmp_path,
        old_pages=[('fr','A1','Titre',old)],
        new_pages=[('fr','A1','Titre',new)],
        remote_pages={('fr','Titre'):(10,old)},
    )
    assert p['counts']['update'] == 1
    assert p['counts']['blocked'] == 0
    operation = p['operations']['update'][0]
    effective = tmp_path / operation['source_path']
    text = effective.read_text(encoding='utf-8')
    assert 'Argument généré par IA' not in text
    assert '|résumé=Nouveau' in text


def test_update_removes_retired_remote_creation_date(tmp_path):
    old = argument('Ancien').replace('|rubriques=Société', '|date-création=2017-04-09\n|rubriques=Société')
    new = argument('Nouveau')
    p, *_ = plan(
        tmp_path,
        old_pages=[('fr','A1','Titre',old)],
        new_pages=[('fr','A1','Titre',new)],
        remote_pages={('fr','Titre'):(10,old)},
    )
    assert p['counts']['update'] == 1
    operation = p['operations']['update'][0]
    text = (tmp_path / operation['source_path']).read_text(encoding='utf-8')
    assert '|date-création=' not in text


def test_update_adopts_only_remote_preservable_metadata_drift(tmp_path):
    old = argument("Ancien")
    remote = old.replace(
        "|rubriques=Société",
        "|rubriques=Société, Politique\n|mots-clés=liberté d'expression, censure",
    )
    proposed = argument("Nouveau")
    p, *_ = plan(
        tmp_path,
        old_pages=[("fr", "A1", "Titre", old)],
        new_pages=[("fr", "A1", "Titre", proposed)],
        remote_pages={("fr", "Titre"): (11, remote)},
        remote_revisions={("fr", "Titre", 10): {
            "revision_id": 10, "text": old, "summary": "", "tags": [],
        }},
    )
    assert p["counts"]["update"] == 1
    assert p["counts"]["blocked"] == 0
    assert p["counts"]["manual_review"] == 0
    operation = p["operations"]["update"][0]
    assert operation["preserved_remote_metadata_drift"]["parameters"] == [
        "mots-clés", "rubriques",
    ]
    effective = (tmp_path / operation["source_path"]).read_text(encoding="utf-8")
    assert "|résumé=Nouveau" in effective
    assert "|rubriques=Société, Politique" in effective
    assert "|mots-clés=liberté d'expression, censure" in effective


def test_metadata_drift_adoption_rejects_outside_template_change(tmp_path):
    old = argument("Ancien")
    remote = old.replace("|rubriques=Société", "|rubriques=Politique") + "[[Catégorie:Ajout humain]]\n"
    proposed = argument("Nouveau")
    p, *_ = plan(
        tmp_path,
        old_pages=[("fr", "A1", "Titre", old)],
        new_pages=[("fr", "A1", "Titre", proposed)],
        remote_pages={("fr", "Titre"): (11, remote)},
        remote_revisions={("fr", "Titre", 10): {
            "revision_id": 10, "text": old, "summary": "", "tags": [],
        }},
    )
    assert p["counts"]["update"] == 0
    assert p["counts"]["manual_review"] == 1


def test_explicit_retirement_can_delete_attested_historical_page_without_ai_marker(tmp_path):
    old = argument('Ancien').replace(MARKER, '')
    kept = argument('Conservé')
    migrations=[{'language':'fr','old_page_id':'A1','kind':'remove','reason':'Retrait éditorial explicite'}]
    p, config, path, adapter = plan(
        tmp_path,
        old_pages=[('fr','A1','Retiré',old),('fr','A2','Conservé',kept)],
        new_pages=[('fr','A2','Conservé',kept)],
        migrations=migrations,
        remote_pages={('fr','Retiré'):(10,old),('fr','Conservé'):(20,kept)},
    )
    assert p['counts']['delete'] == 1
    assert p['counts']['blocked'] == 0
    assert p['operations']['delete'][0]['historical_page_without_generated_marker'] is True
    receipt = module.PlanExecutor(config, adapter, path).execute(p, p['plan_sha256'], only_delete=True)
    assert receipt['counts']['deleted'] == 1


def test_deferred_translation_blocks_english_remote_update_scope(tmp_path):
    config, path = make_fixture(
        tmp_path,
        languages=("en",),
        old_pages=[],
        new_pages=[("en", "A1", "English title", argument("English"))],
    )
    manifest_path = tmp_path / "corpus" / "demo" / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["normative_versions"] = {"consolidated_norm": "1.2.34"}
    manifest["translation_status"] = {"en": "deferred"}
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    try:
        module.RemoteUpdatePlanner(config, FakeAdapter(), path)
    except module.UpdateError as exc:
        assert "deferred" in str(exc)
    else:
        raise AssertionError("reprise anglaise acceptée pendant la traduction différée")


def test_authorized_manual_remote_adoption_allows_controlled_update(tmp_path):
    old, human, proposed = argument("Ancien"), argument("Modification humaine"), argument("Nouveau")
    adoption = [{
        "language": "fr", "page_id": "A1", "title": "Titre",
        "observed_revision_id": 11, "observed_sha256": module.sha_text(human),
        "allow_proposed_change": True, "reason": "Modification manuelle fournie par le propriétaire",
        "allowed_lifecycle_parameter_changes": [],
    }]
    p, *_ = plan(
        tmp_path, old_pages=[("fr", "A1", "Titre", old)],
        new_pages=[("fr", "A1", "Titre", proposed)],
        remote_pages={("fr", "Titre"): (11, human)}, remote_adoptions=adoption,
    )
    assert p["counts"]["update"] == 1
    assert p["counts"]["manual_review"] == 0
    assert p["operations"]["update"][0]["expected_revision_id"] == 11


def test_authorized_existing_unowned_page_can_be_adopted_and_updated(tmp_path):
    remote, proposed = argument("Manuel"), argument("Normalisé")
    adoption = [{
        "language": "fr", "page_id": "A1", "title": "Titre",
        "observed_revision_id": 21, "allow_proposed_change": True,
        "reason": "Page créée manuellement puis intégrée au corpus",
        "allowed_lifecycle_parameter_changes": [],
    }]
    p, *_ = plan(
        tmp_path, old_pages=[], new_pages=[("fr", "A1", "Titre", proposed)],
        remote_pages={("fr", "Titre"): (21, remote)}, remote_adoptions=adoption,
    )
    assert p["counts"]["update"] == 1
    assert p["counts"]["blocked"] == 0


def test_adoption_can_authorize_removing_out_of_scope_relations(tmp_path):
    remote = "{{Argument|justifications={{Justification|page=Outside}}|sections=Politics}}"
    proposed = "{{Argument|sections=Politics}}"
    adoption = [{
        "language": "en", "page_id": "A1", "title": "Title",
        "observed_revision_id": 21, "observed_sha256": module.sha_text(remote),
        "allow_proposed_change": True,
        "reason": "The relation lies outside the explicitly bounded graph.",
        "allowed_lifecycle_parameter_changes": [],
        "allowed_parameter_deletions": ["justifications"],
    }]
    p, *_ = plan(
        tmp_path, languages=("en",), old_pages=[],
        new_pages=[("en", "A1", "Title", proposed)],
        remote_pages={("en", "Title"): (21, remote)}, remote_adoptions=adoption,
    )
    assert p["counts"]["update"] == 1
    assert p["counts"]["blocked"] == 0


def test_remote_adoption_rejects_changed_revision(tmp_path):
    old, human, proposed = argument("Ancien"), argument("Modification humaine"), argument("Nouveau")
    adoption = [{
        "language": "fr", "page_id": "A1", "title": "Titre",
        "observed_revision_id": 10, "allow_proposed_change": True,
        "reason": "Révision attendue", "allowed_lifecycle_parameter_changes": [],
    }]
    p, *_ = plan(
        tmp_path, old_pages=[("fr", "A1", "Titre", old)],
        new_pages=[("fr", "A1", "Titre", proposed)],
        remote_pages={("fr", "Titre"): (11, human)}, remote_adoptions=adoption,
    )
    assert p["counts"]["blocked"] == 1
    assert "ne correspond plus" in p["operations"]["blocked"][0]["justification"]


def test_dieu_manual_sync_plan_has_no_blocked_or_manual_review(tmp_path):
    old_religions = "{{Argument\n|débat-dédié=Les religions se rejoignent-elles ?\n|rubriques=Religion et spiritualité\n|mots-clés=Dieu, religion, contradiction, pluralisme religieux\n}}\n"
    proposed_religions = old_religions.replace("{{Argument\n", "{{Argument\n|résumé=Résumé vérifié. Deuxième phrase.\n", 1)
    new_parent_remote = "{{Argument\n|justifications={{Justification\n|page=Les religions se contredisent\n|titre-affiché=Les religions se contredisent\n}}\n|rubriques=Culture, Religion et spiritualité\n|mots-clés=Dieu, religion, contradiction\n}}\n"
    new_parent_proposed = new_parent_remote
    reinc_remote = "{{Argument\n|initialisation=Objection@30833\n|débat-dédié=La réincarnation existe-t-elle ?\n|rubriques=Religion et spiritualité\n|mots-clés=réincarnation\n}}\n"
    reinc_proposed = reinc_remote.replace("|mots-clés=réincarnation\n", "|mots-clés=réincarnation, scepticisme\n")
    fatima_remote = "{{Argument\n|initialisation=Objection@6604\n|débat-dédié=Le miracle du soleil de Fatima est-il fondé ?\n|rubriques=Religion et spiritualité, Science\n|mots-clés=miracle, soleil, Fatima, illusion, charlatanisme\n}}\n"
    fatima_proposed = fatima_remote.replace("miracle, soleil, Fatima", "miracle, Fatima")
    external = "Argument externe"
    aseity_old = "{{Argument\n|résumé=Texte. Deuxième phrase.\n|objections={{Objection\n|page=Objection interne\n|titre-affiché=Objection interne\n}}\n|rubriques=Philosophie\n}}\n"
    aseity_remote = aseity_old.replace(
        "|objections={{Objection\n|page=Objection interne\n|titre-affiché=Objection interne\n}}",
        f"|objections={{{{Objection\n|page=Objection interne\n|titre-affiché=Objection interne\n}}}}{{{{Objection\n|page={external}\n|titre-affiché={external}\n}}}}",
        1,
    )
    debate_remote = "{{Débat\n|arguments-contre={{Argument contre\n|page=Argument retiré\n|titre-affiché=Argument retiré\n}}\n}}\n"
    debate_proposed = "{{Débat\n}}\n"
    new_pages = [
        ("fr", "dieu", "Dieu existe-t-il ?", debate_proposed, "debate"),
        ("fr", "A0016", "Les religions se contredisent", proposed_religions),
        ("fr", "A0755", "Dieu n'existe pas car les religions se contredisent", new_parent_proposed),
        ("fr", "A0756", "La réincarnation n'existe pas", reinc_proposed),
        ("fr", "A0757", "Le miracle du soleil de Fatima n'est pas fondé", fatima_proposed),
        ("fr", "A0752", "L'aséité divine est menacée", aseity_remote),
    ]
    old_pages = [
        ("fr", "dieu", "Dieu existe-t-il ?", debate_remote, "debate", 1),
        ("fr", "A0016", "Les religions se contredisent", old_religions, "argument", 2),
        ("fr", "A0752", "L'aséité divine est menacée", aseity_old, "argument", 3),
    ]
    adoptions = [
        {"language":"fr","page_id":"dieu","title":"Dieu existe-t-il ?","observed_revision_id":11,"observed_sha256":module.sha_text(debate_remote),"reason":"Révision manuelle adoptée.","allow_proposed_change":True,"allowed_lifecycle_parameter_changes":[],"allowed_parameter_deletions":["arguments-contre"]},
        {"language":"fr","page_id":"A0016","title":"Les religions se contredisent","observed_revision_id":12,"observed_sha256":module.sha_text(old_religions),"reason":"Révision manuelle adoptée.","allow_proposed_change":True,"allowed_lifecycle_parameter_changes":[]},
        {"language":"fr","page_id":"A0755","title":"Dieu n'existe pas car les religions se contredisent","observed_revision_id":13,"observed_sha256":module.sha_text(new_parent_remote),"reason":"Révision manuelle adoptée.","allow_proposed_change":True,"allowed_lifecycle_parameter_changes":[]},
        {"language":"fr","page_id":"A0756","title":"La réincarnation n'existe pas","observed_revision_id":14,"observed_sha256":module.sha_text(reinc_remote),"reason":"Révision manuelle adoptée.","allow_proposed_change":True,"allowed_lifecycle_parameter_changes":[]},
        {"language":"fr","page_id":"A0757","title":"Le miracle du soleil de Fatima n'est pas fondé","observed_revision_id":15,"observed_sha256":module.sha_text(fatima_remote),"reason":"Révision manuelle adoptée.","allow_proposed_change":True,"allowed_lifecycle_parameter_changes":[]},
        {"language":"fr","page_id":"A0752","title":"L'aséité divine est menacée","observed_revision_id":16,"observed_sha256":module.sha_text(aseity_remote),"reason":"Relation externe conservée.","allow_proposed_change":False,"allowed_lifecycle_parameter_changes":[],"external_relations":[{"relation":"objection","page":external,"displayed_title":external}]},
    ]
    remote = {
        ("fr", "Dieu existe-t-il ?"):(11, debate_remote),
        ("fr", "Les religions se contredisent"):(12, old_religions),
        ("fr", "Dieu n'existe pas car les religions se contredisent"):(13, new_parent_remote),
        ("fr", "La réincarnation n'existe pas"):(14, reinc_remote),
        ("fr", "Le miracle du soleil de Fatima n'est pas fondé"):(15, fatima_remote),
        ("fr", "L'aséité divine est menacée"):(16, aseity_remote),
    }
    result, *_ = plan(tmp_path, remote_pages=remote, old_pages=old_pages, new_pages=new_pages, remote_adoptions=adoptions)
    assert result["counts"]["blocked"] == 0
    assert result["counts"]["manual_review"] == 0
    # The former date-only addition is now correctly a no-op.
    assert result["counts"]["update"] == 4
    assert result["counts"]["skip"] == 2
    assert any(row["page_id"] == "A0755" for row in result["operations"]["skip"])
    assert result["counts"]["move"] == 0


def test_interlanguage_explicit_assignment_survives_historical_restoration():
    remote = "{{Argument\n|résumé=Texte.\n|rubriques=Philosophie\n|date-création=2020-01-01\n}}\n"
    link = "{{Lien interlangue\n|langue=en\n|page=English title\n}}"
    proposed = remote.replace("|rubriques=", f"|interlangue={link}\n|rubriques=", 1)
    snapshot = module.protected_lifecycle_snapshot(remote, "fr", "argument")
    states = {
        key: {"present": present, "value": value}
        for key, (present, value) in snapshot.items()
    }
    effective, audit = module.preserve_remote_lifecycle_parameters(
        remote,
        proposed,
        "fr",
        "argument",
        desired_preserved_parameters=states,
        allow_historical_restoration=True,
        explicit_parameter_assignments={"interlangue": link},
    )
    assert f"|interlangue={link}" in effective
    assert audit["explicit_parameter_assignments"] == {"interlangue": link}


def test_french_interlanguage_addition_gets_page_specific_summary_and_executes(tmp_path):
    old = "{{Argument\n|résumé=Texte.\n|rubriques=Philosophie\n}}\n"
    en_title = "English title"
    link = f"{{{{Lien interlangue\n|langue=en\n|page={en_title}\n}}}}"
    new = old.replace("|rubriques=", f"|interlangue={link}\n|rubriques=", 1)
    config, path = make_fixture(
        tmp_path,
        languages=("fr",),
        old_pages=[("fr", "A1", "Titre français", old)],
        new_pages=[("fr", "A1", "Titre français", new)],
    )
    manifest_path = tmp_path / "corpus" / "demo" / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["translation_status"] = {"en": "ready"}
    manifest["pages"].append({
        "language": "en", "page_id": "A1", "page_type": "argument",
        "canonical_title": en_title, "file_path": "output/en/A1.wiki", "sha256": "0" * 64,
    })
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    adapter = FakeAdapter({("fr", "Titre français"): (10, old)})
    planner = module.RemoteUpdatePlanner(config, adapter, path)
    planned = planner.build_plan()
    assert planned["counts"]["update"] == 1
    row = planned["operations"]["update"][0]
    expected = f"Ajout du lien interlangue vers la page anglaise : [[:en:{en_title}|{en_title}]]"
    assert row["edit_summary_policy"] == "french_interlanguage_addition"
    assert row["edit_summary"] == expected
    executor = module.PlanExecutor(config, adapter, path)
    receipt = executor.execute(planned, planned["plan_sha256"])
    assert receipt["results"][0]["edit_summary"] == expected
    assert any(event[0] == "write" and event[3] == expected for event in adapter.events)


def test_non_interlanguage_french_update_gets_diff_specific_summary(tmp_path):
    old, new = argument("Ancien"), argument("Nouveau")
    p, config, path, adapter = plan(
        tmp_path,
        old_pages=[("fr", "A1", "Titre", old)],
        new_pages=[("fr", "A1", "Titre", new)],
        remote_pages={("fr", "Titre"): (10, old)},
    )
    assert p["edit_summary_contract"] == "page_specific_v1"
    row = p["operations"]["update"][0]
    assert row["edit_summary_policy"] == "content_diff_sections_v2"
    assert row["edit_summary"] == "/* Résumé */ Modification du contenu"
    executor = module.PlanExecutor(config, adapter, path)
    receipt = executor.execute(p, p["plan_sha256"])
    assert receipt["results"][0]["edit_summary"] == "/* Résumé */ Modification du contenu"
    assert receipt["results"][0]["edit_summary"] != "Corrections"


@pytest.mark.parametrize("operation", ["update", "move"])
@pytest.mark.parametrize("old,new", [
    ("{{Argument|citations=Source}}", "{{Argument|résumé=Ajout|citations=Source}}"),
    (argument(""), argument("Ajout")),
    (argument("Ancien"), argument("Nouveau")),
    (argument("Ancien"), argument("")),
])
def test_existing_summary_cannot_change_under_a_generic_update_scope(tmp_path, operation, old, new):
    p, _, _, adapter = plan(
        tmp_path, authorize_summary_changes=False,
        old_pages=[("fr", "A1", "Titre", old)],
        new_pages=[("fr", "A1", "Renommé" if operation == "move" else "Titre", new)],
        remote_pages={("fr", "Titre"): (10, old)},
    )
    assert p["counts"]["blocked"] == 1
    assert "résumé" in p["operations"]["blocked"][0]["justification"]
    assert not any(e[0] in {"write", "move"} for e in adapter.events)


def test_citation_fix_preserves_existing_summary_without_summary_permission(tmp_path):
    old = "{{Argument|résumé=Résumé historique|citations=Ancienne source}}"
    new = old.replace("Ancienne source", "Source corrigée")
    p, config, path, adapter = plan(
        tmp_path, authorize_summary_changes=False,
        old_pages=[("fr", "A1", "Titre", old)], new_pages=[("fr", "A1", "Titre", new)],
        remote_pages={("fr", "Titre"): (10, old)},
    )
    assert p["operations"]["update"][0]["edit_summary"] == "/* Citations */ Modification du contenu"
    module.PlanExecutor(config, adapter, path).execute(p, p["plan_sha256"])
    assert module.top_level_parameter_map(adapter.pages[("fr", "Titre")][1], "fr", "argument")[2] == module.top_level_parameter_map(new, "fr", "argument")[2]


def test_legacy_plan_without_specific_summary_permission_is_blocked_before_first_write(tmp_path):
    old, new = argument("Ancien"), argument("Nouveau")
    p, config, path, adapter = plan(
        tmp_path, old_pages=[("fr", "A1", "Titre", old)],
        new_pages=[("fr", "A1", "Titre", new), ("fr", "A0", "Nouvelle page", argument("Création"))],
        remote_pages={("fr", "Titre"): (10, old)},
    )
    p["operations"]["update"][0].pop("summary_change_authorization")
    p.pop("plan_sha256")
    p["plan_sha256"] = module.sha_object(p)
    with pytest.raises(module.PlanConflict, match="résumé"):
        module.PlanExecutor(config, adapter, path).execute(p, p["plan_sha256"])
    assert not any(e[0] in {"write", "move"} for e in adapter.events)


def test_english_argument_summary_has_the_same_default_protection(tmp_path):
    old, new = "{{Argument|summary=Original}}", "{{Argument|summary=Rewritten}}"
    p, *_ = plan(
        tmp_path, languages=("en",), authorize_summary_changes=False,
        old_pages=[("en", "A1", "Title", old)], new_pages=[("en", "A1", "Title", new)],
        remote_pages={("en", "Title"): (10, old)},
    )
    assert p["counts"]["blocked"] == 1


@pytest.mark.parametrize("language,model,field,text_key", [
    ("fr","Citation","citations","citation"), ("en","Quote","quotes","quote"),
])
@pytest.mark.parametrize("operation", ["update","move"])
def test_update_and_move_protect_existing_citations(tmp_path,language,model,field,text_key,operation):
    quote="{{"+model+"|"+text_key+"=Citation historique}}"
    old="{{Argument|"+field+"="+quote+"}}"
    new="{{Argument|"+field+"=}}"
    p,*_=plan(tmp_path,languages=(language,),
        old_pages=[(language,"A1","Titre",old)],
        new_pages=[(language,"A1","Renommé" if operation=="move" else "Titre",new)],
        remote_pages={(language,"Titre"):(10,old)})
    assert p["counts"]["blocked"]==1
    assert "citation existante" in p["operations"]["blocked"][0]["justification"]


def test_duplicate_or_unlocated_quote_is_not_a_deletion_permission():
    quote="{{Citation|citation=Texte historique|auteurs=Auteur}}"
    with pytest.raises(module.UpdateError,match="citation existante"):
        module.assert_citation_change_authorized(quote+quote,quote)
    with pytest.raises(module.UpdateError,match="citation existante"):
        module.assert_citation_change_authorized(quote,"",{"decision":"explicit_user_request"})
    module.assert_citation_change_authorized(quote,quote+"{{Citation|citation=Nouvelle source}}")


def test_retired_french_quote_warning_alias_is_not_a_citation_rewrite():
    old = "{{Argument|citations={{Citation|citation=Texte historique|avertissements-citation=Citation trop courte}}}}"
    new = "{{Argument|citations={{Citation|citation=Texte historique|avertissements=Citation trop courte}}}}"
    module.assert_citation_change_authorized(old, new)
    module.assert_citation_change_authorized(old, old)
    with pytest.raises(module.UpdateError, match="citation existante"):
        module.assert_citation_change_authorized(new, old)
    with pytest.raises(module.UpdateError, match="citation existante"):
        module.assert_citation_change_authorized(
            old,
            new.replace("Citation trop courte", "Texte abrégé"),
        )


def test_quote_protection_covers_quotes_inside_debate_introduction():
    old="{{Débat|introduction={{Citation|citation=Historique}}}}"
    with pytest.raises(module.UpdateError,match="citation existante"):
        module.assert_citation_change_authorized(old,"{{Débat|introduction=Autre texte}}")


def test_old_plan_cannot_remove_a_quote_before_or_after_other_page_creations(tmp_path):
    old="{{Argument|citations={{Citation|citation=Historique}}}}"
    new="{{Argument|citations=}}"
    config,path=make_fixture(tmp_path,old_pages=[("fr","A1","Titre",old)],
        new_pages=[("fr","A1","Titre",new),("fr","A0","Création",argument("Création"))])
    manifest_path=tmp_path/"corpus/demo/manifest.json"
    manifest=json.loads(manifest_path.read_text())
    manifest["pages"][0]["citation_change_authorization"]={
        "decision":"explicit_user_request","action":"edit","instruction":"Retire cette citation pour ce test."
    }
    manifest_path.write_text(json.dumps(manifest))
    adapter=FakeAdapter({("fr","Titre"):(10,old)})
    p=module.RemoteUpdatePlanner(config,adapter,path).build_plan()
    manifest["pages"][0].pop("citation_change_authorization")
    manifest_path.write_text(json.dumps(manifest))
    p["operations"]["update"][0].pop("citation_change_authorization")
    p["new_manifest_sha256"]=module.sha_file(manifest_path)
    p.pop("plan_sha256");p["plan_sha256"]=module.sha_object(p)
    with pytest.raises(module.PlanConflict,match="citation existante"):
        module.PlanExecutor(config,adapter,path).execute(p,p["plan_sha256"])
    assert not any(e[0] in {"write","move"} for e in adapter.events)


def test_remote_page_without_expected_main_template_is_page_specific_manual_review(tmp_path):
    old = argument("Ancien")
    proposed = argument("Nouveau")
    remote = "#REDIRECT [[Autre titre]]\n"
    p, *_ = plan(
        tmp_path,
        old_pages=[("fr", "A1", "Titre", old)],
        new_pages=[("fr", "A1", "Titre", proposed)],
        remote_pages={("fr", "Titre"): (11, remote)},
    )
    assert p["counts"]["manual_review"] == 1
    row = p["operations"]["manual_review"][0]
    assert row["title"] == "Titre"
    assert "Modèle principal introuvable" in row["remote_structure_error"]
    assert row["remote_excerpt"].startswith("#REDIRECT")


def test_56_interlanguage_only_preserves_human_changes(tmp_path):
    remote = argument("Modification humaine conservée")
    proposed = argument("Version du corpus différente")
    config, path = make_fixture(
        tmp_path,
        languages=("fr",),
        old_pages=[("fr", "A1", "Titre", argument("Ancien"))],
        new_pages=[("fr", "A1", "Titre", proposed)],
    )
    corpus = tmp_path / "corpus" / "demo"
    en_dir = corpus / "output" / "en"; en_dir.mkdir(parents=True, exist_ok=True)
    en_file = en_dir / "A1.wiki"; en_file.write_text("{{Argument\n|summary=English\n}}\n", encoding="utf-8")
    manifest = json.loads((corpus / "manifest.json").read_text())
    manifest["translation_status"] = {"en": "ready"}
    manifest["pages"].append({"language":"en","page_id":"A1","page_type":"argument","canonical_title":"English title","file_path":"output/en/A1.wiki","sha256":module.sha_file(en_file)})
    (corpus / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    config["interlanguage_only"] = True
    path.write_text(json.dumps(config), encoding="utf-8")
    adapter = FakeAdapter({("fr", "Titre"):(11, remote)})
    planner = module.RemoteUpdatePlanner(config, adapter, path)
    p = planner.build_plan()
    assert p["counts"]["update"] == 1
    assert p["counts"]["manual_review"] == 0
    row = p["operations"]["update"][0]
    desired = Path(tmp_path / row["source_path"]).read_text(encoding="utf-8")
    assert "Modification humaine conservée" in desired
    assert "Version du corpus différente" not in desired
    assert "|interlangue={{Lien interlangue\n|langue=en\n|page=English title\n}}" in desired
    assert row["edit_summary"] == "Ajout du lien interlangue vers la page anglaise : [[:en:English title|English title]]"


def test_57_interlanguage_only_preserves_external_parameter(tmp_path):
    remote = "{{Argument\n|résumé=Texte\n|objections={{Objection\n|page=Ajout humain\n|titre-affiché=Ajout humain\n}}\n|rubriques=Philosophie\n}}\n"
    proposed = "{{Argument\n|résumé=Texte\n|rubriques=Philosophie\n}}\n"
    config, path = make_fixture(tmp_path, languages=("fr",), old_pages=[], new_pages=[("fr","A1","Titre",proposed)])
    corpus = tmp_path / "corpus" / "demo"; en_dir=corpus/"output"/"en"; en_dir.mkdir(parents=True,exist_ok=True)
    en_file=en_dir/"A1.wiki"; en_file.write_text("{{Argument\n|summary=x\n}}\n",encoding="utf-8")
    manifest=json.loads((corpus/"manifest.json").read_text()); manifest["translation_status"]={"en":"ready"}; manifest["pages"].append({"language":"en","page_id":"A1","page_type":"argument","canonical_title":"English title","file_path":"output/en/A1.wiki","sha256":module.sha_file(en_file)}); (corpus/"manifest.json").write_text(json.dumps(manifest),encoding="utf-8")
    config["interlanguage_only"]=True; path.write_text(json.dumps(config),encoding="utf-8")
    adapter=FakeAdapter({("fr","Titre"):(25,remote)})
    p=module.RemoteUpdatePlanner(config,adapter,path).build_plan()
    assert p["counts"]["update"]==1 and p["counts"]["blocked"]==0
    row=p["operations"]["update"][0]; desired=(tmp_path/row["source_path"]).read_text(encoding="utf-8")
    assert "Ajout humain" in desired


def test_58_interlanguage_only_keeps_redirect_and_adds_direct_language_link(tmp_path):
    remote = "#REDIRECTION [[L'homme est déterminé]]\n"
    proposed = argument("Page complète du corpus")
    config, path = make_fixture(tmp_path, languages=("fr",), old_pages=[], new_pages=[("fr","A1","Il n'existe pas de libre arbitre",proposed)])
    corpus=tmp_path/"corpus"/"demo"; en_dir=corpus/"output"/"en"; en_dir.mkdir(parents=True,exist_ok=True)
    en_file=en_dir/"A1.wiki"; en_file.write_text("{{Argument\n|summary=x\n}}\n",encoding="utf-8")
    manifest=json.loads((corpus/"manifest.json").read_text()); manifest["translation_status"]={"en":"ready"}; manifest["pages"].append({"language":"en","page_id":"A1","page_type":"argument","canonical_title":"There is no free will","file_path":"output/en/A1.wiki","sha256":module.sha_file(en_file)}); (corpus/"manifest.json").write_text(json.dumps(manifest),encoding="utf-8")
    config["interlanguage_only"]=True; path.write_text(json.dumps(config),encoding="utf-8")
    adapter=FakeAdapter({("fr","Il n'existe pas de libre arbitre"):(30,remote)})
    p=module.RemoteUpdatePlanner(config,adapter,path).build_plan(); assert p["counts"]["update"]==1
    row=p["operations"]["update"][0]; desired=(tmp_path/row["source_path"]).read_text(encoding="utf-8")
    assert desired.startswith("#REDIRECTION [[L'homme est déterminé]]")
    assert "[[en:There is no free will]]" in desired
    assert row["interlanguage_representation"] == "redirect_added"


def test_59_interlanguage_only_executor_rechecks_pure_overlay(tmp_path):
    # A pure link overlay must preserve, not normalize, historical defects.
    remote = argument("Modification humaine conservée").replace(
        "|rubriques=", "|objections=\n|rubriques=")
    proposed = argument("Version corpus")
    config, path = make_fixture(tmp_path, languages=("fr",), old_pages=[("fr","A1","Titre",argument("Ancien"))], new_pages=[("fr","A1","Titre",proposed)])
    corpus=tmp_path/"corpus"/"demo"; en_dir=corpus/"output"/"en"; en_dir.mkdir(parents=True,exist_ok=True)
    en_file=en_dir/"A1.wiki"; en_file.write_text("{{Argument\n|summary=x\n}}\n",encoding="utf-8")
    manifest=json.loads((corpus/"manifest.json").read_text()); manifest["translation_status"]={"en":"ready"}; manifest["pages"].append({"language":"en","page_id":"A1","page_type":"argument","canonical_title":"English title","file_path":"output/en/A1.wiki","sha256":module.sha_file(en_file)}); (corpus/"manifest.json").write_text(json.dumps(manifest),encoding="utf-8")
    config["interlanguage_only"]=True; path.write_text(json.dumps(config),encoding="utf-8")
    adapter=FakeAdapter({("fr","Titre"):(11,remote)})
    planner=module.RemoteUpdatePlanner(config,adapter,path); p=planner.build_plan()
    executor=module.PlanExecutor(config,adapter,path); receipt=executor.execute(p,p["plan_sha256"])
    assert receipt["counts"]["updated"] == 1
    final = adapter.pages[("fr", "Titre")][1]
    assert "Modification humaine conservée" in final
    assert "|page=English title" in final
    assert "|objections=\n" in final
    assert module.only_french_interlanguage_overlay(remote, final, "argument", "English title")
    with pytest.raises(module.UpdateError, match="Paramètre relationnel vide interdit"):
        module.assert_relation_rendering_safe(remote, final, "fr", "argument")


@pytest.mark.parametrize("redirect", [False, True])
def test_59b_interlanguage_only_explicitly_retargets_superseded_title(tmp_path, redirect, monkeypatch):
    if redirect:
        remote = "#REDIRECTION [[Cible humaine]]\n\n<!-- keep -->\n[[en:Old English title  ]]\n"
    else:
        remote = argument("Texte humain").replace(
            "|rubriques=Société",
            "|interlangue={{Lien interlangue | langue = en |page=Old English title  <!-- keep -->\n}}\n|rubriques=Société",
        )
    proposed = argument("Version corpus")
    config, path = make_fixture(tmp_path, languages=("fr",), old_pages=[], new_pages=[("fr", "A1", "Titre", proposed)])
    corpus = tmp_path / "corpus" / "demo"; en_dir = corpus / "output" / "en"; en_dir.mkdir(parents=True, exist_ok=True)
    en_file = en_dir / "A1.wiki"; en_file.write_text("{{Argument\n|summary=x\n}}\n", encoding="utf-8")
    manifest = json.loads((corpus / "manifest.json").read_text()); manifest["translation_status"] = {"en": "ready"}; manifest["pages"].append({"language":"en","page_id":"A1","page_type":"argument","canonical_title":"Final English title","file_path":"output/en/A1.wiki","sha256":module.sha_file(en_file)}); (corpus / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    config["interlanguage_only"] = True
    import wikidebia_final_publication as publication
    import wikidebia_workflow_baseline as baseline
    old = tmp_path / "old-pair"
    old.mkdir()
    previous = json.loads(json.dumps(manifest))
    previous["pages"][-1]["canonical_title"] = "Old English title"
    for directory, title in ((old, "Old English title"), (corpus, "Final English title")):
        publication.write_json(directory / "data/registre_debat.json", {"graph": {"nodes": [
            {"id": "A1", "status": "active", "en": {"canonical_title": title}}]}})
    published = {"pages": [{"page_id": "A1", "page_type": "argument", "status": "published",
                            "canonical_title": "Final English title", "revision_id": 12}]}
    monkeypatch.setattr(baseline, "_load_signed_published_state", lambda *args: (None, published))
    plans = {"_manifest": previous,
             "en_plan": {"actions": [{"language": "en", "page_id": "A1", "title": "Old English title",
                                      "operation": "create"}]},
             "fr_plan": {"operations": {"update": [{"language": "fr", "page_id": "A1", "title": "Titre"}]}}}
    history = [(old, tmp_path, plans, {"completed_at": "2026-12-04"})]
    retargets = publication._same_work_interlanguage_retargets(tmp_path, "demo", corpus, history)
    assert retargets == {"A1": "Old English title"}
    published["pages"][0]["canonical_title"] = "Unrelated English title"
    assert publication._same_work_interlanguage_retargets(tmp_path, "demo", corpus, history) == {}
    published["pages"][0]["canonical_title"] = "Final English title"
    path.write_text(json.dumps(config), encoding="utf-8")
    adapter = FakeAdapter({("fr", "Titre"): (11, remote)})
    conflict = module.RemoteUpdatePlanner(config, adapter, path).build_plan()["operations"]["blocked"][0]
    assert conflict["observed_english_title"] == "Old English title"
    assert conflict["expected_english_title"] == "Final English title"
    config["interlanguage_retargets"] = retargets
    path.write_text(json.dumps(config), encoding="utf-8")
    plan = module.RemoteUpdatePlanner(config, adapter, path).build_plan()
    assert plan["counts"]["update"] == 1 and plan["counts"]["blocked"] == 0
    row = plan["operations"]["update"][0]
    assert row["previous_interlanguage_title"] == "Old English title"
    receipt = module.PlanExecutor(config, adapter, path).execute(plan, plan["plan_sha256"])
    assert receipt["counts"]["updated"] == 1
    final = adapter.pages[("fr", "Titre")][1]
    assert row["interlanguage_representation"] == ("redirect_retargeted" if redirect else "template_retargeted")
    assert final == remote.replace("Old English title", "Final English title")
    assert not module.only_french_interlanguage_overlay(remote, final, "argument", "Final English title")
    assert module.only_french_interlanguage_overlay(remote, final, "argument", "Final English title", "Old English title")


def test_60_postwrite_verification_retries_until_chatgpt_tag_is_visible(tmp_path):
    old = argument("Ancien")
    new = argument("Nouveau")
    config, path = make_fixture(
        tmp_path,
        old_pages=[("fr", "A1", "Titre", old)],
        new_pages=[("fr", "A1", "Titre", new)],
    )
    config["verification_attempts"] = 4
    config["verification_delay_seconds"] = 0
    path.write_text(json.dumps(config), encoding="utf-8")

    class LaggingTagAdapter(FakeAdapter):
        def __init__(self, pages):
            super().__init__(pages)
            self.postwrite_reads = 0

        def read_revision(self, title, revision_id):
            row = super().read_revision(title, revision_id)
            if row is None:
                return None
            self.postwrite_reads += 1
            copy = dict(row)
            if self.postwrite_reads < 3:
                copy["tags"] = []
            return copy

    adapter = LaggingTagAdapter({("fr", "Titre"): (10, old)})
    planned = module.RemoteUpdatePlanner(config, adapter, path).build_plan()
    receipt = module.PlanExecutor(config, adapter, path).execute(planned, planned["plan_sha256"])
    assert receipt["counts"]["updated"] == 1
    assert adapter.postwrite_reads == 3


def test_page_specific_summary_is_recomputed_and_tampering_is_blocked(tmp_path):
    old, new = argument("Ancien"), argument("Nouveau")
    planned, config, path, adapter = plan(
        tmp_path,
        old_pages=[("fr", "A1", "Titre", old)],
        new_pages=[("fr", "A1", "Titre", new)],
        remote_pages={("fr", "Titre"): (10, old)},
    )
    row = planned["operations"]["update"][0]
    row["edit_summary"] = "Corrections"
    unsigned = dict(planned)
    unsigned.pop("plan_sha256", None)
    planned["plan_sha256"] = module.sha_object(unsigned)
    executor = module.PlanExecutor(config, adapter, path)
    try:
        executor.execute(planned, planned["plan_sha256"])
    except module.PlanConflict as exc:
        assert "Résumé individualisé divergent" in str(exc) or "Résumé générique interdit" in str(exc)
    else:
        raise AssertionError("Un résumé falsifié ne doit jamais être exécuté")


def test_first_english_publication_uses_french_receipt_and_deferred_installed_manifest(tmp_path):
    fr_text = argument("Français déjà publié")
    en_text = argument("English first publication")
    config, config_path = make_fixture(
        tmp_path,
        languages=("fr", "en"),
        old_pages=[("fr", "A1", "Titre FR", fr_text)],
        new_pages=[
            ("fr", "A1", "Titre FR", fr_text),
            ("en", "A1", "EN title", en_text),
        ],
    )

    # Simulate ./wikidebia update with a new archive staged outside corpus/.
    staged = tmp_path / ".state" / "update-staging" / "candidate"
    staged.parent.mkdir(parents=True, exist_ok=True)
    (tmp_path / "corpus" / "demo").rename(staged)
    config["corpus_root"] = str(staged.relative_to(tmp_path))
    config_path.write_text(json.dumps(config), encoding="utf-8")

    # The currently installed corpus is the previous French-only release.  Its
    # explicit deferred status is the attestation that the English baseline was
    # intentionally empty before this first bilingual publication.
    installed = tmp_path / "corpus" / "demo"
    (installed / "output" / "fr").mkdir(parents=True)
    installed_fr = installed / "output" / "fr" / "A1.wiki"
    installed_fr.write_text(fr_text, encoding="utf-8")
    (installed / "manifest.json").write_text(json.dumps({
        "debate_id": "demo",
        "release_version": "previous",
        "translation_status": {"en": "deferred"},
        "pages": [{
            "language": "fr",
            "page_id": "A1",
            "page_type": "argument",
            "canonical_title": "Titre FR",
            "file_path": "output/fr/A1.wiki",
            "sha256": module.sha_file(installed_fr),
        }],
    }), encoding="utf-8")

    # French checkpoint state exists; English has never been published.
    (tmp_path / ".state" / "published" / "demo" / "en" / "latest.json").unlink()
    adapter = FakeAdapter({("fr", "Titre FR"): (10, fr_text)})
    planner = module.RemoteUpdatePlanner(config, adapter, config_path)
    plan_data = planner.build_plan()

    assert plan_data["counts"]["skip"] == 1
    assert plan_data["counts"]["create"] == 1
    assert plan_data["counts"]["manual_review"] == 0
    assert plan_data["counts"]["blocked"] == 0
    source = plan_data["state_source"]
    assert source["resolution"] == "per_language_attested_v1"
    assert source["per_language"]["fr"]["kind"] == "published_state_receipt"
    assert source["per_language"]["en"]["kind"] == "previous_installed_manifest"
    assert source["per_language"]["en"]["empty_baseline"] is True


def test_missing_english_state_still_blocks_without_deferred_prior_evidence(tmp_path):
    fr_text = argument("Français")
    en_text = argument("English")
    config, config_path = make_fixture(
        tmp_path,
        languages=("fr", "en"),
        old_pages=[("fr", "A1", "Titre FR", fr_text)],
        new_pages=[
            ("fr", "A1", "Titre FR", fr_text),
            ("en", "A1", "EN title", en_text),
        ],
    )
    (tmp_path / ".state" / "published" / "demo" / "en" / "latest.json").unlink()
    try:
        module.RemoteUpdatePlanner(config, FakeAdapter({("fr", "Titre FR"): (10, fr_text)}), config_path)
    except module.UpdateError as exc:
        assert "Langue(s) sans preuve : en" in str(exc)
    else:
        raise AssertionError("une baseline anglaise inconnue a été acceptée sans preuve")


def test_signed_plan_producer_versions_are_provenance_on_resume(tmp_path):
    text = argument("Même")
    p, config, path, adapter = plan(
        tmp_path,
        old_pages=[("fr", "A1", "Titre", text)],
        new_pages=[("fr", "A1", "Titre", text)],
        remote_pages={("fr", "Titre"): (10, text)},
    )
    # Simulate a plan signed by the immediately preceding installed components.
    p["kit_version"] = "2.16.45"
    p["required_validator_version"] = "0.4.104"
    p.pop("plan_sha256", None)
    p["plan_sha256"] = module.sha_object(p)

    executor = module.PlanExecutor(config, adapter, path)
    executor.verify_plan(p, p["plan_sha256"])


def test_signed_plan_still_blocks_manifest_divergence_across_versions(tmp_path):
    text = argument("Même")
    p, config, path, adapter = plan(
        tmp_path,
        old_pages=[("fr", "A1", "Titre", text)],
        new_pages=[("fr", "A1", "Titre", text)],
        remote_pages={("fr", "Titre"): (10, text)},
    )
    p["kit_version"] = "2.16.45"
    p["required_validator_version"] = "0.4.104"
    p["new_manifest_sha256"] = "f" * 64
    p.pop("plan_sha256", None)
    p["plan_sha256"] = module.sha_object(p)

    executor = module.PlanExecutor(config, adapter, path)
    try:
        executor.verify_plan(p, p["plan_sha256"])
    except module.PlanConflict as exc:
        assert "new_manifest_sha256" in str(exc)
    else:
        raise AssertionError("un plan signé pour un autre manifeste a été accepté")


def _enable_validation_cache(tmp_path, config, config_path):
    counter = tmp_path / "validator-count.txt"
    validator = tmp_path / "validator.py"
    validator.write_text(
        "from pathlib import Path\n"
        f"p=Path({str(counter)!r})\n"
        "p.write_text(str(int(p.read_text())+1) if p.exists() else '1')\n"
        "import json\n"
        "print(json.dumps({'validator_version':'0.4.73','result':'passed','summary':{'errors':0,'warnings':0}}))\n",
        encoding="utf-8",
    )
    config["validator"].update({
        "command": [TEST_VALIDATOR_PYTHON, str(validator), "validate"],
        "fingerprint_path": str(validator),
        "cache_dir": ".state/validation-cache/remote-update",
    })
    config_path.write_text(json.dumps(config), encoding="utf-8")
    return counter


def test_validation_cache_reuses_exact_corpus_and_validator(tmp_path):
    text = argument("Même")
    config, config_path = make_fixture(
        tmp_path,
        old_pages=[("fr", "A1", "Titre", text)],
        new_pages=[("fr", "A1", "Titre", text)],
    )
    counter = _enable_validation_cache(tmp_path, config, config_path)
    remote_pages = {("fr", "Titre"): (10, text)}

    first = module.RemoteUpdatePlanner(config, FakeAdapter(remote_pages), config_path)
    first_plan = first.build_plan()
    # The producer label and planner's version are not validator inputs.
    config["kit_version"] = "new-kit"
    config["validator"]["required_version"] = "new-provenance"
    config_path.write_text(json.dumps(config), encoding="utf-8")
    second = module.RemoteUpdatePlanner(config, FakeAdapter(remote_pages), config_path)
    second_plan = second.build_plan()

    assert first.validation_cache_status == "miss"
    assert second.validation_cache_status == "hit"
    assert first.validation_cache_key == second.validation_cache_key
    assert counter.read_text() == "1"
    assert first_plan["validator_report_sha256"] == second_plan["validator_report_sha256"]


def test_validation_cache_key_changes_with_corpus_content(tmp_path):
    text = argument("Même")
    config, config_path = make_fixture(
        tmp_path,
        old_pages=[("fr", "A1", "Titre", text)],
        new_pages=[("fr", "A1", "Titre", text)],
    )
    counter = _enable_validation_cache(tmp_path, config, config_path)
    remote_pages = {("fr", "Titre"): (10, text)}
    first = module.RemoteUpdatePlanner(config, FakeAdapter(remote_pages), config_path)
    first.build_plan()
    changed = tmp_path / "corpus/demo/data/cache-key-change.txt"
    changed.parent.mkdir()
    changed.write_text("changed\n", encoding="utf-8")
    second = module.RemoteUpdatePlanner(config, FakeAdapter(remote_pages), config_path)
    second.build_plan()

    assert second.validation_cache_status == "miss"
    assert first.validation_cache_key != second.validation_cache_key
    assert counter.read_text() == "2"


@pytest.mark.parametrize("damage", ["tampered", "json", "symlink", "directory"])
def test_invalid_validation_cache_is_recomputed_without_accepting_bad_report(tmp_path, damage):
    text = argument("Même")
    config, config_path = make_fixture(
        tmp_path, old_pages=[("fr", "A1", "Titre", text)], new_pages=[("fr", "A1", "Titre", text)],
    )
    counter = _enable_validation_cache(tmp_path, config, config_path)
    remote_pages = {("fr", "Titre"): (10, text)}
    first = module.RemoteUpdatePlanner(config, FakeAdapter(remote_pages), config_path)
    first_plan = first.build_plan()
    cache_path = first.validation_cache_path
    assert cache_path is not None
    if damage == "tampered":
        cached = json.loads(cache_path.read_text(encoding="utf-8"))
        cached["report"]["summary"]["warnings"] = 99
        cache_path.write_text(json.dumps(cached), encoding="utf-8")
    elif damage == "json":
        cache_path.write_text("invalid json", encoding="utf-8")
    else:
        cache_path.unlink()
        if damage == "symlink":
            target = tmp_path / "do-not-touch"
            target.write_text("unchanged", encoding="utf-8")
            cache_path.symlink_to(target)
        else:
            cache_path.mkdir()

    second = module.RemoteUpdatePlanner(config, FakeAdapter(remote_pages), config_path)
    result = second.build_plan()
    assert second.validation_cache_status == "invalid_recomputed"
    assert result["validator_report_sha256"] == first_plan["validator_report_sha256"]
    assert counter.read_text() == "2"
    if damage == "symlink":
        assert cache_path.is_symlink() and target.read_text() == "unchanged"
    elif damage == "directory":
        assert cache_path.is_dir()
    else:
        third = module.RemoteUpdatePlanner(config, FakeAdapter(remote_pages), config_path)
        third.build_plan()
        assert third.validation_cache_status == "hit"
        assert counter.read_text() == "2"


def test_planner_and_publisher_share_same_validation_and_keep_separate_warning_policy(tmp_path):
    text = argument("Même")
    config, config_path = make_fixture(
        tmp_path, old_pages=[("fr", "A1", "Titre", text)], new_pages=[("fr", "A1", "Titre", text)],
    )
    counter = _enable_validation_cache(tmp_path, config, config_path)
    validator = tmp_path / "validator.py"
    validator.write_text(validator.read_text().replace("'warnings':0", "'warnings':1"), encoding="utf-8")
    planner = module.RemoteUpdatePlanner(config, FakeAdapter({("fr", "Titre"): (10, text)}), config_path)
    report = planner._validate_new_corpus()
    assert counter.read_text() == "1"
    publication = {**config, "operation": {"id": "test", "kind": "full_page",
                   "languages": ["fr"], "edit_summaries": {"fr": "Test"}}}
    publisher = module._publish.GenericPublisher(publication, FakeAdapter(), config_path)
    with pytest.raises(module._publish.PublicationError, match="Trop d'avertissements"):
        publisher._validate_structural_scopes()
    assert counter.read_text() == "1"
    publication["validator"]["max_warnings"] = 1
    assert publisher._validate_structural_scopes() == report
    assert counter.read_text() == "1"
    # Runtime bytecode cannot invalidate either the plan fingerprint or cache.
    validator_dir = tmp_path / "runtime-validator"
    validator_dir.mkdir()
    (validator_dir / "validate.py").write_text("VALUE = 1\n", encoding="utf-8")
    before = module._publish.sha_tree(validator_dir)
    (validator_dir / "__pycache__").mkdir()
    (validator_dir / "__pycache__/validate.pyc").write_bytes(b"runtime")
    assert module._publish.sha_tree(validator_dir) == before == module.deterministic_tree_sha(validator_dir)


def test_validation_cache_unavailable_directory_does_not_block(tmp_path):
    text = argument("Même")
    config, config_path = make_fixture(
        tmp_path, old_pages=[("fr", "A1", "Titre", text)], new_pages=[("fr", "A1", "Titre", text)],
    )
    counter = _enable_validation_cache(tmp_path, config, config_path)
    (tmp_path / ".state/validation-cache").write_text("not a directory", encoding="utf-8")
    planner = module.RemoteUpdatePlanner(config, FakeAdapter({("fr", "Titre"): (10, text)}), config_path)
    planner.build_plan()
    assert planner.validation_cache_status == "unavailable"
    assert counter.read_text() == "1"


def test_cache_key_changes_on_documentary_expiration_not_every_day(tmp_path, monkeypatch):
    from datetime import date
    import wikidebia_validation_cache as cache

    text = argument("Même")
    config, config_path = make_fixture(
        tmp_path, old_pages=[("fr", "A1", "Titre", text)], new_pages=[("fr", "A1", "Titre", text)],
    )
    counter = _enable_validation_cache(tmp_path, config, config_path)
    path = tmp_path / "corpus/demo/data/en_content_lock.json"
    path.parent.mkdir()
    path.write_text(json.dumps({"arguments": [{"citations": [{"id": "A1-C1",
        "published_quote_evidence": {"documentary_proof": {
            "applicability": {"as_of": "2026-11-01"},
            "attestations": {"test": {"review": {"valid_until": "2026-12-10"}}},
        }}}]}]}), encoding="utf-8")
    remote = {("fr", "Titre"): (10, text)}
    keys = []
    for day, expected in [(date(2026, 12, 1), "miss"), (date(2026, 12, 10), "hit"),
                          (date(2026, 12, 11), "miss")]:
        monkeypatch.setattr(cache, "_today", lambda: day)
        planner = module.RemoteUpdatePlanner(config, FakeAdapter(remote), config_path)
        planner._validate_new_corpus()
        assert planner.validation_cache_status == expected
        keys.append(planner.validation_cache_key)
    assert keys[0] == keys[1] != keys[2]
    assert counter.read_text() == "2"


def test_deterministic_tree_hash_ignores_runtime_bytecode(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    (source / "module.py").write_text("VALUE = 1\n", encoding="utf-8")
    before = module.deterministic_tree_sha(source)
    (source / "__pycache__").mkdir()
    (source / "__pycache__/module.pyc").write_bytes(b"runtime")
    (source / ".pytest_cache").mkdir()
    (source / ".pytest_cache/state").write_text("runtime", encoding="utf-8")

    assert module.deterministic_tree_sha(source) == before


def test_signed_plan_still_blocks_config_divergence_across_versions(tmp_path):
    text = argument("Même")
    p, config, path, adapter = plan(
        tmp_path,
        old_pages=[("fr", "A1", "Titre", text)],
        new_pages=[("fr", "A1", "Titre", text)],
        remote_pages={("fr", "Titre"): (10, text)},
    )
    p["kit_version"] = "2.16.45"
    p["required_validator_version"] = "0.4.104"
    p["config_sha256"] = "e" * 64
    p.pop("plan_sha256", None)
    p["plan_sha256"] = module.sha_object(p)

    executor = module.PlanExecutor(config, adapter, path)
    try:
        executor.verify_plan(p, p["plan_sha256"])
    except module.PlanConflict as exc:
        assert "config_sha256" in str(exc)
    else:
        raise AssertionError("un plan signé pour une autre configuration a été accepté")

def test_interlanguage_only_comparison_rejects_changes_outside_main_template():
    original = "{{Argument\n|résumé=Source gelée\n|rubriques=Philosophie\n}}\n[[Catégorie:Source]]\n<!-- note -->\n"
    proposed, kind = module.add_french_interlanguage_to_remote(
        original, "argument", "English title"
    )
    assert kind == "template_added"
    assert module.only_french_interlanguage_addition(
        original, proposed, "argument", "English title"
    )
    assert module.only_french_interlanguage_overlay(
        original, proposed, "argument", "English title"
    )
    for changed in (
        proposed.replace("[[Catégorie:Source]]", "[[Catégorie:Autre]]"),
        proposed.replace("<!-- note -->", "<!-- modified -->"),
        proposed + "Ajout non autorisé",
        proposed.rstrip("\n"),
    ):
        assert not module.only_french_interlanguage_addition(
            original, changed, "argument", "English title"
        )
        assert not module.only_french_interlanguage_overlay(
            original, changed, "argument", "English title"
        )


def test_redirect_interlanguage_preserves_original_trailing_whitespace():
    original = "#REDIRECTION [[Cible historique]]\n\n<!-- conservé -->\n\n"
    result, kind = module.add_french_interlanguage_to_remote(
        original, "argument", "English title"
    )
    assert kind == "redirect_added"
    assert result == original + "[[en:English title]]\n"
    assert module.only_french_interlanguage_overlay(
        original, result, "argument", "English title"
    )
    assert not module.only_french_interlanguage_overlay(
        original, result.replace("\n\n<!-- conservé -->", "\n<!-- conservé -->"),
        "argument", "English title"
    )


def test_interlanguage_only_comparison_rejects_main_template_formatting_changes():
    old = "{{Argument\n|résumé=Texte préservé\n|rubriques=Philosophie\n}}\n"
    changed, _ = module.add_french_interlanguage_to_remote(old, "argument", "English title")
    assert module.only_french_interlanguage_addition(old, changed, "argument", "English title")
    modified = changed.replace("|rubriques=Philosophie", "|rubriques =Philosophie")
    assert not module.only_french_interlanguage_addition(
        old, modified, "argument", "English title"
    )
    assert not module.only_french_interlanguage_overlay(
        old, modified, "argument", "English title"
    )


def test_pure_french_interlanguage_addition_accepts_historical_parameter_position():
    old = "{{Argument\n|résumé=Texte préservé\n|rubriques=Philosophie\n|date-création=2020-01-01\n}}\n"
    link = module.french_interlanguage_value("English title")
    changed = old.replace("|rubriques=", "|interlangue=" + link + "\n|rubriques=", 1)
    assert module.only_french_interlanguage_addition(
        old, changed, "argument", "English title"
    )
    assert module.only_french_interlanguage_overlay(
        old, changed, "argument", "English title"
    )



def test_remote_update_plan_batches_current_pages_without_individual_reads(tmp_path):
    first = argument("Premier")
    second = argument("Deuxième")

    class BatchedOnlyAdapter(FakeAdapter):
        def read_pages(self, titles):
            self.events.append(("batched_inventory", self.language, tuple(titles)))
            return {
                title: ((True, *self.pages[(self.language, title)])
                        if (self.language, title) in self.pages else (False, None, ""))
                for title in titles
            }

        def read_page(self, title):
            self.events.append(("read_one", self.language, title))
            raise AssertionError("per-page planning call despite a complete batch")

    config, path = make_fixture(
        tmp_path, languages=("fr",), old_pages=[],
        new_pages=[
            ("fr", "A1", "Titre premier", first),
            ("fr", "A2", "Titre deuxième", second),
        ],
    )
    adapter = BatchedOnlyAdapter()
    p = module.RemoteUpdatePlanner(config, adapter, path).build_plan()
    assert p["counts"]["create"] == 2
    assert [row[0] for row in adapter.events].count("batched_inventory") == 1
    assert not any(row[0] == "read_one" for row in adapter.events)


def test_remote_update_plan_rejects_incomplete_batch(tmp_path):
    class IncompleteAdapter(FakeAdapter):
        def read_pages(self, titles):
            return {}

        def read_page(self, title):
            raise AssertionError("must not silently fall back to unverified per-page reads")

    config, path = make_fixture(
        tmp_path, languages=("fr",), old_pages=[],
        new_pages=[("fr", "A1", "Titre", argument("Nouveau"))],
    )
    adapter = IncompleteAdapter()
    with pytest.raises(module.UpdateError, match="incomplète"):
        module.RemoteUpdatePlanner(config, adapter, path).build_plan()
    assert not any(e[0] == "write" for e in adapter.events)
    assert adapter.language is None


def test_remote_update_plan_respects_existing_prefetch_hook(tmp_path):
    content = argument("Ancien")

    class PrefetchedAdapter(FakeAdapter):
        def __init__(self, pages):
            super().__init__(pages)
            self.prefetch_calls = 0

        def prefetch_pages(self, titles):
            self.prefetch_calls += 1
            self.events.append(("prefetch", self.language, tuple(titles)))

        def read_pages(self, titles):
            raise AssertionError("planner must not duplicate recording adapter prefetch")

    config, path = make_fixture(
        tmp_path, languages=("fr",),
        old_pages=[("fr", "A1", "Titre", content)],
        new_pages=[("fr", "A1", "Titre", content)],
    )
    adapter = PrefetchedAdapter({("fr", "Titre"): (10, content)})
    plan = module.RemoteUpdatePlanner(config, adapter, path).build_plan()
    assert plan["counts"]["skip"] == 1
    assert adapter.prefetch_calls == 1


def test_relation_rendering_guard_allows_only_exact_ligature_expansion():
    old = "{{Argument|résumé=L’œuvre.|objections={{Objection|page=L'œuvre|titre-affiché=Œuvre et eﬀet}}}}"
    corrected = old.replace("page=L'œuvre", "page=L'oeuvre").replace('titre-affiché=Œuvre et eﬀet', 'titre-affiché=OEuvre et effet')
    module.assert_relation_rendering_safe(old, corrected, 'fr', 'argument')
    with pytest.raises(module.UpdateError, match='Ligature'):
        module.assert_relation_rendering_safe(old, old, 'fr', 'argument')
    with pytest.raises(module.UpdateError, match='Modification silencieuse'):
        module.assert_relation_rendering_safe(old, corrected.replace('OEuvre et effet', 'Autre libellé'), 'fr', 'argument')


def test_relation_rendering_guard_rejects_typographic_apostrophe_in_target_and_label():
    old = '{{Argument|résumé=L’objectif est inchangé.|objections={{Objection|page=L’autonomie aide|titre-affiché=L’autonomie}}}}'
    corrected = old.replace("page=L’autonomie", "page=L'autonomie").replace("titre-affiché=L’autonomie", "titre-affiché=L'autonomie")
    module.assert_relation_rendering_safe(old, corrected, 'fr', 'argument')
    for field in ("page", "titre-affiché"):
        with pytest.raises(module.UpdateError, match=f'objections.{field}'):
            module.assert_relation_rendering_safe(old, corrected.replace(f"{field}=L'", f"{field}=L’"), 'fr', 'argument')


def test_relation_removal_summary_all_four_families_both_languages():
    examples = [
        ("fr", "argument", "Argument", "justifications", "Justification", "Suppression de la justification"),
        ("fr", "argument", "Argument", "objections", "Objection", "Suppression de l'objection"),
        ("fr", "debate", "Débat", "arguments-pour", "Argument pour", "Suppression de l'argument pour"),
        ("fr", "debate", "Débat", "arguments-contre", "Argument contre", "Suppression de l'argument contre"),
        ("en", "argument", "Argument", "justifications", "Justification", "Removal of the justification"),
        ("en", "argument", "Argument", "objections", "Objection", "Removal of the objection"),
        ("en", "debate", "Debate", "pro-arguments", "Pro argument", "Removal of the pro argument"),
        ("en", "debate", "Debate", "con-arguments", "Con argument", "Removal of the con argument"),
    ]
    for lang, kind, model, parameter, template, expected in examples:
        old = "{{" + model + "|" + parameter + "={{" + template + "|page=A}}}}"
        new = "{{" + model + "}}"
        reason = "redondance" if lang == "fr" else "redundancy"
        context = {"renames": {}, "reasons": {parameter: {"A": reason}}}
        assert module.relation_diff_edit_summary(old, new, lang, kind, context) == f"{expected} ({reason})"


def test_relation_removal_does_not_confuse_rename_reorder_or_empty_parameter():
    before = "{{Argument|objections={{Objection|page=A}}{{Objection|page=B}}|justifications=}}"
    after = "{{Argument|objections={{Objection|page=B}}{{Objection|page=A renommé}}}}"
    assert module._removed_relation_targets(before, after, "fr", "argument", {"A": "A renommé"}) == {}
    assert module._removed_relation_targets(before, before, "fr", "argument", {"A": "A renommé"}) == {}
    new = "{{Argument|résumé=Texte}}"
    context = {"renames": {}, "reasons": {"objections": {"A": "redondance", "B": "redondance"}}}
    assert module.relation_diff_edit_summary(before, new, "fr", "argument", context, move=True) == (
        "Renommage du titre canonique; Suppression de 2 objections (redondance); Mise à jour du résumé et des justifications"
    )


def test_relation_removal_planner_and_executor_keep_migration_reason(tmp_path):
    old = argument("Texte").replace("}}", "|objections={{Objection|page=Enfant|titre-affiché=Enfant}}}}", 1)
    new = argument("Texte")
    child = argument("Texte enfant")
    p, config, path, adapter = plan(
        tmp_path, old_pages=[("fr", "A1", "Parent", old), ("fr", "A2", "Enfant", child)],
        new_pages=[("fr", "A1", "Parent", new)],
        migrations=[{"language": "fr", "old_page_id": "A2", "kind": "remove", "reason": "hors sujet"}],
        remote_pages={("fr", "Parent"): (10, old), ("fr", "Enfant"): (10, child)},
    )
    row = p["operations"]["update"][0]
    assert row["edit_summary_policy"] == "content_diff_relations_v2"
    assert row["edit_summary"] == "/* Objections */ Suppression de l'objection (hors sujet)"
    executor = module.PlanExecutor(config, adapter, path)
    receipt = executor.execute(p, p["plan_sha256"])
    assert any(row.get("edit_summary") == "/* Objections */ Suppression de l'objection (hors sujet)" for row in receipt["results"])


def test_title_summary_uses_sealed_review_and_reaches_parent_and_move(tmp_path):
    child = argument("Texte enfant")
    old_parent = argument("Texte parent").replace("}}", "|objections={{Objection|page=Ancien titre|titre-affiché=Libellé conservé}}}}", 1)
    new_parent = old_parent.replace("page=Ancien titre", "page=Nouveau titre")
    config, path = make_fixture(
        tmp_path, old_pages=[("fr", "A1", "Parent", old_parent), ("fr", "A2", "Ancien titre", child)],
        new_pages=[("fr", "A1", "Parent", new_parent), ("fr", "A2", "Nouveau titre", child)],
    )
    review = {
        "debate_id": "demo", "status": "approved",
        "items": [{"entity_id": "A2", "source": {"canonical_title": "Ancien titre"}}],
        "final_values": [{"entity_id": "A2", "canonical_title": "Nouveau titre",
                          "decisions": {"canonical_title": "change"},
                          "rationales": {"canonical_title": "Précision du raisonnement exposé"}}],
    }
    import hashlib
    review["review_sha256"] = hashlib.sha256(json.dumps(review, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()
    review_path = tmp_path / "corpus/demo/reviews/fr/graph_title_review.json"
    review_path.parent.mkdir(parents=True)
    review_path.write_text(json.dumps(review), encoding="utf-8")
    adapter = FakeAdapter({("fr", "Parent"): (10, old_parent), ("fr", "Ancien titre"): (10, child)})
    planned = module.RemoteUpdatePlanner(config, adapter, path).build_plan()
    move = planned["operations"]["move"][0]
    update = planned["operations"]["update"][0]
    assert move["edit_summary"] == "Renommage du titre canonique (Précision du raisonnement exposé)"
    assert update["edit_summary"] == "/* Objections */ Actualisation du lien de l'objection après renommage vers [[Nouveau titre]] (Précision du raisonnement exposé)"
    assert update["edit_summary_policy"] == "content_diff_titles_v3"
    receipt = module.PlanExecutor(config, adapter, path).execute(planned, planned["plan_sha256"])
    assert any(row.get("edit_summary") == update["edit_summary"] for row in receipt["results"])


def test_title_summary_differentiates_displayed_title_spelling_and_removal():
    for language, model, template, display_key in (
        ("fr", "Argument", "Objection", "titre-affiché"),
        ("en", "Argument", "Objection", "displayed-title"),
    ):
        old = "{{" + model + "|objections={{" + template + "|page=Coeur|" + display_key + "=Cœur}}{{" + template + "|page=B}}}}"
        new = "{{" + model + "|objections={{" + template + "|page=Coeur|" + display_key + "=Coeur}}}}"
        context = {"renames": {}, "reasons": {"objections": {"B": "redondance" if language == "fr" else "redundancy"}}, "title_reasons": {}}
        summary = module.relation_diff_edit_summary(old, new, language, "argument", context)
        assert ("Modification du titre affiché" if language == "fr" else "Change of the displayed title") in summary
        assert ("Suppression de l'objection" if language == "fr" else "Removal of the objection") in summary
        assert ("dissociation des ligatures" if language == "fr" else "ligature expansion") in summary
        assert module._relation_title_events(old, old, language, "argument", {}) == []
    assert module._canonical_title_summary("fr", {"old_title": "Cœur", "new_title": "Coeur"}) == (
        "Correction orthographique du titre canonique (dissociation des ligatures)"
    )


def _independent_fr_link_fixture(tmp_path):
    old_pages = [("fr", f"A{i}", f"Titre {i}", argument(f"Texte {i}"))
                 for i in range(1, 4)]
    config, path = make_fixture(tmp_path, old_pages=old_pages, new_pages=old_pages,
                                authorize_summary_changes=False)
    corpus = tmp_path / "corpus" / "demo"
    manifest_path = corpus / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["translation_status"] = {"en": "ready"}
    for row in list(manifest["pages"]):
        source = corpus / "output" / "en" / f"{row['page_id']}.wiki"
        source.parent.mkdir(parents=True, exist_ok=True)
        source.write_text("{{Argument|summary=English}}\n", encoding="utf-8")
        manifest["pages"].append({
            "language": "en", "page_id": row["page_id"], "page_type": row["page_type"],
            "canonical_title": f"English {row['page_id']}",
            "file_path": source.relative_to(corpus).as_posix(), "sha256": module.sha_file(source),
        })
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    config["interlanguage_only"] = True
    config["verification_attempts"] = 1
    config["verification_delay_seconds"] = 0
    path.write_text(json.dumps(config), encoding="utf-8")
    adapter = FakeAdapter({("fr", row[2]): (10, row[3]) for row in old_pages})
    planned = module.RemoteUpdatePlanner(config, adapter, path).build_plan()
    assert planned["counts"]["update"] == len(old_pages)
    assert planned["counts"]["blocked"] == planned["counts"]["manual_review"] == 0
    return config, path, adapter, planned, old_pages


def test_scoped_interlanguage_plan_keeps_untouched_attested_pages(tmp_path):
    config, path, adapter, _, _ = _independent_fr_link_fixture(tmp_path)
    state_path = tmp_path / ".state/published/demo/fr/latest.json"
    initial = json.loads(state_path.read_text(encoding="utf-8"))
    before = {row["page_id"]: row for row in initial["pages"]}
    # A different human revision outside the scope must neither block the
    # selected link nor be described as having been reverified.
    adapter.pages[("fr", "Titre 1")] = (27, argument("Modification humaine"))
    config["interlanguage_page_ids"] = ["A2"]
    path.write_text(json.dumps(config), encoding="utf-8")
    adapter.events.clear()
    planned = module.RemoteUpdatePlanner(config, adapter, path).build_plan(mode="no_delete")
    assert [row["page_id"] for row in planned["operations"]["update"]] == ["A2"]
    assert [event for event in adapter.events if event[0] == "read_pages"] == [
        ("read_pages", "fr", ("Titre 2",))]
    executor = module.PlanExecutor(config, adapter, path)
    # A valid hash is insufficient to expand the signed selector.
    import copy
    expanded = copy.deepcopy(planned)
    expanded["operations"]["update"].append(dict(expanded["operations"]["update"][0], page_id="A1"))
    expanded.pop("plan_sha256")
    expanded["plan_sha256"] = module.sha_object(expanded)
    with pytest.raises(module.PlanConflict, match="périmètre exact"):
        executor.verify_plan(expanded, expanded["plan_sha256"])
    receipt = executor.execute(planned, planned["plan_sha256"])
    assert [row["page_id"] for row in receipt["results"]] == ["A2"]
    assert adapter.write_count == 1
    state = json.loads(state_path.read_text(encoding="utf-8"))
    after = {row["page_id"]: row for row in state["pages"]}
    assert after["A1"] == before["A1"] and after["A3"] == before["A3"]
    assert after["A2"]["revision_id"] != before["A2"]["revision_id"]
    assert state["carried_forward"] == {
        "source_state_sha256": initial["state_sha256"], "page_ids": ["A1", "A3"]}
    assert (tmp_path / state["receipt_path"]).is_file()
    assert [event for event in adapter.events if event[0] == "write"][0][2] == "Titre 2"
    assert executor.resume_latest_receipt(planned, planned["plan_sha256"],
                                          expected_execution_mode="full_update") == receipt
    assert adapter.write_count == 1
    for invalid in ([], ["A2", "A2"], ["not-in-manifest"]):
        config["interlanguage_page_ids"] = invalid
        with pytest.raises(module.UpdateError, match="Périmètre interlangue"):
            module.RemoteUpdatePlanner(config, adapter, path)


@pytest.mark.parametrize("failure", ["changed", "missing", "protected"])
def test_fr_interlanguage_local_conflict_preserves_other_links_and_resumes(tmp_path, failure):
    config, path, adapter, plan, old = _independent_fr_link_fixture(tmp_path)
    original_write = adapter.write_page

    def protected(**kwargs):
        if kwargs["title"] == "Titre 1":
            raise module._publish.PageRevisionConflict("protectedpage")
        return original_write(**kwargs)

    if failure == "changed":
        adapter.pages[("fr", "Titre 1")] = (11, argument("Ajout humain après le plan"))
    elif failure == "missing":
        del adapter.pages[("fr", "Titre 1")]
    else:
        adapter.write_page = protected
    before = adapter.pages.get(("fr", "Titre 1"))
    executor = module.PlanExecutor(config, adapter, path)
    with pytest.raises(module.PartialUpdateError, match="1 argument"):
        executor.execute(plan, plan["plan_sha256"])
    saved = json.loads(executor._progress_path().read_text(encoding="utf-8"))
    assert saved["status"] == "failed"
    assert saved["completed_count"] == 2 and saved["total_count"] == 3
    assert saved["deferred_actions"] == [{"language": "fr", "page_id": "A1", "operation": "update"}]
    assert [row["page_id"] for row in saved["completed"]] == ["A2", "A3"]
    assert adapter.pages.get(("fr", "Titre 1")) == before
    assert adapter.write_count == 2
    latest = tmp_path / ".state/published/demo/fr/latest.json"
    inventory_before = latest.read_bytes()
    assert not (tmp_path / ".state/receipts/demo/latest.json").exists()
    assert not list((tmp_path / ".state/receipts/demo").glob("*.json"))
    for title in ("Titre 2", "Titre 3"):
        assert "|interlangue=" in adapter.pages[("fr", title)][1]
    # Simulate external resolution restoring the exact originally authorized
    # state, not an automatic overwrite of a human edit.
    adapter.pages[("fr", "Titre 1")] = (10, old[0][3])
    adapter.write_page = original_write
    executor = module.PlanExecutor(config, adapter, path)
    assert latest.read_bytes() == inventory_before
    receipt = executor.execute(plan, plan["plan_sha256"])
    assert receipt["counts"] == {"updated": 3}
    assert [row["page_id"] for row in receipt["results"]] == ["A1", "A2", "A3"]
    assert adapter.write_count == 3
    assert len(json.loads(latest.read_text(encoding="utf-8"))["pages"]) == 3
    final = json.loads(executor._progress_path().read_text(encoding="utf-8"))
    assert final["status"] == "completed" and "deferred_actions" not in final


@pytest.mark.parametrize("damage", ["duplicate", "foreign", "wrong_hash"])
def test_sparse_fr_checkpoint_rejects_results_outside_the_signed_plan(tmp_path, damage):
    config, path, adapter, plan, old = _independent_fr_link_fixture(tmp_path)
    adapter.pages[("fr", "Titre 1")] = (11, argument("Modification concurrente"))
    executor = module.PlanExecutor(config, adapter, path)
    with pytest.raises(module.PartialUpdateError):
        executor.execute(plan, plan["plan_sha256"])
    checkpoint = executor._progress_path()
    saved = json.loads(checkpoint.read_text(encoding="utf-8"))
    if damage == "duplicate":
        saved["completed"].append(dict(saved["completed"][0]))
    elif damage == "foreign":
        saved["completed"][0]["page_id"] = "FOREIGN"
    else:
        saved["completed"][0]["content_sha256"] = "0" * 64
    saved.pop("checkpoint_sha256")
    saved["checkpoint_sha256"] = module.sha_object(saved)
    checkpoint.write_text(json.dumps(saved), encoding="utf-8")
    adapter.pages[("fr", "Titre 1")] = (10, old[0][3])
    with pytest.raises(module.PlanConflict, match="checkpoint interlangue"):
        executor.execute(plan, plan["plan_sha256"])
    assert adapter.write_count == 2


@pytest.mark.parametrize("failure", ["transport", "verification"])
def test_fr_interlanguage_uncertain_failure_does_not_continue(tmp_path, failure):
    config, path, adapter, plan, _ = _independent_fr_link_fixture(tmp_path)
    original_read = adapter.read_revision
    if failure == "transport":
        adapter.fail_after_writes = 0
        expected = RuntimeError
    else:
        adapter.read_revision = lambda title, rev: None if title == "Titre 1" else original_read(title, rev)
        expected = module.PlanConflict
    with pytest.raises(expected) as exc:
        module.PlanExecutor(config, adapter, path).execute(plan, plan["plan_sha256"])
    assert not isinstance(exc.value, module.PartialUpdateError)
    assert all("|interlangue=" not in adapter.pages[("fr", f"Titre {i}")][1] for i in (2, 3))


def test_local_page_cache_uses_existing_private_validation_directory(tmp_path, monkeypatch):
    from wikidebia_validation_cache import ValidationCache

    corpus = tmp_path / "corpus"
    corpus.mkdir()
    validator = tmp_path / "validator.py"
    validator.write_text("VALUE = 1\n", encoding="utf-8")
    monkeypatch.setenv("WIKIDEBIA_LOCAL_PAGE_CHECK_CACHE", "/untrusted/inherited")
    config = {"fingerprint_path": str(validator)}
    cache = ValidationCache(tmp_path, corpus, config, ["validate"])
    assert cache.read() is None
    expected = tmp_path / ".state/validation-cache/remote-update/local-page-checks.json"
    assert cache.subprocess_environment()["WIKIDEBIA_LOCAL_PAGE_CHECK_CACHE"] == str(expected)
    disabled = ValidationCache(tmp_path, corpus, {**config, "cache_dir": None}, ["validate"])
    assert disabled.read() is None
    assert "WIKIDEBIA_LOCAL_PAGE_CHECK_CACHE" not in disabled.subprocess_environment()


def test_move_with_redirect_can_resume_after_interrupted_content_update(tmp_path):
    old, new = argument("Ancien"), argument("Nouveau")
    p, config, path, adapter = plan(
        tmp_path, old_pages=[("fr", "A1", "Ancien titre", old)],
        new_pages=[("fr", "A1", "Nouveau titre", new)],
        remote_pages={("fr", "Ancien titre"): (10, old)},
    )
    assert p["counts"]["move"] == 1
    assert p["operations"]["move"][0]["leave_redirect"]
    executor = module.PlanExecutor(config, adapter, path)
    adapter.fail_after_writes = 0
    with pytest.raises(RuntimeError, match="interruption"):
        executor.execute(p, p["plan_sha256"])
    redirect = adapter.pages[("fr", "Ancien titre")]
    assert redirect[1] == module.redirect_text("fr", "Nouveau titre")
    assert adapter.pages[("fr", "Nouveau titre")][1] == old
    adapter.fail_after_writes = None
    receipt = executor.execute(p, p["plan_sha256"])
    assert receipt["results"][0]["resumed_after_move"] is True
    assert adapter.pages[("fr", "Nouveau titre")][1] == new
    assert adapter.pages[("fr", "Ancien titre")] == redirect
    assert len([event for event in adapter.events if event[0] == "move"]) == 1
    assert adapter.write_count == 1


@pytest.mark.parametrize("redirect", [
    "#REDIRECT [[Nouveau_titre]]\n",
    "#REDIRECTION [[Nouveau titre]]\n",
])
def test_move_already_done_with_direct_redirect_is_skipped_in_fresh_plan(tmp_path, redirect):
    old = argument("Historique")
    p, *_ = plan(
        tmp_path, old_pages=[("fr", "A1", "Ancien titre", old)],
        new_pages=[("fr", "A1", "Nouveau titre", old)],
        remote_pages={("fr", "Ancien titre"): (20, redirect),
                      ("fr", "Nouveau titre"): (10, old)},
    )
    assert p["counts"]["move"] == 0
    assert p["counts"]["blocked"] == 0
    assert p["operations"]["skip"][0]["title"] == "Nouveau titre"


@pytest.mark.parametrize("redirect,target_text", [
    ("#REDIRECT [[Autre titre]]\n", argument("Historique")),
    ("#REDIRECT [[Nouveau titre#Section]]\n", argument("Historique")),
    ("#REDIRECT [[Nouveau titre]]\n", argument("Modification humaine")),
])
def test_move_resume_never_treats_an_unrelated_redirect_or_target_as_completion(tmp_path, redirect, target_text):
    old = argument("Historique")
    p, config, path, adapter = plan(
        tmp_path, old_pages=[("fr", "A1", "Ancien titre", old)],
        new_pages=[("fr", "A1", "Nouveau titre", old)],
        remote_pages={("fr", "Ancien titre"): (10, old)},
    )
    adapter.pages[("fr", "Ancien titre")] = (20, redirect)
    adapter.pages[("fr", "Nouveau titre")] = (21, target_text)
    with pytest.raises(module.PlanConflict):
        module.PlanExecutor(config, adapter, path).execute(p, p["plan_sha256"])
    assert not any(event[0] in {"move", "write"} for event in adapter.events)
    assert adapter.pages[("fr", "Ancien titre")] == (20, redirect)
    assert adapter.pages[("fr", "Nouveau titre")] == (21, target_text)


def test_sectioned_reference_comment_preserves_reviewed_motive():
    old = "{{Argument|références-sitographiques={{Référence sitographique|lien=https://example.org/old|site=Exemple}}}}"
    new = old.replace("/old", "/new")
    summary = module.sectioned_content_diff_edit_summary(
        old, new, "fr", "argument", {"références-sitographiques": "Ancienne URL morte"},
    )
    assert summary == "/* Références */ Modification : lien (Ancienne URL morte)"
    assert module.content_diff_edit_summary(old, new, "fr", "argument") == "Mise à jour des références"


def test_sectioned_comments_identify_all_changed_fields():
    old = "{{Argument|résumé=Ancien|rubriques=Politique|mots-clés=travail}}"
    new = "{{Argument|résumé=Nouveau|rubriques=Politique, Société|mots-clés=travail, emploi}}"
    summary = module.sectioned_content_diff_edit_summary(old, new, "fr", "argument")
    assert "Résumé : Modification du contenu" in summary
    assert "Rubriques : Ajout : Société" in summary
    assert "Mots-clés : Ajout : emploi" in summary
    assert "/*" not in summary


def test_sectioned_english_comments_are_localized():
    old = "{{Argument|summary=Old}}"
    new = "{{Argument|summary=New}}"
    assert module.sectioned_content_diff_edit_summary(old, new, "en", "argument") == "/* Summary */ Changed content"


def test_selected_standard_plan_excludes_old_pages_and_verifies_shared_parent(tmp_path, monkeypatch):
    import wikidebia_translation_scope as scope
    from test_selected_remote_compare import OBLIGATION, SHARED, existing

    new = "{{Argument\n|summary=Independent argument.\n|sections=Society\n}}\n"
    old = "{{Argument\n|argument-warnings=Argument generated by AI\n|summary=Historical content.\n}}\n"
    config, path = make_fixture(tmp_path, languages=("en",),
        old_pages=[("en", "E", "Excluded old argument", old),
                   ("en", "C", "Shared parent", SHARED, "argument", 41)],
        new_pages=[("en", "A", "New title", new)])
    corpus = tmp_path / "corpus/demo"
    population = {"scope_receipt_sha256": "1"*64, "target_graph_sha256": "2"*64,
                  "selected_render_sha256": "3"*64, "work_id": "WORK-TEST",
                  "publication_ids": {"fr": {"A", "C"}, "en": {"A"}},
                  "reused_ids": {"C"}, "omitted_ids": {"E"},
                  "reused_page_obligations": {"C": OBLIGATION}}
    monkeypatch.setattr(scope, "publication_population", lambda *_: population)
    monkeypatch.setattr(module.RemoteUpdatePlanner, "_registry", lambda self: {"graph": {"nodes": [
        {"id": "C", "pages": {"en": {"wiki": existing("Shared parent")}}}]}})
    normalization = corpus / "reviews/fr/translation_normalization_receipt.json"
    normalization.parent.mkdir(parents=True)
    normalization.write_text(json.dumps({"pages": []}), encoding="utf-8")
    adapter = FakeAdapter({("en", "Excluded old argument"): (10, old),
                           ("en", "Shared parent"): (41, SHARED)})
    planner = module.RemoteUpdatePlanner(config, adapter, path)
    result = planner.build_plan(mode="all")
    assert result["counts"]["create"] == 1
    assert result["counts"]["delete"] == result["counts"]["redirect"] == result["counts"]["move"] == 0
    assert result["counts"]["manual_review"] == 0
    assert result["state_source"]["translation_scope"] == scope.publication_binding(population)
    evidence = result["state_source"]["selected_reuse_observations"]
    assert evidence[0]["action"] == "reuse_unchanged"
    assert evidence[0]["extra_relations_preserved"]
    batches = [event for event in adapter.events if event[0] == "read_pages"]
    assert batches == [("read_pages", "en", ("New title", "Shared parent"))]
    assert adapter.write_count == 0
    adapter.pages[("en", "Shared parent")] = (42, SHARED)
    changed = planner.build_plan()
    assert changed["counts"]["manual_review"] == 1
    assert changed["state_source"]["selected_reuse_observations"][0]["reason"] == "reused_revision_changed"
    with pytest.raises(module.UpdateError, match="aucune suppression"):
        planner.build_plan(mode="only_delete")


def test_selected_generic_executor_cannot_write_even_a_valid_signed_plan(tmp_path):
    config, path = make_fixture(tmp_path, languages=("fr",),
        old_pages=[("fr", "A", "Titre", argument("Ancien"))],
        new_pages=[("fr", "A", "Titre", argument("Nouveau"))])
    adapter = FakeAdapter({("fr", "Titre"): (10, argument("Ancien"))})
    result = module.RemoteUpdatePlanner(config, adapter, path).build_plan()
    corpus = tmp_path / "corpus/demo"
    # A presence-only guard is intentional even if the scope has been damaged.
    marker = corpus / "data/en_scope_application.json"
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text("{}", encoding="utf-8")
    executor = module.PlanExecutor(config, adapter, path)
    adapter.events.clear()
    with pytest.raises(module.PlanConflict, match="Publication sélective interdite"):
        executor.execute(result, result["plan_sha256"])
    assert adapter.events == [] and adapter.write_count == 0
