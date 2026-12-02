"""Paired create-only EN and link-only FR publication of detached arguments.

Use GenericPublisher's plan, create-only/base-revision write primitives and
progress machinery. Never publish a corpus or install a corpus inventory.
One owner confirmation binds the entire paired plan. On replay, every
completed write must still be attributable to that exact authorized action.
"""
from __future__ import annotations

from dataclasses import asdict
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
import sys

from wikidebia_corpus_build import assert_no_symlinks, exclusive_lock
from wikidebia_detached_publication import DetachedEditPublisher, run_prepared
from wikidebia_direct_translation_packet import build_packet, verify_packet
from wikidebia_direct_translation_review import (
    _hex, _lock_id, _targets_absent, _verify_finalized,
)
from wikidebia_direct_translation_source import verify_workspace
from wikidebia_final_publication import _authorization, _common_remote
from wikidebia_occurrence_insertion import _read_pages
from wikidebia_occurrence_publication import _check_config, _control, _load, _once, _seal
from wikidebia_public_visibility import _html_links_to_english, _public_url
from wikidebia_publish import GenericPublisher, PublicationError, mediawiki_summary_matches, sha_text
from wikidebia_release_info import publication_plan_is_compatible
from wikidebia_translation_continuation import _client
from wikidebia_translation_relevance import _digest
from wikidebia_translation_request import _english_observations, verify_request
from wikidebia_update import build_adapter

PROFILE = "direct_detached_bilingual_translation_1"
OPERATION = "workflow_direct_detached_bilingual_translation"
BASELINE = "wikidebia-detached-translation-publication-baseline-1.0"
PREFLIGHT = "wikidebia-detached-translation-publication-preflight-1.0"
EN_RECEIPT = "wikidebia-detached-translation-english-publication-1.0"
RECEIPT = "wikidebia-detached-translation-publication-1.0"
IMPLEMENTATION = (
    "wikidebia_direct_translation_publication.py",
    "wikidebia_direct_translation_packet.py",
    "wikidebia_direct_translation_review.py",
    "wikidebia_direct_translation_source.py",
    "wikidebia_detached_publication.py",
    "wikidebia_quote_resume.py",
)


def _require(condition, message):
    if not condition:
        raise PublicationError(message)


def _sha(value):
    return sha256(value.encode("utf-8") if isinstance(value, str) else value).hexdigest()


def _time(value):
    result = datetime.fromisoformat(value)
    _require(result.tzinfo is not None, "Revision evidence requires a timezone")
    return result


def _identity(preview):
    return "detached-translation-" + preview["preview_sha256"]


def _baseline(preview, packet_sha):
    return _seal({"schema":BASELINE, "request_sha256":preview["request_sha256"],
                  "preview_sha256":preview["preview_sha256"],"packet_sha256":packet_sha,
                  "scope":"selected_arguments_en_create_fr_link", "complete_corpus":False,
                  "publication_authorized":False}, "baseline_sha256")


def _config(root, directory, preview, packet_sha):
    config = _common_remote(root,_identity(preview),directory/"pages",directory,["en","fr"])
    config.update(publication_profile=PROFILE,manifest_file="preview.json",
                  detached_packet_sha256=packet_sha,logs_dir=str(directory/"logs"),
                  change_tags=["chatgpt"],translation_change_tag="translated-fr",
                  operation={"id":OPERATION,"kind":"full_page","languages":["en","fr"],
                             "page_types":["argument"],"source_path_field":"file_path",
                             "create_missing":True,"update_existing":True,
                             "edit_summaries":{"en":"Translation of the French page",
                                               "fr":"Ajout du lien interlangue vers la page anglaise"}},
                  validator={"fingerprint_path":str(root/"validator"),
                             "scopes":["detached_translation_render"]})
    return config


def _file_name(language,pid):
    _require(language in {"fr","en"} and pid.startswith("DA-")
             and len(pid)==27 and all(c in "0123456789abcdef" for c in pid[3:]),
             "Invalid detached argument file identity")
    return language+"-"+pid+".wiki"


