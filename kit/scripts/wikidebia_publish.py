from __future__ import annotations

from wikidebia_release_info import KIT_VERSION, REQUIRED_VALIDATOR_VERSION, PUBLICATION_PLAN_SCHEMA, PUBLICATION_PLAN_SCHEMA_VERSION, publication_plan_is_compatible, require_validator_report

import argparse
import datetime as dt
import hashlib
import json
import os
import re
import subprocess
import sys
import threading
import time
import unicodedata
from wikidebia_title_structure import canonical_title_structure_issues
from wikidebia_validation_cache import ValidationCache, ValidationCacheError, source_tree_sha
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Protocol

PUBLICATION_PLAN_VERSION = PUBLICATION_PLAN_SCHEMA
DIRECT_INTERLANGUAGE_PROFILE = "norm_1_2_direct_interlanguage"
DEFERRED_TRANSLATION_PROFILE = "norm_1_2_deferred_translation"
DIRECT_PROFILES = {DIRECT_INTERLANGUAGE_PROFILE, DEFERRED_TRANSLATION_PROFILE}
REQUIRED_DIRECT_SCOPES = {"schema", "coherence", "graph", "files", "batches", "sources", "wikicode", "bilingual", "editorial", "workflow"}
PAIRED_EM_DASH_RE = re.compile(r"\s—\s[^—\n]{1,500}?\s—(?=\s|[.,;:!?])")
SPLIT_ADJACENT_TEMPLATES_RE = re.compile(r"}}[ \t\r\n]+\{\{")
LEGACY_PROFILE = "legacy"
MEDIAWIKI_SUMMARY_CHARACTER_LIMIT = 500


def mediawiki_summary_matches(expected: str, observed: str) -> bool:
    """Accept the exact deterministic truncation performed by MediaWiki.

    Edit summaries longer than 500 Unicode characters are stored as the first
    497 characters followed by ``...``.  Content, author and tags remain
    independently verified; this only prevents a successfully created page
    from becoming unrecoverable because the server shortened its summary.
    """
    if observed == expected:
        return True
    return (
        len(expected) > MEDIAWIKI_SUMMARY_CHARACTER_LIMIT
        and observed == expected[: MEDIAWIKI_SUMMARY_CHARACTER_LIMIT - 3] + "..."
    )
DEFAULT_FAMILY_DIR = Path(__file__).resolve().parent.parent / "families"


class PublicationError(RuntimeError):
    pass


class IdentityError(PublicationError):
    pass


class RevisionConflict(PublicationError):
    pass


class CollisionError(PublicationError):
    pass


class PageRevisionConflict(RevisionConflict):
    """Definitive, page-local refusal before a write; other pages are unaffected."""

    def __init__(self, message, *, api_code=None):
        super().__init__(message)
        self.api_code = api_code


class PartialPublicationError(RevisionConflict):
    """Some authorized pages remain pending; no complete state may be attested."""

    def __init__(self, message, *, deferred_page_ids=(), deferred_reasons=None):
        super().__init__(message)
        self.deferred_page_ids = tuple(deferred_page_ids)
        self.deferred_reasons = dict(deferred_reasons or {})


