"""Private transaction primitives shared by the detached publication flows.
No Work or complete corpus is fabricated; paths stay within the project.
"""
from pathlib import Path
import re
from wikidebia_corpus_build import assert_control_directory, write_json
from wikidebia_direct_page_evidence import DirectPageError as RelevanceError, _digest, _read
from wikidebia_publish import PublicationError
from wikidebia_public_visibility import AnonymousMediaWiki
from wikidebia_translation_request import verify_request, _page_type, _declared_target, _title, prepare_request

PENDING = {"target_discovery_required", "candidate_title_absent_discovery_required"}
PRESENT = "equivalence_review_required"


def _require(condition, message):
    if not condition:
        raise PublicationError(message)


def _signed(value, key):
    _require(isinstance(value, dict) and value.get(key) == _digest({k:v for k,v in value.items() if k != key}),
             "Invalid occurrence publication fingerprint: " + key)


def _seal(value, key):
    return {**value, key: _digest(value)}


def _hex(value):
    return isinstance(value, str) and re.fullmatch(r"[a-f0-9]{64}", value) is not None


def _control(root, parts, *, create=False):
    path = root
    for part in parts:
        path = assert_control_directory(path / part, root, create=create)
    return path


def _load(root, rel, key=None):
    value = _read(_safe_file(root, rel))
    if key:
        _signed(value, key)
    return value


def _once(path, value):
    _require(not path.is_symlink(), "Unsafe occurrence publication artifact")
    if path.exists():
        _require(_read(path) == value, "Existing occurrence publication artifact differs: " + path.name)
    else:
        write_json(path, value)


def _public_client():
    from wikidebia_public_visibility import AnonymousMediaWiki
    client = AnonymousMediaWiki()
    client.headers["Cache-Control"] = "no-cache"
    return client


def _check_config(saved, expected):
    # The producer's version is provenance; every operational setting,
    # identity, path, tag and scope remains exactly bound to the saved plan.
    _require(isinstance(saved, dict) and isinstance(saved.get("kit_version"), str)
             and bool(saved["kit_version"])
             and {k:v for k,v in saved.items() if k != "kit_version"}
                 == {k:v for k,v in expected.items() if k != "kit_version"},
             "Unexpected occurrence publication configuration")


def _safe_file(root, relative):
    root = root.resolve()
    relative = Path(relative)
    _require(not relative.is_absolute() and ".." not in relative.parts,
             "Unsafe insertion evidence path")
    path = root
    for part in relative.parts:
        path = path / part
        _require(not path.is_symlink(), "Unsafe insertion evidence symlink")
    _require(path.is_file() and path.resolve().is_relative_to(root),
             "Missing insertion evidence: " + str(relative))
    return path


def _require_request(condition, message):
    if not condition:
        raise RelevanceError(message)


def _client(client):
    if client is not None:
        return client
    result = AnonymousMediaWiki()
    result.headers["Cache-Control"] = "no-cache"
    return result


class _ArchivedRequest:
    """Replay the archived intake observations, including an absent candidate.

    This is used to establish the consistency of the old request only. It
    cannot authorize work or attest current public absence/presence.
    """
    def __init__(self, saved):
        self.data = {"fr": {}, "en": {}}
        for row in saved["pages"]:
            for language, title, observed in (
                ("fr", row["title_fr"], row["french"]),
                ("en", row["candidate_english_title"], row["english"]),
            ):
                if language == "en" and title is None:
                    _require_request(observed is None, "Unexpected archived English observation")
                    continue
                _require_request(title and title not in self.data[language] and isinstance(observed, dict),
                         "Ambiguous archived request identity")
                if language == "en" and observed["status"] == "absent":
                    value = {"exists": False}
                else:
                    _require_request(observed["status"] == "present", "Unverified archived page")
                    value = {"exists": True, "redirect": False, "canonical_title": title,
                             "revision_id": observed["revision_id"], "text": observed["text"]}
                self.data[language][title] = value

    def pages(self, language, titles):
        return {title: self.data[language][title] for title in titles}