def _materialize(root,directory,preview):
    pages = _control(root,(".state","direct-translation",preview["request_sha256"],
                           "publications",preview["preview_sha256"],"pages"),create=True)
    _require(pages.parent == directory,"Unexpected detached publication directory")
    _once(pages/"preview.json",preview)
    for row in preview["pages"]:
        for language,key in (("en","english_text"),("fr","french_after_text")):
            path = pages/_file_name(language,row["id"])
            raw = row[key].encode("utf-8")
            _require(not path.is_symlink(),"Unsafe detached publication source")
            if path.exists():
                _require(path.is_file() and path.read_bytes()==raw,"Detached source bytes changed")
            else:
                path.write_bytes(raw)
                path.chmod(0o600)


class DirectTranslationPublisher(GenericPublisher):
    """One indivisible paired plan; no generic-profile bypass or page filter."""

    implementation_fingerprints = IMPLEMENTATION

    def __init__(self,root,directory,workspace,packet_result,preview,saved,review,lock_sha,
                 config,adapter,*,client,refresh_quote_index=None):
        self.transaction = directory
        self.workspace = workspace
        self.packet_result = packet_result
        self.packet_dir = Path(packet_result["packet_path"])
        self.preview = preview
        self.saved_request = saved
        self.review = review
        self.lock_sha = lock_sha
        self.rows = {row["id"]:row for row in preview["pages"]}
        self.public_reader = client
        self.refresh_quote_index = refresh_quote_index
        self.initial_authorization = False
        super().__init__(config,adapter,directory/"publication-config.json")
        _require(self.project_root==root and self.root==directory/"pages",
                 "Detached publisher outside its canonical transaction")

    def _transaction_id(self):
        return _identity(self.preview)

    def _load_manifest(self):
        return {"debate_id":self._transaction_id(),"translation_status":{"en":"ready"},
                "pages":[{"language":language,"page_id":pid,"page_type":"argument",
                          "page_origin":"new" if language=="en" else "preexisting",
                          "canonical_title":row["title_"+language],
                          "file_path":_file_name(language,pid),
                          "sha256":row["english_raw_sha256" if language=="en" else "french_after_raw_sha256"]}
                         for language in ("en","fr") for pid,row in self.rows.items()]}

    def _validate_configuration(self):
        expected = _config(self.project_root,self.transaction,self.preview,self.packet_result["packet_sha256"])
        _check_config(self.config,expected)
        _require(_load(self.transaction,"publication-config.json")==self.config,
                 "Detached publication configuration changed")

    def _publication_text(self,row,text):
        original = self.rows[row["page_id"]]
        expected = original["english_text" if row["language"]=="en" else "french_after_text"]
        _require(self._source_path(row).read_bytes()==expected.encode("utf-8"),
                 "Exact detached publication source changed")
        return expected

    def _summary_for_page(self,language,page_id,page_type):
        _require(page_id in self.rows and page_type=="argument" and language in {"en","fr"},
                 "Invalid detached summary population")
        if language=="en":
            return super()._summary_for_page(language,page_id,page_type)
        title=self.rows[page_id]["title_en"]
        return f"Ajout du lien interlangue vers la page anglaise : [[:en:{title}|{title}]]"

    def _validate_local(self):
        assert_no_symlinks(self.transaction)
        expected = {k:v for k,v in self.packet_result.items() if k not in
                    {"packet_path","fresh_public_verification","remote_writes"}}
        result=verify_packet(self.project_root,self.packet_dir,expected)
        _require(_load(self.packet_dir,"preview.json","preview_sha256")==self.preview
                 and _load(self.root,"preview.json","preview_sha256")==self.preview,
                 "Detached publication preview differs from independently checked packet")
        _require({p.name for p in self.root.iterdir()}==
                 {"preview.json"}|{_file_name(lang,pid) for lang in ("fr","en") for pid in self.rows},
                 "Unexpected detached publication files")
        for manifest_row in self._selected_pages():
            self._publication_text(manifest_row,"")
        # No new finalization or scope can be adopted while replaying a plan.
        workspace,saved,_,review,lock_sha = _verify_finalized(
            self.project_root,self.preview["request_sha256"],self.preview["finalization_id"])
        _require(workspace==self.workspace and saved==self.saved_request and review==self.review
                 and lock_sha==self.lock_sha,"Detached publication source or review changed")
        return result

    def _package_fingerprints(self):
        result=super()._package_fingerprints()
        result.update(detached_packet_sha256=self.packet_result["packet_sha256"],
                      detached_preview_sha256=self.preview["preview_sha256"],
                      detached_request_sha256=self.preview["request_sha256"])
        for name in IMPLEMENTATION:
            result[name]=_sha(Path(__file__).with_name(name).read_bytes())
        return result

    def _exact_actions(self,plan):
        actions=[]
        for manifest_row in self._selected_pages():
            row=self.rows[manifest_row["page_id"]]
            baseline=(False,None,"") if manifest_row["language"]=="en" else (
                True,row["french_revision_id"],row["french_before_text"])
            actions.append(asdict(self._plan_row(manifest_row,remote_snapshot=baseline)))
        n=len(self.rows)
        _require(plan.get("actions")==actions and not plan.get("blockers")
                 and all(a["operation"]==("create" if a["language"]=="en" else "update") for a in actions)
                 and plan.get("counts")=={"en":{"create":n,"update":0,"skip":0,"block":0,"total":n},
                                         "fr":{"create":0,"update":n,"skip":0,"block":0,"total":n}}
                 and plan.get("operation_id")==OPERATION and plan.get("operation_kind")=="full_page"
                 and plan.get("publication_profile")==PROFILE and plan.get("debate_id")==self._transaction_id()
                 and plan.get("edit_summaries")==self.operation["edit_summaries"]
                 and plan.get("change_tags")==["chatgpt"] and plan.get("translation_change_tag")==self.translation_tag
                 and plan.get("validator_report_sha256")==_digest(self._validate_local())
                 and publication_plan_is_compatible(plan),
                 "Plan differs from exact paired create/link operations")

    _verify_package_fingerprints = DetachedEditPublisher._verify_package_fingerprints

    def _prepared(self):
        baseline=_load(self.transaction,"baseline.json","baseline_sha256")
        plan=_load(self.transaction,"publication-plan.json","plan_sha256")
        preflight=_load(self.transaction,"preflight.json","preflight_sha256")
        _require(baseline==_baseline(self.preview,self.packet_result["packet_sha256"])
                 and preflight==_preflight(self,baseline,plan),"Detached paired preflight changed")
        self._verify_package_fingerprints(plan)
        return baseline,preflight,plan

    _assert_paired_translation_authorization = DetachedEditPublisher._assert_paired_translation_authorization

    def _authorization(self):
        return _load(self.transaction,"authorization.json","authorization_sha256")

    def _proof_path(self,action):
        return self.transaction/"revisions"/action["language"]/(action["page_id"]+".json")

    def _proof(self,action,revision,text):
        return _seal({"language":action["language"],"page_id":action["page_id"],"title":action["title"],
                      "revision_id":revision,"raw_sha256":_sha(text),
                      "authorization_sha256":self._authorization()["authorization_sha256"]},"proof_sha256")

    def _verify_remote_row(self,action,user,*,require_original=False):
        language=action["language"]
        row=self.rows[action["page_id"]]
        exists,revision,text=self.adapter.read_page(action["title"])
        proof_path=self._proof_path(action)
        proof_present=proof_path.exists() or proof_path.is_symlink()
        if language=="en" and not exists:
            _require(revision is None and not proof_present
                     and not (self.transaction/"english-receipt.json").exists(),
                     "Attested English creation disappeared or is ambiguous")
            return None,"",False
        _require(exists is True and type(revision) is int and revision>0 and isinstance(text,str),
                 "Unverified authenticated page identity")
        if language=="fr" and revision==row["french_revision_id"] and text==row["french_before_text"]:
            _require(not proof_present and not (self.transaction/"final-receipt.json").exists(),
                     "Attested French link was reverted")
            return revision,text,False
        expected=row["english_text" if language=="en" else "french_after_text"]
        parent=0 if language=="en" else row["french_revision_id"]
        _require(not require_original and revision>parent and text==expected,
                 "Reviewed remote revision changed: "+action["title"])
        authorization=self._authorization()
        evidence=self.adapter.read_revision(action["title"],revision)
        _require(isinstance(evidence,dict) and evidence.get("revision_identity_complete") is True
                 and evidence.get("revision_id")==revision and evidence.get("title")==action["title"]
                 and type(evidence.get("page_id")) is int and evidence["page_id"]>0
                 and evidence.get("parent_id")==parent and evidence.get("user")==user
                 and evidence.get("text")==text
                 and mediawiki_summary_matches(self._summary_for_action(action),str(evidence.get("summary") or ""))
                 and set(self._tags_for_action(action)).issubset(evidence.get("tags") or []),
                 "Equivalent content is not the attested authorized revision: "+action["title"])
        _require(_time(authorization["authorized_at"]).replace(microsecond=0)
                 <=_time(evidence["timestamp"])<=datetime.now(timezone.utc),
                 "Revision is outside its publication authorization")
        if proof_present:
            _require(_load(self.transaction,str(proof_path.relative_to(self.transaction)),"proof_sha256")
                     ==self._proof(action,revision,text),"Previously attested revision changed")
        return revision,text,True

    def _public_row(self,action,revision,text):
        language,title=action["language"],action["title"]
        if language=="en":
            observed=_english_observations(self.public_reader,[title])[title]
            if revision is None:
                _require(observed["status"]=="absent","Public English title is not absent: "+title)
                return
        else:
            observed=_read_pages(self.public_reader,language,[title])[title]
        _require(observed["status"]=="present" and observed["revision_id"]==revision
                 and observed["text"]==text,"Public revision differs from authenticated revision: "+title)

    def _dependencies(self):
        # The request may include already translated arguments or an insertion
        # parent. Those pages are read-only and never enter the write plan.
        others=[r for r in self.saved_request["pages"] if r["title_fr"] not in
                {p["title_fr"] for p in self.rows.values()}]
        french=_read_pages(self.public_reader,"fr",[r["title_fr"] for r in others])
        english=_english_observations(self.public_reader,[r["candidate_english_title"] for r in others])
        for row in others:
            _require(french[row["title_fr"]]==row["french"]
                     and english[row["candidate_english_title"]]==row["english"],
                     "Read-only request dependency changed: "+row["title_fr"])

    def _observe(self,plan,*,original_only):
        self._dependencies()
        observations={}
        for language in self.languages:
            _,user=self._site(language)
            self.adapter.open_language(language,user)
            try:
                self.adapter.assert_identity(user)
                rights=set(self.adapter.user_rights())
                _require("edit" in rights and (language!="en" or "createpage" in rights),
                         "Missing detached "+language+" publication rights")
                self._change_tag_gate(language)
                for action in (a for a in plan["actions"] if a["language"]==language):
                    revision,text,complete=self._verify_remote_row(action,user,require_original=original_only)
                    self._public_row(action,revision,text)
                    observations[(language,action["page_id"])]=(revision,text,complete)
            finally:
                self.adapter.close_language()
        for pid in self.rows:
            _require(not observations[("fr",pid)][2] or observations[("en",pid)][2],
                     "French link exists without its attested English creation")
        return observations

    def _quote_inputs(self):
        audit=self.review.get("quote_duplicate_audit")
        if audit is None:
            return None
        from wikidebia_quote_index_stage import stored_index
        return audit,self.review["final_values"]["arguments"],stored_index(self.workspace,audit["index_sha256"]),self.lock_sha

    def _fresh_quote_check(self):
        from wikidebia_quote_index_stage import verify_current
        inputs=self._quote_inputs()
        return verify_current(self.workspace,*inputs) if inputs is not None else None

    def _verify_authorized_quotes(self,authorization):
        import wikidebia_quote_index_contract as q
        from wikidebia_quote_index_stage import stored_index
        inputs=self._quote_inputs()
        approved=authorization.get("quote_duplicate_preflight")
        if inputs is None:
            _require(approved is None,"Unexpected authorized quotation audit")
            return None
        original,args,index,lock_sha=inputs
        q.verify_final_audit(original,args,index,lock_sha)
        _require(isinstance(approved,dict),"Missing authorized quotation audit")
        selected=stored_index(self.workspace,approved["index_sha256"])
        checked,authorized=_time(approved["checked_at"]),_time(authorization["authorized_at"])
        _require(_time(original["checked_at"])<=checked<=authorized
                 and (authorized-checked).total_seconds()<=300
                 and _time(selected["finished_utc"])>=_time(index["finished_utc"]),
                 "Authorized quotation audit timestamp or index changed")
        result=q.verify_final_audit(approved,args,selected,lock_sha)
        _require(result["scope_sha256"]==original["scope_sha256"],"Authorized quotation scope changed")
        return result

    def _resume_quote_check(self,authorization,plan,observations):
        import wikidebia_quote_index_contract as q
        from wikidebia_quote_index_stage import require_refresh_complete,_selected_refresh,stored_index
        from wikidebia_quote_resume import observe
        from wikidebia_published_quote_review import write_private
        previous=self._verify_authorized_quotes(authorization)
        if previous is None or all(observations[("en",pid)][2] for pid in self.rows):
            return
        if self.refresh_quote_index is not None:
            from wikidebia_quote_index_collect import collect
            collect(self.workspace,self.refresh_quote_index,previous_sha=previous["index_sha256"],
                    force=True,project_root=self.project_root)
        require_refresh_complete(self.workspace)
        selected=_selected_refresh(self.workspace)
        _require(selected is not None and selected!=previous["index_sha256"],
                 "Fresh post-authorization quote index required; use --refresh-quote-index RESOLVER_ROOT")
        index=stored_index(self.workspace,selected)
        _require(_time(index["started_utc"])>=_time(authorization["authorized_at"]),
                 "Quote index predates authorization; refresh the public index")
        q.validate(index,selected,"en")
        _,args,_,lock_sha=self._quote_inputs()
        # Read-only EN projection of the already verified paired plan. This
        # has no independent authority; the original paired digest is kept.
        english={**plan,"actions":[a for a in plan["actions"] if a["language"]=="en"]}
        english["plan_sha256"]=_digest({k:v for k,v in english.items() if k!="plan_sha256"})
        proofs=observe(args,index,english,self,authorization)
        quoted={a["id"] for a in args if a["citations"]}
        completed={pid for pid in quoted if observations[("en",pid)][2]}
        _require({p["page_id"] for p in proofs}==completed,
                 "Refreshed quote index does not attest all completed quoted targets")
        result=q.final_audit(args,index,selected,lock_sha,resume_pages=proofs)
        _require(result["scope_sha256"]==previous["scope_sha256"]
                 and result["status"]=="clear_exact_literal_scope",
                 "Refreshed public quote index contains a blocking duplicate")
        write_private(self.workspace,{"schema":"wikidebia-detached-resume-quote-check-1",
                    "authorization_sha256":authorization["authorization_sha256"],
                    "paired_plan_sha256":plan["plan_sha256"],"audit":result,
                    "publication_authorized":False},"resume-audit")

    def _attest_english(self,plan,*,authenticated):
        actions=[a for a in plan["actions"] if a["language"]=="en"]
        observed=_read_pages(self.public_reader,"en",[a["title"] for a in actions])
        rows=[]
        for action in actions:
            row=self.rows[action["page_id"]]
            public=observed[action["title"]]
            _require(public["text"]==row["english_text"],"English target changed: "+action["title"])
            if authenticated:
                _,user=self._site("en")
                revision,text,complete=self._verify_remote_row(action,user)
                _require(complete and public["revision_id"]==revision and public["text"]==text,
                         "English creation is not publicly attested")
            self.public_reader.html("en",action["title"])
            rows.append({"id":action["page_id"],"title_en":action["title"],
                         "english_revision_id":public["revision_id"],"english_raw_sha256":public["raw_sha256"]})
        result=_seal({"schema":EN_RECEIPT,"plan_sha256":plan["plan_sha256"],
                      "packet_sha256":self.packet_result["packet_sha256"],"pages":rows,
                      "public_verified":True},"receipt_sha256")
        if authenticated:
            _once(self.transaction/"english-receipt.json",result)
        else:
            _require(_load(self.transaction,"english-receipt.json","receipt_sha256")==result,
                     "Previously attested English revision changed")
        return result

    def _execute_action(self,action,user,summary):
        language=action["language"]
        rights=set(self.adapter.user_rights())
        _require("edit" in rights and (language!="en" or "createpage" in rights),"Missing publication rights")
        revision,text,complete=self._verify_remote_row(action,user)
        self._public_row(action,revision,text)
        row=self.rows[action["page_id"]]
        if language=="en":
            french=_read_pages(self.public_reader,"fr",[row["title_fr"]])[row["title_fr"]]
            _require((french["revision_id"]==row["french_revision_id"] and french["text"]==row["french_before_text"])
                     or (complete and french["revision_id"]>row["french_revision_id"]
                         and french["text"]==row["french_after_text"]),
                     "French source changed before English creation")
        else:
            english_receipt=_load(self.transaction,"english-receipt.json","receipt_sha256")
            expected=next(p for p in english_receipt["pages"] if p["id"]==row["id"])
            public=_read_pages(self.public_reader,"en",[row["title_en"]])[row["title_en"]]
            _require(public["revision_id"]==expected["english_revision_id"]
                     and public["raw_sha256"]==expected["english_raw_sha256"]
                     and public["text"]==row["english_text"],"English target changed before French link")
            self.public_reader.html("en",row["title_en"])
        result=super()._execute_action(action,user,summary)
        _require(result in ({"created","skipped"} if language=="en" else {"updated","skipped"}),
                 "Unexpected paired publication action")
        revision,text,complete=self._verify_remote_row(action,user)
        _require(complete,"Detached revision not attested after write")
        _once(self._proof_path(action),self._proof(action,revision,text))
        return result

    def _save_published_state(self,language,actions,plan):
        if language=="en":
            self._attest_english(plan,authenticated=True)
            return
        english=self._attest_english(plan,authenticated=False)
        targets={r["id"]:r for r in english["pages"]}
        observed=_read_pages(self.public_reader,"fr",[a["title"] for a in actions])
        _,user=self._site("fr")
        pages=[]
        for action in actions:
            row=self.rows[action["page_id"]]
            revision,text,complete=self._verify_remote_row(action,user)
            public=observed[action["title"]]
            _require(complete and public["revision_id"]==revision and public["text"]==text,
                     "French link revision is not publicly attested")
            _require(_html_links_to_english(self.public_reader.html("fr",row["title_fr"]),
                     _public_url("fr",row["title_fr"]),row["title_en"]),
                     "French rendered HTML does not expose the reviewed English link")
            pages.append({**targets[row["id"]],"title_fr":row["title_fr"],
                          "french_revision_id":revision,"french_raw_sha256":_sha(text)})
        _,preflight,_=self._prepared()
        receipt=_seal({"schema":RECEIPT,"status":"published","scope":"selected_arguments_en_create_fr_link",
                       "complete_corpus":False,"public_verified":True,
                       "request_sha256":self.preview["request_sha256"],"preview_sha256":self.preview["preview_sha256"],
                       "packet_sha256":self.packet_result["packet_sha256"],"plan_sha256":plan["plan_sha256"],
                       "preflight_sha256":preflight["preflight_sha256"],"english_receipt_sha256":english["receipt_sha256"],
                       "pages":pages,"english_creations":len(pages),"french_link_additions":len(pages)},"receipt_sha256")
        _once(self.transaction/"final-receipt.json",receipt)

    def publish(self,*,plan,confirmation,**kwargs):
        _require(not kwargs,"Paired detached publication cannot be filtered")
        self._verify_plan(plan,confirmation)
        authorization=self._authorization()
        observations=self._observe(plan,original_only=self.initial_authorization)
        if any(not observations[("en",pid)][2] for pid in self.rows):
            import wikidebia_translation_review as canonical
            canonical._check_current_portable_reviews(self.project_root,self.workspace,
                                                       self.review["final_values"]["arguments"])
        if self.initial_authorization:
            self._verify_authorized_quotes(authorization)
        else:
            self._resume_quote_check(authorization,plan,observations)
        return super().publish(plan=plan,confirmation=confirmation)