def normalize_wikicode(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n").rstrip("\n")

def _alphabetical_key(value: str) -> str:
    folded = unicodedata.normalize("NFKD", value.casefold())
    return "".join(c for c in folded if not unicodedata.combining(c))


def alphabetical_values(value: str) -> list[str]:
    items = [item.strip() for item in value.split(",") if item.strip()]
    return sorted(items, key=_alphabetical_key)


def _first_alpha_is_upper(value: str) -> bool:
    first = next((c for c in value.strip() if c.isalpha()), "")
    return bool(first and first.isupper())


def _complete_topic_is_interrogative(value: str, language: str) -> bool:
    clean = value.strip()
    if not clean or "?" in clean:
        return True
    if language == "fr":
        return bool(re.match(r"^(?:si\b|faut[- ]?il\b|est[- ]?ce\s+que\b|doit[- ]?on\b|peut[- ]?on\b)", clean, flags=re.I))
    return bool(re.match(r"^(?:whether\b|if\b|should\b|can\b|could\b|is\b|are\b|do\b|does\b|must\b)", clean, flags=re.I))


def sha_text(text: str) -> str:
    return hashlib.sha256(normalize_wikicode(text).encode("utf-8")).hexdigest()


def sha_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def portable(path: Path, root: Path) -> str:
    try:
        return path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return path.name


def sha_object(value: Any) -> str:
    payload = json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def sha_tree(path: Path) -> str:
    try:
        return source_tree_sha(path)
    except ValidationCacheError as exc:
        raise PublicationError(str(exc)) from exc


def dotted_get(value: Any, dotted_path: str) -> Any:
    current = value
    for part in dotted_path.split("."):
        if not isinstance(current, dict) or part not in current:
            raise PublicationError(f"Champ introuvable : {dotted_path}")
        current = current[part]
    return current


def recursive_find_version(value: Any) -> str | None:
    if isinstance(value, dict):
        for key in ("validator_version", "version"):
            candidate = value.get(key)
            if isinstance(candidate, str) and candidate:
                return candidate
        for child in value.values():
            found = recursive_find_version(child)
            if found:
                return found
    elif isinstance(value, list):
        for child in value:
            found = recursive_find_version(child)
            if found:
                return found
    return None


@dataclass(frozen=True)
class ParameterSpan:
    name: str
    value_start: int
    value_end: int


def _main_template_parameter_spans(text: str) -> list[ParameterSpan]:
    start = text.find("{{")
    if start < 0:
        raise PublicationError("Aucun modèle principal trouvé")
    template_depth = 0
    link_depth = 0
    in_comment = False
    pipes: list[int] = []
    main_close: int | None = None
    index = start
    while index < len(text):
        if in_comment:
            end = text.find("-->", index)
            if end < 0:
                raise PublicationError("Commentaire HTML non fermé")
            index = end + 3
            in_comment = False
            continue
        if text.startswith("<!--", index):
            in_comment = True
            index += 4
            continue
        if text.startswith("[[", index):
            link_depth += 1
            index += 2
            continue
        if text.startswith("]]", index) and link_depth:
            link_depth -= 1
            index += 2
            continue
        if text.startswith("{{", index):
            template_depth += 1
            index += 2
            continue
        if text.startswith("}}", index):
            if template_depth == 1:
                main_close = index
                break
            if template_depth > 1:
                template_depth -= 1
                index += 2
                continue
            raise PublicationError("Fermeture de modèle inattendue")
        if text[index] == "|" and template_depth == 1 and link_depth == 0:
            pipes.append(index)
        index += 1
    if main_close is None:
        raise PublicationError("Modèle principal non fermé")
    boundaries = pipes + [main_close]
    spans: list[ParameterSpan] = []
    for position, pipe in enumerate(pipes):
        segment_end = boundaries[position + 1]
        segment = text[pipe + 1 : segment_end]
        equal = segment.find("=")
        if equal < 0:
            continue
        name = segment[:equal].strip()
        if not name:
            continue
        spans.append(
            ParameterSpan(
                name=name,
                value_start=pipe + 1 + equal + 1,
                value_end=segment_end,
            )
        )
    return spans



def _main_template_close_index(text: str) -> int:
    """Retourne la position du }} fermant le modèle principal."""
    start = text.find("{{")
    if start < 0:
        raise PublicationError("Aucun modèle principal trouvé")

    template_depth = 0
    link_depth = 0
    in_comment = False
    index = start

    while index < len(text):
        if in_comment:
            end = text.find("-->", index)
            if end < 0:
                raise PublicationError("Commentaire HTML non fermé")
            index = end + 3
            in_comment = False
            continue

        if text.startswith("<!--", index):
            in_comment = True
            index += 4
            continue

        if text.startswith("[[", index):
            link_depth += 1
            index += 2
            continue

        if text.startswith("]]", index) and link_depth:
            link_depth -= 1
            index += 2
            continue

        if text.startswith("{{", index):
            template_depth += 1
            index += 2
            continue

        if text.startswith("}}", index):
            if template_depth == 1:
                return index

            if template_depth > 1:
                template_depth -= 1
                index += 2
                continue

            raise PublicationError(
                "Fermeture de modèle inattendue"
            )

        index += 1

    raise PublicationError("Modèle principal non fermé")


def extract_parameter(text: str, parameter: str) -> str:
    matches = [
        span
        for span in _main_template_parameter_spans(text)
        if span.name == parameter
    ]

    if len(matches) != 1:
        raise PublicationError(
            f"Le paramètre |{parameter}= doit apparaître exactement "
            f"une fois ; trouvé : {len(matches)}"
        )

    span = matches[0]

    return text[
        span.value_start:span.value_end
    ].rstrip(" \t\r\n")


def replace_parameter(
    text: str,
    parameter: str,
    value: str,
    *,
    insert_if_missing: bool = False,
) -> str:
    matches = [
        span
        for span in _main_template_parameter_spans(text)
        if span.name == parameter
    ]

    if len(matches) == 0 and insert_if_missing:
        close = _main_template_close_index(text)
        clean = value.rstrip(" \t\r\n")

        if close > 0 and text[close - 1] in "\r\n":
            insertion = f"|{parameter}={clean}\n"
        else:
            insertion = f"\n|{parameter}={clean}\n"

        return text[:close] + insertion + text[close:]

    if len(matches) != 1:
        raise PublicationError(
            f"Le paramètre |{parameter}= doit apparaître exactement "
            f"une fois ; trouvé : {len(matches)}"
        )

    span = matches[0]
    old_value = text[span.value_start:span.value_end]
    suffix = old_value[
        len(old_value.rstrip(" \t\r\n")):
    ]
    clean = value.rstrip(" \t\r\n")

    return (
        text[:span.value_start]
        + clean
        + suffix
        + text[span.value_end:]
    )

def remove_parameter(text: str, parameter: str) -> str:
    """Omit one optional named parameter while preserving surrounding bytes."""
    matches = [span for span in _main_template_parameter_spans(text) if span.name == parameter]
    if not matches:
        return text
    if len(matches) != 1:
        raise PublicationError(f"Paramètre {parameter} ambigu")
    span = matches[0]
    start = text.rfind("|", 0, span.value_start)
    if start < 0:
        raise PublicationError(f"Paramètre {parameter} illisible")
    return text[:start] + text[span.value_end:]


def editorial_title_move_summary(row: Mapping[str, Any]) -> str:
    prefix = "/* Titles */ " if row.get("edit_summary_format") == "sectioned" else ""
    return prefix + "Canonical title correction: " + row["title_edit"]["note"]


def editorial_delta_edit_summary(before: str, after: str, row: Mapping[str, Any]) -> str:
    """Describe the actual live diff using the ordinary relation summary rules."""
    from wikidebia_update import (
        _removed_relation_targets, _relation_title_events, _title_event_key, _relation_target_key,
        relation_diff_edit_summary, content_diff_edit_summary, changed_top_level_parameters,
        sectioned_content_diff_edit_summary,
    )
    page_type = row["page_type"]
    sectioned = row.get("edit_summary_format") == "sectioned"
    if row.get("language") == "fr":
        prefix = "/* Lien interlangue */ " if sectioned else ""
        return prefix + "Actualisation du lien interlangue après renommage anglais"
    changed = set(changed_top_level_parameters(before, after, "en", page_type))
    reference_edits = row.get("reference_edits") or {}
    reference_count = sum(len(edit["replacements"]) for field, edit in reference_edits.items()
                          if field in changed and field != "quotes")
    quote_count = len(reference_edits.get("quotes", {}).get("replacements", [])) if "quotes" in changed else 0
    added_count = sum(len(edit.get("additions", [])) for field, edit in reference_edits.items() if field in changed)
    removed_count = sum(len(edit.get("removals", [])) for field, edit in reference_edits.items() if field in changed)
    metadata_fields = sorted({item["parameter"] for field, edit in reference_edits.items()
                              if field in changed for item in edit.get("metadata_replacements", [])
                              if item["old"] != item["new"]})
    def with_reference_detail(summary):
        parts = []
        if reference_count:
            parts.append(f"Corrected {reference_count} reference URL" + ("s" if reference_count != 1 else ""))
        if quote_count:
            parts.append(f"Corrected {quote_count} quotation source URL" + ("s" if quote_count != 1 else ""))
        if metadata_fields:
            parts.append("Corrected reference metadata (" + ", ".join(metadata_fields) + ")")
        if added_count:
            parts.append(f"Added {added_count} reviewed reference" + ("s" if added_count != 1 else ""))
        if removed_count:
            parts.append(f"Removed {removed_count} reference" + ("s" if removed_count != 1 else "") + " at explicit request")
        if sectioned and summary.startswith("/* ") and " */ " in summary:
            prefix, body = summary.split(" */ ", 1)
            return prefix + " */ " + "; ".join([*parts, body])
        return "; ".join([*parts, summary])

    renames = {_relation_target_key(dep["old_title"]): _relation_target_key(dep["new_title"])
               for dep in row.get("link_retargets") or []}
    removed = _removed_relation_targets(before, after, "en", page_type, renames)
    events = _relation_title_events(before, after, "en", page_type, renames)
    if not removed and not events:
        if not sectioned:
            return with_reference_detail(content_diff_edit_summary(before, after, "en", page_type))
        reasons = {field: str(edit.get("note") or "").strip()
                   for edits in (row.get("text_edits") or {}, reference_edits)
                   for field, edit in edits.items() if field in changed and edit.get("note")}
        # A single reviewed field may reuse its recorded page-level motive.
        if len(changed) == 1 and not reasons and row.get("review_note"):
            reasons[next(iter(changed))] = str(row["review_note"]).strip()
        return with_reference_detail(sectioned_content_diff_edit_summary(
            before, after, "en", page_type, reasons,
        ))
    reason = str(((row.get("relation_edits") or {}).get("review") or {}).get("note") or "").strip()
    if not reason and renames and not removed:
        reason = "Reviewed canonical title correction"
    if not reason:
        raise PublicationError("Motif de correction relationnelle absent")
    context = {
        "renames": renames,
        "reasons": {field: {title: reason for title in counts} for field, counts in removed.items()},
        "title_reasons": {_title_event_key(event): reason for event in events},
        **({"sectioned_comment": True} if sectioned else {}),
    }
    return with_reference_detail(relation_diff_edit_summary(before, after, "en", page_type, context))


def _same_work_relation_desired_text(decision, local_text, remote_text, page_type):
    from wikidebia_update import UpdateError, same_work_relation_overlay
    try:
        desired = same_work_relation_overlay(local_text, remote_text, page_type, decision)
    except UpdateError as exc:
        raise PageRevisionConflict(str(exc)) from exc
    if sha_text(desired) != decision.get("proposed_sha256"):
        raise PageRevisionConflict("Correction relationnelle distante divergente du plan")
    return desired


@dataclass
class PageAction:
    operation_id: str
    kind: str
    language: str
    page_id: str
    page_type: str
    title: str
    source_path: str
    parameter: str | None
    local_file_sha256: str
    local_target_sha256: str
    remote_revision_id: int | None
    remote_sha256: str | None
    remote_target_sha256: str | None
    desired_sha256: str | None
    classification: str
    operation: str
    edit_summary: str = ""
    change_tags: list[str] | None = None
    note: str | None = None


class Adapter(Protocol):
    def open_language(self, language: str, expected_user: str) -> None: ...
    def open_language_read_only(self, language: str) -> None: ...
    def close_language(self) -> None: ...
    def assert_identity(self, expected_user: str) -> None: ...
    def available_change_tags(self) -> set[str]: ...
    def spam_blacklist_matches(self, urls: list[str]) -> set[str]: ...
    def read_pages(self, titles: list[str]) -> dict[str, tuple[bool, int | None, str]]: ...
    def read_page(self, title: str) -> tuple[bool, int | None, str]: ...
    def read_revision(self, title: str, revision_id: int) -> dict[str, Any] | None: ...
    def write_page(
        self,
        *,
        title: str,
        text: str,
        summary: str,
        tags: list[str],
        expected_user: str,
        create_only: bool,
        base_revision_id: int | None,
    ) -> int: ...


class PywikibotAdapter:
    def __init__(
        self,
        family: str,
        codes: dict[str, str],
        pywikibot_dir: str | Path,
        family_file: str | Path | None = None,
    ) -> None:
        self.family = family
        self.codes = codes
        self.pywikibot_dir = Path(pywikibot_dir).expanduser().resolve()
        self.family_file = (
            Path(family_file).expanduser().resolve()
            if family_file
            else (DEFAULT_FAMILY_DIR / f"{family}_family.py").resolve()
        )
        self.site: Any | None = None

    def _prepare_environment(self, language: str | None = None, *, read_only: bool = False) -> None:
        config_path = self.pywikibot_dir / "user-config.py"
        if self.pywikibot_dir.is_dir() and config_path.is_file():
            os.environ["PYWIKIBOT_DIR"] = str(self.pywikibot_dir)
            os.environ.pop("PYWIKIBOT_NO_USER_CONFIG", None)
            return

        # Codex managed environments inject BotPassword credentials as
        # variables.  Pywikibot can then be configured entirely in memory by
        # _register_family/_configure_managed_username/_login; requiring the
        # Debian server's private user-config.py would wrongly force an SSH
        # dependency and encourage copying credentials out of the environment.
        managed_variables = () if language is None else (
            f"WIKIDEBIA_{language.upper()}_BOT_USERNAME",
            f"WIKIDEBIA_{language.upper()}_BOT_PASSWORD",
        )
        managed_values = [bool(os.environ.get(name)) for name in managed_variables]
        if any(managed_values) and not all(managed_values):
            missing = [name for name in managed_variables if not os.environ.get(name)]
            raise PublicationError(
                "Identifiants Pywikibot gérés incomplets : " + ", ".join(missing)
            )
        if read_only or (managed_values and all(managed_values)):
            os.environ.pop("PYWIKIBOT_DIR", None)
            os.environ["PYWIKIBOT_NO_USER_CONFIG"] = "2"
            return

        if not self.pywikibot_dir.is_dir():
            raise PublicationError(f"Dossier Pywikibot introuvable : {self.pywikibot_dir}")
        raise PublicationError(
            f"user-config.py absent dans : {self.pywikibot_dir}; "
            "dans un environnement géré, utilisez les variables "
            f"WIKIDEBIA_{str(language or 'FR').upper()}_BOT_USERNAME/PASSWORD"
        )

    def _register_family(self, pywikibot: Any) -> None:
        family_files = getattr(getattr(pywikibot, "config", None), "family_files", None)
        if family_files is None:
            raise PublicationError("Configuration des familles Pywikibot indisponible")
        if self.family not in family_files:
            if not self.family_file.is_file():
                raise PublicationError(f"Fichier de famille introuvable : {self.family_file}")
            family_files[self.family] = str(self.family_file)

    def _configure_access_header(self, pywikibot: Any) -> None:
        """Forward the managed Wikidebates access secret to Cloudflare.

        Managed environment secrets exposed as variables are not converted to
        HTTP headers automatically.  Keep this opt-in limited to the custom
        Wikidebates family and never log the value.
        """
        if self.family != "wikidebates":
            return
        access_token = os.environ.get("WIKIDEBIA_API_TOKEN")
        if not access_token:
            return
        config = getattr(pywikibot, "config", None)
        if config is None:
            raise PublicationError("Configuration Pywikibot indisponible")
        headers = dict(getattr(config, "extra_headers", {}) or {})
        headers["X-Wikidebia-Access"] = access_token
        config.extra_headers = headers

    def _configure_managed_username(self, pywikibot: Any, language: str, expected_user: str) -> None:
        """Load a managed BotPassword login name without weakening identity checks."""
        variable = f"WIKIDEBIA_{language.upper()}_BOT_USERNAME"
        login_name = os.environ.get(variable)
        if not login_name:
            return
        main_username = login_name.partition("@")[0]
        if not main_username or main_username != expected_user:
            raise IdentityError(
                f"Le compte principal de {variable} ne correspond pas à l’identité attendue {expected_user!r}"
            )
        config = getattr(pywikibot, "config", None)
        usernames = getattr(config, "usernames", None)
        if usernames is None:
            raise PublicationError("Configuration des identités Pywikibot indisponible")
        usernames.setdefault(self.family, {})[self.codes[language]] = main_username

    # Pywikibot has a SINGLE process-wide requests.Session and cookie jar.
    # Wikidebates FR/EN set cookies for .wikidebates.org with the same names;
    # logging into EN replaces the FR session.  A separate cookie jar is
    # required for each wiki, including during Pywikibot's cookie-only login.
    _wikidebates_cookie_jars: dict[tuple[str, str], Any] = {}

    def _activate_site_cookies(self, pywikibot: Any, language: str) -> None:
        if self.family != "wikidebates":
            return
        http = pywikibot.comms.http
        key = (str(self.pywikibot_dir), self.codes[language])
        jar = self._wikidebates_cookie_jars.get(key)
        if jar is None:
            # Separate files too: loading Pywikibot's default ChatGPT cookie
            # file would reintroduce already-shared cross-wiki cookies.
            # The username includes the wiki code only in the local filename;
            # it does not change the remote MediaWiki account.
            class SiteCookieJar(http.PywikibotCookieJar):
                def load(self, user: str = "", *args: Any, **kwargs: Any) -> None:
                    scoped_user = f"{user}-wikidebates-{language}"
                    super().load(scoped_user, *args, **kwargs)

            jar = SiteCookieJar()
            self._wikidebates_cookie_jars[key] = jar
        # Both references must change together. Pywikibot accesses cookie_jar
        # to load/save, and Requests uses session.cookies on HTTP requests.
        http.cookie_jar = jar
        http.session.cookies = jar

    def _login(self, pywikibot: Any, language: str, expected_user: str) -> None:
        """Authenticate with a managed BotPassword without persisting its value."""
        username_variable = f"WIKIDEBIA_{language.upper()}_BOT_USERNAME"
        password_variable = f"WIKIDEBIA_{language.upper()}_BOT_PASSWORD"
        login_name = os.environ.get(username_variable)
        password = os.environ.get(password_variable)
        if not login_name and not password:
            config = getattr(pywikibot, "config", None)
            usernames = getattr(config, "usernames", {}) if config is not None else {}
            family_users = usernames.get(self.family, {}) if isinstance(usernames, dict) else {}
            configured = family_users.get(self.codes[language]) or family_users.get("*")
            if not configured:
                raise PublicationError(
                    "Identité d’écriture absente : configurez "
                    f"{username_variable} et {password_variable}, ou une identité Pywikibot "
                    f"pour {self.family}:{self.codes[language]}"
                )
            self.site.login()
            return
        if not login_name or not password:
            missing = username_variable if not login_name else password_variable
            raise PublicationError(f"Secret d’authentification incomplet : {missing} absent")
        main_username = login_name.partition("@")[0]
        if not main_username or main_username != expected_user:
            raise IdentityError(
                f"Le compte principal de {username_variable} ne correspond pas à l’identité attendue {expected_user!r}"
            )

        original_manager = pywikibot.login.ClientLoginManager

        class ManagedClientLoginManager(original_manager):
            def __init__(self, *args: Any, **kwargs: Any) -> None:
                kwargs["password"] = password
                super().__init__(*args, **kwargs)
                self.login_name = login_name

        pywikibot.login.ClientLoginManager = ManagedClientLoginManager
        try:
            self.site.login()
        finally:
            pywikibot.login.ClientLoginManager = original_manager

    def open_language(self, language: str, expected_user: str) -> None:
        self._prepare_environment(language)
        import pywikibot
        self._configure_access_header(pywikibot)
        self._register_family(pywikibot)
        self._configure_managed_username(pywikibot, language, expected_user)
        self._activate_site_cookies(pywikibot, language)
        self.site = pywikibot.Site(code=self.codes[language], fam=self.family)
        # Pywikibot may return a cached Site with an expired server session.
        # Calling logout() here requires a valid CSRF token even when the
        # remote API now sees an anonymous user, and can prevent re-login.
        # login() already reuses valid cookies or authenticates again; retain
        # the strict identity assertion rather than invalidating the session.
        self._login(pywikibot, language, expected_user)
        self.assert_identity(expected_user)

    def open_language_read_only(self, language: str) -> None:
        """Open a public wiki without requiring publication credentials.

        Audits and recovery checks must be able to compare immutable evidence
        with the live wiki even when BotPassword credentials are intentionally
        unavailable.  The managed access header remains configured, but this
        path never logs in and therefore cannot accidentally authorize writes.
        """
        self._prepare_environment(language, read_only=True)
        import pywikibot
        self._configure_access_header(pywikibot)
        self._register_family(pywikibot)
        self._activate_site_cookies(pywikibot, language)
        self.site = pywikibot.Site(code=self.codes[language], fam=self.family)

    def close_language(self) -> None:
        # BotPassword credentials and cookies live only in this process.  A
        # remote logout adds no publication safety, and MediaWiki logout calls
        # can block indefinitely after a long write run.  Dropping the Site
        # object closes our local session without introducing a fallible remote
        # operation after all page revisions have already been verified.
        self.site = None

    def assert_identity(self, expected_user: str) -> None:
        actual = None if self.site is None else self.site.user()
        if actual != expected_user:
            raise IdentityError(f"Compte actif inattendu : {actual!r}")

    def available_change_tags(self) -> set[str]:
        if self.site is None:
            raise PublicationError("Site non ouvert")
        tags: set[str] = set()
        continuation: dict[str, Any] = {}
        while True:
            data = self.site.simple_request(
                action="query",
                list="tags",
                tglimit="max",
                tgprop="active|defined",
                **continuation,
            ).submit()
            for row in ((data.get("query") or {}).get("tags") or []):
                if row.get("name") and ("active" in row or row.get("active") is True):
                    tags.add(str(row["name"]))
            if not data.get("continue"):
                break
            continuation = data["continue"]
        return tags

    def spam_blacklist_matches(self, urls: list[str]) -> set[str]:
        """Return MediaWiki SpamBlacklist matches for the proposed URLs."""
        if self.site is None:
            raise PublicationError("Site non ouvert")
        matches: set[str] = set()
        for index in range(0, len(urls), 50):
            data = self.site.simple_request(
                action="spamblacklist", url=urls[index:index + 50],
            ).submit()
            matches.update(str(value) for value in ((data.get("spamblacklist") or {}).get("matches") or []))
        return matches

    def read_page(self, title: str) -> tuple[bool, int | None, str]:
        if self.site is None:
            raise PublicationError("Site non ouvert")
        import pywikibot
        page = pywikibot.Page(self.site, title)
        if not page.exists():
            return False, None, ""
        return True, int(page.latest_revision_id), page.text

    def read_pages(self, titles: list[str]) -> dict[str, tuple[bool, int | None, str]]:
        """Read a stable planning snapshot with at most one request per 50 titles."""
        if self.site is None:
            raise PublicationError("Site non ouvert")
        requested = list(dict.fromkeys(str(title) for title in titles if str(title)))
        result: dict[str, tuple[bool, int | None, str]] = {}
        for index in range(0, len(requested), 50):
            batch = requested[index:index + 50]
            data = self.site.simple_request(
                action="query",
                prop="revisions",
                titles="|".join(batch),
                rvprop="ids|content",
                rvslots="main",
            ).submit()
            query = data.get("query") or {}
            normalized = {
                str(row.get("from")): str(row.get("to"))
                for row in (query.get("normalized") or [])
                if row.get("from") and row.get("to")
            }
            raw_pages = query.get("pages") or {}
            pages = raw_pages.values() if isinstance(raw_pages, dict) else raw_pages
            by_title = {str(row.get("title") or ""): row for row in pages}
            for title in batch:
                row = by_title.get(normalized.get(title, title))
                if row is None:
                    raise PublicationError(f"Réponse MediaWiki incomplète pour la page : {title}")
                if "missing" in row or int(row.get("pageid", 0) or 0) < 0:
                    result[title] = (False, None, "")
                    continue
                revisions = row.get("revisions") or []
                if not revisions:
                    raise PublicationError(f"Révisions MediaWiki absentes pour une page existante : {title}")
                revision = revisions[0]
                slot = (revision.get("slots") or {}).get("main") or {}
                text = slot.get("content", slot.get("*", revision.get("*", "")))
                result[title] = (True, int(revision["revid"]), str(text or ""))
        return result

    def read_page_revisions(self, titles: list[str]) -> dict[str, tuple[bool, int | None]]:
        """Read only existence and latest revision IDs, without page content."""
        if self.site is None:
            raise PublicationError("Site non ouvert")
        requested = list(dict.fromkeys(str(title) for title in titles if str(title)))
        result: dict[str, tuple[bool, int | None]] = {}
        for index in range(0, len(requested), 50):
            batch = requested[index:index + 50]
            data = self.site.simple_request(
                action="query", prop="revisions", titles="|".join(batch), rvprop="ids",
            ).submit()
            query = data.get("query") or {}
            normalized = {str(row.get("from")): str(row.get("to")) for row in (query.get("normalized") or []) if row.get("from") and row.get("to")}
            raw_pages = query.get("pages") or {}
            pages = raw_pages.values() if isinstance(raw_pages, dict) else raw_pages
            by_title = {str(row.get("title") or ""): row for row in pages}
            for title in batch:
                row = by_title.get(normalized.get(title, title))
                if row is None:
                    raise PublicationError(f"Réponse MediaWiki incomplète pour la page : {title}")
                if "missing" in row or int(row.get("pageid", 0) or 0) < 0:
                    result[title] = (False, None)
                else:
                    revisions = row.get("revisions") or []
                    if not revisions:
                        raise PublicationError(f"Révisions MediaWiki absentes pour une page existante : {title}")
                    result[title] = (True, int(revisions[0]["revid"]))
        return result

    def read_revision(self, title: str, revision_id: int) -> dict[str, Any] | None:
        if self.site is None:
            raise PublicationError("Site non ouvert")
        data = self.site.simple_request(
            action="query",
            prop="revisions",
            revids=int(revision_id),
            rvprop="ids|content|comment|tags|user|timestamp",
            rvslots="main",
        ).submit()
        for page in ((data.get("query") or {}).get("pages") or {}).values():
            revisions = page.get("revisions") or []
            if not revisions:
                continue
            revision = revisions[0]
            slot = (revision.get("slots") or {}).get("main") or {}
            return {
                "revision_id": int(revision.get("revid", revision_id)),
                "parent_id": int(revision.get("parentid", 0) or 0),
                # Extra identity evidence for the opt-in quote resume gate.
                # Do not confuse the compatibility defaults above with an
                # explicit parent/revision identity returned by MediaWiki.
                "page_id": page.get("pageid"),
                "title": page.get("title"),
                "timestamp": str(revision.get("timestamp") or ""),
                "revision_identity_complete": (
                    type(page.get("pageid")) is int and page["pageid"] > 0
                    and isinstance(page.get("title"),str) and bool(page["title"])
                    and type(revision.get("revid")) is int and revision["revid"] > 0
                    and type(revision.get("parentid")) is int and revision["parentid"] >= 0
                    and bool(revision.get("timestamp"))
                ),
                "user": str(revision.get("user") or ""),
                "text": slot.get("content", slot.get("*", revision.get("*", ""))),
                "summary": revision.get("comment", "") or "",
                "tags": list(revision.get("tags") or []),
            }
        return None

    def write_page(
        self,
        *,
        title: str,
        text: str,
        summary: str,
        tags: list[str],
        expected_user: str,
        create_only: bool,
        base_revision_id: int | None,
    ) -> int:
        if self.site is None:
            raise PublicationError("Site non ouvert")
        self.assert_identity(expected_user)
        parameters: dict[str, Any] = {
            "action": "edit",
            "title": title,
            "text": text,
            "summary": summary,
            "bot": 1,
            "assert": "user",
            "assertuser": expected_user,
            "md5": hashlib.md5(text.encode("utf-8")).hexdigest(),
        }
        if tags:
            parameters["tags"] = "|".join(tags)
        if create_only:
            parameters["createonly"] = 1
        else:
            if base_revision_id is None:
                raise RevisionConflict("baserevid absent pour une modification")
            parameters["baserevid"] = int(base_revision_id)
            parameters["nocreate"] = 1
        parameters["token"] = self.site.tokens["csrf"]
        try:
            data = self.site.simple_request(**parameters).submit()
        except Exception as exc:
            # MediaWiki definitively rejected this edit. Do not classify
            # identity, permission-wide, transport or uncertain write failures
            # as local conflicts.
            code = getattr(exc, "code", None)
            if code in {"editconflict", "articleexists", "pagedeleted", "missingtitle",
                        "protectedpage", "protectedtitle", "invalidtitle",
                        "titleblacklist-forbidden", "titleblacklist-forbidden-edit"}:
                raise PageRevisionConflict(f"Refus MediaWiki {code} : {title}", api_code=code) from exc
            raise
        return int(data["edit"]["newrevid"])


class GenericPublisher:
    def __init__(self, config: dict[str, Any], adapter: Adapter, config_path: Path,
                 *, _progressive_batch: dict[str, Any] | None = None) -> None:
        self.config = config
        self.adapter = adapter
        self.config_path = config_path.resolve()
        self.project_root = Path(config.get("project_root") or Path.cwd()).expanduser().resolve()
        self.root = self._resolve(config["corpus_root"])
        self.manifest_path = self.root / str(config.get("manifest_file", "manifest.json"))
        if not self.manifest_path.is_file():
            raise PublicationError(f"Manifest introuvable : {self.manifest_path}")
        self.manifest = self._load_manifest()
        self.operation = dict(config["operation"])
        self.publication_profile = str(config.get("publication_profile") or LEGACY_PROFILE)
        self.languages = tuple(self.operation.get("languages") or config.get("languages") or ())
        self.tags = list(config.get("change_tags") or ["chatgpt"])
        self.translation_tag = str(config.get("translation_change_tag") or "translated-fr")
        self.publication_url_replacements = list(config.get("publication_url_replacements") or [])
        logs_dir = self._resolve(config["logs_dir"])
        operation_id = str(self.operation.get("id") or self.operation.get("kind") or "publication")
        self.log_path = logs_dir / f"{operation_id}.jsonl"
        self._tag_cache: dict[str, set[str]] = {}
        self._registry_cache: dict[str, Any] | None | bool = False
        self._progress_io_lock = threading.Lock()
        self._progressive_batch = _progressive_batch
        self._progressive_report = None
        if _progressive_batch is not None or (self.manifest.get("publication_scope") or {}).get("kind") == "progressive_local_projection":
            from wikidebia_render import progressive_planner_report, RenderError
            try:
                self._progressive_report = progressive_planner_report(
                    self.project_root, self.root, self.manifest, _progressive_batch)
            except (RenderError, ValueError, OSError, KeyError, TypeError) as exc:
                raise PublicationError(str(exc)) from exc
        self._validate_configuration()

    def _load_manifest(self):
        return json.loads(self.manifest_path.read_text(encoding="utf-8"))

    def _resolve(self, value: str | Path) -> Path:
        path = Path(value).expanduser()
        return path.resolve() if path.is_absolute() else (self.project_root / path).resolve()

    def _english_translation_status(self) -> str:
        return str(((self.manifest.get("translation_status") or {}).get("en") or "pending"))

    def _english_translation_deferred(self) -> bool:
        return self._english_translation_status() == "deferred"

    def _translation_scope_ready(self) -> bool:
        if self._classification_delta():
            return False
        return (self._english_translation_status() in {"ready", "published"}
                or getattr(self, "_progressive_report", None) is not None)

    def _is_new_english_translation_page(self, row: dict[str, Any]) -> bool:
        return (
            str(row.get("language") or "") == "en"
            and str(row.get("page_origin") or "new") == "new"
            and self.operation.get("kind") == "full_page"
            and self._translation_scope_ready()
        )

    def _remote_content_text(self, language: str, text: str) -> str:
        """Apply explicit, signed compatibility rewrites to remote content.

        The release corpus remains byte-for-byte immutable.  Rewrites belong to
        the publication operation and therefore participate in the config and
        desired-content fingerprints recorded by the publication plan.
        """
        result = text
        for index, replacement in enumerate(
            self.operation.get("remote_content_replacements") or []
        ):
            if not isinstance(replacement, dict):
                raise PublicationError(
                    f"Remplacement de contenu distant invalide à l'index {index}"
                )
            source = str(replacement.get("from") or "")
            target = str(replacement.get("to") or "")
            languages = [
                str(value) for value in (replacement.get("languages") or [])
            ]
            if not source or not target or source == target:
                raise PublicationError(
                    f"Remplacement de contenu distant incomplet à l'index {index}"
                )
            if languages and language not in languages:
                continue
            result = result.replace(source, target)
        return result

    def _verified_existing_translation_creation(
        self,
        *,
        row: dict[str, Any],
        title: str,
        revision_id: int,
        remote_text: str,
        summary: str,
        tags: list[str],
    ) -> bool:
        if not self._is_new_english_translation_page(row):
            return True
        # A deferred quotation is an update to a page already created by
        # this Work, not another first creation. The final planner derives
        # this decision from completed lots and the existing published state.
        decision = (self.operation.get("approved_existing_updates") or {}).get(row.get("page_id")) or {}
        if decision.get("decision") in {"same_work_deferred_quote_completion", "same_work_deferred_quote_reuse",
                                        "same_work_relation_retarget", "same_work_relation_reuse"}:
            kind = decision["decision"]
            return (
                row.get("page_type") in ({"argument", "debate"} if kind.startswith("same_work_relation_") else {"argument"})
                and decision.get("page_id") == row.get("page_id")
                and decision.get("title") == title
                and decision.get("observed_revision_id") == revision_id
                and decision.get("observed_sha256") == sha_text(remote_text)
                and bool(decision.get("previous_lot_receipt_sha256"))
                and (bool(decision.get("added_citation_ids"))
                     if kind == "same_work_deferred_quote_completion"
                     else bool(decision.get("relation_retargets"))
                     if kind == "same_work_relation_retarget"
                     else decision.get("proposed_sha256") == decision.get("observed_sha256"))
            )
        observed = self.adapter.read_revision(title, revision_id)
        if not observed:
            return False
        expected_user = self._site("en")[1]
        return (
            int(observed.get("parent_id", -1)) == 0
            and str(observed.get("user") or "") == expected_user
            and sha_text(str(observed.get("text", ""))) == sha_text(remote_text)
            and mediawiki_summary_matches(summary, str(observed.get("summary") or ""))
            and all(tag in (observed.get("tags") or []) for tag in tags)
        )

    def _classification_delta(self) -> bool:
        return (getattr(self, "manifest", {}).get("publication_scope") or {}).get("kind") in {
            "existing_english_classification_delta", "existing_english_editorial_delta",
        }

    def _validate_configuration(self) -> None:
        # kit_version is producer provenance only. Compatibility is governed by
        # the schemas/capabilities consumed below. Historical config value "2"
        # therefore remains readable without a release-number gate.
        if self.manifest.get("debate_id") != self.config.get("debate_id"):
            raise PublicationError("debate_id divergent entre la configuration et le manifeste")
        validator = self.config.get("validator") or {}
        # required_version is retained as provenance for historical configs;
        # the executed validator is accepted by report schema/capability.
        classification = self._classification_delta()
        if classification or "editorial-delta" in (validator.get("scopes") or []):
            allowed = {"id", "kind", "languages", "page_types", "page_type_order",
                       "source_path_field", "create_missing", "update_existing", "edit_summaries"}
            french_retargets = any(row.get("language") == "fr" for row in self.manifest.get("pages") or [])
            expected_languages = ("en", "fr") if french_retargets else ("en",)
            if (not classification or self.manifest.get("global_status") != "editorial_delta"
                    or self.languages != expected_languages or self.publication_profile not in DIRECT_PROFILES
                    or (french_retargets and (self.manifest.get("publication_scope") or {}).get("editorial_scope") == "en")
                    or self.operation.get("id") != "workflow_editorial_update_en"
                    or self.operation.get("kind") != "full_page"
                    or self.operation.get("source_path_field", "file_path") != "file_path"
                    or self.operation.get("create_missing") is not False
                    or self.operation.get("update_existing") is not True
                    or set(self.operation) - allowed
                    or self.config.get("remote_title_overrides") or self.publication_url_replacements
                    or validator.get("scopes") != ["editorial-delta"]
                    or self._english_translation_status() != "published"):
                raise PublicationError("La validation différentielle est réservée aux corrections éditoriales de pages anglaises existantes")
        if self.publication_profile in DIRECT_PROFILES and not classification:
            scopes = {str(value) for value in (validator.get("scopes") or [])}
            missing_scopes = sorted(REQUIRED_DIRECT_SCOPES - scopes)
            if missing_scopes:
                raise PublicationError(
                    "Portées obligatoires du validateur absentes : " + ", ".join(missing_scopes)
                )
        if self.tags != ["chatgpt"]:
            raise PublicationError("La balise obligatoire doit être exactement : chatgpt")
        if not self.languages:
            raise PublicationError("Aucune langue sélectionnée")
        for entry in self.publication_url_replacements:
            if (not isinstance(entry, dict) or entry.get("owner_approved") is not True
                    or str(entry.get("language") or "") not in self.languages
                    or not str(entry.get("page_id") or "").strip()
                    or not str(entry.get("old_url") or "").startswith(("http://", "https://"))
                    or not str(entry.get("new_url") or "").startswith(("http://", "https://"))
                    or entry.get("old_url") == entry.get("new_url")
                    or len(str(entry.get("reason") or "").strip()) < 24
                    or not re.fullmatch(r"[a-f0-9]{64}", str(entry.get("authorization_receipt_sha256") or ""))):
                raise PublicationError("Substitution d’URL de publication invalide")
        if getattr(self, "_progressive_report", None) is not None:
            if (self.languages != ("en",) or self.operation.get("kind") != "full_page"
                    or self.operation.get("id") != "workflow_final_publish_en"
                    or self.publication_profile not in DIRECT_PROFILES):
                raise PublicationError("Le lot progressif ne permet que le plan anglais final")
        elif self._english_translation_deferred() and "en" in self.languages:
            raise PublicationError("La portée anglaise est interdite tant que translation_status.en vaut deferred")
        sites = self.config.get("sites") or {}
        summaries = self.operation.get("edit_summaries") or {}
        for language in self.languages:
            site = sites.get(language) or {}
            if not str(site.get("code") or "").strip():
                raise PublicationError(f"Code de site absent pour {language}")
            if not str(site.get("expected_user") or "").strip():
                raise PublicationError(f"expected_user absent pour {language}")
            if not str(summaries.get(language) or "").strip():
                raise PublicationError(f"Résumé de modification absent pour {language}")
        if self.publication_profile not in {*DIRECT_PROFILES, LEGACY_PROFILE}:
            raise PublicationError(
                "publication_profile doit être norm_1_2_direct_interlanguage, norm_1_2_deferred_translation ou legacy"
            )
        kind = self.operation.get("kind")
        if kind not in {"full_page", "parameter_update"}:
            raise PublicationError("operation.kind doit être full_page ou parameter_update")
        if kind == "full_page":
            configured_order = list(self.operation.get("page_type_order") or [])
            if "debate" in configured_order and "argument" in configured_order:
                if configured_order.index("debate") > configured_order.index("argument"):
                    raise PublicationError(
                        "page_type_order doit placer debate avant argument dans chaque langue"
                    )
        # Validate publication-layer rewrites before any remote connection.  The
        # actual application is deterministic and is covered by the signed plan.
        self._remote_content_text(self.languages[0], "")
        if kind == "parameter_update":
            parameters = self.operation.get("parameters") or {}
            for language in self.languages:
                if not str(parameters.get(language) or "").strip():
                    raise PublicationError(f"Paramètre cible absent pour {language}")
            if self.operation.get("create_missing") is True:
                raise PublicationError("parameter_update ne peut pas créer une page absente")
            if (
                self.publication_profile in DIRECT_PROFILES
                and any(str(parameters.get(language) or "") == "interlangue" for language in self.languages)
            ):
                if self._english_translation_deferred():
                    raise PublicationError(
                        "La mise à jour séparée de |interlangue= n'est autorisée qu'après sortie du mode deferred."
                    )
        requirements = self.config.get("manifest_requirements") or {}
        for field, expected in requirements.items():
            actual = dotted_get(self.manifest, field)
            if actual != expected:
                raise PublicationError(
                    f"Exigence de manifeste divergente pour {field} : {actual!r} au lieu de {expected!r}"
                )

    def _prepare_logging(self) -> None:
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        probe = self.log_path.parent / ".wikidebia_write_probe"
        try:
            probe.write_text("ok\n", encoding="utf-8")
            probe.unlink()
        except OSError as exc:
            raise PublicationError(f"Répertoire de journaux inaccessible : {exc}") from exc

    def _log(self, event: dict[str, Any]) -> None:
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        with self.log_path.open("a", encoding="utf-8", newline="\n") as stream:
            stream.write(json.dumps(event, ensure_ascii=False, sort_keys=True) + "\n")

    def _progress_path(self) -> Path:
        return self.log_path.with_name(self.log_path.stem + "-progress.json")

    def _load_progress(self, plan: dict[str, Any]) -> dict[tuple[str, str], str]:
        path = self._progress_path()
        if not path.is_file():
            return {}
        try:
            value = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}
        unsigned = dict(value)
        claimed = unsigned.pop("checkpoint_sha256", None)
        if claimed != sha_object(unsigned) or value.get("plan_sha256") != plan.get("plan_sha256"):
            return {}
        return {
            (str(row["language"]), str(row["page_id"])): str(row["result"])
            for row in value.get("completed") or []
        }

    def _write_progress(
        self, plan: dict[str, Any], progress: dict[tuple[str, str], str], status: str,
        *, phase: str, total_count: int, current_action: dict[str, Any] | None = None,
        failed_action: dict[str, Any] | None = None, error: Exception | None = None,
        deferred_actions: list[dict[str, Any]] | None = None,
        emit: bool = False,
    ) -> None:
        with self._progress_io_lock:
            value: dict[str, Any] = {
                "schema": "wikidebia-publication-progress-1.0",
                "schema_version": "1.0",
                "debate_id": self.config["debate_id"],
                "operation_id": self.operation["id"],
                "plan_sha256": plan["plan_sha256"],
                "phase": phase,
                "status": status,
                "completed_count": len(progress),
                "total_count": total_count,
                "updated_at": dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat(),
                "completed": [
                    {"language": language, "page_id": page_id, "result": result}
                    for (language, page_id), result in sorted(progress.items())
                ],
            }
            action = current_action or failed_action
            if action is not None:
                value["current"] = {
                    "language": action.get("language"),
                    "page_id": action.get("page_id"),
                    "operation": action.get("operation"),
                }
            if failed_action is not None:
                value["failed_action"] = {
                    "language": failed_action.get("language"),
                    "page_id": failed_action.get("page_id"),
                    "operation": failed_action.get("operation"),
                }
            if error is not None:
                value["error_type"] = type(error).__name__
            if deferred_actions:
                value["deferred_actions"] = [
                    {"language": row["language"], "page_id": row["page_id"],
                     "operation": row["operation"]}
                    for row in deferred_actions
                ]
                value["deferred_count"] = len(deferred_actions)
            value["checkpoint_sha256"] = sha_object(value)
            self._atomic_write_progress(value)
        if emit:
            self._emit_progress(value)

    def _atomic_write_progress(self, value: dict[str, Any]) -> None:
        path = self._progress_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(path.suffix + ".tmp")
        temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
        os.replace(temporary, path)

    def _emit_progress(self, value: dict[str, Any]) -> None:
        current = value.get("current") if isinstance(value.get("current"), dict) else {}
        event = {
            "event": "wikidebia_progress",
            "debate_id": self.config["debate_id"],
            "phase": value.get("phase"),
            "status": value.get("status"),
            "completed_count": value.get("completed_count"),
            "total_count": value.get("total_count"),
            "language": current.get("language"),
            "operation": current.get("operation"),
            "page_id": current.get("page_id"),
            "updated_at": value.get("updated_at"),
        }
        if value.get("deferred_count"):
            event["deferred_count"] = value["deferred_count"]
        print(json.dumps(event, ensure_ascii=False, sort_keys=True), file=sys.stderr, flush=True)

    def _refresh_progress_heartbeat(self, plan: dict[str, Any]) -> None:
        emitted: dict[str, Any] | None = None
        with self._progress_io_lock:
            path = self._progress_path()
            if not path.is_file():
                return
            try:
                value = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                return
            unsigned = dict(value)
            claimed = unsigned.pop("checkpoint_sha256", None)
            if (
                claimed != sha_object(unsigned)
                or value.get("plan_sha256") != plan.get("plan_sha256")
                or value.get("operation_id") != self.operation.get("id")
                or value.get("status") != "running"
            ):
                return
            value["updated_at"] = dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat()
            value["heartbeat_count"] = int(value.get("heartbeat_count") or 0) + 1
            value["checkpoint_sha256"] = sha_object({
                key: item for key, item in value.items() if key != "checkpoint_sha256"
            })
            self._atomic_write_progress(value)
            emitted = value
        if emitted is not None:
            self._emit_progress(emitted)

    def _start_progress_heartbeat(self, plan: dict[str, Any]) -> tuple[threading.Event, threading.Thread] | None:
        interval = float(self.config.get("progress_heartbeat_seconds", 30))
        if interval <= 0:
            return None
        stop = threading.Event()

        def heartbeat() -> None:
            while not stop.wait(interval):
                try:
                    self._refresh_progress_heartbeat(plan)
                except Exception:
                    # A diagnostic heartbeat must not interrupt publication.
                    return

        thread = threading.Thread(
            target=heartbeat,
            name=f"wikidebia-progress-{self.config['debate_id']}",
            daemon=True,
        )
        thread.start()
        return stop, thread

    def _site(self, language: str) -> tuple[str, str]:
        site = self.config["sites"][language]
        return str(site["code"]), str(site["expected_user"])

    def _summary(self, language: str) -> str:
        return str(self.operation["edit_summaries"][language])

    def _french_source_title(self, page_id: str, page_type: str) -> str:
        matches = [
            row for row in (self.manifest.get("pages") or [])
            if str(row.get("language")) == "fr"
            and str(row.get("page_id")) == page_id
            and str(row.get("page_type") or "") == page_type
        ]
        if len(matches) != 1:
            raise PublicationError(
                f"Impossible de résoudre la page française source pour {page_type} {page_id}"
            )
        title = str(matches[0].get("canonical_title") or "").strip()
        if not title:
            raise PublicationError(
                f"Titre français source absent pour {page_type} {page_id}"
            )
        return title

    def _summary_for_page(self, language: str, page_id: str, page_type: str) -> str:
        if self._classification_delta():
            row = self._manifest_page(language, page_id)
            before = (self.root / row["baseline_path"]).read_text(encoding="utf-8")
            after = self._source_path(row).read_text(encoding="utf-8")
            return editorial_title_move_summary(row) if row.get("title_edit") else editorial_delta_edit_summary(before, after, row)
        completion = (self.operation.get("approved_existing_updates") or {}).get(page_id) or {}
        if language == "en" and completion.get("decision") == "same_work_relation_retarget":
            return "Correction of argument link targets following title review"
        if language == "en" and completion.get("decision") == "same_work_deferred_quote_completion":
            count = len(completion["added_citation_ids"])
            return "Addition of deferred quotation" if count == 1 else f"Addition of {count} deferred quotations"
        # A translated English page receives a page-specific cross-wiki source link.
        # The source title comes from the locked French page manifest with the same
        # logical page id; it is never inferred from the English title.
        if (
            language == "en"
            and self.operation.get("kind") == "full_page"
            and self._translation_scope_ready()
        ):
            source_title = self._french_source_title(page_id, page_type)
            return f"Translation of the French page: [[:fr:{source_title}|{source_title}]]"
        return self._summary(language)

    def _summary_for_action(self, action: dict[str, Any]) -> str:
        if self._classification_delta():
            # The live delta can be narrower than the original review. Its
            # exact summary is checked again against the bytes before writing.
            summary = str(action.get("edit_summary") or "")
            if not summary.strip():
                raise PublicationError("Résumé de correction différentielle absent")
            return summary
        expected = self._summary_for_page(
            str(action.get("language") or ""),
            str(action.get("page_id") or ""),
            str(action.get("page_type") or ""),
        )
        planned = str(action.get("edit_summary") or "")
        if planned != expected:
            raise PublicationError(
                f"Résumé individualisé divergent dans le plan : {action.get('page_id')}"
            )
        return planned

    def _tags_for_page(self, language: str, page_id: str, page_type: str) -> list[str]:
        tags = list(self.tags)
        if (
            language == "en"
            and self.operation.get("kind") == "full_page"
            and self._translation_scope_ready()
            and self.translation_tag not in tags
        ):
            tags.append(self.translation_tag)
        return tags

    def _tags_for_action(self, action: dict[str, Any]) -> list[str]:
        expected = self._tags_for_page(
            str(action.get("language") or ""),
            str(action.get("page_id") or ""),
            str(action.get("page_type") or ""),
        )
        planned = list(action.get("change_tags") or [])
        if planned != expected:
            raise PublicationError(
                f"Balises individualisées divergentes dans le plan : {action.get('page_id')}"
            )
        return planned

    def _required_tags_for_language(self, language: str) -> list[str]:
        tags = list(self.tags)
        if (
            language == "en"
            and self.operation.get("kind") == "full_page"
            and self._translation_scope_ready()
            and self.translation_tag not in tags
        ):
            tags.append(self.translation_tag)
        return tags

    def _parameter(self, language: str) -> str | None:
        if self.operation["kind"] != "parameter_update":
            return None
        return str(self.operation["parameters"][language])

    def _change_tag_gate(self, language: str, required_tags: list[str] | None = None) -> None:
        if language not in self._tag_cache:
            self._tag_cache[language] = self.adapter.available_change_tags()
        tags = required_tags or self._required_tags_for_language(language)
        missing = [tag for tag in tags if tag not in self._tag_cache[language]]
        if missing:
            raise PublicationError(
                f"Balise(s) inactive(s) sur {language} : {', '.join(missing)}"
            )

    def _selected_pages(self) -> list[dict[str, Any]]:
        page_types = set(self.operation.get("page_types") or [])
        excluded = set(self.operation.get("exclude_page_types") or [])
        excluded_page_ids = {
            str(value) for value in (self.operation.get("exclude_page_ids") or [])
            if str(value).strip()
        }
        selected = []
        for row in self.manifest.get("pages", []):
            if row.get("language") not in self.languages:
                continue
            if page_types and row.get("page_type") not in page_types:
                continue
            if row.get("page_type") in excluded:
                continue
            if str(row.get("page_id") or "") in excluded_page_ids:
                continue
            selected.append(row)
        if not selected:
            raise PublicationError("Aucune page du manifeste ne correspond à l'opération")
        identities = [(row.get("language"), row.get("page_id")) for row in selected]
        if len(identities) != len(set(identities)):
            raise PublicationError("Identifiants de pages dupliqués dans la sélection")
        language_order = {
            value: index
            for index, value in enumerate(self.operation.get("language_order") or self.languages)
        }
        configured_type_order = list(self.operation.get("page_type_order") or [])
        if self.operation.get("kind") == "full_page":
            # Invariant de publication : la page Débat/Debate précède toujours
            # toutes les pages Argument de la même langue.
            type_order = {"debate": 0, "argument": 1}
        else:
            type_order = {value: index for index, value in enumerate(configured_type_order)}
        selected.sort(
            key=lambda row: (
                language_order.get(row.get("language"), 9999),
                type_order.get(row.get("page_type"), 9999),
                str(row.get("page_id", "")),
                str(row.get("canonical_title", "")),
            )
        )
        expected = self.operation.get("expected_counts") or {}
        if expected:
            for language, count in expected.items():
                actual = sum(1 for row in selected if row.get("language") == language)
                if actual != int(count):
                    raise PublicationError(
                        f"Nombre de pages {language} inattendu : {actual} au lieu de {count}"
                    )
        return selected

    def _source_path(self, row: dict[str, Any]) -> Path:
        template = self.operation.get("source_path_template")
        if template:
            relative = str(template).format(**row)
        else:
            field = str(self.operation.get("source_path_field") or "file_path")
            relative = row.get(field)
            if not relative:
                raise PublicationError(
                    f"Chemin source absent pour {row.get('language')}/{row.get('page_id')}"
                )
        return self.root / str(relative)

    def _remote_title(self, row: dict[str, Any]) -> str:
        overrides = self.operation.get("remote_title_overrides") or self.config.get("remote_title_overrides") or {}
        by_language = overrides.get(row["language"], {})
        return str(by_language.get(row["page_id"], row["canonical_title"]))

    def _manifest_page(self, language: str, page_id: str) -> dict[str, Any] | None:
        for row in self.manifest.get("pages", []):
            if row.get("language") == language and str(row.get("page_id")) == page_id:
                return row
        return None

    def _registry(self) -> dict[str, Any] | None:
        """Charge le registre maître une seule fois, s'il est déclaré par le manifeste."""
        if self._registry_cache is not False:
            return self._registry_cache if isinstance(self._registry_cache, dict) else None
        relative = str(((self.manifest.get("core_files") or {}).get("registry")) or "").strip()
        if not relative:
            self._registry_cache = None
            return None
        path = self.root / relative
        if not path.is_file():
            raise PublicationError(f"Registre maître introuvable : {path}")
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise PublicationError(f"Registre maître illisible : {path}") from exc
        if not isinstance(data, dict):
            raise PublicationError(f"Registre maître invalide : {path}")
        self._registry_cache = data
        return data

    def _locked_english_title(self, page_id: str, page_type: str) -> str:
        """Résout une cible anglaise verrouillée et cohérente avec le manifeste."""
        registry = self._registry()
        record: dict[str, Any] | None = None
        if registry is not None and page_type == "debate":
            debate = registry.get("debate") or {}
            if str(debate.get("id") or "") in {"", page_id, str(self.manifest.get("debate_id") or "")}:
                candidate = ((debate.get("pages") or {}).get("en") or {})
                if isinstance(candidate, dict):
                    record = candidate
        elif registry is not None and page_type == "argument":
            for node in ((registry.get("graph") or {}).get("nodes") or []):
                if isinstance(node, dict) and str(node.get("id") or "") == page_id:
                    candidate = node.get("en") or {}
                    if isinstance(candidate, dict):
                        record = candidate
                    break
        if record is None:
            english = self._manifest_page("en", page_id)
            manifest_title = str((english or {}).get("canonical_title") or "").strip()
            if english is not None and manifest_title and not self._english_translation_deferred():
                return manifest_title
            raise PublicationError(f"Entrée anglaise introuvable dans le registre maître : {page_id}")
        status = str(record.get("title_status") or "").strip()
        title = str(record.get("canonical_title") or "").strip()
        if status != "locked" or not title:
            raise PublicationError(f"Titre canonique anglais non verrouillé dans le registre maître : {page_id}")
        english = self._manifest_page("en", page_id)
        if english is not None:
            manifest_title = str(english.get("canonical_title") or "").strip()
            if not manifest_title or manifest_title != title:
                raise PublicationError(f"Titre anglais du manifeste divergent du registre maître : {page_id}")
        return title

    def _uses_renamed_template_parameters(self) -> bool:
        value = str(((self.manifest.get("normative_versions") or {}).get("consolidated_norm") or "")).strip()
        match = re.fullmatch(r"(\d+)\.(\d+)\.(\d+)", value)
        if not match:
            return True
        return tuple(map(int, match.groups())) >= (1, 2, 69)

    def _validate_norm_120_page(self, row: dict[str, Any], text: str) -> None:
        language = str(row.get("language") or "")
        page_id = str(row.get("page_id") or "")
        page_type = str(row.get("page_type") or "")
        if SPLIT_ADJACENT_TEMPLATES_RE.search(text):
            raise PublicationError(
                "Deux modèles MediaWiki adjacents doivent être accolés sous la forme }}{{ : " + f"{language}/{page_id}"
            )
        if re.search(r"<\s*references\b", text, flags=re.IGNORECASE):
            raise PublicationError(
                f"Balise <references /> interdite par les règles éditoriales actives : {language}/{page_id}"
            )
        names = [span.name for span in _main_template_parameter_spans(text)]
        if self.operation["kind"] == "full_page" and set(names) & {"date-création", "creation-date"}:
            raise PublicationError(f"Paramètre de date de création obsolète : {language}/{page_id}; reconstruire le corpus")
        json_author = re.search(r"(?m)^\s*\|\s*(?:auteurs|authors)\s*=\s*\[", text)
        if json_author:
            raise PublicationError(
                f"Un champ auteurs/authors contient un tableau JSON au lieu de texte MediaWiki : {language}/{page_id}"
            )
        for match in re.finditer(r"(?m)^\s*\|\s*(?:auteurs|authors)\s*=\s*(.*?)\s*$", text):
            author_value = match.group(1).strip()
            malformed_separator = (
                ";" in author_value
                or "，" in author_value
                or bool(re.search(r"\s+,|,(?! )|, {2,}|,$", author_value))
            )
            if malformed_separator:
                raise PublicationError(
                    "Plusieurs auteurs doivent être séparés exactement par une virgule suivie d’une espace : "
                    f"{language}/{page_id}"
                )
        section_param = "rubriques" if language == "fr" else "sections"
        if section_param in names:
            actual_sections = [item.strip() for item in extract_parameter(text, section_param).split(",") if item.strip()]
            expected_sections = alphabetical_values(extract_parameter(text, section_param))
            if actual_sections != expected_sections:
                raise PublicationError(
                    f"{section_param} doit être rangé par ordre alphabétique : {language}/{page_id}"
                )
        if language == "en":
            if "interlangue" in names:
                raise PublicationError(f"Lien interlangue interdit en anglais : {page_id}")
            if self._is_new_english_translation_page(row):
                if page_type == "argument" and "initialization" in names:
                    raise PublicationError(
                        f"Une nouvelle traduction anglaise d’Argument ne doit pas contenir |initialization= : {page_id}"
                    )
            if page_type == "debate":
                if "type" in names:
                    raise PublicationError("Le paramètre anglais |type= est interdit par les règles éditoriales actives")
                if "expanded-topic" in names and "complete-topic" not in names:
                    expanded_parameter = "expanded-topic"
                else:
                    expanded_parameter = "expanded-topic" if self._uses_renamed_template_parameters() else "complete-topic"
                if names.count("topic") != 1 or names.count(expanded_parameter) != 1:
                    raise PublicationError(
                        f"La page Debate anglaise doit contenir exactement |topic= et |{expanded_parameter}="
                    )
        if page_type == "debate":
            wikipedia_parameter = "articles-Wikipédia" if language == "fr" else "wikipedia-articles"
            wikipedia_model = "Article Wikipédia" if language == "fr" else "Wikipedia article"
            related_parameter = "débats-connexes" if language == "fr" else "related-debates"
            if names.count(wikipedia_parameter) != 1:
                raise PublicationError(
                    f"La page de débat doit contenir exactement un |{wikipedia_parameter}= non vide : {language}/{page_id}"
                )
            wikipedia_value = extract_parameter(text, wikipedia_parameter)
            article_pattern = rf"\{{\{{\s*{re.escape(wikipedia_model)}\b(?:(?!\}}\}}).)*\|\s*page\s*=\s*[^|{{}}\r\n]+(?:(?!\}}\}}).)*\}}\}}"
            if not wikipedia_value.strip() or not re.search(article_pattern, wikipedia_value, flags=re.IGNORECASE | re.DOTALL):
                raise PublicationError(
                    f"|{wikipedia_parameter}= doit contenir au moins un sous-modèle {wikipedia_model} avec un titre vérifié : {language}/{page_id}"
                )
            old_related = (row.get("preserved_parameters") or {}).get(related_parameter) or {}
            historical_french_related = (
                language == "fr" and row.get("page_origin") == "preexisting"
                and old_related.get("present") is True
                and old_related.get("value") == extract_parameter(text, related_parameter)
            )
            if related_parameter in names and not historical_french_related:
                raise PublicationError(
                    f"Le paramètre |{related_parameter}= ne doit pas être publié : {language}/{page_id}"
                )
            topic_param = "sujet" if language == "fr" else "topic"
            current_complete = "sujet-développé" if language == "fr" else "expanded-topic"
            legacy_complete = "sujet-complet" if language == "fr" else "complete-topic"
            if current_complete in names and legacy_complete not in names:
                complete_param = current_complete
            else:
                complete_param = current_complete if self._uses_renamed_template_parameters() else legacy_complete
            topic_value = extract_parameter(text, topic_param) if topic_param in names else ""
            complete_value = extract_parameter(text, complete_param) if complete_param in names else ""
            if not _first_alpha_is_upper(topic_value):
                raise PublicationError(f"{topic_param} doit commencer par une majuscule : {language}/{page_id}")
            if _complete_topic_is_interrogative(complete_value, language):
                raise PublicationError(
                    f"{complete_param} doit compléter l’en-tête sous une forme non interrogative : {language}/{page_id}"
                )
        if language == "en":
            return
        if language != "fr":
            return
        prose = ""
        if page_type == "argument" and "résumé" in names:
            prose = extract_parameter(text, "résumé")
        elif page_type == "debate" and "introduction" in names:
            prose = extract_parameter(text, "introduction")
        prose_without_refs = re.sub(r"<ref\b[^>]*>.*?</ref>", "", prose, flags=re.IGNORECASE | re.DOTALL)
        if PAIRED_EM_DASH_RE.search(prose_without_refs):
            raise PublicationError(
                f"Incise française entre tirets cadratins interdite; utiliser des parenthèses : {page_id}"
            )
        interlanguage_count = names.count("interlangue")
        if self._english_translation_deferred():
            if interlanguage_count == 0:
                return
            if interlanguage_count != 1:
                raise PublicationError(f"La page française ne peut contenir qu'un seul |interlangue= : {page_id}")
        elif interlanguage_count != 1:
            raise PublicationError(f"La page française doit contenir exactement un |interlangue= : {page_id}")
        value = extract_parameter(text, "interlangue")
        if not value.strip():
            raise PublicationError(f"Le paramètre |interlangue= ne peut pas être vide : {page_id}")
        if not re.search(r"\{\{\s*Lien interlangue\b", value):
            raise PublicationError(f"Le lien français doit utiliser {{{{Lien interlangue}}}} : {page_id}")
        target = self._locked_english_title(page_id, page_type)
        target_value = extract_parameter(value, "page")
        language_value = extract_parameter(value, "langue")
        if language_value.strip() != "en" or target_value.strip() != target:
            raise PublicationError(f"Cible interlangue divergente pour {page_id} : {target_value!r} au lieu de {target!r}")


    def _validate_local_files(self) -> None:
        if self._classification_delta():
            # The independent scoped validator checks the three source files,
            # the page identity and every changed parameter. Historical titles
            # and preserved parameters are not revalidated as new pages.
            return
        parameter_kind = self.operation["kind"] == "parameter_update"
        for row in self._selected_pages():
            if self.operation["kind"] == "full_page":
                title_issues = canonical_title_structure_issues(str(row.get("canonical_title") or ""))
                if title_issues:
                    raise PublicationError(
                        f"Titre canonique à revoir : {row['language']}/{row['page_id']} ({', '.join(title_issues)})"
                    )
            path = self._source_path(row)
            if not path.is_file():
                raise PublicationError(f"Fichier local absent : {path}")
            declared = row.get("sha256")
            if declared and sha_file(path) != declared and not self.operation.get("allow_source_sha_mismatch", False):
                raise PublicationError(f"Empreinte locale divergente : {path}")
            text = path.read_text(encoding="utf-8")
            if self.publication_profile in DIRECT_PROFILES:
                self._validate_norm_120_page(row, text)
            if parameter_kind:
                value = extract_parameter(text, str(self._parameter(row["language"])))
                if not value.strip():
                    raise PublicationError(
                        f"Paramètre local vide : {row['language']}/{row['page_id']}"
                    )

    def _validator_command(self) -> list[str]:
        validator = self.config["validator"]
        command = [str(item) for item in validator["command"]]
        if not command:
            raise PublicationError("Commande du validateur vide")
        scopes = list(validator.get("scopes") or [])
        if "validate" in command:
            index = command.index("validate")
            command = command[: index + 1] + [str(self.root)] + command[index + 1 :]
        else:
            command.append(str(self.root))
        for scope in scopes:
            command.extend(["--scope", str(scope)])
        command.extend(["--format", "json"])
        return command

    def _validate_structural_scopes(self) -> dict[str, Any]:
        if getattr(self, "_progressive_report", None) is not None:
            from wikidebia_render import progressive_planner_report
            return progressive_planner_report(self.project_root, self.root, self.manifest,
                                              self._progressive_batch)
        validator = self.config["validator"]
        command = self._validator_command()
        cache = ValidationCache(self.project_root, self.root, validator, command)
        report = cache.read()
        if report is None:
            result = subprocess.run(
                command, cwd=self.project_root, text=True, capture_output=True, check=False,
                env=cache.subprocess_environment(),
            )
            if result.returncode != 0:
                raise PublicationError("Validation structurelle refusée :\n" + result.stdout + result.stderr)
            try:
                report = json.loads(result.stdout)
            except json.JSONDecodeError as exc:
                raise PublicationError("Sortie JSON du validateur illisible") from exc
        # Always apply this consumer's own report and warning policy, even
        # when the structural validation was performed by the update planner.
        require_validator_report(report, PublicationError)
        summary = report.get("summary") or {}
        errors = int(summary.get("errors", 0))
        warnings = int(summary.get("warnings", 0))
        if report.get("result") != "passed" or errors != 0:
            raise PublicationError("Validation structurelle non positive")
        max_warnings = int(validator.get("max_warnings", 0))
        if warnings > max_warnings:
            raise PublicationError(
                f"Trop d'avertissements du validateur : {warnings} > {max_warnings}"
            )
        for field, expected in (validator.get("expected_metrics") or {}).items():
            actual = dotted_get(report, field)
            if actual != expected:
                raise PublicationError(
                    f"Métrique divergente pour {field} : {actual!r} au lieu de {expected!r}"
                )
        if self._classification_delta():
            metrics = (report.get("metrics") or {}).get("editorial_delta") or {}
            if (metrics.get("kind") != (self.manifest.get("publication_scope") or {}).get("kind")
                    or metrics.get("pages") != len(self.manifest.get("pages") or [])):
                raise PublicationError("Validation différentielle absente ou incomplète")
        cache.write(report)
        return report

    def _validate_local(self) -> dict[str, Any]:
        self._validate_local_files()
        return self._validate_structural_scopes()

    def _package_fingerprints(self) -> dict[str, str]:
        validator_path = self._resolve(self.config["validator"]["fingerprint_path"])
        selected = []
        for row in self._selected_pages():
            path = self._source_path(row)
            selected.append(
                {
                    "language": row["language"],
                    "page_id": row["page_id"],
                    "page_type": row.get("page_type"),
                    "source_path": str(path.relative_to(self.root)),
                    "sha256": sha_file(path),
                }
            )
        return {
            "manifest_sha256": sha_file(self.manifest_path),
            "selected_sources_fingerprint": sha_object(selected),
            "validator_fingerprint": sha_tree(validator_path),
            "kit_script_sha256": sha_file(Path(__file__).resolve()),
            "title_structure_rules_sha256": sha_file(Path(__file__).with_name("wikidebia_title_structure.py")),
            "config_sha256": sha_file(self.config_path),
        }

    def inspect(self) -> dict[str, Any]:
        report = self._validate_local()
        counts: dict[str, dict[str, int]] = {}
        for row in self._selected_pages():
            language = str(row["language"])
            page_type = str(row.get("page_type") or "unknown")
            language_counts = counts.setdefault(language, {})
            language_counts[page_type] = language_counts.get(page_type, 0) + 1
        return {
            "kit_version": KIT_VERSION,
            "debate_id": self.config["debate_id"],
            "operation": self.operation["id"],
            "kind": self.operation["kind"],
            "validator_version": recursive_find_version(report),
            "counts": counts,
        }

    def _spam_blacklist_gate(self, rows: list[dict[str, Any]], *,
                             defer_conflicts: bool = False) -> dict[str, str]:
        checker = getattr(self.adapter, "spam_blacklist_matches", None)
        if not callable(checker):
            return {}
        by_url: dict[str, set[str]] = {}
        for row in rows:
            text = self._publication_text(row, self._source_path(row).read_text(encoding="utf-8"))
            text = self._remote_content_text(str(row["language"]), text)
            for url in re.findall(r"https?://[^\s<>\[\]{}|\"']+", text):
                by_url.setdefault(url, set()).add(str(row.get("page_id") or "?"))
        if not by_url:
            return {}
        matches = checker(sorted(by_url))
        if not matches:
            return {}
        by_page: dict[str, set[str]] = {}
        matched = set()
        for url, page_ids in by_url.items():
            refused = {match for match in matches if match in url}
            matched.update(refused)
            for page_id in page_ids:
                if refused:
                    by_page.setdefault(page_id, set()).update(refused)
        prefix = "URL refusée par la liste anti-spam MediaWiki avant publication : "
        if defer_conflicts and matched == set(matches):
            return {pid: prefix + ", ".join(sorted(values))
                    for pid, values in by_page.items()}
        affected = sorted(by_page)
        raise PublicationError(
            prefix + ", ".join(sorted(matches))
            + (" (pages : " + ", ".join(affected) + ")" if affected else "")
        )

    def _publication_text(self, row: Mapping[str, Any], text: str) -> str:
        if self._classification_delta():
            return text
        if self.operation["kind"] == "full_page" and any(
            span.name in {"date-création", "creation-date"} for span in _main_template_parameter_spans(text)
        ):
            raise PublicationError("Paramètre de date de création obsolète : reconstruire le corpus avant publication")
        value = text
        for entry in self.publication_url_replacements:
            if (entry.get("language") != row.get("language")
                    or str(entry.get("page_id")) != str(row.get("page_id"))):
                continue
            old_url, new_url = str(entry["old_url"]), str(entry["new_url"])
            if value.count(old_url) != 1:
                raise PublicationError(
                    f"URL source absente ou dupliquée pour {row.get('language')}/{row.get('page_id')}"
                )
            value = value.replace(old_url, new_url, 1)
        return value

    def build_plan(self) -> dict[str, Any]:
        report = self._validate_local()
        actions: list[dict[str, Any]] = []
        blockers: list[dict[str, Any]] = []
        selected = self._selected_pages()
        for language in self.languages:
            rows = [row for row in selected if row["language"] == language]
            if not rows:
                continue
            _, user = self._site(language)
            self.adapter.open_language(language, user)
            try:
                self.adapter.assert_identity(user)
                self._change_tag_gate(language)
                progressive = getattr(self, "_progressive_report", None) is not None
                if not progressive and not self._classification_delta():
                    self._spam_blacklist_gate(rows)
                # The adapter already supports 50-page MediaWiki batches.
                # A planning pass can safely reuse this read-only snapshot:
                # write-time checks still re-read each page individually.
                titles = [self._remote_title(row) for row in rows]
                if len(titles) != len(set(titles)):
                    raise PublicationError("Titres distants dupliqués dans le plan")
                reader = getattr(self.adapter, "read_pages", None)
                snapshots = reader(titles) if callable(reader) else None
                if snapshots is not None and (
                    not isinstance(snapshots, dict) or set(snapshots) != set(titles)
                ):
                    raise PublicationError("Réponse MediaWiki incomplète pendant la préparation du plan")
                language_actions = [
                    self._plan_row(row, remote_snapshot=snapshots[title] if snapshots is not None else None)
                    for row, title in zip(rows, titles)
                ]
                if progressive:
                    # An equivalent existing page needs no edit and no URL
                    # recheck. Isolate definitive refusals in the same plan.
                    write_rows = [row for row, action in zip(rows, language_actions)
                                  if action.operation in {"create", "update"}]
                    refused = self._spam_blacklist_gate(write_rows, defer_conflicts=True)
                    for action in language_actions:
                        if action.page_id in refused:
                            action.operation = "block"
                            action.classification = "spam_blacklist"
                            action.note = refused[action.page_id]
                for action in language_actions:
                    action_dict = asdict(action)
                    actions.append(action_dict)
                    if action.operation == "block":
                        blockers.append(
                            {
                                "language": action.language,
                                "page_id": action.page_id,
                                "page_type": action.page_type,
                                "title": action.title,
                                "classification": action.classification,
                                "note": action.note,
                            }
                        )
            finally:
                self.adapter.close_language()
        deferred_actions = []
        if self._classification_delta():
            blocked_ids = {row["page_id"] for row in blockers if row["language"] == "en"}
            for action in actions:
                row = self._manifest_page(action["language"], action["page_id"])
                if action["operation"] != "block" and any(
                        dep["page_id"] in blocked_ids for dep in row.get("link_retargets") or []):
                    action.update(operation="block", classification="rename_dependency",
                                  note="Un renommage nécessaire au lien n'est pas prêt")
                    blockers.append({key: action[key] for key in
                                     ("language", "page_id", "page_type", "title", "classification", "note")})
            deferred_actions = blockers
            actions = [item for item in actions if item["operation"] != "block"]
            # Moves and their exact skips precede any dependent link edit.
            actions.sort(key=lambda action: (self.languages.index(action["language"]),
                         not bool(self._manifest_page(action["language"], action["page_id"]).get("title_edit"))))
            blockers = []
        counts: dict[str, dict[str, int]] = {}
        for language in self.languages:
            language_actions = [item for item in actions if item["language"] == language]
            counts[language] = {
                operation: sum(1 for item in language_actions if item["operation"] == operation)
                for operation in ("create", "update", "skip", "block")
            }
            moves = sum(item["operation"] == "move" for item in language_actions)
            if moves:
                counts[language]["move"] = moves
            counts[language]["total"] = len(language_actions)
        plan: dict[str, Any] = {
            "schema": PUBLICATION_PLAN_SCHEMA,
            "schema_version": PUBLICATION_PLAN_SCHEMA_VERSION,
            "plan_version": PUBLICATION_PLAN_VERSION,
            "publication_profile": self.publication_profile,
            "kit_version": KIT_VERSION,
            "debate_id": self.config["debate_id"],
            "operation_id": self.operation["id"],
            "operation_kind": self.operation["kind"],
            "required_validator_version": REQUIRED_VALIDATOR_VERSION,
            "validator_report_sha256": sha_object(report),
            "package_fingerprints": self._package_fingerprints(),
            "change_tags": self.tags,
            "translation_change_tag": self.translation_tag,
            "edit_summaries": self.operation["edit_summaries"],
            "actions": actions,
            "blockers": blockers,
            "counts": counts,
        }
        if getattr(self, "_progressive_report", None) is not None:
            plan["publication_scope"] = self.manifest["publication_scope"]
            plan["remote_write_authorized"] = False
        if self._classification_delta():
            plan["publication_scope"] = self.manifest["publication_scope"]
            plan["deferred_actions"] = deferred_actions
        self._verify_occurrence_insertion_plan(plan, fresh=True)
        plan["plan_sha256"] = sha_object(plan)
        return plan

    def _editorial_delta_overlay(self, row: Mapping[str, Any], proposed: str, current: str) -> str:
        """Apply reviewed fields to current bytes, keeping unrelated human edits.

        A selected field may still equal its original value, or already equal
        the reviewed target after an interrupted or earlier lot. Any other
        value is a conflict, not a reason to overwrite that field.
        """
        from wikidebia_update import top_level_parameter_map, UpdateError, assert_citation_change_authorized

        if row.get("language") == "fr":
            from wikidebia_update import retarget_existing_french_interlanguage
            dep = row["link_retargets"][0]
            try:
                return retarget_existing_french_interlanguage(current, row["page_type"],
                                                              dep["old_title"], dep["new_title"])
            except (UpdateError, ValueError) as exc:
                raise PageRevisionConflict(str(exc)) from exc

        edits = row.get("relation_edits") or {}
        if "insertion_targets" in edits:
            from wikidebia_remote_compare import RemoteComparisonError, overlay_published_translation_insertions
            from wikidebia_update import is_redirect
            try:
                desired, additions = overlay_published_translation_insertions(current, row["page_type"], edits)
                if additions:
                    # The completed paired publication already establishes
                    # the identity. Check only targets of actual new links.
                    reader = getattr(self.adapter, "read_pages", None)
                    observed = (reader(sorted(additions)) if callable(reader)
                                else {title: self.adapter.read_page(title) for title in sorted(additions)})
                    for title in additions:
                        exists, revision, text = observed[title]
                        if not exists or not revision or is_redirect(text):
                            raise PageRevisionConflict("Traduction cible absente ou divergente : " + title)
                        # The completed pair identifies the destination; a
                        # subsequent editorial change does not change that
                        # identity. Reject missing, redirected or non-Argument
                        # pages, but do not require their original bytes.
                        model, positional, _ = top_level_parameter_map(text, "en", "argument")
                        if (positional or model.casefold() != "argument" or not re.match(
                                r"\s*\{\{\s*Argument\s*(?:\||\}\})", text, re.I)):
                            raise PageRevisionConflict("Traduction cible absente ou divergente : " + title)
                return desired
            except (RemoteComparisonError, UpdateError, KeyError, TypeError, ValueError) as exc:
                raise PageRevisionConflict(str(exc)) from exc

        original = (self.root / row["baseline_path"]).read_text(encoding="utf-8")
        page_type = str(row["page_type"])
        fields = row["changed_fields"]
        expected_model = "Debate" if page_type == "debate" else "Argument"

        def parameters(text):
            try:
                model, positional, _ = top_level_parameter_map(text, "en", page_type)
                if (positional or model.casefold() != expected_model.casefold()
                        or not re.match(r"\s*\{\{\s*" + expected_model + r"\s*(?:\||\}\})", text, re.I)):
                    raise PublicationError("Modèle principal distant ambigu")
                spans = _main_template_parameter_spans(text)
                values = {}
                for field in fields:
                    matches = [span for span in spans if span.name.strip().casefold() == field.casefold()]
                    if len(matches) > 1 or (matches and matches[0].name != field):
                        raise PublicationError("Paramètre différentiel ambigu : " + field)
                    values[field] = (text[matches[0].value_start:matches[0].value_end].rstrip(" \t\r\n")
                                     if matches else None)
                return values
            except (UpdateError, PublicationError, ValueError) as exc:
                raise PageRevisionConflict(str(exc)) from exc

        before, after, live = parameters(original), parameters(proposed), parameters(current)
        # Compare *all* selected fields before constructing the overlay. A
        # conflict on one field defers only this page; no partial rewrite.
        for field in fields:
            reference_removal = bool((row.get("reference_edits") or {}).get(field, {}).get("removals"))
            if ((after[field] is None and field not in {"pro-arguments", "con-arguments", "justifications", "objections"}
                 and not reference_removal)
                    or live[field] not in (before[field], after[field])):
                raise PageRevisionConflict(f"Champ anglais modifié depuis la revue : {field}")
        for field in fields:
            if live[field] != after[field]:
                candidate = (remove_parameter(current, field) if after[field] is None
                             else replace_parameter(current, field, after[field], insert_if_missing=live[field] is None))
                try:
                    assert_citation_change_authorized(current, candidate,
                        row.get("citation_change_authorization") if field == "quotes" else None)
                except UpdateError as exc:
                    raise PageRevisionConflict(str(exc)) from exc
                current = candidate
        return current

    def _plan_editorial_move(self, row, proposed, common, destination):
        from wikidebia_update import _move_redirect_matches, is_redirect

        old = row["title_edit"]["old_title"]
        source_exists, source_rev, source_text = self.adapter.read_page(old)
        exists, revision, current = destination
        try:
            if canonical_title_structure_issues(row["canonical_title"]):
                raise PageRevisionConflict("Titre canonique à revoir")
            if exists:
                if not source_exists or not _move_redirect_matches(source_text, row["canonical_title"]):
                    raise PageRevisionConflict("La cible du renommage existe déjà")
                if is_redirect(current):
                    raise PageRevisionConflict("La destination du renommage est une redirection")
                # A fresh comparison must not adopt a different page solely
                # because the old address now redirects there. The exact
                # imported or reviewed content is sufficient for a new plan;
                # an interrupted authorized plan retains its live digest.
                baseline = (self.root / row["baseline_path"]).read_text(encoding="utf-8")
                if current not in (baseline, proposed):
                    raise PageRevisionConflict("Identité du contenu déjà déplacé à examiner")
            else:
                if not source_exists or source_rev is None or is_redirect(source_text):
                    raise PageRevisionConflict("Source du renommage absente ou redirigée")
                revision, current = source_rev, source_text
                if not callable(getattr(self.adapter, "move_page", None)):
                    raise PageRevisionConflict("Déplacement MediaWiki indisponible")
            if revision is None:
                raise PageRevisionConflict("Révision de renommage absente")
            desired = self._editorial_delta_overlay(row, proposed, current)
            operation = "skip" if exists and desired == current else "move"
            classification, note = ("already_equivalent" if operation == "skip" else "canonical_title_move"), None
            current_sha, desired_sha = sha_text(current), sha_text(desired)
        except PageRevisionConflict as exc:
            operation, classification, note = "block", "revision_conflict", str(exc)
            current_sha, desired_sha = None, None
        return PageAction(**common, remote_revision_id=revision, remote_sha256=current_sha,
                          remote_target_sha256=current_sha, desired_sha256=desired_sha,
                          classification=classification, operation=operation, note=note)

    def _occurrence_insertion_receipt(self, action):
        row = self._manifest_page(str(action.get("language") or ""), str(action.get("page_id") or ""))
        if row is None or "occurrence_insertion" not in (row.get("existing_english_update") or {}):
            return None
        from wikidebia_occurrence_adoption import (
            verify_action, verify_execution_config, verify_package_insertion,
        )
        try:
            receipt = verify_package_insertion(self.root, self.manifest, row,
                                               work_id=self.config_path.parent.name)
            verify_execution_config(self.config, row, receipt)
            verify_action(receipt, action, source_path=row["file_path"])
            return receipt
        except (ValueError, KeyError, TypeError, OSError, RuntimeError) as exc:
            raise PublicationError("Preuve d'insertion anglaise invalide : " + str(exc)) from exc

    def _verify_occurrence_insertion_plan(self, plan, *, fresh=False):
        selected = {
            (row["language"], row["page_id"]): row for row in self._selected_pages()
            if "occurrence_insertion" in (row.get("existing_english_update") or {})
        }
        if not selected:
            return
        from wikidebia_occurrence_adoption import verify_fresh_insertion
        for key in selected:
            rows = [action for action in plan.get("actions", [])
                    if (action.get("language"), action.get("page_id")) == key]
            if len(rows) != 1:
                raise PublicationError("Le plan doit contenir exactement une mise à jour pour chaque insertion")
            receipt = self._occurrence_insertion_receipt(rows[0])
            if fresh:
                try:
                    verify_fresh_insertion(self.project_root, receipt)
                except (ValueError, KeyError, TypeError, OSError, RuntimeError) as exc:
                    raise PublicationError("Revalidation de l'insertion impossible : " + str(exc)) from exc

    def _plan_row(
        self, row: dict[str, Any],
        *, remote_snapshot: tuple[bool, int | None, str] | None = None,
    ) -> PageAction:
        language = str(row["language"])
        page_id = str(row["page_id"])
        page_type = str(row.get("page_type") or "unknown")
        source_path = self._source_path(row)
        local_text = self._publication_text(row, source_path.read_text(encoding="utf-8"))
        parameter = self._parameter(language)
        local_target = local_text if parameter is None else extract_parameter(local_text, parameter)
        title = self._remote_title(row)
        if remote_snapshot is None:
            exists, revision_id, remote_text = self.adapter.read_page(title)
        else:
            if not isinstance(remote_snapshot, (tuple, list)) or len(remote_snapshot) != 3:
                raise PublicationError(f"Snapshot MediaWiki invalide : {title}")
            exists, revision_id, remote_text = remote_snapshot
        page_summary = self._summary_for_page(language, page_id, page_type)
        page_tags = self._tags_for_page(language, page_id, page_type)
        common = dict(
            operation_id=str(self.operation["id"]),
            kind=str(self.operation["kind"]),
            language=language,
            page_id=page_id,
            page_type=page_type,
            title=title,
            source_path=str(source_path.relative_to(self.root)),
            parameter=parameter,
            local_file_sha256=sha_file(source_path),
            local_target_sha256=sha_text(local_target),
            edit_summary=page_summary,
            change_tags=page_tags,
        )
        if GenericPublisher._classification_delta(self):
            if row.get("title_edit"):
                return self._plan_editorial_move(row, local_text, common, (exists, revision_id, remote_text))
            current_sha = sha_text(remote_text) if exists else None
            desired_sha = None
            try:
                if not exists or revision_id is None:
                    raise PageRevisionConflict("Page anglaise absente ; aucune recréation implicite")
                desired = self._editorial_delta_overlay(row, local_text, remote_text)
                desired_sha = sha_text(desired)
                operation, classification, note = (("skip", "already_equivalent", None)
                    if current_sha == desired_sha else ("update", "content_differs", None))
                if operation == "update":
                    common["edit_summary"] = editorial_delta_edit_summary(remote_text, desired, row)
            except PageRevisionConflict as exc:
                operation, classification, note = "block", "revision_conflict", str(exc)
            return PageAction(**common, remote_revision_id=revision_id,
                              remote_sha256=current_sha, remote_target_sha256=current_sha,
                              desired_sha256=desired_sha, classification=classification,
                              operation=operation, note=note)
        approved = (self.operation.get("approved_existing_updates") or {}).get(page_id) or {}
        relation_overlay = language == "en" and bool(approved.get("canonical_proposed_sha256"))
        if not exists:
            if (self.operation["kind"] == "full_page" and self.operation.get("create_missing", True)
                    and not relation_overlay):
                desired_create_text = local_text
                desired_create_text = self._remote_content_text(language, desired_create_text)
                return PageAction(
                    **common,
                    remote_revision_id=None,
                    remote_sha256=None,
                    remote_target_sha256=None,
                    desired_sha256=sha_text(desired_create_text),
                    classification="remote_absent",
                    operation="create",
                )
            return PageAction(
                **common,
                remote_revision_id=None,
                remote_sha256=None,
                remote_target_sha256=None,
                desired_sha256=None,
                classification="remote_absent",
                operation="block",
                note="La page distante est absente et l'opération ne l'autorise pas.",
            )
        if revision_id is None:
            raise PublicationError(f"Révision distante absente : {title}")
        try:
            if self.operation["kind"] == "full_page":
                remote_target = remote_text
                desired_text = (_same_work_relation_desired_text(approved, local_text, remote_text, page_type)
                                if relation_overlay else local_text)
                if self._is_new_english_translation_page(row):
                    # The exact reuse accepted in a progressive Work must
                    # also survive its ordinary final closure. No authorship
                    # is inferred and this branch never edits the reused page.
                    desired_remote = desired_text if relation_overlay else self._remote_content_text(language, desired_text)
                    repaired_debate = (
                        page_type == "debate"
                        and approved.get("decision") in {"same_work_relation_retarget", "same_work_relation_reuse"}
                        and approved.get("page_id") == page_id
                        and approved.get("title") == title
                        and approved.get("proposed_sha256") == sha_text(desired_remote)
                        and bool(approved.get("previous_lot_receipt_sha256"))
                    )
                    if ((getattr(self, "_progressive_report", None) is not None
                            or self.operation.get("id") == "workflow_final_publish_en")
                            and (page_type == "argument" or repaired_debate)
                            and title == row.get("canonical_title")
                            and remote_text == desired_remote):
                        return PageAction(
                            **common,
                            remote_revision_id=revision_id,
                            remote_sha256=sha_text(remote_text),
                            remote_target_sha256=sha_text(remote_text),
                            desired_sha256=sha_text(remote_text),
                            classification="equivalent_existing",
                            operation="skip",
                            note="Traduction identique déjà présente au titre canonique attendu.",
                        )
                    if not self._verified_existing_translation_creation(
                        row=row,
                        title=title,
                        revision_id=revision_id,
                        remote_text=remote_text,
                        summary=page_summary,
                        tags=page_tags,
                    ):
                        return PageAction(
                            **common,
                            remote_revision_id=revision_id,
                            remote_sha256=sha_text(remote_text),
                            remote_target_sha256=sha_text(remote_text),
                            desired_sha256=None,
                            classification="unverified_existing_translation",
                            operation="block",
                            note="La page anglaise existe mais sa révision courante ne peut pas être prouvée comme création de traduction Wikidéb’IA.",
                        )
            else:
                assert parameter is not None
                insert_missing = bool(
                    self.operation.get("insert_missing_parameter", False)
                )

                matches = [
                    span
                    for span in _main_template_parameter_spans(remote_text)
                    if span.name == parameter
                ]

                if len(matches) == 0 and insert_missing:
                    remote_target = ""
                else:
                    remote_target = extract_parameter(
                        remote_text,
                        parameter,
                    )

                desired_text = replace_parameter(
                    remote_text,
                    parameter,
                    local_target,
                    insert_if_missing=insert_missing,
                )
            if not relation_overlay:
                desired_text = self._remote_content_text(language, desired_text)
        except PublicationError as exc:
            return PageAction(
                **common,
                remote_revision_id=revision_id,
                remote_sha256=sha_text(remote_text),
                remote_target_sha256=None,
                desired_sha256=None,
                classification="remote_content_invalid",
                operation="block",
                note=str(exc),
            )
        if normalize_wikicode(remote_text) == normalize_wikicode(desired_text):
            operation = "skip"
            classification = "already_equivalent"
        elif self.operation["kind"] == "parameter_update" or self.operation.get("update_existing", False):
            operation = "update"
            classification = "content_differs"
        else:
            operation = "block"
            classification = "existing_page_collision"
        note = None
        if operation == "block":
            note = "La page existe avec un contenu différent et update_existing=false."
        return PageAction(
            **common,
            remote_revision_id=revision_id,
            remote_sha256=sha_text(remote_text),
            remote_target_sha256=sha_text(remote_target),
            desired_sha256=sha_text(desired_text),
            classification=classification,
            operation=operation,
            note=note,
        )

    def _verify_progressive_plan_inputs(self, plan, current_fingerprints):
        """A compatible producer upgrade is not a change to the authorized edits.

        Keep the original plan and checkpoint identity. Only the three known
        implementation fingerprints may differ. Recompute the exact intended
        bytes, titles and selection with the current writer before execution;
        the ordinary paired authorization and local/write-time checks still
        apply. Never reinterpret the scope of an approved lot.
        """
        previous = plan.get("package_fingerprints")
        provenance = {"validator_fingerprint", "kit_script_sha256", "title_structure_rules_sha256"}
        stable = {"manifest_sha256", "selected_sources_fingerprint", "config_sha256"}
        if (not isinstance(previous, dict) or set(previous) != stable | provenance
                or set(current_fingerprints) != stable | provenance
                or any(previous[key] != current_fingerprints[key] for key in stable)):
            raise PublicationError("Corpus ou configuration du lot progressif modifié depuis le plan")
        rows = {(row["language"], row["page_id"]): row for row in self._selected_pages()}
        actions = plan.get("actions") or []
        if (len(actions) != len(rows)
                or {(action["language"], action["page_id"]) for action in actions} != set(rows)
                or not actions or actions[0].get("page_type") != "debate"):
            raise PublicationError("Sélection du lot progressif différente depuis la mise à jour")
        for action in actions:
            row = rows[(action["language"], action["page_id"])]
            if (action["language"] != "en" or action.get("kind") != "full_page"
                    or action.get("operation_id") != self.operation["id"]
                    or action.get("operation") not in {"create", "update", "skip"}
                    or action.get("parameter") is not None
                    or action.get("page_type") != row.get("page_type")
                    or action.get("title") != self._remote_title(row)
                    or action.get("source_path") != str(self._source_path(row).relative_to(self.root))):
                raise PublicationError("Action progressive différente depuis la mise à jour")
            desired, _ = self._desired_text(action, "")
            if sha_text(desired) != action.get("desired_sha256"):
                raise PublicationError("Contenu progressif différent depuis la mise à jour : " + action["title"])

    def _can_reuse_final_plan_after_upgrade(self, plan, current_fingerprints):
        """Keep an ordinary paired final plan if only producer code changed.

        No new edits, selected pages, summaries or tags are inferred. The
        caller still verifies the signed bilingual authorization; publish()
        also runs the current local validator and ordinary revision guards.
        Complex replacements and old incompatible plans keep their migration.
        """
        operation = self.operation
        if (getattr(self, "_selected_transaction", None) is not None
                or self.languages != ("en",)
                or operation.get("id") != "workflow_final_publish_en"
                or operation.get("kind") != "full_page"
                or operation.get("approved_existing_updates")
                or operation.get("update_existing")
                or operation.get("exclude_page_ids")
                or operation.get("late_existing_english_reuse_receipt_sha256")
                or operation.get("remote_content_replacements")
                or operation.get("remote_content_replacements_receipt_sha256")
                or self.publication_url_replacements
                or plan.get("publication_scope")
                or not publication_plan_is_compatible(plan)
                or plan.get("publication_profile") != self.publication_profile
                or plan.get("debate_id") != self.config.get("debate_id")
                or plan.get("operation_id") != operation.get("id")
                or plan.get("operation_kind") != "full_page"
                or plan.get("blockers")
                or plan.get("change_tags") != self.tags
                or plan.get("translation_change_tag") != self.translation_tag
                or plan.get("edit_summaries") != operation.get("edit_summaries")):
            return False
        actions = plan.get("actions") or []
        if not actions or any(
                row.get("operation") not in {"create", "skip"}
                or row.get("publication_creation_date")
                for row in actions):
            return False
        if plan.get("plan_sha256") != sha_object(
                {key: value for key, value in plan.items() if key != "plan_sha256"}):
            return False
        try:
            self._verify_progressive_plan_inputs(plan, current_fingerprints)
            for row in actions:
                self._summary_for_action(row)
                self._tags_for_action(row)
        except (PublicationError, OSError, ValueError, KeyError, TypeError):
            return False
        return True

    def _verify_package_fingerprints(self, plan):
        current_fingerprints = self._package_fingerprints()
        if plan.get("package_fingerprints") != current_fingerprints:
            if getattr(self, "_progressive_report", None) is not None:
                self._verify_progressive_plan_inputs(plan, current_fingerprints)
            elif not self._can_reuse_final_plan_after_upgrade(plan, current_fingerprints):
                raise PublicationError("Corpus, configuration, validateur ou kit modifié depuis le plan")

    def _verify_plan(self, plan: dict[str, Any], confirmation: str) -> None:
        self._progressive_execution_actions = {}
        if ((plan.get("publication_scope") or {}).get("kind") == "progressive_local_projection"
                and getattr(self, "_progressive_report", None) is None):
            raise PublicationError("Lot progressif préparé en lecture seule")
        from wikidebia_translation_scope import APPLICATION_PATH, SCOPE_PATH, TARGET_GRAPH_PATH, CANONICAL_RENDER_PATH
        if ((self.manifest.get("editorial_controls") or {}).get("translation_scope_application")
                or any((self.root / rel).exists() or (self.root / rel).is_symlink()
                       for rel in (APPLICATION_PATH, SCOPE_PATH, TARGET_GRAPH_PATH, CANONICAL_RENDER_PATH))):
            from wikidebia_selected_publication import verify_selected_transaction
            try:
                self._selected_transaction = verify_selected_transaction(
                    self.project_root, self.root, self.config_path, self.config, plan, language="en")
                if self._selected_transaction is None:
                    raise ValueError("Missing selected scope")
            except (ValueError, KeyError, TypeError, OSError, RuntimeError) as exc:
                raise PublicationError("Autorisation bilingue sélective invalide : " + str(exc)) from exc
        copy = dict(plan)
        claimed = copy.pop("plan_sha256", None)
        if not claimed or claimed != sha_object(copy) or confirmation != claimed:
            raise PublicationError("SHA-256 du plan divergent")
        if not publication_plan_is_compatible(plan):
            raise PublicationError("Schéma du plan de publication incompatible")
        if plan.get("publication_profile") != self.publication_profile:
            raise PublicationError("Profil de publication divergent dans le plan")
        if plan.get("debate_id") != self.config.get("debate_id"):
            raise PublicationError("Plan rattaché à un autre débat")
        if plan.get("operation_id") != self.operation.get("id"):
            raise PublicationError("Plan rattaché à une autre opération")
        self._verify_package_fingerprints(plan)
        if plan.get("change_tags") != self.tags:
            raise PublicationError("Balises divergentes du plan")
        if plan.get("translation_change_tag") != self.translation_tag:
            raise PublicationError("Balise de traduction divergente du plan")
        if any(action.get("publication_creation_date") for action in plan.get("actions", [])):
            raise PublicationError("Plan historique daté non exécutable : reconstruire et autoriser un nouveau plan")
        self._assert_paired_translation_authorization(plan)
        self._verify_occurrence_insertion_plan(plan)
        if plan.get("edit_summaries") != self.operation.get("edit_summaries"):
            raise PublicationError("Résumés de modification divergents du plan")
        for action in plan.get("actions", []):
            self._summary_for_action(action)
            self._tags_for_action(action)
        if plan.get("blockers"):
            raise CollisionError("Le plan contient des bloqueurs")
        if getattr(self, "_progressive_report", None) is not None:
            self._progressive_execution_actions = {row["page_id"]: sha_object(row)
                                                   for row in plan["actions"]}

    def _assert_paired_translation_authorization(self, plan: dict[str, Any]) -> None:
        """Fail closed for English translations outside a signed bilingual Work.

        This is deliberately checked when *loading* a signed plan, including
        resumed or page-filtered publication. A forged operation ID alone can
        never authorize an English edit.
        """
        if self._classification_delta():
            if plan.get("publication_scope") != self.manifest["publication_scope"]:
                raise PublicationError("Périmètre de correction différentielle divergent")
            rows = {(row["language"], row["page_id"]): row for row in self.manifest["pages"]}
            actions = plan.get("actions") or []
            deferred = plan.get("deferred_actions") or []
            identities = [(a.get("language"), a.get("page_id")) for a in [*actions, *deferred]]
            if len(identities) != len(set(identities)) or set(identities) != set(rows):
                raise PublicationError("Sélection différentielle divergente")
            verified_move_ids = set()
            for action in actions:
                row = rows[(action["language"], action["page_id"])]
                if any(dep["page_id"] not in verified_move_ids for dep in row.get("link_retargets") or []):
                    raise PublicationError("Ordre ou périmètre des dépendances de renommage divergent")
                if row.get("title_edit"):
                    verified_move_ids.add(row["page_id"])
                after = self._source_path(row).read_text(encoding="utf-8")
                expected = {"language": row["language"], "page_type": row["page_type"],
                            "title": row["canonical_title"], "source_path": row["file_path"],
                            "local_file_sha256": row["sha256"],
                            "local_target_sha256": sha_text(after), "parameter": None,
                            "kind": "full_page", "operation_id": "workflow_editorial_update_en"}
                permitted = {"move", "skip"} if row.get("title_edit") else {"update", "skip"}
                if (action.get("operation") not in permitted
                        or (row.get("title_edit") and action.get("edit_summary") != editorial_title_move_summary(row))
                        or any(action.get(k) != v for k, v in expected.items())
                        or type(action.get("remote_revision_id")) is not int
                        or action["remote_revision_id"] <= 0
                        or any(not re.fullmatch(r"[a-f0-9]{64}", str(action.get(key) or ""))
                               for key in ("remote_sha256", "desired_sha256"))
                        or (action["operation"] == "skip"
                            and action.get("remote_sha256") != action.get("desired_sha256"))):
                    raise PublicationError("Action étrangère au différentiel de classification")
            return
        if getattr(self, "_progressive_report", None) is not None:
            from wikidebia_final_publication import _assert_progressive_authorized_plan, FinalPublicationError
            try:
                _assert_progressive_authorized_plan(self.project_root, self.root,
                                                    self.config_path, plan, "en")
            except (FinalPublicationError, ValueError, OSError, TypeError, KeyError) as exc:
                raise PublicationError("Autorisation bilingue progressive requise : " + str(exc)) from exc
            return
        if (
            self.operation.get("kind") != "full_page"
            or self._english_translation_status() not in {"ready", "published"}
        ):
            return
        english_mutations = [
            action for action in plan.get("actions") or []
            if action.get("language") == "en"
            and action.get("operation") in {"create", "update"}
        ]
        if not english_mutations:
            return

        # Keep the separate W11 path for an *initial* bilingual corpus: it
        # creates the French debate as the canonical first write, uses one
        # bilingual plan and requires its signed debate-test receipt. This
        # exception does not apply to previously published French sources or
        # stand-alone English plans.
        french_debate_creates = [
            action for action in plan.get("actions") or []
            if action.get("language") == "fr"
            and action.get("page_type") == "debate"
            and action.get("operation") == "create"
        ]
        french_manifest = [
            row for row in self.manifest.get("pages") or []
            if row.get("language") == "fr"
        ]
        if (
            self.operation.get("id") != "workflow_final_publish_en"
            and self.publication_profile in DIRECT_PROFILES
            and set(self.languages) == {"fr", "en"}
            and len(french_debate_creates) == 1
            and french_manifest
            and all(row.get("page_origin", "new") == "new" for row in french_manifest)
        ):
            return

        if self.operation.get("id") != "workflow_final_publish_en":
            raise PublicationError(
                "Traduction anglaise : publication générique interdite sans transaction bilingue attestée"
            )

        directory = self.config_path.parent
        try:
            expected_parent = (
                self.project_root / ".state" / "final-publication"
                / str(self.config.get("debate_id") or "")
            ).resolve()
            if (
                self.config_path.name != "english-publication-config.json"
                or directory.is_symlink()
                or directory.parent != expected_parent
                or not directory.name
            ):
                raise ValueError("Dossier de transaction bilingue inattendu")

            def signed(name: str, field: str) -> dict[str, Any]:
                path = directory / name
                if path.is_symlink() or not path.is_file():
                    raise ValueError(f"Preuve manquante : {name}")
                data = json.loads(path.read_text(encoding="utf-8"))
                if not isinstance(data, dict) or not data.get(field):
                    raise ValueError(f"Preuve incorrecte : {name}")
                body = {key: value for key, value in data.items() if key != field}
                if data[field] != sha_object(body):
                    raise ValueError(f"Empreinte incorrecte : {name}")
                return data

            baseline = signed("baseline.json", "baseline_sha256")
            safety = signed("safety-update-plan.json", "plan_sha256")
            french = signed("french-update-plan.json", "plan_sha256")
            preflight = signed("preflight.json", "preflight_sha256")
            authorization = signed("authorization.json", "authorization_sha256")
            french_config_path = directory / "french-update-config.json"
            if french_config_path.is_symlink() or not french_config_path.is_file():
                raise ValueError("Configuration française manquante")
            french_config = json.loads(french_config_path.read_text(encoding="utf-8"))
            if not isinstance(french_config, dict):
                raise ValueError("Configuration française incorrecte")

            debate_id = self.config["debate_id"]
            if (
                baseline.get("debate_id") != debate_id
                or baseline.get("work_id") != directory.name
                or safety.get("debate_id") != debate_id
                or french.get("debate_id") != debate_id
                or french.get("languages") != ["fr"]
                or french.get("edit_summary_contract") != "page_specific_v1"
                or french.get("config_sha256") != sha_file(french_config_path)
                or french.get("new_manifest_sha256") != sha_file(self.manifest_path)
                or french_config.get("debate_id") != debate_id
                or french_config.get("languages") != ["fr"]
                or french_config.get("interlanguage_only") is not True
                or Path(str(french_config.get("corpus_root") or "")).resolve() != self.root
                or preflight.get("status") != "ready"
                or preflight.get("remote_write_authorized") is not False
                or preflight.get("remote_write_performed") is not False
                or preflight.get("english_plan_sha256") != plan.get("plan_sha256")
                or preflight.get("french_plan_sha256") != french.get("plan_sha256")
                or preflight.get("safety_plan_sha256") != safety.get("plan_sha256")
                or authorization.get("status") != "authorized"
                or authorization.get("remote_write_authorized") is not True
                or authorization.get("execution_started") is not True
                or authorization.get("baseline_sha256") != baseline.get("baseline_sha256")
                or authorization.get("preflight_sha256") != preflight.get("preflight_sha256")
            ):
                raise ValueError("La paire EN/FR ou les preuves signées divergent")

            french_ops = french.get("operations") or {}
            if any(french_ops.get(kind) for kind in (
                "create", "move", "redirect", "delete", "manual_review", "blocked"
            )):
                raise ValueError("Le plan français contient des opérations non interlangues")
            if any(
                row.get("language") != "fr"
                or row.get("edit_summary_policy") != "french_interlanguage_addition"
                or "only_interlanguage_addition" not in (row.get("preconditions") or [])
                for row in french_ops.get("update") or []
            ):
                raise ValueError("Mutation française hors ajout interlangue")
            safety_ops = safety.get("operations") or {}
            if any(safety_ops.get(kind) for kind in (
                "move", "redirect", "delete", "manual_review", "blocked"
            )):
                raise ValueError("Le plan de sécurité contient des opérations bloquées")

            # The preflight is a complete pair, not merely a plausible hash.
            expected = {}
            for row in plan.get("actions") or []:
                if row.get("language") != "en":
                    raise ValueError("Le plan anglais contient une autre langue")
                kind = str(row.get("operation") or "")
                if kind not in {"create", "update", "skip"}:
                    raise ValueError("Opération anglaise non autorisée")
                key = ("en", str(row.get("page_id") or ""), str(row.get("title") or ""))
                if not key[1] or not key[2] or key in expected:
                    raise ValueError("Identité anglaise absente ou dupliquée")
                expected[key] = (kind, kind != "create")
            for kind in ("update", "skip"):
                for row in french_ops.get(kind) or []:
                    key = ("fr", str(row.get("page_id") or ""), str(row.get("title") or ""))
                    if not key[1] or not key[2] or key in expected:
                        raise ValueError("Identité française absente ou dupliquée")
                    expected[key] = (kind, True)
            snapshots = preflight.get("remote_snapshots")
            if not isinstance(snapshots, list) or len(snapshots) != len(expected):
                raise ValueError("Préflight incomplet")
            observed = {}
            for row in snapshots:
                if not isinstance(row, dict):
                    raise ValueError("Snapshot invalide")
                key = (
                    str(row.get("language") or ""),
                    str(row.get("page_id") or ""),
                    str(row.get("title") or ""),
                )
                if key in observed:
                    raise ValueError("Snapshot dupliqué")
                observed[key] = (row.get("operation"), row.get("exists"))
            if observed != expected:
                raise ValueError("Le préflight ne couvre pas exactement les plans EN/FR")
        except (OSError, ValueError, TypeError, KeyError, IndexError) as exc:
            raise PublicationError(
                "Préflight bilingue attesté requis pour la publication anglaise"
            ) from exc

    def _desired_text(self, action: dict[str, Any], remote_text: str) -> tuple[str, str]:
        source_path = self.root / action["source_path"]
        if sha_file(source_path) != action["local_file_sha256"]:
            raise PublicationError(f"Fichier local modifié depuis le plan : {action['source_path']}")
        row = self._manifest_page(str(action["language"]), str(action["page_id"]))
        if row is None:
            raise PublicationError(f"Page absente du manifeste : {action['page_id']}")
        local_text = self._publication_text(row, source_path.read_text(encoding="utf-8"))
        parameter = action.get("parameter")
        local_target = local_text if not parameter else extract_parameter(local_text, str(parameter))
        if sha_text(local_target) != action["local_target_sha256"]:
            raise PublicationError(f"Cible locale modifiée depuis le plan : {action['page_id']}")
        def checked(desired: str) -> tuple[str, str]:
            # Run on the current revision even for a previously approved
            # plan. A stale release must not reintroduce a removed label.
            from wikidebia_update import assert_no_reintroduced_relation_titles, UpdateError
            try:
                assert_no_reintroduced_relation_titles(
                    remote_text, desired, action["language"], action["page_type"],
                )
            except UpdateError as exc:
                raise PageRevisionConflict(str(exc)) from exc
            return desired, local_target

        if GenericPublisher._classification_delta(self):
            return checked(self._editorial_delta_overlay(row, local_text, remote_text))
        decision = (self.operation.get("approved_existing_updates") or {}).get(action.get("page_id")) or {}
        if action["language"] == "en" and decision.get("canonical_proposed_sha256"):
            return checked(_same_work_relation_desired_text(decision, local_text, remote_text, action["page_type"]))
        desired = (
            local_text
            if not parameter
            else replace_parameter(
                remote_text,
                str(parameter),
                local_target,
                insert_if_missing=bool(
                    self.operation.get(
                        "insert_missing_parameter",
                        False,
                    )
                ),
            )
        )
        desired = self._remote_content_text(str(action["language"]), desired)
        return checked(desired)

    def _verify_written_revision(
        self,
        *,
        title: str,
        revision_id: int,
        desired_text: str,
        summary: str,
        tags: list[str] | None = None,
    ) -> dict[str, Any]:
        attempts = max(1, int(self.config.get("verification_attempts", 8)))
        delay = max(0.0, float(self.config.get("verification_delay_seconds", 2)))
        expected_tags = list(tags or self.tags)
        observed: dict[str, Any] | None = None
        for index in range(attempts):
            observed = self.adapter.read_revision(title, revision_id)
            if (
                observed
                and sha_text(str(observed.get("text", ""))) == sha_text(desired_text)
                and mediawiki_summary_matches(summary, str(observed.get("summary") or ""))
                and all(tag in (observed.get("tags") or []) for tag in expected_tags)
            ):
                return observed
            if index + 1 < attempts and delay:
                time.sleep(delay)
        self._log(
            {
                "event": "verification_failure",
                "title": title,
                "revision_id": revision_id,
                "expected_content_sha256": sha_text(desired_text),
                "expected_summary": summary,
                "expected_tags": expected_tags,
                "observed": observed,
            }
        )
        raise RevisionConflict(f"Échec de vérification de la révision {revision_id} pour {title}")

    def create_debate_test_receipt(
        self,
        *,
        plan: dict[str, Any],
        confirmation: str,
    ) -> dict[str, Any]:
        """Crée et vérifie la page Débat française canonique liée au plan signé."""
        self._verify_plan(plan, confirmation)
        self._validate_local()
        self._prepare_logging()
        if self.publication_profile not in DIRECT_PROFILES:
            raise PublicationError("Le test de la page Débat est réservé au profil de publication directe")
        if self.operation.get("kind") != "full_page":
            raise PublicationError("Le test de la page Débat exige une opération full_page")
        actions = [
            action
            for action in plan.get("actions", [])
            if action.get("language") == "fr" and action.get("page_type") == "debate"
        ]
        if len(actions) != 1:
            raise PublicationError(
                "Le plan doit contenir exactement une page Débat française canonique"
            )
        action = actions[0]
        if action.get("operation") != "create" or action.get("classification") != "remote_absent":
            raise CollisionError(
                "Le test canonique exige que la page Débat française soit absente dans le plan"
            )
        current_language = "fr"
        title = str(action["title"])
        _, user = self._site(current_language)
        summary = self._summary_for_page(current_language, str(action["page_id"]), "debate")
        action_tags = self._tags_for_action(action)
        source_path = self.root / str(action["source_path"])
        if sha_file(source_path) != action["local_file_sha256"]:
            raise PublicationError("Fichier local modifié depuis le plan")
        desired_text = source_path.read_text(encoding="utf-8")
        self.adapter.open_language(current_language, user)
        try:
            self.adapter.assert_identity(user)
            self._change_tag_gate(current_language)
            exists, _, _ = self.adapter.read_page(title)
            if exists:
                raise CollisionError("La page Débat française existe déjà depuis la simulation")
            revision_id = self.adapter.write_page(
                title=title, text=desired_text, summary=summary, tags=action_tags,
                expected_user=user, create_only=True, base_revision_id=None,
            )
            self._verify_written_revision(
                title=title, revision_id=revision_id, desired_text=desired_text, summary=summary, tags=action_tags
            )
        finally:
            self.adapter.close_language()
        receipt: dict[str, Any] = {
            "receipt_version": "wikidebia-debate-test-receipt-1",
            "status": "passed",
            "kit_version": KIT_VERSION,
            "validator_version": REQUIRED_VALIDATOR_VERSION,
            "plan_sha256": plan["plan_sha256"],
            "package_fingerprints": plan["package_fingerprints"],
            "debate_id": self.config["debate_id"],
            "operation_id": self.operation["id"],
            "language": current_language,
            "page_id": action["page_id"],
            "page_type": "debate",
            "canonical_title": title,
            "source_path": action["source_path"],
            "local_file_sha256": action["local_file_sha256"],
            "desired_sha256": action["desired_sha256"],
            "content_sha256": sha_text(desired_text),
            "revision_id": revision_id,
            "expected_user": user,
            "summary": summary,
            "tags": action_tags,
        }
        receipt["receipt_sha256"] = sha_object(receipt)
        self._log({"event": "canonical_debate_test_verified", **receipt})
        return receipt

    def _verify_debate_test_receipt(self, plan: dict[str, Any], receipt: dict[str, Any] | None) -> None:
        if (
            self.publication_profile not in DIRECT_PROFILES
            or self.operation.get("kind") != "full_page"
        ):
            return
        french_debate_actions = [
            action
            for action in plan.get("actions", [])
            if action.get("language") == "fr"
            and action.get("page_type") == "debate"
            and action.get("operation") == "create"
        ]
        # Le reçu canonique n'est requis que lorsqu'une page Débat française doit
        # réellement être créée. Une page déjà strictement équivalente est un skip
        # sûr et ne doit pas empêcher la commande intégrée de reprendre.
        if not french_debate_actions:
            return
        if not isinstance(receipt, dict):
            raise PublicationError("Le profil de publication directe exige --debate-test-receipt")
        copy = dict(receipt)
        claimed = copy.pop("receipt_sha256", None)
        if not claimed or claimed != sha_object(copy):
            raise PublicationError("Empreinte du reçu de test de la page Débat divergente")
        checks = {
            "receipt_version": "wikidebia-debate-test-receipt-1",
            "status": "passed",
            "kit_version": KIT_VERSION,
            "validator_version": REQUIRED_VALIDATOR_VERSION,
            "plan_sha256": plan.get("plan_sha256"),
            "package_fingerprints": plan.get("package_fingerprints"),
            "debate_id": self.config.get("debate_id"),
            "operation_id": self.operation.get("id"),
            "language": "fr",
            "page_type": "debate",
            "tags": self._tags_for_action(french_debate_actions[0]),
        }
        for field, expected in checks.items():
            if receipt.get(field) != expected:
                raise PublicationError(f"Reçu de test de la page Débat divergent : {field}")
        title = str(receipt.get("canonical_title") or "")
        language = "fr"
        matching_actions = [
            action
            for action in plan.get("actions", [])
            if action.get("language") == language
            and action.get("page_type") == "debate"
            and action.get("page_id") == receipt.get("page_id")
            and action.get("title") == title
        ]
        if len(matching_actions) != 1:
            raise PublicationError("La page Débat du reçu ne correspond pas au plan")
        action = matching_actions[0]
        if action.get("operation") != "create" or action.get("classification") != "remote_absent":
            raise PublicationError("L'action Débat du reçu n'est pas une création distante absente")
        action_checks = {
            "source_path": action.get("source_path"),
            "local_file_sha256": action.get("local_file_sha256"),
            "desired_sha256": action.get("desired_sha256"),
            "content_sha256": action.get("desired_sha256"),
            "summary": self._summary_for_action(action),
        }
        for field, expected in action_checks.items():
            if receipt.get(field) != expected:
                raise PublicationError(f"Reçu de test de la page Débat divergent : {field}")
        _, user = self._site(language)
        if receipt.get("expected_user") != user:
            raise PublicationError("Identité attendue divergente dans le reçu")
        revision_id = int(receipt.get("revision_id") or 0)
        if revision_id <= 0:
            raise PublicationError("Identifiant de révision invalide dans le reçu Débat")
        self.adapter.open_language(language, user)
        try:
            self.adapter.assert_identity(user)
            self._change_tag_gate(language)
            exists, latest_revision_id, latest_text = self.adapter.read_page(title)
            if not exists or latest_revision_id != revision_id:
                raise RevisionConflict(
                    "La page Débat testée n'est plus à la révision attestée"
                )
            if sha_text(latest_text) != receipt.get("content_sha256"):
                raise RevisionConflict("Le contenu courant de la page Débat testée diverge")
            observed = self.adapter.read_revision(title, revision_id)
            if not observed:
                raise RevisionConflict("Révision du test de la page Débat introuvable")
            if sha_text(str(observed.get("text", ""))) != receipt.get("content_sha256"):
                raise RevisionConflict("Contenu du test de la page Débat divergent")
            if observed.get("summary") != receipt.get("summary"):
                raise RevisionConflict("Résumé du test de la page Débat divergent")
            if any(tag not in (observed.get("tags") or []) for tag in (receipt.get("tags") or [])):
                raise RevisionConflict("Balise du test de la page Débat divergente")
        finally:
            self.adapter.close_language()

    def _corpus_version(self) -> str:
        for value in (
            self.manifest.get("release_version"),
            (self.manifest.get("release") or {}).get("version") if isinstance(self.manifest.get("release"), dict) else None,
            self.manifest.get("generated_date"),
        ):
            if isinstance(value, str) and value.strip():
                return value.strip()
        return "manifest-" + sha_file(self.manifest_path)[:16]

    def _save_published_state(self, language: str, actions: list[dict[str, Any]], plan: dict[str, Any]) -> None:
        base_value = self.config.get("published_state_dir") or ".state/published"
        base = self._resolve(base_value) / str(self.config["debate_id"]) / language
        latest = base / "latest.json"
        previous_pages: dict[str, dict[str, Any]] = {}
        previous = None
        if latest.is_file():
            try:
                previous = json.loads(latest.read_text(encoding="utf-8"))
                unsigned = dict(previous)
                claimed = unsigned.pop("state_sha256", None)
                if (
                    not isinstance(claimed, str)
                    or claimed != sha_object(unsigned)
                    or previous.get("debate_id") != self.config["debate_id"]
                    or previous.get("language") != language
                    or not isinstance(previous.get("pages"), list)
                ):
                    raise PublicationError("État publié antérieur invalide : attestation refusée")
                for row in previous["pages"]:
                    if not isinstance(row, dict) or not row.get("page_id"):
                        raise PublicationError("Inventaire publié antérieur invalide")
                    page_id = str(row["page_id"])
                    if page_id in previous_pages:
                        raise PublicationError("Identifiant dupliqué dans l'état publié antérieur")
                    previous_pages[page_id] = dict(row)
            except (OSError, ValueError, TypeError) as exc:
                raise PublicationError("État publié antérieur illisible : attestation refusée") from exc
        # Attestation is a complete read, never a best-effort inventory. An
        # incomplete API response or a concurrent wiki change cannot silently
        # become a signed, incomplete published state.
        titles = [str(action["title"]) for action in actions]
        if self._classification_delta():
            from wikidebia_update import _move_redirect_matches
            for action in actions:
                row = self._manifest_page(language, action["page_id"])
                if row and row.get("title_edit"):
                    exists, _, text = self.adapter.read_page(row["title_edit"]["old_title"])
                    if not exists or not _move_redirect_matches(text, action["title"]):
                        raise RevisionConflict("Redirection historique du renommage absente ou divergente")
        if len(titles) != len(set(titles)):
            raise PublicationError("Titres dupliqués dans l'attestation de publication")
        batch_reader = getattr(self.adapter, "read_pages", None)
        observed = (
            batch_reader(titles) if callable(batch_reader)
            else {title: self.adapter.read_page(title) for title in titles}
        )
        if not isinstance(observed, dict) or set(observed) != set(titles):
            raise RevisionConflict("Réponse MediaWiki incomplète pendant l'attestation")
        for action in actions:
            title = str(action["title"])
            exists, revision_id, remote_text = observed[title]
            if not exists or revision_id is None or int(revision_id) <= 0:
                raise RevisionConflict(f"Page distante absente pendant l'attestation : {title}")
            actual_sha = sha_text(remote_text)
            desired_sha = action.get("desired_sha256")
            if not isinstance(desired_sha, str) or len(desired_sha) != 64:
                raise PublicationError(f"Empreinte attendue absente du plan : {title}")
            if actual_sha != desired_sha:
                # A signed skip may be equivalent modulo MediaWiki newline
                # normalization: keep its original exact remote revision.
                if not (
                    action.get("operation") == "skip"
                    and actual_sha == action.get("remote_sha256")
                    and int(revision_id) == action.get("remote_revision_id")
                ):
                    raise RevisionConflict(f"Contenu distant divergent du plan pendant l'attestation : {title}")
            previous_pages[str(action["page_id"])] = {
                "page_id": str(action["page_id"]),
                "page_type": str(action.get("page_type") or "unknown"),
                "canonical_title": title,
                "content_sha256": actual_sha,
                "revision_id": int(revision_id),
                "status": "published",
            }
        instant = dt.datetime.now(dt.timezone.utc)
        now = (instant if getattr(self, "_progressive_report", None) is not None
               else instant.replace(microsecond=0)).isoformat().replace("+00:00", "Z")
        if getattr(self, "_selected_transaction", None) is not None:
            from wikidebia_selected_publication import preserve_prior_inventory
            selected_ids = self._selected_transaction["population"]["publication_ids"][language]
            pages = preserve_prior_inventory(previous, [previous_pages[pid] for pid in selected_ids],
                                             debate_id=self.config["debate_id"], language=language,
                                             selected_ids=selected_ids)
        else:
            pages = sorted(previous_pages.values(), key=lambda row: (row.get("page_type", ""), row.get("page_id", "")))
        receipt: dict[str, Any] = {
            "receipt_version": "wikidebia-publication-state-receipt-1.0",
            "kit_version": KIT_VERSION,
            "debate_id": self.config["debate_id"],
            "language": language,
            "corpus_version": self._corpus_version(),
            "published_at": now,
            "plan_sha256": plan["plan_sha256"],
            "pages": pages,
        }
        receipt["receipt_sha256"] = sha_object(receipt)
        receipt_base = self._resolve(self.config.get("receipts_dir") or ".state/receipts") / str(self.config["debate_id"])
        receipt_path = receipt_base / f"publication-{language}-{now.replace(':', '').replace('-', '')}.json"
        receipt_base.mkdir(parents=True, exist_ok=True)
        receipt_path.write_text(json.dumps(receipt, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
        state: dict[str, Any] = {
            "state_version": "wikidebia-published-state-1.0",
            "debate_id": self.config["debate_id"],
            "language": language,
            "corpus_version": self._corpus_version(),
            "publication_date": now,
            "source_manifest_sha256": sha_file(self.manifest_path),
            "plan_sha256": plan["plan_sha256"],
            "receipt_path": portable(receipt_path, self.project_root),
            "receipt_sha256": receipt["receipt_sha256"],
            "pages": pages,
        }
        state["state_sha256"] = sha_object(state)
        base.mkdir(parents=True, exist_ok=True)
        latest.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
        stamped = base / (now.replace(":", "").replace("-", "") + ".json")
        stamped.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")

    def publish(
        self,
        *,
        plan: dict[str, Any],
        confirmation: str,
        language: str | None = None,
        page_id: str | None = None,
        page_type: str | None = None,
        debate_test_receipt: dict[str, Any] | None = None,
        _progress: dict[tuple[str, str], str] | None = None,
    ) -> dict[str, int]:
        self._verify_plan(plan, confirmation)
        if getattr(self, "_progressive_report", None) is not None and any(
                value is not None for value in (language, page_id, page_type)):
            raise PublicationError("Le périmètre progressif approuvé ne peut pas être filtré à l'exécution")
        if self._classification_delta() and "fr" in self.languages and any(
                value is not None for value in (language, page_id, page_type)):
            raise PublicationError("Le différentiel bilingue ne peut être filtré à l'exécution")
        if getattr(self, "_selected_transaction", None) is not None and any(x is not None for x in (language, page_id, page_type)):
            raise PublicationError("Une publication sélective autorisée ne peut pas être filtrée")
        self._verify_debate_test_receipt(plan, debate_test_receipt)
        self._validate_local()
        self._prepare_logging()
        actions = list(plan["actions"])
        # The initial bilingual creation exception above is atomic: a page
        # filter must not turn it into an English-only bypass.
        if (
            self._english_translation_status() in {"ready", "published"}
            and self.operation.get("kind") == "full_page"
            and self.operation.get("id") != "workflow_final_publish_en"
            and any(a.get("language") == "en" and a.get("operation") in {"create", "update"} for a in actions)
            and any(a.get("language") == "fr" and a.get("operation") == "create" for a in actions)
            and (language is not None or page_id is not None or page_type is not None)
        ):
            raise PublicationError("Une création bilingue initiale ne peut être filtrée en publication anglaise isolée")
        if language:
            actions = [item for item in actions if item["language"] == language]
        if page_id:
            actions = [item for item in actions if item["page_id"] == page_id]
        if page_type:
            actions = [item for item in actions if item["page_type"] == page_type]
        if not actions:
            raise PublicationError("Aucune action ne correspond aux filtres")
        progress = self._load_progress(plan)
        if _progress is not None:
            progress.update(_progress)
        total_count = len(plan["actions"])
        self._write_progress(
            plan, progress, "running",
            phase="preflight", total_count=total_count, emit=True,
        )
        heartbeat_handle = self._start_progress_heartbeat(plan)
        counts = {"created": 0, "updated": 0, "skipped": 0}
        if any(action["operation"] == "move" for action in actions):
            counts["moved"] = 0
        deferred: list[dict[str, Any]] = []
        deferred_reasons: dict[str, str] = {}
        # Start with the final English lot only. In this workflow each
        # Argument edit is independent once Debate has been established.
        # The paired French publication still requires a complete English lot.
        allow_local_deferral = self._classification_delta() or (
            self.operation.get("id") == "workflow_final_publish_en"
            and self.operation.get("kind") == "full_page"
            and self.languages == ("en",)
        )
        phase = "execution"
        current_action: dict[str, Any] | None = None
        execution_started = False
        emit_stride = max(1, int(self.config.get("progress_emit_every_operations", 25)))
        grouped_progress = getattr(self, "_progressive_report", None) is not None
        completed_moves = set()

        def raise_deferred():
            ids = ", ".join(str(row["page_id"]) for row in deferred[:20])
            if len(deferred) > 20:
                ids += ", …"
            scope = "bilingue" if "fr" in self.languages else "anglaise"
            raise PartialPublicationError(
                f"Publication {scope} partielle : {len(deferred)} argument(s) à reprendre "
                f"({ids}). {len(progress)}/{total_count} pages traitées ; "
                "les autres arguments autorisés ont été traités sans écraser les pages en conflit.",
                deferred_page_ids=list(dict.fromkeys(row["page_id"] for row in deferred)),
                deferred_reasons=deferred_reasons,
            )

        try:
            for current_language in self.languages:
                language_actions = [item for item in actions if item["language"] == current_language]
                if not language_actions:
                    continue
                _, user = self._site(current_language)
                self.adapter.open_language(current_language, user)
                try:
                    self.adapter.assert_identity(user)
                    self._change_tag_gate(current_language)
                    for action in language_actions:
                        current_action = action
                        if not grouped_progress or not execution_started:
                            self._write_progress(
                                plan, progress, "running",
                                phase=phase, total_count=total_count, current_action=action,
                                deferred_actions=deferred, emit=not execution_started,
                            )
                        execution_started = True
                        summary = self._summary_for_action(action)
                        key = (str(action["language"]), str(action["page_id"]))
                        try:
                            row = self._manifest_page(current_language, action["page_id"]) if self._classification_delta() else None
                            if row and any(dep["page_id"] not in completed_moves
                                           for dep in row.get("link_retargets") or []):
                                raise PageRevisionConflict("Renommage nécessaire au lien non effectué")
                            result = self._execute_action(action, user, summary)
                            if row and row.get("title_edit"):
                                completed_moves.add(row["page_id"])
                        except PageRevisionConflict as exc:
                            if not allow_local_deferral or (action.get("page_type") != "argument" and not self._classification_delta()):
                                raise
                            # Do not let a previous observation of this page
                            # count as completed after a conflicting revision.
                            progress.pop(key, None)
                            if _progress is not None:
                                _progress.pop(key, None)
                            deferred.append(action)
                            if exc.api_code:
                                deferred_reasons[str(action["page_id"])] = "mediawiki_" + exc.api_code
                            self._log({"event": "page_conflict_deferred", **self._identity(action),
                                       "plan_sha256": plan["plan_sha256"],
                                       "error_type": type(exc).__name__, "api_code": exc.api_code})
                            self._write_progress(
                                plan, progress, "running", phase=phase,
                                total_count=total_count, current_action=action,
                                deferred_actions=deferred, emit=True,
                            )
                            continue
                        if key not in progress or result != "skipped":
                            progress[key] = result
                        if _progress is not None:
                            _progress.update(progress)
                        emit_now = len(progress) % emit_stride == 0 or len(progress) == total_count
                        # Progressive creations and exact skips are idempotent.
                        # Save the existing recovery checkpoint at reporting
                        # boundaries, not twice for each successful page.
                        if not grouped_progress or emit_now:
                            self._write_progress(
                                plan, progress, "running",
                                phase=phase, total_count=total_count, current_action=action,
                                deferred_actions=deferred, emit=emit_now,
                            )
                        counts[result] += 1
                        delay = max(0.0, float(self.config.get("write_delay_seconds", 0.5)))
                        if result in {"created", "updated", "moved"} and delay:
                            time.sleep(delay)
                    if deferred and not self._classification_delta():
                        current_action = deferred[0]
                        raise_deferred()
                    # Keep the existing per-language inventory only for a
                    # complete language lot. Other languages may still advance
                    # where their individual move dependencies succeeded.
                    if not any(row["language"] == current_language for row in deferred):
                        self._save_published_state(current_language, language_actions, plan)
                finally:
                    self.adapter.close_language()
            if deferred:
                current_action = deferred[0]
                raise_deferred()
            current_action = None
            phase = "completed"
            self._write_progress(
                plan, progress, "completed",
                phase=phase, total_count=total_count, emit=True,
            )
            return counts
        except BaseException as exc:
            # Also retain the current group on an ordinary keyboard interrupt.
            try:
                self._write_progress(
                    plan, progress, "failed",
                    phase=phase, total_count=total_count,
                    failed_action=current_action, error=exc, deferred_actions=deferred, emit=True,
                )
            except Exception:
                # Preserve the remote operation error if diagnostic storage
                # itself is unavailable.
                pass
            raise
        finally:
            if heartbeat_handle is not None:
                heartbeat_handle[0].set()
                heartbeat_handle[1].join(timeout=2)

    def _execute_editorial_move(self, action, row, user, summary):
        """One reviewed plan; move the history and retain the original address.

        If interrupted after the move, the exact redirect and target content
        allow the already-authorized content correction to resume.
        """
        from wikidebia_update import _move_redirect_matches, is_redirect

        old, new = row["title_edit"]["old_title"], action["title"]
        source_exists, source_rev, source = self.adapter.read_page(old)
        target_exists, target_rev, target = self.adapter.read_page(new)
        moved_now = False
        if target_exists:
            if (not source_exists or not _move_redirect_matches(source, new)
                    or target_rev is None or is_redirect(target)):
                raise PageRevisionConflict("Destination du renommage occupée ou redirection divergente")
        else:
            if (action["operation"] != "move" or not source_exists or source_rev is None
                    or is_redirect(source) or source_rev != action["remote_revision_id"]
                    or sha_text(source) != action["remote_sha256"]):
                raise PageRevisionConflict("Source du renommage modifiée ou absente")
            desired, _ = self._desired_text(action, source)
            if sha_text(desired) != action["desired_sha256"]:
                raise PublicationError("Contenu du renommage divergent du plan")
            rights = getattr(self.adapter, "user_rights", None)
            if not callable(rights) or "move" not in rights():
                raise PageRevisionConflict("Droit de déplacement MediaWiki absent")
            try:
                self.adapter.move_page(old_title=old, new_title=new, reason=summary,
                                       expected_user=user, leave_redirect=True)
            except Exception as exc:
                code = str(getattr(exc, "code", ""))
                if code in {"articleexists", "pagedeleted", "protectedpage", "protectedtitle", "permissiondenied",
                            "cantmove", "cantmove-anon", "immobilenamespace", "selfmove"}:
                    raise PageRevisionConflict("Déplacement MediaWiki refusé : " + code, api_code=code) from exc
                raise
            moved_now = True
            source_exists, _, source = self.adapter.read_page(old)
            target_exists, target_rev, target = self.adapter.read_page(new)
            if (not source_exists or not _move_redirect_matches(source, new)
                    or not target_exists or target_rev is None or sha_text(target) != action["remote_sha256"]):
                raise PageRevisionConflict("Déplacement effectué mais contenu ou redirection à vérifier")
            self._log({"event": "page_move_verified", **self._identity(action),
                       "old_title": old, "revision_id": target_rev, "summary": summary})
        current_sha = sha_text(target)
        if current_sha == action["desired_sha256"]:
            return "moved" if moved_now else "skipped"
        if action["operation"] != "move" or current_sha != action["remote_sha256"]:
            raise PageRevisionConflict("Contenu de la destination modifié depuis le plan")
        desired, _ = self._desired_text(action, target)
        if sha_text(desired) != action["desired_sha256"]:
            raise PublicationError("Correction après renommage divergente du plan")
        content_summary = editorial_delta_edit_summary(target, desired, row)
        tags = self._tags_for_action(action)
        revision = self.adapter.write_page(title=new, text=desired, summary=content_summary,
                                           tags=tags, expected_user=user, create_only=False,
                                           base_revision_id=target_rev)
        self._verify_written_revision(title=new, revision_id=revision, desired_text=desired,
                                      summary=content_summary, tags=tags)
        self._log({"event": "page_update_verified", **self._identity(action),
                   "old_revision_id": target_rev, "new_revision_id": revision, "summary": content_summary})
        return "moved" if moved_now else "updated"

    def _execute_action(self, action: dict[str, Any], user: str, summary: str) -> str:
        if (self.manifest.get("publication_scope") or {}).get("kind") == "progressive_local_projection":
            if getattr(self, "_progressive_execution_actions", {}).get(action.get("page_id")) != sha_object(action):
                raise PublicationError("Action progressive hors du plan bilingue autorisé")
        insertion = self._occurrence_insertion_receipt(action)
        action_tags = self._tags_for_action(action)
        if self._classification_delta():
            row = self._manifest_page(action["language"], action["page_id"])
            if row and row.get("title_edit"):
                return self._execute_editorial_move(action, row, user, summary)
        exists, revision_id, remote_text = self.adapter.read_page(action["title"])
        if action["operation"] == "create":
            source_path = self.root / action["source_path"]
            if sha_file(source_path) != action["local_file_sha256"]:
                raise PublicationError(f"Fichier local modifié : {action['source_path']}")
            row = self._manifest_page(str(action.get("language") or ""), str(action.get("page_id") or ""))
            if row is None:
                raise PublicationError(f"Page absente du manifeste : {action.get('language')}/{action.get('page_id')}")
            desired_text = self._publication_text(row, source_path.read_text(encoding="utf-8"))
            desired_text = self._remote_content_text(
                str(action.get("language") or ""), desired_text
            )
            if sha_text(desired_text) != action["desired_sha256"]:
                raise PublicationError(f"Contenu de création divergent du plan : {action['title']}")
            if exists:
                if revision_id is None:
                    raise PageRevisionConflict(f"Révision distante absente : {action['title']}")
                exact_argument_reuse = (
                    self._is_new_english_translation_page(row)
                    and (getattr(self, "_progressive_report", None) is not None
                         or self.operation.get("id") == "workflow_final_publish_en")
                    and row.get("page_type") == "argument"
                    and action["title"] == row.get("canonical_title")
                    and remote_text == desired_text
                )
                # The same exact reuse accepted at planning must remain
                # available if the page appears between planning and writing.
                # This is a skip, not an attribution or an update.
                if (self._is_new_english_translation_page(row)
                        and not exact_argument_reuse
                        and not self._verified_existing_translation_creation(
                            row=row,
                            title=action["title"],
                            revision_id=revision_id,
                            remote_text=remote_text,
                            summary=summary,
                            tags=action_tags,
                        )):
                    raise PageRevisionConflict(f"Collision anglaise non vérifiée depuis le plan : {action['title']}")
                if sha_text(remote_text) == action["desired_sha256"]:
                    self._log({"event": "resume_skip_equivalent", **self._identity(action), "revision_id": revision_id})
                    return "skipped"
                raise PageRevisionConflict(f"Collision créée depuis le plan : {action['title']}")
            new_revision = self.adapter.write_page(
                title=action["title"],
                text=desired_text,
                summary=summary,
                tags=action_tags,
                expected_user=user,
                create_only=True,
                base_revision_id=None,
            )
            self._verify_written_revision(
                title=action["title"], revision_id=new_revision, desired_text=desired_text, summary=summary, tags=action_tags
            )
            self._log({
                "event": "page_creation_verified",
                **self._identity(action),
                "new_revision_id": new_revision,
                "content_sha256": sha_text(desired_text),
                "summary": summary,
                "tags": action_tags,
            })
            return "created"
        if not exists or revision_id is None:
            raise PageRevisionConflict(f"Page distante absente : {action['title']}")
        desired_text, _ = self._desired_text(action, remote_text)
        current_sha = sha_text(remote_text)
        desired_sha = sha_text(desired_text)
        if desired_sha == current_sha:
            if insertion is not None:
                # A resumed insertion is not an ordinary content-equivalent
                # skip: prove that this exact approved edit was performed.
                from wikidebia_occurrence_adoption import verify_completed_insertion
                try:
                    verify_completed_insertion(
                        insertion, action, revision_id, remote_text,
                        self.adapter.read_revision(action["title"], revision_id),
                        user=user, summary=summary, tags=action_tags,
                    )
                except (ValueError, KeyError, TypeError, OSError, RuntimeError) as exc:
                    raise RevisionConflict("Reprise d'insertion non attestée : " + str(exc)) from exc
            self._log({"event": "skip_equivalent", **self._identity(action), "revision_id": revision_id})
            return "skipped"
        if action["operation"] == "skip":
            raise PageRevisionConflict(f"La page n'est plus équivalente : {action['title']}")
        if action["operation"] != "update":
            raise PublicationError(f"Opération non exécutable : {action['operation']}")
        if revision_id != action["remote_revision_id"] or current_sha != action["remote_sha256"]:
            raise PageRevisionConflict(f"Révision distante divergente depuis le plan : {action['title']}")
        if desired_sha != action["desired_sha256"]:
            raise PublicationError(f"Résultat local divergent du plan : {action['title']}")
        if self._classification_delta():
            row = self._manifest_page(action["language"], action["page_id"])
            if summary != editorial_delta_edit_summary(remote_text, desired_text, row):
                raise PublicationError("Résumé de correction différentielle divergent du contenu effectivement modifié")
        decision = (self.operation.get("approved_existing_updates") or {}).get(action.get("page_id")) or {}
        if decision.get("decision") == "same_work_relation_retarget":
            from wikidebia_update import retarget_argument_links
            if retarget_argument_links(remote_text, "en", action["page_type"],
                                       decision["relation_retargets"]) != desired_text:
                raise PublicationError("La réparation anglaise modifierait autre chose que les cibles de liens")
        if insertion is not None:
            from wikidebia_occurrence_adoption import verify_prewrite
            try:
                verify_prewrite(self.project_root, insertion, action, revision_id, remote_text, desired_text)
            except (ValueError, KeyError, TypeError, OSError, RuntimeError) as exc:
                raise RevisionConflict("Insertion devenue divergente : " + str(exc)) from exc
        new_revision = self.adapter.write_page(
            title=action["title"],
            text=desired_text,
            summary=summary,
            tags=action_tags,
            expected_user=user,
            create_only=False,
            base_revision_id=revision_id,
        )
        self._verify_written_revision(
            title=action["title"], revision_id=new_revision, desired_text=desired_text, summary=summary
        )
        event = "parameter_update_verified" if action["kind"] == "parameter_update" else "page_update_verified"
        self._log({
            "event": event,
            **self._identity(action),
            "old_revision_id": revision_id,
            "new_revision_id": new_revision,
            "old_content_sha256": current_sha,
            "new_content_sha256": desired_sha,
            "parameter": action.get("parameter"),
            "summary": summary,
            "tags": action_tags,
        })
        return "updated"

    @staticmethod
    def _identity(action: dict[str, Any]) -> dict[str, Any]:
        return {
            "operation_id": action["operation_id"],
            "language": action["language"],
            "page_id": action["page_id"],
            "page_type": action["page_type"],
            "title": action["title"],
        }


def load_config(path: str | Path) -> tuple[dict[str, Any], Path]:
    config_path = Path(path).expanduser().resolve()
    return json.loads(config_path.read_text(encoding="utf-8")), config_path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Kit générique de publication Wikidéb'IA : pages complètes ou paramètres ciblés."
    )
    parser.add_argument("--config", required=True)
    parser.add_argument("--pywikibot-dir")
    parser.add_argument("--mode", choices=("inspect", "plan", "debate-test", "publish"), default="plan")
    parser.add_argument("--plan-output", default="wikidebia_plan.json")
    parser.add_argument("--plan-input")
    parser.add_argument("--confirm-plan-sha256")
    parser.add_argument("--debate-test-receipt-output", default="wikidebia_debate_test_receipt.json")
    parser.add_argument("--debate-test-receipt")
    parser.add_argument("--language")
    parser.add_argument("--page-id")
    parser.add_argument("--page-type")
    parser.add_argument("--execute", action="store_true")
    args = parser.parse_args(argv)

    config, config_path = load_config(args.config)
    if args.pywikibot_dir:
        config["pywikibot_dir"] = args.pywikibot_dir
    project_root = Path(config.get("project_root") or Path.cwd()).expanduser().resolve()
    def resolve(value: str | Path) -> Path:
        candidate = Path(value).expanduser()
        return candidate.resolve() if candidate.is_absolute() else (project_root / candidate).resolve()
    family_file = config.get("family_file")
    operation_languages = config["operation"].get("languages") or config.get("languages") or []
    adapter = PywikibotAdapter(
        str(config["family"]),
        {language: str(config["sites"][language]["code"]) for language in operation_languages},
        resolve(config["pywikibot_dir"]),
        resolve(family_file) if family_file else None,
    )
    publisher = GenericPublisher(config, adapter, config_path)

    if args.mode == "inspect":
        if args.execute:
            raise PublicationError("inspect est strictement en lecture seule")
        print(json.dumps(publisher.inspect(), ensure_ascii=False, indent=2))
        return 0
    if args.mode == "plan":
        if args.execute:
            raise PublicationError("plan est strictement en lecture seule")
        plan = publisher.build_plan()
        Path(args.plan_output).write_text(
            json.dumps(plan, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        print(plan["plan_sha256"])
        print(json.dumps(plan["counts"], ensure_ascii=False, sort_keys=True))
        return 3 if plan["blockers"] else 0
    if args.mode == "debate-test":
        if not args.execute or not args.plan_input or not args.confirm_plan_sha256:
            raise PublicationError(
                "debate-test exige --execute, --plan-input et --confirm-plan-sha256"
            )
        plan = json.loads(Path(args.plan_input).read_text(encoding="utf-8"))
        receipt = publisher.create_debate_test_receipt(
            plan=plan,
            confirmation=args.confirm_plan_sha256,
        )
        Path(args.debate_test_receipt_output).write_text(
            json.dumps(receipt, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        print(receipt["receipt_sha256"])
        return 0
    if not args.execute or not args.plan_input or not args.confirm_plan_sha256:
        raise PublicationError(
            "publish exige --execute, --plan-input et --confirm-plan-sha256"
        )
    plan = json.loads(Path(args.plan_input).read_text(encoding="utf-8"))
    receipt = None
    if args.debate_test_receipt:
        receipt = json.loads(Path(args.debate_test_receipt).read_text(encoding="utf-8"))
    counts = publisher.publish(
        plan=plan,
        confirmation=args.confirm_plan_sha256,
        language=args.language,
        page_id=args.page_id,
        page_type=args.page_type,
        debate_test_receipt=receipt,
    )
    print(json.dumps(counts, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except PublicationError as exc:
        print(f"PUBLICATION BLOQUÉE : {exc}", file=sys.stderr)
        raise SystemExit(2)
