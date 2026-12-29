"""Paired detached publication through the real writer and validator, offline."""
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import quote

import pytest

import wikidebia_direct_translation_publication as publication
import wikidebia_quote_index_contract as q
from wikidebia_quote_index_stage import select_refresh
from wikidebia_corpus_build import write_json
from wikidebia_publish import GenericPublisher, PublicationError
from wikidebia_direct_page_evidence import DirectPageError as RelevanceError, _digest, _read
from wikidebia_translation_request import _declared_target, _page_type
from wikidebia_detached_support import resume_insertion
from test_direct_translation_packet import prepare
from test_wikidebia_quote_index_contract import snapshot


class Adapter:
    def __init__(self,client):
        self.client=client
        self.language=None
        self.writes=[]
        self.revisions={}
        self.next_revision=100
        self.fail_after=None
        self.rights={"edit","createpage"}

    def open_language(self,language,user):
        assert language in {"fr","en"} and user=="ChatGPT" and self.language is None
        self.language=language

    def close_language(self):
        self.language=None

    def assert_identity(self,user):
        assert user=="ChatGPT"

    def user_rights(self):
        return self.rights

    def available_change_tags(self):
        return {"chatgpt","translated-fr"}

    def read_page(self,title):
        row=self.client.data[self.language].get(title)
        return (True,row["revision_id"],row["text"]) if row else (False,None,"")

    def read_pages(self,titles):
        return {title:self.read_page(title) for title in titles}

    def read_revision(self,title,revision):
        return self.revisions.get((self.language,title,revision))

    def write_page(self,**kwargs):
        if self.fail_after is not None and len(self.writes)==self.fail_after:
            raise PublicationError("Synthetic interruption before next write")
        title=kwargs["title"]
        exists,prior,_=self.read_page(title)
        assert kwargs["create_only"] is (self.language=="en")
        assert exists is (self.language=="fr")
        assert kwargs["base_revision_id"]==prior
        assert kwargs["tags"]==(["chatgpt","translated-fr"] if self.language=="en" else ["chatgpt"])
        self.next_revision+=1
        revision=self.next_revision
        self.client.add(self.language,title,kwargs["text"],revision)
        self.writes.append({"language":self.language,"revision":revision,**kwargs})
        self.revisions[(self.language,title,revision)]={
            "revision_identity_complete":True,"revision_id":revision,"page_id":revision+1000,
            "title":title,"parent_id":prior or 0,"timestamp":datetime.now(timezone.utc).isoformat(),
            "user":kwargs["expected_user"],"summary":kwargs["summary"],"tags":kwargs["tags"],
            "text":kwargs["text"]}
        return revision


def scenario(root,**options):
    saved,workspace,preview,packet,client=prepare(root,return_client=True,**options)

    def html(language,title):
        assert title in client.data[language]
        if language=="en":
            return SimpleNamespace(links=[])
        target=_declared_target(_page_type(client.data["fr"][title]["text"],"fr")[1])
        return SimpleNamespace(links=["https://en.wikidebates.org/wiki/"+quote(target.replace(" ","_"))]
                               if target else [])

    client.html=html
    adapter=Adapter(client)
    write_json(root/"config/wikidebia.local.json",{
        "verification_attempts":1,"verification_delay_seconds":0,"write_delay_seconds":0})
    inventory=root/".state/published/other-debate/en/latest.json"
    write_json(inventory,{"untouched":"historical inventory"})
    directory=workspace/"publications"/preview["preview_sha256"]

    def run(confirm=None,**kwargs):
        return publication.run_publication(root,saved["request_sha256"],preview["preview_sha256"],
            confirm_preflight_sha256=confirm,adapter=adapter,client=client,**kwargs)

    return SimpleNamespace(root=root,saved=saved,workspace=workspace,preview=preview,packet=packet,
        client=client,adapter=adapter,inventory=inventory,directory=directory,run=run)


