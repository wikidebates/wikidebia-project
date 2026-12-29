#!/usr/bin/env python3
"""Independent, anonymous HTTP verification of a bilingual MediaWiki publication.

An edit API success is NEVER a public-visibility proof. This module uses fresh
anonymous HTTPS GET requests, no Pywikibot Site, cookies, bot tokens, or shared
authenticated HTTP session. English pages must appear at their exact titles;
each French interlanguage link must be present in public wikitext AND in the
rendered, publicly accessible HTML, pointing at the same English page.

A failed or incomplete inspection produces a diagnostic report, never a
positive public-visibility attestation. Publication closure is a separate
decision based on the write receipts.
"""
from __future__ import annotations

import argparse
import hashlib
import html
from html.parser import HTMLParser
from http.client import HTTPException
import json
import re
import sys
import time
import unicodedata
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any, Iterator, Mapping
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, quote, unquote, urlencode, urljoin, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from wikidebia_corpus_build import CorpusBuildError, load_json, sha256_file, validate_debate_id, write_json
from wikidebia_graph_extract import iter_templates, normalize_key

REPORT_SCHEMA = "wikidebia-public-visibility-report-1.0"
CHECKPOINT_SCHEMA = "wikidebia-public-visibility-checkpoint-1.0"
CHECKPOINT_FILENAME = "public-visibility-checkpoint.json"
PUBLIC_DOMAINS = {"en": "en.wikidebates.org", "fr": "fr.wikidebates.org"}
VERIFIED = "publié et vérifié"
ENGLISH_VERIFIED = "anglais vérifié avant liens français"
PARTIAL = "publication partielle"
UNCONFIRMED = "visibilité publique non confirmée"


class PublicVisibilityError(RuntimeError):
    pass


class PublicUnavailable(PublicVisibilityError):
    pass


class PublicMissing(PublicVisibilityError):
    pass


