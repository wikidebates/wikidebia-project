"""Public visibility is not a write-API acknowledgement or signed plan execution."""
from __future__ import annotations

import io
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from urllib.error import HTTPError, URLError

import pytest

import wikidebia_final_publication as final
import wikidebia_public_visibility as visibility


EN_DEBATE = "{{Debate\n|topic=Should we agree?\n|introduction=An actual debate.\n}}\n"
EN_ARGUMENT = "{{Argument\n|summary=The substantive argument.\n}}\n"
FR_DEBATE = (
    "{{Débat\n|sujet=Faut-il être d'accord ?\n"
    "|interlangue={{Lien interlangue|langue=en|page=Should we agree?}}\n}}\n"
)
FR_ARGUMENT = (
    "{{Argument\n|résumé=Texte français.\n"
    "|interlangue={{Lien interlangue|langue=en|page=An actual argument}}\n}}\n"
)


def _plans():
    en = {
        "plan_sha256": "e" * 64,
        "actions": [
            {"operation": "create", "language": "en", "page_type": "debate",
             "page_id": "demo", "title": "Should we agree?",
             "desired_sha256": visibility._sha_text(EN_DEBATE)},
            {"operation": "skip", "language": "en", "page_type": "argument",
             "page_id": "A0001", "title": "An actual argument",
             "desired_sha256": visibility._sha_text(EN_ARGUMENT),
             "remote_sha256": visibility._sha_text(EN_ARGUMENT)},
        ],
    }
    fr = {
        "plan_sha256": "f" * 64,
        "operations": {
            "update": [
                {"language": "fr", "page_type": "debate", "page_id": "demo",
                 "title": "Faut-il être d'accord ?"},
            ],
            "skip": [
                {"language": "fr", "page_type": "argument", "page_id": "A0001",
                 "title": "Un argument réel"},
            ],
        },
    }
    return en, fr


class AnonymousFake:
    """Separate public observation, deliberately independent from writer results."""

    def __init__(self, *, missing_en=(), missing_fr=(), hide_html=(),
                 wrong_link=(), api_unavailable=False, missing_rendered_link=()):
        self.pages_by_language = {
            "en": {"Should we agree?": EN_DEBATE, "An actual argument": EN_ARGUMENT},
            "fr": {"Faut-il être d'accord ?": FR_DEBATE, "Un argument réel": FR_ARGUMENT},
        }
        self.missing_en = set(missing_en)
        self.missing_fr = set(missing_fr)
        self.hide_html = set(hide_html)
        self.wrong_link = set(wrong_link)
        self.api_unavailable = api_unavailable
        self.missing_rendered_link = set(missing_rendered_link)
        self.calls = []

    def pages(self, language, titles):
        self.calls.append(("public_api", language, tuple(titles)))
        if self.api_unavailable:
            raise visibility.PublicUnavailable("HTTP 503 API publique")
        result = {}
        for title in titles:
            if title in (self.missing_en if language == "en" else self.missing_fr):
                result[title] = {"exists": False}
                continue
            text = self.pages_by_language[language][title]
            if (language, title) in self.wrong_link:
                text = text.replace("page=Should we agree?", "page=Wrong English page")
            result[title] = {
                "exists": True, "pageid": 100,
                "revision_id": 5, "canonical_title": title,
                "text": text, "redirect": False,
            }
        return result

    def html(self, language, title):
        self.calls.append(("public_html", language, title))
        if (language, title) in self.hide_html:
            raise visibility.PublicMissing("HTTP 404")
        href = (
            '<a href="https://en.wikidebates.org/wiki/Should_we_agree%3F">EN</a>'
            if title == "Faut-il être d'accord ?"
            else '<a href="https://en.wikidebates.org/wiki/An_actual_argument">EN</a>'
        )
        if (language, title) in self.missing_rendered_link:
            href = ""
        body = (
            f'<html><h1 id="firstHeading"><span>{title}</span></h1>'
            f'<div id="mw-content-text"><div class="mw-parser-output">{href}</div></div></html>'
        )
        document = visibility._PublicDocument()
        document.feed(body)
        assert document.heading == title
        return document