@pytest.mark.parametrize("insertion",[False,True])
def test_exact_paired_publication_and_idempotent_resume(tmp_path,insertion):
    s=scenario(tmp_path,insertion=insertion)
    before=deepcopy(s.client.data)
    inventory=s.inventory.read_bytes()
    pre=s.run()
    assert pre["counts"]=={"en":{"create":1,"update":0,"skip":0,"block":0,"total":1},
                          "fr":{"create":0,"update":1,"skip":0,"block":0,"total":1}}
    assert not pre["remote_write_authorized"] and s.adapter.writes==[] and s.client.data==before
    assert s.run()==pre
    with pytest.raises(PublicationError,match="Confirm the exact"):
        s.run("0"*64)
    assert not (s.directory/"authorization.json").exists()
    receipt=s.run(pre["preflight_sha256"])
    assert receipt["public_verified"] and not receipt["complete_corpus"]
    assert receipt["english_creations"]==receipt["french_link_additions"]==1
    en,fr=s.adapter.writes
    page,=s.preview["pages"]
    assert en["language"]=="en" and en["create_only"] and en["text"]==page["english_text"]
    assert en["summary"]==f'Translation of the French page: [[:fr:{page["title_fr"]}|{page["title_fr"]}]]'
    assert fr["language"]=="fr" and not fr["create_only"] and fr["text"]==page["french_after_text"]
    assert fr["base_revision_id"]==page["french_revision_id"]
    assert s.inventory.read_bytes()==inventory and not (tmp_path/"corpus").exists()
    for lang in ("fr","en"):
        for title,old in before[lang].items():
            if title!=page["title_"+lang]:
                assert s.client.data[lang][title]==old
    assert s.run(pre["preflight_sha256"])==receipt and len(s.adapter.writes)==2
    assert _read(s.directory/"final-receipt.json")==receipt
    if insertion:
        fresh=resume_insertion(s.saved,client=s.client)
        assert fresh["pages"][1]["next_action"]=="equivalence_review_required"
        assert not fresh["publication_authorized"] and len(s.adapter.writes)==2


@pytest.mark.parametrize("change",["fr_revision","en_collision","rights"])
def test_changed_preflight_blocks_all_writes(tmp_path,change):
    s=scenario(tmp_path)
    pre=s.run()
    page,=s.preview["pages"]
    if change=="fr_revision":
        s.client.data["fr"][page["title_fr"]]["revision_id"]+=1
    elif change=="en_collision":
        s.client.add("en",page["title_en"],page["english_text"],199)
    else:
        s.adapter.rights={"edit"}
    with pytest.raises((PublicationError,RelevanceError)):
        s.run(pre["preflight_sha256"])
    assert s.adapter.writes==[] and not (s.directory/"authorization.json").exists()


@pytest.mark.parametrize("phase",["en","fr"])
def test_public_html_failure_resumes_without_duplicate_write(tmp_path,phase):
    s=scenario(tmp_path)
    pre=s.run()
    html=s.client.html

    def unavailable(language,title):
        if language==phase:
            raise PublicationError("Synthetic public HTML failure")
        return html(language,title)

    s.client.html=unavailable
    with pytest.raises(PublicationError,match="HTML failure"):
        s.run(pre["preflight_sha256"])
    assert len(s.adapter.writes)==(1 if phase=="en" else 2)
    assert (s.directory/"authorization.json").exists()
    assert not (s.directory/"final-receipt.json").exists()
    s.client.html=html
    receipt=s.run(pre["preflight_sha256"])
    assert receipt["public_verified"] and len(s.adapter.writes)==2