def _verify_archived(saved):
    _require_request(saved.get("status") == "review_required" and not saved.get("blocking_issues"),
             "Continuation requires an unblocked direct request")
    return verify_request(saved, client=_ArchivedRequest(saved))


def _pending_pages(saved):
    mode = saved["request"]["mode"]
    _require_request(mode in {"standalone", "insertion"}, "Link-only requests do not require translation")
    rows = saved["pages"] if mode == "standalone" else saved["pages"][1:]
    _require_request(all(row["next_action"] in PENDING | {PRESENT} for row in rows),
             "Unresolved public identity blocks translation handoff")
    pending = [row for row in rows if row["next_action"] in PENDING]
    _require_request(pending, "No untranslated page in this request; review the existing English equivalents")
    return pending, [row["title_fr"] for row in rows if row["next_action"] == PRESENT]



def _only_new_link(before, after, title):
    """Allow only an exact insertion of the newly declared FR interlanguage link.

    Accept the existing publisher's layout as well as the detached editor's
    layout, including an already-empty link parameter. No content rewriting,
    retargeting or unrelated whitespace normalization is permitted.
    """
    old_kind, old = _page_type(before, "fr")
    new_kind, new = _page_type(after, "fr")
    if old_kind != "argument" or new_kind != old_kind or _declared_target(old) is not None:
        return False
    if _declared_target(new) != title:
        return False
    old_params = {k:v for k,v in old.params.items() if k != "interlangue"}
    new_params = {k:v for k,v in new.params.items() if k != "interlangue"}
    if old_params != new_params:
        return False
    link = new.get("interlangue")
    pattern = re.escape(link) if "interlangue" in old.params else r"\|\s*interlangue\s*=\s*" + re.escape(link)
    for match in re.finditer(pattern, after):
        for start in {match.start(), match.start()-1}:
            for end in {match.end(), match.end()+1}:
                if start < 0 or end > len(after):
                    continue
                if start != match.start() and after[start:match.start()] != "\n":
                    continue
                if end != match.end() and after[match.end():end] != "\n":
                    continue
                if after[:start] + after[end:] == before:
                    return True
    return False


def resume_insertion(saved, *, translated_child=None, client=None):
    """Refresh only an unresolved child after its translation is publicly present.

    Return an ordinary direct request, ready for the same contextual review
    and insertion publisher. The old request does not confer equivalence or
    publication approval on the new page.
    """
    source = _verify_archived(saved)
    _require_request(source["request"]["mode"] == "insertion", "Expected an insertion request")
    parent, child = source["pages"]
    _require_request(parent["next_action"] == PRESENT and child["next_action"] in PENDING,
             "Continuation requires an existing parent and a previously unresolved child")
    explicit = dict(source["request"]["english_candidates"])
    if translated_child is not None:
        target = _title(translated_child)
        _require_request(child["candidate_english_title"] in (None, target),
                 "New English child conflicts with the original explicit candidate")
        explicit[child["title_fr"]] = target
    public = _client(client)
    fresh = prepare_request("insertion", source["request"]["french_titles"], list(explicit.items()), client=public)
    _require_request(fresh["status"] == "review_required" and not fresh["blocking_issues"],
             "Current insertion request is blocked")
    new_parent, new_child = fresh["pages"]
    _require_request(new_parent == parent and fresh["relation"] == source["relation"],
             "Original parent or contextual relation changed; prepare a new insertion request")
    _require_request(new_child["next_action"] == PRESENT,
             "Child translation is not yet a publicly present direct English candidate")
    target = new_child["candidate_english_title"]
    _require_request(child["candidate_english_title"] in (None, target),
             "Current child differs from the original explicit candidate")
    before, after = child["french"], new_child["french"]
    _require_request(before == after or (
        after["revision_id"] > before["revision_id"]
        and new_child["declared_english_title"] == target
        and _only_new_link(before["text"], after["text"], target)),
        "French child changed beyond the new interlanguage link; review fresh source")
    for row in (new_parent, new_child):
        public.html("en", row["candidate_english_title"])
    return fresh