def _run(client):
    en, fr = _plans()
    return visibility.verify_public_visibility(
        "demo", "EDIT-20261121-001", en, fr, client=client,
        manifest_sha256="m" * 64,
    )


def test_public_debate_and_all_pages_and_links_are_independently_verified():
    client = AnonymousFake()
    result = _run(client)
    assert result["status"] == visibility.VERIFIED
    assert result["public_debate_verified"] is True
    assert result["public_debate_url"] == "https://en.wikidebates.org/wiki/Should_we_agree%3F"
    assert result["english_pages_checked"] == result["english_pages_verified"] == 2
    assert result["french_links_checked"] == result["french_links_verified"] == 2
    assert result["issues"] == []
    assert result["report_sha256"] == visibility._sha_object({
        k: v for k, v in result.items() if k != "report_sha256"
    })
    assert sum(call[0] == "public_html" for call in client.calls) == 4


def test_write_succeeds_but_english_page_absent_in_public_api_is_partial():
    # The author of the page can see a successful API write while anonymous
    # public readers still cannot find the page. Never upgrade this to done.
    writer_result = {"action": "edit", "result": "Success", "newrevid": 4242}
    assert writer_result["result"] == "Success"
    report = _run(AnonymousFake(missing_en={"Should we agree?"}))
    assert report["status"] == visibility.PARTIAL
    assert report["public_debate_verified"] is False
    assert report["english_pages_verified"] == 1
    assert report["french_links_verified"] == 1
    assert any(x["kind"] == "english_page" and "introuvable" in x["reason"]
               for x in report["issues"])


@pytest.mark.parametrize("title", ["Should we agree?", "An actual argument"])
def test_english_404_html_after_api_success_is_publication_partial(title):
    result = _run(AnonymousFake(hide_html={("en", title)}))
    assert result["status"] == visibility.PARTIAL
    assert result["english_pages_verified"] == 1


def test_english_pages_but_wrong_french_interlanguage_target_is_partial():
    result = _run(AnonymousFake(wrong_link={("fr", "Faut-il être d'accord ?")}))
    assert result["status"] == visibility.PARTIAL
    assert result["english_pages_verified"] == 2
    assert result["french_links_verified"] == 1
    assert result["issues"][0]["kind"] == "french_link"


def test_link_existing_only_in_wikitext_but_not_html_must_fail():
    result = _run(AnonymousFake(missing_rendered_link={("fr", "Un argument réel")}))
    assert result["status"] == visibility.PARTIAL
    assert "HTML public" in result["issues"][0]["reason"]


def test_public_api_unavailable_is_unconfirmed_not_falsely_partial():
    result = _run(AnonymousFake(api_unavailable=True))
    assert result["status"] == visibility.UNCONFIRMED
    assert result["english_pages_verified"] == 0
    assert result["french_links_verified"] == 0
    assert len(result["issues"]) == 4


def test_incomplete_batch_is_unconfirmed_not_unchecked_success():
    class Incomplete(AnonymousFake):
        def pages(self, language, titles):
            return {}

    result = _run(Incomplete())
    assert result["status"] == visibility.UNCONFIRMED


def test_changed_english_content_is_partial_even_when_page_exists():
    client = AnonymousFake()
    client.pages_by_language["en"]["Should we agree?"] = "{{Debate|topic=Unrelated debate}}"
    result = _run(client)
    assert result["status"] == visibility.PARTIAL
    assert any("Contenu public différent" in x["reason"] for x in result["issues"])


@pytest.mark.parametrize("url", [
    "https://wikidebates.org/wiki/Should_we_agree",
    "http://en.wikidebates.org/wiki/Should_we_agree",
    "https://attacker.example/wiki/Should_we_agree",
    "https://en.wikidebates.org:443/wiki/Should_we_agree",
])
def test_anonymous_reader_rejects_non_exact_public_hosts_and_schemes(url):
    with pytest.raises(visibility.PublicUnavailable):
        visibility._verify_host(url, "en")