def _preflight(publisher,baseline,plan):
    preview=publisher.preview
    return _seal({"schema":PREFLIGHT,"status":"ready","scope":baseline["scope"],
                  "baseline_sha256":baseline["baseline_sha256"],"packet_sha256":baseline["packet_sha256"],
                  "preview_sha256":preview["preview_sha256"],"plan_sha256":plan["plan_sha256"],
                  "pages":[{"id":r["id"],"title_fr":r["title_fr"],"title_en":r["title_en"],
                            "french_revision_id":r["french_revision_id"],"english_operation":"create",
                            "french_operation":"add_link"} for r in preview["pages"]],
                  "counts":plan["counts"],"complete_corpus":False,"owner_approval_required":True,
                  "remote_write_authorized":False,"remote_write_performed":False},"preflight_sha256")


def _observe_prewrite(publisher,saved,plan):
    verify_request(saved,client=publisher.public_reader)
    _targets_absent(saved,publisher.review["final_values"]["arguments"],publisher.public_reader)
    publisher._observe(plan,original_only=True)
    import wikidebia_translation_review as canonical
    canonical._check_current_portable_reviews(publisher.project_root,publisher.workspace,
                                              publisher.review["final_values"]["arguments"])
    publisher._fresh_quote_check()


def run_publication(project_root,request_sha,preview_sha,*,confirm_preflight_sha256=None,
                    adapter=None,client=None,refresh_quote_index=None):
    root=project_root.expanduser().resolve()
    _require(_hex(request_sha) and _hex(preview_sha),"Invalid detached publication identity")
    _require(refresh_quote_index is None or confirm_preflight_sha256 is not None,
             "Quote refresh on resume requires the exact preflight confirmation")
    with exclusive_lock(root,"direct-translation-publication",OPERATION):
        # Independently reverify the actual canonical packet even on resume.
        packet_result=build_packet(root,request_sha,preview_sha)
        with exclusive_lock(root,_lock_id(request_sha),OPERATION):
            workspace,_,_=verify_workspace(root,request_sha)
            preview=_load(workspace,"renders/"+preview_sha+".json","preview_sha256")
            workspace,saved,_,review,lock_sha=_verify_finalized(root,request_sha,preview["finalization_id"])
            directory=_control(root,(".state","direct-translation",request_sha,
                                      "publications",preview_sha),create=True)
            assert_no_symlinks(directory)
            if confirm_preflight_sha256 is not None:
                _require((directory/"preflight.json").is_file(),"Prepare the exact detached preflight before confirmation")
            if refresh_quote_index is not None:
                _require((directory/"authorization.json").is_file(),"Quote resume refresh requires an existing authorization")
            _materialize(root,directory,preview)
            config=_config(root,directory,preview,packet_result["packet_sha256"])
            path=directory/"publication-config.json"
            if path.exists():
                stored=_load(directory,path.name)
                _check_config(stored,config)
                config=stored
            else:
                _once(path,config)
            publisher=DirectTranslationPublisher(root,directory,workspace,packet_result,preview,saved,review,
                        lock_sha,config,adapter if adapter is not None else build_adapter(config,root),
                        client=_client(client),refresh_quote_index=refresh_quote_index)

            def authorize(directory,baseline,preflight):
                quote_check=publisher._fresh_quote_check()
                result=_authorization(directory,baseline,preflight,quote_check=quote_check)
                publisher.initial_authorization=True
                return result

            return run_prepared(publisher,saved,confirm_preflight_sha256,
                                baseline=lambda p:_baseline(p,packet_result["packet_sha256"]),
                                preflight=_preflight,observe=_observe_prewrite,authorize=authorize)


def add_arguments(parser):
    parser.add_argument("request_sha256")
    parser.add_argument("preview_sha256")
    parser.add_argument("--confirm-preflight-sha256")
    parser.add_argument("--refresh-quote-index",type=Path,metavar="RESOLVER_ROOT")


def run(root,args):
    try:
        result=run_publication(root,args.request_sha256,args.preview_sha256,
                   confirm_preflight_sha256=args.confirm_preflight_sha256,refresh_quote_index=args.refresh_quote_index)
        print(json.dumps(result,ensure_ascii=False,indent=2,allow_nan=False))
        return 0
    except (OSError,ValueError,RuntimeError,KeyError,TypeError,AttributeError,StopIteration) as exc:
        print("Publication autonome bloquée : "+str(exc),file=sys.stderr)
        return 2
