"""Preserve editorial prose before, between and after imported quotations."""

from __future__ import annotations

import copy
from typing import Any, Mapping, Sequence, Callable

from wikidebia_graph_extract import iter_templates, normalize_key


def inventory_passages(value: str, node_id: str) -> list[dict[str, Any]]:
    calls = [c for c in iter_templates(value or "") if normalize_key(c.name) == "citation"]
    result: list[dict[str, Any]] = []
    cursor = 0
    for index, call in enumerate(calls, 1):
        start = value.find(call.raw, cursor)
        if start < 0:
            raise ValueError(f"Citations imbriquées ou chevauchantes dans {node_id}")
        gap = value[cursor:start]
        if gap.strip():
            result.append({"id": f"{node_id}-P{len(result)+1:03d}",
                           "before_citation_id": f"{node_id}-C{index:03d}", "text": gap})
        cursor = start + len(call.raw)
    gap = (value or "")[cursor:]
    if gap.strip():
        result.append({"id": f"{node_id}-P{len(result)+1:03d}",
                       "before_citation_id": None, "text": gap})
    return result


def blank_translations(passages: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    return [{"id": p["id"], "before_citation_id": p["before_citation_id"],
             "source_text": p["text"], "text": "", "equivalent_to_french": False,
             "review_note": ""} for p in passages]


def validate_translations(rows: Any, sources: Sequence[Mapping[str, Any]], node_id: str) -> list[dict[str, Any]]:
    if not isinstance(rows, list) or len(rows) != len(sources):
        raise ValueError(f"Couverture des passages hors Citation incomplète dans {node_id}")
    result = []
    for row, source in zip(rows, sources):
        if not isinstance(row, dict) or any(row.get(k) != source.get(k) for k in ("id", "before_citation_id")):
            raise ValueError(f"Ordre ou ancrage des passages hors Citation modifié dans {node_id}")
        if row.get("source_text") != source.get("text"):
            raise ValueError(f"Source d'un passage hors Citation modifiée dans {node_id}")
        if not isinstance(row.get("text"), str) or not row["text"].strip():
            raise ValueError(f"Traduction d'un passage hors Citation absente dans {node_id}")
        if row.get("equivalent_to_french") is not True or len(str(row.get("review_note") or "").strip()) < 12:
            raise ValueError(f"Revue d'un passage hors Citation absente dans {node_id}")
        result.append(copy.deepcopy(row))
    return result


def render_sequence(citations: Sequence[Mapping[str, Any]], passages: Sequence[Mapping[str, Any]],
                    renderer: Callable[[Mapping[str, Any]], str]) -> str:
    ids = [c.get("id") for c in citations]
    if len(set(ids)) != len(ids):
        raise ValueError("Identifiants de citation dupliqués")
    positions = {value: i for i, value in enumerate(ids)}
    positions[None] = len(ids)
    previous = -1
    by_anchor: dict[Any, list[str]] = {}
    passage_ids = set()
    for passage in passages:
        anchor = passage.get("before_citation_id")
        if anchor not in positions or positions[anchor] < previous or passage.get("id") in passage_ids:
            raise ValueError("Ancrage, ordre ou identité des passages hors Citation invalide")
        text = passage.get("text")
        if not isinstance(text, str) or not text.strip():
            raise ValueError("Passage hors Citation vide")
        previous = positions[anchor]
        passage_ids.add(passage.get("id"))
        by_anchor.setdefault(anchor, []).append(text)
    result = []
    for citation in citations:
        result.extend(by_anchor.get(citation.get("id"), []))
        result.append(renderer(citation))
    result.extend(by_anchor.get(None, []))
    return "".join(result)


def deferred_quote_additions(old_text: str, new_text: str, old_ids: Sequence[str],
                             old_missing: Sequence[str], new_ids: Sequence[str],
                             new_missing: Sequence[str]) -> list[str]:
    """Recognize only insertion of previously deferred occurrences.

    Reuse the ordinary wikicode parser; compare non-quote fields, and retain
    each existing Quote block byte-for-byte, including its collection note.
    No remote write or editorial approval is inferred here.
    """
    import re
    from wikidebia_graph_extract import _template_spans, parse_template
    from wikidebia_update import top_level_parameter_map

    groups = (old_ids, old_missing, new_ids, new_missing)
    if any(not isinstance(group, (list, tuple))
           or any(not isinstance(cid, str) or not cid for cid in group)
           or len(group) != len(set(group)) for group in groups):
        raise ValueError("Identifiants de citations différées invalides")
    before, remaining, after, pending = map(set, groups)
    if (before & remaining or after & pending
            or before | remaining != after | pending
            or not pending < remaining or not before <= after
            or list(old_ids) != [cid for cid in new_ids if cid in before]):
        raise ValueError("L'ajout ne correspond pas exactement aux citations différées")
    old_model, old_pos, old_fields = top_level_parameter_map(old_text, "en", "argument")
    new_model, new_pos, new_fields = top_level_parameter_map(new_text, "en", "argument")
    old_quotes = old_fields.pop("quotes", "")
    new_quotes = new_fields.pop("quotes", "")
    if (old_model != new_model or old_pos != new_pos
            or list(old_fields.items()) != list(new_fields.items())):
        raise ValueError("Le complément modifie des champs autres que quotes")

    def blocks(value):
        # The underlying parser returns nested spans too. Keep only the
        # outer templates; nested markup within a quotation stays untouched.
        spans = []
        for start, end in _template_spans(value):
            if spans and start < spans[-1][1]:
                continue
            spans.append((start, end))
        if not spans:
            if value.strip():
                raise ValueError("Texte hors citation inattendu")
            return []
        if value[:spans[0][0]].strip():
            raise ValueError("Texte avant citation inattendu")
        result = []
        for index, (start, end) in enumerate(spans):
            raw = value[start:end]
            call = parse_template(raw)
            if call is None or call.name != "Quote":
                raise ValueError("Modèle hors Quote dans le complément")
            following = value[end:spans[index + 1][0] if index + 1 < len(spans) else len(value)].strip()
            if following and not re.fullmatch(r"<small>Collection: [^<>]+</small>", following):
                raise ValueError("Passage éditorial hors citation dans le complément")
            result.append((raw, following))
        return result

    old_blocks, new_blocks = blocks(old_quotes), blocks(new_quotes)
    if len(old_blocks) != len(old_ids) or len(new_blocks) != len(new_ids):
        raise ValueError("Nombre de citations différent des occurrences contrôlées")
    current = dict(zip(new_ids, new_blocks))
    if any(current[cid] != block for cid, block in zip(old_ids, old_blocks)):
        raise ValueError("Une citation déjà publiée a été modifiée")
    return [cid for cid in new_ids if cid not in before]