def test_url_encoding_handles_spaces_and_apostrophes():
    url = visibility._public_url("en", "Is Europe's future secure?")
    assert url.startswith("https://en.wikidebates.org/wiki/Is_Europe's_future_secure%3F")


def test_nested_first_heading_is_not_contaminated_by_page_content():
    doc = visibility._PublicDocument()
    doc.feed('<h1 id="firstHeading"><span>English</span> Debate</h1>'
             '<div class="mw-parser-output">Irrelevant text</div>')
    assert doc.heading == "English Debate"
    assert doc.content_seen is True


def test_missing_debate_or_duplicate_page_plan_blocks_instead_of_claiming_success():
    en, fr = _plans()
    en["actions"][0]["page_type"] = "argument"
    with pytest.raises(visibility.PublicVisibilityError):
        visibility.verify_public_visibility("demo", "EDIT-TEST", en, fr, client=AnonymousFake())


def test_signed_diagnostic_is_written_when_page_cannot_be_seen(tmp_path: Path):
    en, fr = _plans()
    report = visibility.check_or_record(
        tmp_path, "demo", "EDIT-TEST", en, fr,
        client=AnonymousFake(missing_en={"Should we agree?"}),
    )
    assert report["status"] == visibility.PARTIAL
    saved = json.loads((tmp_path / "public-visibility-report.json").read_text())
    assert saved["public_debate_url"] == report["public_debate_url"]
    assert saved["report_sha256"] == report["report_sha256"]
    assert not (tmp_path / "publication-receipt.json").exists()


def test_public_visibility_resumes_only_missing_observations_even_after_days(tmp_path: Path):
    en, fr = _plans()
    checkpoint = tmp_path / visibility.CHECKPOINT_FILENAME
    first = visibility.check_or_record(tmp_path, "demo", "EDIT-TEST", en, fr,
                                      client=AnonymousFake(hide_html={("en", "An actual argument")}))
    assert first["english_pages_verified"] == first["french_links_verified"] == 1
    saved = json.loads(checkpoint.read_text())
    saved.pop("checkpoint_sha256")
    assert saved["observations"]["en"]["demo"]["revision_id"] == 5
    old = (datetime.now(timezone.utc) - timedelta(days=30)).isoformat()
    saved["observations"]["fr"]["demo"]["checked_at"] = old
    saved["checkpoint_sha256"] = visibility._sha_object(saved)
    checkpoint.write_text(json.dumps(saved))

    client = AnonymousFake()
    result = visibility.check_or_record(tmp_path, "demo", "EDIT-TEST", en, fr, client=client)
    assert result["status"] == visibility.VERIFIED
    assert client.calls == [
        ("public_api", "en", ("An actual argument",)), ("public_html", "en", "An actual argument"),
    ]
    assert result["observations_from"] == old
    assert result["observations_reused"] == {"en": 1, "fr": 2}
    assert visibility.checkpoint_progress(tmp_path, {"debate_id": "demo", "work_id": "EDIT-TEST"}) == {"en": 2, "fr": 2}


@pytest.mark.parametrize("field,value", [
    ("checked_at", "2999-01-01T00:00:00+00:00"),
    ("revision_id", 0),
    ("content_sha256", "invalid"),
])
def test_invalid_observations_are_rechecked_without_resetting_other_pages(tmp_path, field, value):
    en, fr = _plans()
    checkpoint = tmp_path / visibility.CHECKPOINT_FILENAME
    visibility.verify_public_visibility("demo", "EDIT-TEST", en, fr, client=AnonymousFake(),
                                        checkpoint_path=checkpoint)
    saved = json.loads(checkpoint.read_text())
    saved.pop("checkpoint_sha256")
    saved["observations"]["en"]["demo"][field] = value
    saved["checkpoint_sha256"] = visibility._sha_object(saved)
    checkpoint.write_text(json.dumps(saved))
    client = AnonymousFake()
    report = visibility.verify_public_visibility("demo", "EDIT-TEST", en, fr, client=client,
                                                 checkpoint_path=checkpoint)
    assert report["status"] == visibility.VERIFIED
    assert report["observations_reused"] == {"en": 1, "fr": 2}
    assert client.calls == [
        ("public_api", "en", ("Should we agree?",)), ("public_html", "en", "Should we agree?"),
    ]