@pytest.mark.parametrize("mutation",["revision","actor","parent","tags","timestamp","deleted"])
def test_english_creation_replay_refuses_unattested_identity(tmp_path,mutation):
    s=scenario(tmp_path)
    pre=s.run()
    s.adapter.fail_after=1
    with pytest.raises(PublicationError,match="Synthetic interruption"):
        s.run(pre["preflight_sha256"])
    write,=s.adapter.writes
    evidence=s.adapter.revisions[("en",write["title"],write["revision"])]
    if mutation=="revision":
        s.client.data["en"][write["title"]]["revision_id"]+=1
    elif mutation=="actor":
        evidence["user"]="Other editor"
    elif mutation=="parent":
        evidence["parent_id"]=91
    elif mutation=="tags":
        evidence["tags"]=["chatgpt"]
    elif mutation=="timestamp":
        evidence["timestamp"]="2020-01-01T00:00:00+00:00"
    else:
        del s.client.data["en"][write["title"]]
    s.adapter.fail_after=None
    with pytest.raises(PublicationError):
        s.run(pre["preflight_sha256"])
    assert len(s.adapter.writes)==1 and not (s.directory/"final-receipt.json").exists()


def test_generic_profile_cannot_execute_and_rehashed_plan_cannot_expand_scope(tmp_path):
    s=scenario(tmp_path)
    pre=s.run()
    path=s.directory/"publication-config.json"
    with pytest.raises(PublicationError):
        GenericPublisher(_read(path),s.adapter,path)
    planpath=s.directory/"publication-plan.json"
    plan=_read(planpath)
    plan["actions"][0]["operation"]="update"
    plan["plan_sha256"]=_digest({k:v for k,v in plan.items() if k!="plan_sha256"})
    write_json(planpath,plan)
    with pytest.raises(PublicationError):
        s.run(pre["preflight_sha256"])
    assert s.adapter.writes==[] and not (s.directory/"authorization.json").exists()


def test_implementation_only_change_preserves_exact_approval(tmp_path,monkeypatch):
    s=scenario(tmp_path)
    pre=s.run()
    real=publication.DirectTranslationPublisher._package_fingerprints

    def changed(self):
        return {**real(self),"validator_fingerprint":"1"*64,
                "wikidebia_direct_translation_publication.py":"2"*64}

    monkeypatch.setattr(publication.DirectTranslationPublisher,"_package_fingerprints",changed)
    assert s.run(pre["preflight_sha256"])["public_verified"]
    assert len(s.adapter.writes)==2


def test_partial_english_quote_resume_needs_fresh_index_and_exempts_only_own_exact_page(tmp_path):
    s=scenario(tmp_path,two=True,quotes="ai")
    pre=s.run()
    s.adapter.fail_after=1
    with pytest.raises(PublicationError,match="Synthetic interruption"):
        s.run(pre["preflight_sha256"])
    assert len(s.adapter.writes)==1 and s.adapter.writes[0]["language"]=="en"
    s.adapter.fail_after=None
    with pytest.raises(PublicationError,match="Fresh post-authorization quote index"):
        s.run(pre["preflight_sha256"])
    assert len(s.adapter.writes)==1
    first=s.adapter.writes[0]
    evidence=s.adapter.revisions[("en",first["title"],first["revision"])]
    sealed=_read(Path(s.packet["packet_path"])/"review.json")
    args=sealed["final_values"]["arguments"]
    done=next(a for a in args if a["canonical_title"]==first["title"])
    pending=next(a for a in args if a is not done)
    own=(evidence["page_id"],first["title"],first["revision"],done["citations"][0]["quote"])
    def refresh(rows):
        value=snapshot(rows)
        now=datetime.now(timezone.utc).isoformat()
        value.update(started_utc=now,finished_utc=now)
        file=tmp_path/"resume-index.json"
        write_json(file,value)
        select_refresh(s.workspace,file,q.digest(value))
    refresh([own,(own[0]+1,"Unrelated duplicate",500,pending["citations"][0]["quote"])])
    with pytest.raises(PublicationError,match="blocking duplicate"):
        s.run(pre["preflight_sha256"])
    assert len(s.adapter.writes)==1
    refresh([own])
    receipt=s.run(pre["preflight_sha256"])
    assert receipt["public_verified"] and receipt["english_creations"]==2
    assert [w["language"] for w in s.adapter.writes]==["en","en","fr","fr"]
    assert s.run(pre["preflight_sha256"])==receipt and len(s.adapter.writes)==4
