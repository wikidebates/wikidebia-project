from __future__ import annotations

from typing import Any


def reuses_existing_english_page(node: dict[str, Any] | None) -> bool:
    if not isinstance(node, dict):
        return False
    wiki = ((((node.get("pages") or {}).get("en") or {}).get("wiki") or {}))
    en = node.get("en") or {}
    return (
        wiki.get("check_status") == "equivalent_existing"
        and wiki.get("decision") == "reuse_existing"
        and bool(en.get("canonical_title"))
        and en.get("title_status") == "locked"
    )


def english_translation_status(manifest: dict[str, Any] | None) -> str:
    """Return the explicit English translation state.

    The workflow state is read directly from ``translation_status.en``. Absence of
    the field remains strict and does not depend on the declared norm version.
    """
    if not isinstance(manifest, dict):
        return "pending"
    status = ((manifest.get("translation_status") or {}).get("en"))
    return str(status or "pending")


def english_translation_deferred(manifest: dict[str, Any] | None) -> bool:
    """Return whether English production is explicitly deferred.

    The status is an operational workflow declaration, not a migration of the
    corpus' editorial norm.  It therefore applies to legacy 1.2.x corpora when
    explicitly present; absence of the field remains strict for backwards
    compatibility.
    """
    if not isinstance(manifest, dict):
        return False
    return english_translation_status(manifest) == "deferred"


def selected_english_population(ctx) -> dict[str, frozenset[str]] | None:
    """Resolve language-specific ownership from independently verified evidence.

    Never infer omission from missing titles, files or batches. In particular,
    a damaged receipt must produce a blocking finding, not a smaller expected
    population. Cache only the verified result within this validation run.
    """
    cache_key = "_verified_selected_english_population"
    if cache_key in ctx.cache:
        return ctx.cache[cache_key]
    from .translation_relevance import (
        APPLICATION_PATH, SOURCE_REGISTRY_PATH, SCOPE_PATH, TARGET_GRAPH_PATH,
        REVIEW_PATH, _require, validate_finalized_scope,
    )
    manifest = ctx.manifest() or {}
    control = (manifest.get("editorial_controls") or {}).get("translation_scope_application")
    if control is None and not any(ctx.exists(path) for path in
                                   (APPLICATION_PATH, SOURCE_REGISTRY_PATH, SCOPE_PATH, TARGET_GRAPH_PATH)):
        ctx.cache[cache_key] = None
        return None
    try:
        _require(isinstance(control, dict) and control.get("profile") == "selected-en-content-lock-1.0",
                 "missing selective application capability")
        original, metadata, content, scope, review, application, target = [
            ctx.load_json(path, required=True) for path in (
                SOURCE_REGISTRY_PATH, "data/fr_page_metadata_lock.json", "data/fr_content_lock.json",
                SCOPE_PATH, REVIEW_PATH, APPLICATION_PATH, TARGET_GRAPH_PATH)
        ]
        validate_finalized_scope(original, metadata, content, scope, review)
        from .translation_relevance import _hash
        graph = scope["preview"]["target_graph"]
        _require(control["receipt_sha256"] == application["scope_receipt_sha256"] == scope["receipt_sha256"]
                 and control["target_graph_sha256"] == application["target_graph_sha256"] == _hash(graph)
                 and target["graph"] == graph and target["graph_sha256"] == _hash(graph)
                 and target["scope_receipt_sha256"] == scope["receipt_sha256"]
                 and application["source_registry_sha256"] == _hash(original)
                 and application["review_sha256"] == review["review_sha256"],
                 "unbound language population")
        plan = scope["execution_plan"]
        values = {
            "selected": frozenset(scope["preview"]["selected_page_ids"]),
            "translated": frozenset(plan["argument_translation_ids"]),
            "reused": frozenset(plan["reuse_existing_english_ids"]),
            "omitted": frozenset(plan["excluded_page_ids"]),
        }
        if scope["scope"] == "standalone":
            values["standalone"] = True
        registry = ctx.registry() or {}
        current = registry["graph"]
        source_graph = original["graph"]
        active = {row["id"] for row in current["nodes"] if row["status"] == "active"}
        _require(values["selected"] == values["translated"] | values["reused"]
                 and not values["translated"] & values["reused"]
                 and not values["selected"] & values["omitted"]
                 and active == values["selected"] | values["omitted"]
                 and current["edges"] == source_graph["edges"]
                 and current["occurrences"] == source_graph["occurrences"],
                 "selected population does not match preserved French graph")
        for key, field in (("selected", "selected_page_ids"), ("translated", "translated_page_ids"),
                           ("reused", "reused_page_ids"), ("omitted", "omitted_page_ids")):
            _require(application[field] == sorted(values[key]), "divergent selected population: " + key)
        ctx.cache[cache_key] = values
        return values
    except (ValueError, KeyError, TypeError, AttributeError, OSError) as exc:
        ctx.report.error("WDV-BIL-001", "Périmètre linguistique non vérifiable : " + str(exc),
                         path=APPLICATION_PATH)
        ctx.cache[cache_key] = None
        return None