def test_completed_initial_report_is_reused_without_network_or_rewriting(tmp_path):
    en, fr = _plans()
    first = visibility.check_or_record(tmp_path, "demo", "EDIT-TEST", en, fr, client=AnonymousFake())
    report_path = tmp_path / "public-visibility-report.json"
    original_bytes = report_path.read_bytes()
    client = AnonymousFake(api_unavailable=True)
    second = visibility.check_or_record(tmp_path, "demo", "EDIT-TEST", en, fr, client=client)
    assert second == first and not client.calls
    assert report_path.read_bytes() == original_bytes


def test_completed_explicit_recheck_starts_a_new_observation_round(tmp_path):
    en, fr = _plans()
    original = visibility.check_or_record(tmp_path, "demo", "EDIT-TEST", en, fr, client=AnonymousFake())
    name = "public-visibility-recheck.json"
    first = visibility.check_or_record(tmp_path, "demo", "EDIT-TEST", en, fr,
                                       client=AnonymousFake(), report_filename=name)
    assert first["status"] == visibility.VERIFIED
    client = AnonymousFake(missing_en={"Should we agree?"})
    second = visibility.check_or_record(tmp_path, "demo", "EDIT-TEST", en, fr,
                                        client=client, report_filename=name)
    assert second["status"] == visibility.PARTIAL
    assert second["observations_reused"] == {"en": 0, "fr": 0}
    assert json.loads((tmp_path / "public-visibility-report.json").read_text()) == original


@pytest.mark.parametrize("changed", ["plan", "manifest", "checksum"])
def test_public_checkpoint_is_ignored_when_its_binding_changes(tmp_path: Path, changed):
    en, fr = _plans()
    checkpoint = tmp_path / visibility.CHECKPOINT_FILENAME
    visibility.verify_public_visibility("demo", "EDIT-TEST", en, fr, manifest_sha256="a" * 64,
                                        client=AnonymousFake(), checkpoint_path=checkpoint)
    if changed == "plan":
        en["plan_sha256"] = "b" * 64
    if changed == "checksum":
        saved = json.loads(checkpoint.read_text())
        saved["observations"]["en"]["demo"]["revision_id"] = 6
        checkpoint.write_text(json.dumps(saved))
    client = AnonymousFake()
    report = visibility.verify_public_visibility("demo", "EDIT-TEST", en, fr,
        manifest_sha256=("b" if changed == "manifest" else "a") * 64,
        client=client, checkpoint_path=checkpoint)
    assert report["status"] == visibility.VERIFIED
    assert len([call for call in client.calls if call[0] == "public_html"]) == 4


def test_public_audit_verifies_a_declared_english_page_without_a_create_action(tmp_path: Path):
    en, fr = _plans()
    en["actions"].pop()
    release = tmp_path / "release"
    registry = release / "data/registre_debat.json"
    registry.parent.mkdir(parents=True)
    registry.write_text(json.dumps({"graph": {"nodes": [{
        "id": "A0001", "status": "active", "fr": {"canonical_title": "Un argument réel"},
        "en": {"canonical_title": "An actual argument", "title_status": "locked"},
        "pages": {"en": {"wiki": {"decision": "reuse_existing", "check_status": "equivalent_existing"}}},
    }]}}), encoding="utf-8")
    report = visibility.check_or_record(tmp_path, "demo", "EDIT-TEST", en, fr,
                                        release_copy=release, client=AnonymousFake())
    assert report["status"] == visibility.VERIFIED
    assert report["english_pages_verified"] == report["french_links_verified"] == 2
    with pytest.raises(visibility.PublicVisibilityError, match="page française correspondante"):
        visibility.check_or_record(tmp_path, "demo", "EDIT-TEST", en, fr, client=AnonymousFake())