def _sha_object(value: Mapping[str, Any]) -> str:
    data = json.dumps(dict(value), sort_keys=True, ensure_ascii=False,
                      separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(data.encode("utf-8")).hexdigest()


def _sha_text(value: str) -> str:
    normalized = value.replace("\r\n", "\n").replace("\r", "\n").rstrip("\n")
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def _title(value: str) -> str:
    return unicodedata.normalize("NFC", value.replace("_", " ").strip())


def _public_url(language: str, title: str) -> str:
    if language not in PUBLIC_DOMAINS or not title or any(ch in title for ch in "#\r\n|"):
        raise PublicVisibilityError("Langue ou titre public non conforme")
    return ("https://" + PUBLIC_DOMAINS[language] + "/wiki/"
            + quote(title.replace(" ", "_"), safe="()-,.'~"))


def _verify_host(url: str, language: str) -> None:
    location = urlsplit(url)
    if (location.scheme != "https"
            or location.hostname != PUBLIC_DOMAINS[language]
            or location.username or location.password or location.port):
        raise PublicUnavailable("Redirection hors du wiki public attendu")


class _PublicDocument(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.heading_parts: list[str] = []
        self.in_heading = False
        self.heading_seen = False
        self.content_seen = False
        self.missing_marker = False
        self.links: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        properties = dict(attrs)
        ident = str(properties.get("id") or "")
        classes = str(properties.get("class") or "").split()
        if tag == "h1" and ident == "firstHeading":
            self.in_heading = True
            self.heading_seen = True
        if "mw-parser-output" in classes or ident == "mw-content-text":
            self.content_seen = True
        if ident in {"noarticletext", "mw-newarticletext"} or "noarticletext" in classes:
            self.missing_marker = True
        if tag == "a" and properties.get("href"):
            self.links.append(str(properties["href"]))

    def handle_endtag(self, tag: str) -> None:
        if tag == "h1":
            self.in_heading = False

    def handle_data(self, data: str) -> None:
        if self.in_heading:
            self.heading_parts.append(data)

    @property
    def heading(self) -> str:
        return _title(html.unescape("".join(self.heading_parts)))


class _RejectRedirect(HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, msg, headers, newurl):
        # Explicitly forbid redirects, including cross-site redirects. Exact
        # public page URLs must be directly readable at their planned titles.
        return None


class AnonymousMediaWiki:
    """Separate anonymous urllib opener; never imports an authenticated client."""

    def __init__(self, *, timeout: float = 15.0, defer_on_unavailable: bool = False):
        self.timeout = timeout
        self.defer_on_unavailable = defer_on_unavailable
        self.deferred_languages: dict[str, str] = {}
        self.opener = build_opener(_RejectRedirect)
        self.headers = {
            "User-Agent": "WikidebiaPublicVisibility/1.0 (anonymous read-only audit)",
            "Accept": "text/html, application/json;q=0.8",
        }
        self._rest_only: set[str] = set()
        self._next_request = 0.0
        self._request_interval = 0.75

    def _unavailable(self, language: str, reason: str, *, defer: bool = False) -> PublicUnavailable:
        if self.defer_on_unavailable and defer:
            # One transport failure is enough for an optional observation round.
            # Do not keep connecting to this wiki or sleep through Retry-After.
            # The other language and observations already acquired stay usable.
            reason += " ; contrôle de ce wiki différé pour cet audit"
            self.deferred_languages[language] = reason
        return PublicUnavailable(reason)

    def _http_unavailable(self, language: str, url: str, status: int, headers: Any) -> PublicUnavailable:
        reason = f"HTTP {status}"
        if self.defer_on_unavailable:
            after = str(headers.get("Retry-After") or "").strip() if headers else ""
            if status in {429, 503} and after:
                reason += " (Retry-After : " + after[:80] + ")"
        # Preserve the existing action API 403 -> REST fallback. A denied
        # HTML or REST request, or a server-wide transport failure, need not
        # be repeated for every page during a nonessential audit.
        defer = (status == 429 or 500 <= status < 600 or status == 401
                 or (status == 403 and urlsplit(url).path != "/w/api.php"))
        return self._unavailable(language, reason, defer=defer)

    def _read(self, language: str, url: str) -> bytes:
        _verify_host(url, language)
        if language in self.deferred_languages:
            raise PublicUnavailable(self.deferred_languages[language])
        request = Request(url, headers=self.headers, method="GET")
        retries = 0
        while True:
            wait = self._next_request - time.monotonic()
            if wait > 0:
                time.sleep(wait)
            self._next_request = time.monotonic() + self._request_interval
            try:
                with self.opener.open(request, timeout=self.timeout) as response:
                    _verify_host(response.geturl(), language)
                    status = response.status
                    if status == 404:
                        raise PublicMissing("HTTP 404")
                    if status != 200:
                        raise self._http_unavailable(language, url, status, getattr(response, "headers", None))
                    # Bounded read prevents pathological HTML/API replies.
                    data = response.read(8_000_001)
                    if len(data) > 8_000_000:
                        raise PublicUnavailable("Réponse publique trop volumineuse")
                    return data
            except HTTPError as exc:
                if exc.code == 429 and retries < 4 and not self.defer_on_unavailable:
                    delay = self._rate_limit_delay(exc.headers, retries)
                    exc.close()
                    retries += 1
                    self._request_interval = min(4.0, 2 * self._request_interval)
                    self._next_request = time.monotonic() + delay
                    continue
                exc.close()
                if exc.code in {404, 410}:
                    raise PublicMissing(f"HTTP {exc.code}") from exc
                raise self._http_unavailable(language, url, exc.code, exc.headers) from exc
            except (URLError, OSError, HTTPException) as exc:
                raise self._unavailable(language, f"Lecture HTTPS impossible : {exc}", defer=True) from exc

    @staticmethod
    def _rate_limit_delay(headers: Any, retries: int) -> float:
        minimum = 15 * (2 ** retries)
        after = str(headers.get("Retry-After") or "").strip() if headers else ""
        if after.isdecimal():
            return max(minimum, int(after))
        if after:
            try:
                remaining = parsedate_to_datetime(after).timestamp() - time.time()
                return max(minimum, remaining)
            except (TypeError, ValueError, OverflowError):
                pass
        return minimum

    def html(self, language: str, title: str) -> _PublicDocument:
        content = self._read(language, _public_url(language, title))
        try:
            value = content.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise PublicUnavailable("HTML public non UTF-8") from exc
        document = _PublicDocument()
        document.feed(value)
        if document.missing_marker:
            raise PublicMissing("Page inexistante dans le HTML public")
        if not document.heading_seen or not document.content_seen:
            raise PublicUnavailable("HTML public incomplet ou non MediaWiki")
        if document.heading != _title(title):
            raise PublicMissing(
                f"Titre HTML inattendu : {document.heading!r} au lieu de {_title(title)!r}"
            )
        return document

    def pages(self, language: str, titles: list[str]) -> dict[str, dict[str, Any]]:
        return self._query_pages(language, titles, metadata_only=False)

    def backlinks(self, language: str, title: str, *, max_pages: int = 100) -> list[str]:
        """Enumerate bounded direct main-namespace backlinks, or fail closed.

        This deliberately has no REST fallback: absence of this API must not
        be treated as absence of references to a shared page.
        """
        if language not in PUBLIC_DOMAINS or type(max_pages) is not int or not 1 <= max_pages <= 250:
            raise PublicVisibilityError("Invalid backlink review budget")
        params = {"action": "query", "format": "json", "formatversion": "2",
                  "list": "backlinks", "bltitle": title, "blnamespace": "0", "bllimit": "50"}
        continuation = {}
        cursors = set()
        titles, pageids = set(), set()
        while True:
            url = "https://" + PUBLIC_DOMAINS[language] + "/w/api.php?" + urlencode({**params, **continuation})
            try:
                result = json.loads(self._read(language, url).decode("utf-8"))
            except (ValueError, UnicodeDecodeError) as exc:
                raise PublicUnavailable("Invalid public backlink response") from exc
            query = result.get("query") if isinstance(result, dict) else None
            if not isinstance(query, dict) or not isinstance(query.get("backlinks"), list):
                raise PublicUnavailable("Incomplete public backlink inventory")
            for row in query["backlinks"]:
                if (not isinstance(row, dict) or row.get("ns") != 0
                        or type(row.get("pageid")) is not int or row["pageid"] <= 0
                        or not isinstance(row.get("title"), str) or not row["title"]
                        or row["pageid"] in pageids or row["title"] in titles):
                    raise PublicUnavailable("Ambiguous public backlink inventory")
                pageids.add(row["pageid"])
                titles.add(row["title"])
                if len(titles) > max_pages:
                    raise PublicUnavailable("Backlink review budget exceeded")
            if "continue" not in result:
                return sorted(titles)
            continuation = result["continue"]
            if (not isinstance(continuation, dict) or set(continuation) != {"continue", "blcontinue"}
                    or not all(isinstance(value, str) and value for value in continuation.values())):
                raise PublicUnavailable("Invalid backlink continuation")
            cursor = tuple(sorted(continuation.items()))
            if cursor in cursors or len(titles) >= max_pages or len(cursors) >= max_pages:
                raise PublicUnavailable("Incomplete or oversized backlink inventory")
            cursors.add(cursor)

    def revision_metadata(self, language: str, titles: list[str]) -> dict[str, dict[str, Any]]:
        """Read current identity and main-slot hash without downloading wikitext."""
        return self._query_pages(language, titles, metadata_only=True)

    def _query_pages(self, language: str, titles: list[str], *, metadata_only: bool) -> dict[str, dict[str, Any]]:
        if len(titles) > 50 or len(set(titles)) != len(titles):
            raise PublicVisibilityError("Lot public invalide (>50 ou doublons)")
        if language in self._rest_only:
            return self._rest_pages(language, titles)
        params = {
            "action": "query", "format": "json", "formatversion": "2",
            "prop": "revisions", "rvslots": "main",
            "rvprop": "ids|slotsha1|contentmodel" if metadata_only else "ids|content",
            "titles": "|".join(titles),
        }
        url = ("https://" + PUBLIC_DOMAINS[language]
               + "/w/api.php?" + urlencode(params))
        try:
            result = json.loads(self._read(language, url).decode("utf-8"))
        except PublicUnavailable as exc:
            if getattr(exc.__cause__, "code", None) != 403:
                raise
            # Some wikis expose wikitext anonymously through the REST API only.
            self._rest_only.add(language)
            return self._rest_pages(language, titles)
        except (ValueError, UnicodeDecodeError) as exc:
            raise PublicUnavailable("Réponse JSON anonyme illisible") from exc
        query = result.get("query") if isinstance(result, dict) else None
        if not isinstance(query, dict) or not isinstance(query.get("pages"), list):
            raise PublicUnavailable("Réponse MediaWiki publique sans inventaire de pages")
        normalized: dict[str, str] = {}
        for item in query.get("normalized") or []:
            if not isinstance(item, dict) or not item.get("from") or not item.get("to"):
                raise PublicUnavailable("Normalisation publique malformée")
            origin, target = str(item["from"]), str(item["to"])
            if origin in normalized:
                raise PublicUnavailable("Normalisation publique en double")
            normalized[origin] = target
        by_title: dict[str, dict[str, Any]] = {}
        for page in query["pages"]:
            if not isinstance(page, dict) or not page.get("title"):
                raise PublicUnavailable("Page publique malformée")
            name = str(page["title"])
            if name in by_title:
                raise PublicUnavailable("Page publique dupliquée")
            by_title[name] = page
        output: dict[str, dict[str, Any]] = {}
        for title in titles:
            target = normalized.get(title, title)
            page = by_title.get(target)
            if page is None:
                raise PublicUnavailable(f"Réponse publique incomplète : {title}")
            exists = ("missing" not in page and "invalid" not in page
                      and type(page.get("pageid")) is int and page["pageid"] > 0)
            if not exists:
                output[title] = {"exists": False}
                continue
            revisions = page.get("revisions")
            if not isinstance(revisions, list) or len(revisions) != 1:
                raise PublicUnavailable(f"Révision publique absente : {title}")
            version = revisions[0]
            if (not isinstance(version, dict) or type(version.get("revid")) is not int
                    or version["revid"] <= 0):
                raise PublicUnavailable(f"Identifiant de révision publique absent : {title}")
            main = (version.get("slots") or {}).get("main") or {}
            observed = {
                "exists": True, "pageid": page["pageid"],
                "revision_id": version["revid"],
                "canonical_title": target, "redirect": bool(page.get("redirect")),
            }
            if metadata_only:
                observed.update(slot_sha1=main.get("sha1"), content_model=main.get("contentmodel"),
                                content_hidden=any(flag in version or flag in main
                                                   for flag in ("sha1hidden", "texthidden", "suppressed")))
            else:
                raw = main.get("content", main.get("*", version.get("*")))
                if not isinstance(raw, str):
                    raise PublicUnavailable(f"Wikitexte public indisponible : {title}")
                observed["text"] = raw
            output[title] = observed
        return output

    def _rest_pages(self, language: str, titles: list[str]) -> dict[str, dict[str, Any]]:
        output: dict[str, dict[str, Any]] = {}
        for title in titles:
            url = ("https://" + PUBLIC_DOMAINS[language] + "/w/rest.php/v1/page/"
                   + quote(title.replace(" ", "_"), safe=""))
            try:
                page = json.loads(self._read(language, url).decode("utf-8"))
            except PublicMissing:
                output[title] = {"exists": False}
                continue
            except (PublicVisibilityError, OSError, ValueError) as exc:
                output[title] = {"unavailable": str(exc)}
                continue
            if not isinstance(page, dict):
                output[title] = {"unavailable": "Réponse REST publique malformée"}
                continue
            canonical = page.get("title")
            revision = (page.get("latest") or {}).get("id") if isinstance(page.get("latest"), dict) else None
            source = page.get("source")
            if (type(page.get("id")) is not int or page["id"] <= 0
                    or type(revision) is not int or revision <= 0
                    or not isinstance(canonical, str) or _title(canonical) != _title(title)
                    or page.get("content_model") != "wikitext" or not isinstance(source, str)):
                output[title] = {"unavailable": "Titre, révision ou wikitexte REST public non conforme"}
                continue
            output[title] = {"exists": True, "pageid": page["id"], "revision_id": revision,
                             "canonical_title": canonical, "text": source, "redirect": False}
        return output


def _main_template_present(text: str, page_type: str, language: str) -> bool:
    model = ("débat" if language == "fr" else "debate") if page_type == "debate" else "argument"
    calls = [call for call in iter_templates(text) if normalize_key(call.name) == normalize_key(model)]
    return len(calls) == 1


def _interlanguage_target(text: str, page_type: str) -> str:
    """Read the actual French interlanguage parameter or redirect language link."""
    if re.match(r"^\s*#\s*(?:REDIRECT|REDIRECTION)\b", text, re.I):
        targets = re.findall(r"\[\[\s*en\s*:\s*([^\]|#]+)(?:\|[^\]]*)?\]\]", text, re.I)
        return _title(targets[0]) if len(targets) == 1 else ""
    model = "débat" if page_type == "debate" else "argument"
    calls = [call for call in iter_templates(text) if normalize_key(call.name) == normalize_key(model)]
    if len(calls) != 1:
        return ""
    link = calls[0].get("interlangue")
    targets = [
        call for call in iter_templates(link)
        if normalize_key(call.name) == "lien interlangue"
        and normalize_key(call.get("langue", "lang", "language")) == "en"
    ]
    if len(targets) != 1:
        return ""
    title = targets[0].get("page", "title")
    return _title(title) if title and "#" not in title else ""


def _html_links_to_english(document: _PublicDocument, source_url: str, expected_title: str) -> bool:
    target = _title(expected_title)
    for link in document.links:
        full = urlsplit(urljoin(source_url, html.unescape(link)))
        if full.hostname != PUBLIC_DOMAINS["en"] or full.scheme != "https":
            continue
        link_title: str | None = None
        if full.path.startswith("/wiki/"):
            link_title = unquote(full.path[len("/wiki/"):])
        elif full.path == "/w/index.php":
            links = parse_qs(full.query).get("title") or []
            if len(links) == 1:
                link_title = links[0]
        if link_title is not None and _title(link_title) == target:
            return True
    return False


def _valid_observation(entry: Any, title: str, now: datetime) -> bool:
    """A completed observation is historical evidence, not an expiring lease."""
    if (not isinstance(title, str) or not title or not isinstance(entry, dict) or entry.get("title") != title
            or type(entry.get("revision_id")) is not int or entry["revision_id"] <= 0
            or not re.fullmatch(r"[0-9a-f]{64}", str(entry.get("content_sha256") or ""))):
        return False
    try:
        age = now - datetime.fromisoformat(entry["checked_at"])
    except (KeyError, TypeError, ValueError):
        return False
    return age >= timedelta()


def _read_checkpoint(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        saved = load_json(path, "avancement du contrôle public")
        checksum = saved.pop("checkpoint_sha256", None)
        if saved.get("schema") == CHECKPOINT_SCHEMA and checksum and _sha_object(saved) == checksum:
            return saved
    except (CorpusBuildError, ValueError):
        pass
    return {}


def checkpoint_progress(state_dir: Path, expected_identity: Mapping[str, Any]) -> dict[str, int]:
    saved = _read_checkpoint(state_dir / CHECKPOINT_FILENAME)
    identity = saved.get("identity")
    observations = saved.get("observations")
    if (not isinstance(identity, dict) or not isinstance(observations, dict)
            or any(identity.get(key) != value for key, value in expected_identity.items())):
        return {"en": 0, "fr": 0}
    now = datetime.now(timezone.utc)
    return {
        language: sum(_valid_observation(entry, entry.get("title"), now)
                      for entry in observations[language].values() if isinstance(entry, dict))
        if isinstance(observations.get(language), dict) else 0
        for language in ("en", "fr")
    }


class _VisibilityCheckpoint:
    def __init__(self, path: Path | None, identity: Mapping[str, Any], expected: Mapping[str, Mapping[str, str]],
                 *, write_on_record: bool = True):
        self.path = path
        self.write_on_record = write_on_record
        self.dirty = False
        self.identity = dict(identity)
        self.observations: dict[str, dict[str, Any]] = {language: {} for language in expected}
        saved = _read_checkpoint(path) if path is not None else {}
        if saved.get("identity") != identity:
            return
        now = datetime.now(timezone.utc)
        previous = saved.get("observations")
        if isinstance(previous, dict):
            for language, titles in expected.items():
                entries = previous.get(language)
                if isinstance(entries, dict):
                    self.observations[language] = {
                        key: entries[key] for key, title in titles.items()
                        if _valid_observation(entries.get(key), title, now)
                    }

    def record(self, language: str, row: Mapping[str, str], public: Mapping[str, Any]) -> None:
        entry = {
            "title": row["title"], "revision_id": public["revision_id"],
            "content_sha256": _sha_text(public["text"]),
            "checked_at": datetime.now(timezone.utc).isoformat(),
        }
        self.observations[language][row["page_id"]] = entry
        self.dirty = True
        if self.write_on_record:
            self.flush()

    def flush(self) -> None:
        """Save the same checkpoint once per completed API batch."""
        if self.path is None or not self.dirty:
            return
        checkpoint = {"schema": CHECKPOINT_SCHEMA, "identity": self.identity,
                      "observations": self.observations}
        checkpoint["checkpoint_sha256"] = _sha_object(checkpoint)
        write_json(self.path, checkpoint)
        self.dirty = False


def _expected_pages(
    english_plan: Mapping[str, Any], french_plan: Mapping[str, Any],
    late_reuse: Mapping[str, Any] | None,
    declared_reuse: Mapping[str, Mapping[str, str]] | None = None,
    *, standalone: bool = False,
) -> tuple[list[dict[str, str]], dict[str, dict[str, str]]]:
    english: dict[str, dict[str, str]] = {}
    for action in english_plan.get("actions") or []:
        if not isinstance(action, dict):
            raise PublicVisibilityError("Action anglaise invalide")
        page_id = str(action.get("page_id") or "")
        title = str(action.get("title") or "")
        typ = str(action.get("page_type") or "")
        if (action.get("language") != "en" or action.get("operation") not in {"create", "skip", "update"}
                or not page_id or not title or typ not in {"debate", "argument"} or page_id in english):
            raise PublicVisibilityError("Inventaire anglais invalide ou dupliqué")
        english[page_id] = {
            "page_id": page_id, "title": title, "page_type": typ,
            "expected_sha256": str(action.get("desired_sha256") or ""),
            "operation": str(action["operation"]),
            "reused_sha256": str(action.get("remote_sha256") or ""),
        }
    french: dict[str, dict[str, str]] = {}
    operations = french_plan.get("operations") or {}
    for category in ("update", "skip"):
        for row in operations.get(category) or []:
            if not isinstance(row, dict) or row.get("language") != "fr":
                raise PublicVisibilityError("Opération française non conforme")
            page_id = str(row.get("page_id") or "")
            title = str(row.get("title") or "")
            typ = str(row.get("page_type") or "")
            if not page_id or not title or typ not in {"debate", "argument"} or page_id in french:
                raise PublicVisibilityError("Page française de plan invalide ou dupliquée")
            french[page_id] = {"page_id": page_id, "title": title, "page_type": typ}
    for frontier in (late_reuse or {}).get("frontiers") or []:
        page_id = str(frontier.get("page_id") or "")
        en_title = str(frontier.get("english_title") or "")
        fr_title = str(frontier.get("french_title") or "")
        typ = str(frontier.get("page_type") or "")
        if (not page_id or not en_title or not fr_title or typ not in {"debate", "argument"}
                or page_id in english or page_id in french):
            raise PublicVisibilityError("Frontière de réutilisation ambiguë")
        english[page_id] = {
            "page_id": page_id, "title": en_title, "page_type": typ,
            "expected_sha256": str(frontier.get("english_sha256") or ""),
            "operation": "reused_existing",
            "reused_sha256": "",
        }
        french[page_id] = {"page_id": page_id, "title": fr_title, "page_type": typ}
    for page_id, reused in (declared_reuse or {}).items():
        fr = french.get(page_id)
        if (page_id in english or not fr or fr["page_type"] != "argument"
                or reused["french_title"] != fr["title"]):
            raise PublicVisibilityError("Réutilisation anglaise déclarée incompatible avec les plans")
        english[page_id] = {
            "page_id": page_id, "title": reused["english_title"], "page_type": "argument",
            "expected_sha256": reused["english_sha256"], "operation": "reused_existing",
            "reused_sha256": "",
        }
        if "english_revision_id" in reused:
            revision = reused["english_revision_id"]
            digest = reused.get("english_sha256")
            if (type(revision) is not int or revision <= 0 or not isinstance(digest, str)
                    or not re.fullmatch(r"[a-f0-9]{64}", digest)):
                raise PublicVisibilityError("Identité de réutilisation anglaise non attestée")
            english[page_id]["expected_revision_id"] = revision
    if standalone:
        if (not english or late_reuse or any(row["page_type"] != "argument"
                                            for row in [*english.values(), *french.values()])):
            raise PublicVisibilityError("La publication autonome exige des pages Argument seules")
    elif not english or len([x for x in english.values() if x["page_type"] == "debate"]) != 1:
        raise PublicVisibilityError("Débat anglais unique absent du plan")
    if set(english) != set(french):
        raise PublicVisibilityError("Chaque page anglaise doit avoir exactement une page française correspondante")
    if len({x["title"] for x in english.values()}) != len(english):
        raise PublicVisibilityError("Titres anglais dupliqués dans l'inventaire")
    if len({x["title"] for x in french.values()}) != len(french):
        raise PublicVisibilityError("Titres français dupliqués dans l'inventaire")
    return sorted(english.values(), key=lambda x: (x["page_type"] != "debate", x["page_id"])), french


def verify_public_visibility(
    debate_id: str,
    work_id: str,
    english_plan: Mapping[str, Any],
    french_plan: Mapping[str, Any],
    *,
    client: Any = None,
    late_reuse: Mapping[str, Any] | None = None,
    declared_reuse: Mapping[str, Mapping[str, str]] | None = None,
    manifest_sha256: str = "",
    checkpoint_path: Path | None = None,
    verify_html: bool = True,
    english_only: bool = False,
    standalone: bool = False,
) -> dict[str, Any]:
    """Observe pages by anonymous API, optionally checking rendered HTML."""
    if english_only and (checkpoint_path is not None or not verify_html):
        raise PublicVisibilityError("Le contrôle EN avant liens FR doit être frais et complet")
    verification_mode = "api_and_html" if verify_html else "api_only"
    # The independent post-write audit is resumable and not a prerequisite
    # for real writes. Keep the original retry policy for other callers such
    # as mandatory French revision checks.
    if client is None:
        client = (AnonymousMediaWiki() if english_only
                  else AnonymousMediaWiki(timeout=10.0, defer_on_unavailable=True))
    english, french = _expected_pages(english_plan, french_plan, late_reuse, declared_reuse, standalone=standalone)
    checkpoint = _VisibilityCheckpoint(checkpoint_path, {
        "debate_id": debate_id, "work_id": work_id, "manifest_sha256": manifest_sha256,
        "english_plan_sha256": english_plan.get("plan_sha256"),
        "french_plan_sha256": french_plan.get("plan_sha256"),
        "expected_pages_sha256": _sha_object({"english": english, "french": french}),
        **({"verification_mode": "api_only"} if not verify_html else {}),
    }, {"en": {row["page_id"]: row["title"] for row in english},
        "fr": {key: row["title"] for key, row in french.items()}},
        write_on_record=verify_html)
    debate = next((row for row in english if row["page_type"] == "debate"), None)
    report: dict[str, Any] = {
        "schema": REPORT_SCHEMA,
        "debate_id": debate_id, "work_id": work_id,
        "checked_at": datetime.now(timezone.utc).isoformat(),
        "access": "independent_anonymous_https_no_bot_session",
        "verification_mode": verification_mode,
        "english_plan_sha256": english_plan.get("plan_sha256"),
        "french_plan_sha256": french_plan.get("plan_sha256"),
        "manifest_sha256": manifest_sha256,
        "expected_pages_sha256": checkpoint.identity["expected_pages_sha256"],
        "observations_reused": {language: len(entries) for language, entries in checkpoint.observations.items()},
        "public_debate_url": _public_url("en", debate["title"]) if debate else None,
        "public_debate_verified": False,
        **({"publication_scope": "standalone",
            "public_argument_urls": [_public_url("en", row["title"]) for row in english]}
           if standalone else {}),
        "english_pages_expected": len(english),
        "english_pages_checked": 0,
        "english_pages_verified": 0,
        "french_links_expected": 0 if english_only else len(english),
        "french_links_checked": 0,
        "french_links_verified": 0,
        "issues": [],
        "remote_writes": 0,
    }
    if english_only:
        report["phase"] = "english_before_french"
        report["bilingual_publication_verified"] = False
    issues: list[dict[str, str]] = report["issues"]
    concrete_error = False
    unavailable = False
    en_verified: set[str] = set()

    def record(kind: str, row: Mapping[str, str], reason: str, *, missing: bool) -> None:
        nonlocal concrete_error, unavailable
        concrete_error |= missing
        unavailable |= not missing
        issues.append({"kind": kind, "page_id": row["page_id"],
                       "title": row["title"], "reason": reason})

    def public_pages(language: str, rows: list[dict[str, str]]) -> Iterator[tuple[dict[str, str], dict[str, Any] | None]]:
        pending = [row for row in rows if row["page_id"] not in checkpoint.observations[language]]
        for row in rows:
            if row["page_id"] in checkpoint.observations[language]:
                yield row, None
        for start in range(0, len(pending), 50):
            batch = pending[start:start + 50]
            titles = [row["title"] for row in batch]
            try:
                observed = client.pages(language, titles)
                if not isinstance(observed, dict) or set(observed) != set(titles):
                    raise PublicUnavailable("Inventaire API public incomplet")
            except (PublicVisibilityError, OSError) as exc:
                observed = {title: {"unavailable": str(exc)} for title in titles}
            for row in batch:
                value = observed[row["title"]]
                yield row, value if isinstance(value, dict) else {"unavailable": "Observation publique invalide"}
            # API-only checks already retrieve 50 pages in a single request.
            # Persist the same observations once per batch, not once per page.
            checkpoint.flush()

    for row, visible in public_pages("en", english):
        title = row["title"]
        report["english_pages_checked"] += 1
        if visible is None:
            en_verified.add(row["page_id"])
            report["english_pages_verified"] += 1
            if debate is not None and row["page_id"] == debate["page_id"]:
                report["public_debate_verified"] = True
            continue
        if visible.get("unavailable"):
            record("english_page", row, str(visible["unavailable"]), missing=False)
            continue
        if not visible.get("exists"):
            record("english_page", row, "Page introuvable dans l'API de lecture publique", missing=True)
            continue
        if visible.get("redirect") or re.match(
            r"^\s*#\s*(?:REDIRECT|REDIRECTION)\b", str(visible.get("text") or ""), re.I
        ):
            record("english_page", row, "Titre anglais redirigé au lieu de contenir la page prévue", missing=True)
            continue
        if (english_only or "expected_revision_id" in row) and (
            visible.get("canonical_title") != title or type(visible.get("revision_id")) is not int
            or visible["revision_id"] <= 0 or visible.get("redirect") is not False
        ):
            record("english_page", row, "Identité publique anglaise non conforme", missing=True)
            continue
        if "expected_revision_id" in row and visible["revision_id"] != row["expected_revision_id"]:
            record("english_page", row, "Révision de réutilisation anglaise modifiée", missing=True)
            continue
        if not isinstance(visible.get("text"), str) or not _main_template_present(visible["text"], row["page_type"], "en"):
            record("english_page", row, "Contenu public inattendu ou modèle principal absent", missing=True)
            continue
        actual_sha = _sha_text(visible["text"])
        hashes = {row["expected_sha256"]}
        if row["operation"] == "skip" and row["reused_sha256"]:
            hashes.add(row["reused_sha256"])
        if row["expected_sha256"] and actual_sha not in hashes:
            record("english_page", row, "Contenu public différent du plan attesté", missing=True)
            continue
        if verify_html:
            try:
                client.html("en", title)
            except PublicMissing as exc:
                record("english_page", row, str(exc), missing=True)
                continue
            except (PublicVisibilityError, OSError) as exc:
                record("english_page", row, str(exc), missing=False)
                continue
        checkpoint.record("en", row, visible)
        en_verified.add(row["page_id"])
        report["english_pages_verified"] += 1
        if debate is not None and row["page_id"] == debate["page_id"]:
            report["public_debate_verified"] = True

    # This gate intentionally does not read, expect or assert French links:
    # the caller has not yet written them.
    if english_only:
        report["status"] = (PARTIAL if concrete_error else UNCONFIRMED if unavailable
                            or len(en_verified) != len(english)
                            or (not standalone and not report["public_debate_verified"])
                            else ENGLISH_VERIFIED)
        report["report_sha256"] = _sha_object(report)
        return report

    english_by_id = {row["page_id"]: row for row in english}
    for fr, observed in public_pages("fr", [french[row["page_id"]] for row in english]):
        row = english_by_id[fr["page_id"]]
        report["french_links_checked"] += 1
        if observed is None:
            if row["page_id"] in en_verified:
                report["french_links_verified"] += 1
            else:
                record("french_link", fr, "Cible anglaise non vérifiée publiquement", missing=False)
            continue
        if observed.get("unavailable"):
            record("french_link", fr, str(observed["unavailable"]), missing=False)
            continue
        if not observed.get("exists"):
            record("french_link", fr, "Page française introuvable en lecture publique", missing=True)
            continue
        target = _interlanguage_target(observed.get("text", ""), fr["page_type"])
        if target != _title(row["title"]):
            record("french_link", fr, "Cible interlangue absente ou différente : " + repr(target), missing=True)
            continue
        if verify_html:
            try:
                doc = client.html("fr", fr["title"])
            except PublicMissing as exc:
                record("french_link", fr, str(exc), missing=True)
                continue
            except (PublicVisibilityError, OSError) as exc:
                record("french_link", fr, str(exc), missing=False)
                continue
            if not _html_links_to_english(doc, _public_url("fr", fr["title"]), row["title"]):
                record("french_link", fr, "Lien vers la page anglaise absent du HTML public", missing=True)
                continue
        checkpoint.record("fr", fr, observed)
        if row["page_id"] not in en_verified:
            record("french_link", fr, "Cible anglaise non vérifiée publiquement", missing=False)
            continue
        report["french_links_verified"] += 1

    if not issues and checkpoint_path is not None:
        now = datetime.now(timezone.utc)
        for row in english:
            key = row["page_id"]
            fr = french[key]
            if not _valid_observation(checkpoint.observations["en"].get(key), row["title"], now):
                en_verified.remove(key)
                report["english_pages_verified"] -= 1
                record("english_page", row, "Observation publique invalide, à relire", missing=False)
            if key not in en_verified or not _valid_observation(checkpoint.observations["fr"].get(key), fr["title"], now):
                report["french_links_verified"] -= 1
                record("french_link", fr, "Observation publique invalide, à relire", missing=False)
        report["public_debate_verified"] = debate is not None and debate["page_id"] in en_verified

    if concrete_error:
        report["status"] = PARTIAL
    elif unavailable:
        report["status"] = UNCONFIRMED
    else:
        if ((not standalone and not report["public_debate_verified"])
                or report["english_pages_verified"] != report["english_pages_expected"]
                or report["french_links_verified"] != report["french_links_expected"]):
            report["status"] = UNCONFIRMED
        else:
            report["status"] = VERIFIED
    # The report's creation date is not the date of every page observation.
    dates = [datetime.fromisoformat(entry["checked_at"])
             for entries in checkpoint.observations.values() for entry in entries.values()]
    report["observations_from"] = min(dates).isoformat() if dates else None
    report["observations_to"] = max(dates).isoformat() if dates else None
    deferred = getattr(client, "deferred_languages", {})
    if isinstance(deferred, dict) and deferred:
        report["network_deferred"] = dict(deferred)
    report["report_sha256"] = _sha_object(report)
    return report


def check_or_record(
    state_dir: Path,
    debate_id: str,
    work_id: str,
    english_plan: Mapping[str, Any],
    french_plan: Mapping[str, Any],
    *,
    late_reuse: Mapping[str, Any] | None = None,
    release_copy: Path | None = None,
    manifest_sha256: str = "",
    client: Any = None,
    report_filename: str = "public-visibility-report.json",
    fresh: bool = False,
    verify_html: bool = True,
    selected_safety_plan: Mapping[str, Any] | None = None,
    english_only: bool = False,
) -> dict[str, Any]:
    """Always write the full report, including failures, before returning."""
    allowed_reports = {"public-visibility-report.json", "public-visibility-recheck.json"}
    if english_only:
        allowed_reports = {"public-english-before-french.json"}
    if report_filename not in allowed_reports:
        raise PublicVisibilityError("Nom de rapport non autorisé")
    declared_reuse = {}
    selected = None
    if release_copy is not None and (release_copy / "manifest.json").is_file():
        from wikidebia_translation_scope import publication_population
        selected = publication_population(release_copy, load_json(release_copy / "manifest.json"))
    if selected is not None:
        from wikidebia_selected_publication import verify_selected_pair
        if selected_safety_plan is None or late_reuse is not None:
            raise PublicVisibilityError("La vérification sélective exige le plan de sécurité et interdit l’élagage tardif")
        declared_reuse = verify_selected_pair(release_copy, selected, selected_safety_plan,
                                             english_plan, french_plan)
    elif selected_safety_plan is not None:
        raise PublicVisibilityError("Plan de sécurité sélectif sans périmètre correspondant")
    registry_path = release_copy / "data/registre_debat.json" if release_copy is not None else None
    if selected is None and registry_path is not None and registry_path.is_file():
        from wikidebia_render import _reuses_existing_english_page

        registry = load_json(registry_path, "registre de release")
        for node in (registry.get("graph") or {}).get("nodes") or []:
            if node.get("status") != "active" or not _reuses_existing_english_page(node):
                continue
            wiki = node["pages"]["en"]["wiki"]
            declared_reuse[node["id"]] = {
                "english_title": node["en"]["canonical_title"],
                "french_title": node["fr"]["canonical_title"],
                "english_sha256": str(wiki.get("remote_sha256") or ""),
            }
    checkpoint = None if english_only else state_dir / (CHECKPOINT_FILENAME if report_filename == "public-visibility-report.json"
                              else "public-visibility-recheck-checkpoint.json")
    report_path = state_dir / report_filename
    completion_path = state_dir / "publication-receipt.json"
    initial_path = state_dir / "public-visibility-report.json"
    if fresh and report_path == initial_path:
        raise PublicVisibilityError("Un nouvel audit doit utiliser le rapport de recontrôle")
    # Keep the initial report frozen once the final receipt refers to it.
    if completion_path.is_file():
        completion = load_json(completion_path, "reçu final")
        bound = completion.get("public_visibility_report_sha256")
        if bound and report_path == initial_path:
            initial = load_json(initial_path, "rapport public initial")
            if (initial.get("report_sha256") != bound
                    or bound != _sha_object({key: value for key, value in initial.items() if key != "report_sha256"})
                    or initial.get("status") != completion.get("public_visibility_status")
                    or initial.get("debate_id") != debate_id or initial.get("work_id") != work_id
                    or initial.get("english_plan_sha256") != english_plan.get("plan_sha256")
                    or initial.get("french_plan_sha256") != french_plan.get("plan_sha256")
                    or initial.get("manifest_sha256") != manifest_sha256):
                raise PublicVisibilityError("Rapport public initial lié à une autre publication")
            return initial
    else:
        completion = {}
    if fresh and checkpoint is not None:
        checkpoint.unlink(missing_ok=True)
    elif (checkpoint is not None and report_path != initial_path and not checkpoint.exists() and not report_path.exists()
          and completion.get("public_visibility_status") == UNCONFIRMED):
        # The first optional follow-up resumes the incomplete initial round.
        # Copy only the checkpoint, never the bound initial report itself.
        initial = load_json(initial_path, "rapport public initial")
        digest = initial.get("report_sha256")
        if (digest and digest == completion.get("public_visibility_report_sha256")
                and digest == _sha_object({key: value for key, value in initial.items() if key != "report_sha256"})):
            saved = _read_checkpoint(state_dir / CHECKPOINT_FILENAME)
            if saved:
                write_json(checkpoint, {**saved, "checkpoint_sha256": _sha_object(saved)})
    if checkpoint is not None and report_path.is_file():
        try:
            previous = load_json(report_path, "rapport public précédent")
        except CorpusBuildError:
            previous = {}
        if previous.get("status") == VERIFIED:
            if report_filename == "public-visibility-recheck.json":
                # Explicit rechecks begin a new round only after a completed
                # round. An interrupted round still resumes its own checkpoint.
                checkpoint.unlink(missing_ok=True)
            else:
                standalone = selected is not None and debate_id not in selected["publication_ids"]["en"]
                english, french = _expected_pages(english_plan, french_plan, late_reuse, declared_reuse, standalone=standalone)
                expected_sha = _sha_object({"english": english, "french": french})
                digest = previous.get("report_sha256")
                if (digest and digest == _sha_object({key: value for key, value in previous.items()
                                                     if key != "report_sha256"})
                        and previous.get("schema") == REPORT_SCHEMA
                        and previous.get("verification_mode", "api_and_html")
                            == ("api_and_html" if verify_html else "api_only")
                        and previous.get("debate_id") == debate_id and previous.get("work_id") == work_id
                        and previous.get("english_plan_sha256") == english_plan.get("plan_sha256")
                        and previous.get("french_plan_sha256") == french_plan.get("plan_sha256")
                        and previous.get("manifest_sha256") == manifest_sha256
                        and previous.get("expected_pages_sha256") == expected_sha
                        and (standalone or previous.get("public_debate_verified") is True)
                        and not previous.get("issues")
                        and previous.get("english_pages_verified") == previous.get("english_pages_expected") == len(english)
                        and previous.get("french_links_verified") == previous.get("french_links_expected") == len(english)):
                    # Preserve the exact initial report; a final receipt may
                    # already refer to its digest.
                    return previous
    report = verify_public_visibility(
        debate_id, work_id, english_plan, french_plan, late_reuse=late_reuse,
        manifest_sha256=manifest_sha256, client=client, declared_reuse=declared_reuse,
        checkpoint_path=checkpoint, verify_html=verify_html, english_only=english_only,
        standalone=selected is not None and debate_id not in selected["publication_ids"]["en"],
    )
    write_json(report_path, report)
    return report


def build_parser() -> argparse.ArgumentParser:
	parser = argparse.ArgumentParser(description=__doc__)
	parser.add_argument("debate_id")
	parser.add_argument("--work-id", required=True)
	parser.add_argument("--project-root", type=Path, default=Path.cwd())
	parser.add_argument("--fresh", action="store_true", help="Nouvel audit public sans reprendre les observations précédentes")
	return parser


def main(argv: list[str] | None = None) -> int:
	args = build_parser().parse_args(argv)
	root = args.project_root.expanduser().resolve()
	validate_debate_id(args.debate_id)
	state = root / ".state/final-publication" / args.debate_id / args.work_id
	en_plan = load_json(state / "english-publication-plan.json", "plan anglais")
	fr_plan = load_json(state / "french-update-plan.json", "plan français")
	reuse_path = state / "late-existing-english-reuse.json"
	reuse = load_json(reuse_path, "réutilisation anglaise") if reuse_path.is_file() else None
	manifest_path = root / ".state/editorial-workspaces" / args.debate_id / args.work_id / "release-copy/manifest.json"
	if not manifest_path.is_file():
		raise PublicVisibilityError("Manifeste de la release du Work introuvable")
	# A standalone audit must not overwrite the initial proof of a completed
	# publication. An unfinished initial audit remains resumable by default.
	initial_path = state / "public-visibility-report.json"
	initial_complete = False
	if initial_path.is_file():
		try:
			initial_complete = load_json(initial_path).get("status") == VERIFIED
		except CorpusBuildError:
			pass
	recheck = args.fresh or initial_complete or (state / "publication-receipt.json").is_file()
	from wikidebia_translation_scope import publication_population
	selected = publication_population(manifest_path.parent, load_json(manifest_path))
	selected_args = {"selected_safety_plan": load_json(state / "safety-update-plan.json")} if selected is not None else {}
	report = check_or_record(
		state, args.debate_id, args.work_id, en_plan, fr_plan,
		late_reuse=reuse, release_copy=manifest_path.parent, manifest_sha256=sha256_file(manifest_path),
		report_filename="public-visibility-recheck.json" if recheck else "public-visibility-report.json",
		fresh=args.fresh, **selected_args,
	)
	print(json.dumps(report, ensure_ascii=False, sort_keys=True, indent=2))
	return 0 if report["status"] == VERIFIED else 2


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (PublicVisibilityError, OSError, ValueError, KeyError) as exc:
        print("Visibilité publique non confirmée : " + str(exc), file=sys.stderr)
        raise SystemExit(2)