@pytest.mark.parametrize("defer_on_unavailable", [False, True])
def test_anonymous_wikitext_uses_public_rest_when_action_api_returns_403(monkeypatch, defer_on_unavailable):
    client = visibility.AnonymousMediaWiki(defer_on_unavailable=defer_on_unavailable)
    requests = []

    def read(language, url):
        requests.append(url)
        assert language == "en"
        if "/w/api.php?" in url:
            raise visibility.PublicUnavailable("HTTP 403") from HTTPError(url, 403, "Forbidden", None, None)
        if url.endswith("/Missing"):
            raise visibility.PublicMissing()
        if url.endswith("/Wrong_title"):
            return json.dumps({"title": "Another title", "id": 2, "latest": {"id": 3},
                               "source": EN_ARGUMENT, "content_model": "wikitext"}).encode()
        assert url.endswith("/Should_we_agree%3F")
        return json.dumps({"title": "Should we agree?", "id": 1, "latest": {"id": 5},
                           "source": EN_DEBATE, "content_model": "wikitext"}).encode()

    monkeypatch.setattr(client, "_read", read)
    pages = client.pages("en", ["Should we agree?", "Missing"])
    assert pages["Should we agree?"]["text"] == EN_DEBATE
    assert pages["Should we agree?"]["revision_id"] == 5
    assert pages["Missing"] == {"exists": False}
    assert client.pages("en", ["Wrong title"])["Wrong title"]["unavailable"]
    assert sum("/w/api.php?" in url for url in requests) == 1


def test_public_reader_honours_retry_after_and_slows_down_on_rate_limit(monkeypatch):
    client = visibility.AnonymousMediaWiki()
    url = visibility._public_url("en", "Should we agree?")
    waits = []
    requests = []
    monkeypatch.setattr(visibility, "time", SimpleNamespace(monotonic=lambda: sum(waits), sleep=waits.append))

    def open_public(request, timeout):
        requests.append((request.get_method(), request.get_full_url()))
        if len(requests) == 1:
            raise HTTPError(url, 429, "Too Many Requests", {"Retry-After": "25"}, io.BytesIO())
        response = io.BytesIO(b"Public page")
        response.status = 200
        response.geturl = lambda: url
        return response

    monkeypatch.setattr(client.opener, "open", open_public)
    assert client._read("en", url) == b"Public page"
    assert client._read("en", url) == b"Public page"
    assert waits == [25, 1.5]
    assert requests == [("GET", url)] * 3


@pytest.mark.parametrize("failure", ["rate_limit", "server", "forbidden", "timeout", "transport"])
def test_optional_audit_defers_only_unavailable_wiki_without_long_retries(monkeypatch, failure):
    client = visibility.AnonymousMediaWiki(timeout=10.0, defer_on_unavailable=True)
    en_url = visibility._public_url("en", "Should we agree?")
    fr_url = visibility._public_url("fr", "Faut-il être d'accord ?")
    waits, requests = [], []
    monkeypatch.setattr(visibility, "time", SimpleNamespace(monotonic=lambda: sum(waits), sleep=waits.append))

    def open_public(request, timeout):
        url = request.get_full_url()
        requests.append((url, timeout))
        if url == en_url:
            if failure == "rate_limit":
                raise HTTPError(url, 429, "Too Many Requests", {"Retry-After": "86400"}, io.BytesIO())
            if failure == "server":
                raise HTTPError(url, 503, "Unavailable", {"Retry-After": "120"}, io.BytesIO())
            if failure == "forbidden":
                raise HTTPError(url, 403, "Forbidden", {}, io.BytesIO())
            if failure == "timeout":
                raise TimeoutError("timed out")
            raise URLError("certificate verification failed")
        response = io.BytesIO(b"French page")
        response.status = 200
        response.geturl = lambda: url
        return response

    monkeypatch.setattr(client.opener, "open", open_public)
    with pytest.raises(visibility.PublicUnavailable) as first:
        client._read("en", en_url)
    assert "différé" in str(first.value)
    if failure == "rate_limit":
        assert "86400" in str(first.value)
    assert waits == []
    with pytest.raises(visibility.PublicUnavailable):
        client._read("en", visibility._public_url("en", "Another argument"))
    assert client._read("fr", fr_url) == b"French page"
    assert requests == [(en_url, 10.0), (fr_url, 10.0)]
    assert sum(waits) <= 0.75
    assert set(client.deferred_languages) == {"en"}


def test_optional_audit_retains_french_observations_after_english_rate_limit(tmp_path, monkeypatch):
    en, fr = _plans()
    client = visibility.AnonymousMediaWiki(timeout=10.0, defer_on_unavailable=True)
    waits, requests = [], []
    monkeypatch.setattr(visibility, "time", SimpleNamespace(monotonic=lambda: sum(waits), sleep=waits.append))

    def open_public(request, timeout):
        url = request.get_full_url()
        requests.append(url)
        if "en.wikidebates.org" in url:
            raise HTTPError(url, 429, "Too Many Requests", {"Retry-After": "300"}, io.BytesIO())
        if "/w/api.php?" in url:
            body = json.dumps({"query": {"pages": [
                {"title": title, "pageid": index, "revisions": [
                    {"revid": 5, "slots": {"main": {"content": text}}}
                ]}
                for index, (title, text) in enumerate(AnonymousFake().pages_by_language["fr"].items(), 1)
            ]}})
        else:
            title = next(title for title in AnonymousFake().pages_by_language["fr"]
                         if visibility._public_url("fr", title) == url)
            target = "Should we agree?" if title == "Faut-il être d'accord ?" else "An actual argument"
            body = (f'<html><h1 id="firstHeading">{visibility.html.escape(title)}</h1>'
                    f'<div id="mw-content-text"><a href="{visibility._public_url("en", target)}">EN</a></div></html>')
        response = io.BytesIO(body.encode("utf-8"))
        response.status = 200
        response.geturl = lambda: url
        return response

    monkeypatch.setattr(client.opener, "open", open_public)
    result = visibility.check_or_record(tmp_path, "demo", "EDIT-TEST", en, fr, client=client)
    assert result["status"] == visibility.UNCONFIRMED
    assert result["english_pages_verified"] == result["french_links_verified"] == 0
    assert set(result["network_deferred"]) == {"en"}
    assert visibility.checkpoint_progress(tmp_path, {"debate_id": "demo", "work_id": "EDIT-TEST"}) == {"en": 0, "fr": 2}
    assert sum("en.wikidebates.org" in url for url in requests) == 1
    assert sum("fr.wikidebates.org" in url for url in requests) == 3
    assert sum(waits) <= 3.0
    second = AnonymousFake()
    result = visibility.check_or_record(tmp_path, "demo", "EDIT-TEST", en, fr, client=second)
    assert result["status"] == visibility.VERIFIED
    assert result["observations_reused"] == {"en": 0, "fr": 2}
    assert all(call[1] == "en" for call in second.calls)


@pytest.mark.parametrize("case", ["missing_page", "invalid_write_receipt"])
def test_final_publisher_refuses_concrete_public_error_or_unattested_writes(tmp_path: Path, monkeypatch, case):
    """Concrete public discrepancies and invalid write receipts still block."""
    release = tmp_path / "release"
    release.mkdir()
    (release / "manifest.json").write_text('{"debate_id":"demo"}', encoding="utf-8")
    en, fr = _plans()
    # Keep only one page to simplify this exact orchestration test.
    en["actions"] = en["actions"][:1]
    fr["operations"]["skip"] = []
    plans = {
        "en_plan": en, "fr_plan": fr,
        "en_config": {}, "fr_config": {},
        "en_config_path": tmp_path / "en-config.json",
        "fr_config_path": tmp_path / "fr-config.json",
    }
    baseline = {"baseline_sha256": "b" * 64, "fr": {"mode": "normal"},
                "release": {"release_copy_tree_sha256": "c" * 64}}
    preflight = {"preflight_sha256": "p" * 64}
    authorization = {"authorization_sha256": "a" * 64}
    monkeypatch.setattr(final, "_verify_prepared_publication",
                        lambda *args: (baseline, plans, preflight, preflight))
    monkeypatch.setattr(final, "_authorization",
                        lambda *args, **kwargs: authorization)
    for name in ("_migrate_english_publication_order", "_migrate_english_plan_after_kit_change"):
        monkeypatch.setattr(final, name, lambda *args: (plans, preflight, authorization))
    monkeypatch.setattr(final, "build_adapter", lambda *args: object())

    class SuccessfulWriter:
        def __init__(self, *args):
            pass
        def publish(self, **kw):
            return {"created": 1, "updated": 0, "skipped": 0}

    class SuccessfulFrenchExecutor:
        def __init__(self, *args):
            pass
        def resume_latest_receipt(self, *args, **kwargs):
            return None
        def execute(self, *args, **kwargs):
            return {"receipt_sha256": "r" * 64, "counts": {"updated": 1}}

    monkeypatch.setattr(final, "GenericPublisher", SuccessfulWriter)
    monkeypatch.setattr(final, "PlanExecutor", SuccessfulFrenchExecutor)
    def observe(state, debate, work, ep, fp, **kwargs):
        if case == "invalid_write_receipt":
            path = state / "english-publication-receipt.json"
            value = json.loads(path.read_text())
            value["plan_sha256"] = "0" * 64
            path.write_text(json.dumps(value))
        return visibility.check_or_record(
            state, debate, work, ep, fp,
            client=AnonymousFake(missing_en={"Should we agree?"} if case == "missing_page" else (),
                                 api_unavailable=case == "invalid_write_receipt"),
            manifest_sha256=kwargs.get("manifest_sha256", ""),
        )

    monkeypatch.setattr(final, "check_or_record", observe)
    monkeypatch.setattr(
        final, "_install_release_copy",
        lambda *args: pytest.fail("Une anomalie concrète ou un reçu invalide interdit la clôture"),
    )

    expected_error = "publication partielle" if case == "missing_page" else "Reçu d’écriture finale invalide"
    with pytest.raises(final.FinalPublicationError, match=expected_error) as exc:
        final.publish_final_release(
            tmp_path, "demo", "EDIT-20261121-001", release,
            confirm_preflight_sha256="p" * 64,
        )
    assert exc.value.remote_execution_started is True
    state_dir = tmp_path / ".state/final-publication/demo/EDIT-20261121-001"
    assert (state_dir / "english-publication-receipt.json").is_file()
    assert (state_dir / "french-publication-receipt.json").is_file()
    expected_status = visibility.PARTIAL if case == "missing_page" else visibility.UNCONFIRMED
    assert json.loads((state_dir / "public-visibility-report.json").read_text())["status"] == expected_status
    assert not (state_dir / "publication-receipt.json").exists()


def test_api_only_visibility_checks_pairs_without_individual_html_requests(tmp_path, monkeypatch):
    client = AnonymousFake(hide_html={("en", "An actual argument")})
    en, fr = _plans()
    checkpoint = tmp_path / "checkpoint.json"
    writes = []
    original = visibility.write_json
    def track(path, value):
        if path == checkpoint:
            writes.append(len(value["observations"]["en"]) + len(value["observations"]["fr"]))
        original(path, value)
    monkeypatch.setattr(visibility, "write_json", track)
    result = visibility.verify_public_visibility(
        "demo", "EDIT-20261121-001", en, fr, client=client,
        verify_html=False, checkpoint_path=checkpoint,
    )
    assert writes == [2, 4]
    assert result["status"] == visibility.VERIFIED
    assert result["verification_mode"] == "api_only"
    assert result["english_pages_verified"] == result["french_links_verified"] == 2
    assert len(client.calls) == 2
    assert all(call[0] == "public_api" for call in client.calls)
