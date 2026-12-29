"""Exact title entry points must not change scope or bypass review gates."""
from contextlib import nullcontext
from copy import deepcopy
import json

import pytest

from test_translation_relevance import _scope_fixture
from wikidebia_title_selection import resolve_page_ids, resolve_occurrence_id
from wikidebia_translation_relevance import RelevanceError


def test_resolve_titles_without_mutating_source():
    inputs, _, _ = _scope_fixture()
    before = deepcopy(inputs)
    assert resolve_page_ids(*inputs, ["French_C", "French A"]) == ["C", "A"]
    assert resolve_occurrence_id(*inputs, "Debate FR", "French A") == "O1"
    assert resolve_occurrence_id(*inputs, "French A", "French C") == "O3"
    assert resolve_occurrence_id(*inputs, "French B", "French C") == "O4"
    assert inputs == before


@pytest.mark.parametrize("titles", [[], ["C"], ["french C"], ["Debate FR"],
                                    ["French C", "French_C"], ["French C#section"]])
def test_title_selection_rejects_noncanonical_or_duplicate_requests(titles):
    inputs, _, _ = _scope_fixture()
    with pytest.raises(RelevanceError):
        resolve_page_ids(*inputs, titles)


def test_unknown_occurrence_does_not_infer_an_edge():
    inputs, _, _ = _scope_fixture()
    with pytest.raises(RelevanceError, match="Unknown or ambiguous French occurrence"):
        resolve_occurrence_id(*inputs, "French B", "French D")


def test_collision_is_not_silently_disambiguated():
    inputs, _, _ = _scope_fixture()
    inputs[0]["graph"]["nodes"][0]["fr"]["canonical_title"] = "French_C"
    with pytest.raises(RelevanceError, match="ambiguous"):
        resolve_page_ids(*inputs, ["French C"])


def test_same_parent_child_different_polarity_needs_occurrence_id():
    inputs, _, _ = _scope_fixture()
    graph = inputs[0]["graph"]
    graph["edges"].append({"id": "E5", "parent_node_id": "A", "child_node_id": "C",
                           "status": "active", "relation": "objection", "order": 3})
    graph["occurrences"].append({"id": "O7", "node_id": "C", "parent_occurrence_id": "O1",
                                  "edge_id": "E5", "branch": "pro", "depth": 2,
                                  "occurrence_role": "secondary", "render_children": False, "order": 3})
    with pytest.raises(RelevanceError, match="ambiguous French occurrence"):
        resolve_occurrence_id(*inputs, "French A", "French C")


def test_relevance_cli_title_modes_use_identical_review(monkeypatch, tmp_path, capsys):
    import wikidebia_translation_relevance as relevance

    inputs, _, _ = _scope_fixture()
    monkeypatch.setattr(relevance, "workspace_inputs", lambda *a: inputs)
    common = ["--project-root", str(tmp_path), "--debate-id", "test", "--work-id", "WORK-TEST"]
    assert relevance.main(common + ["standalone-titles", "French C"]) == 0
    by_title = json.loads(capsys.readouterr().out)
    assert relevance.main(common + ["standalone", "C"]) == 0
    assert json.loads(capsys.readouterr().out) == by_title
    assert by_title["review"]["page_ids"] == ["C"]
    assert by_title["preview"]["status"] == "blocked"
    assert not by_title["publication_authorized"]
    assert relevance.main(common + ["titles-context", "French C"]) == 0
    assert json.loads(capsys.readouterr().out)["pages"][0]["page_id"] == "C"
    assert relevance.main(common + ["occurrence-titles-context", "French B", "French C"]) == 0
    assert json.loads(capsys.readouterr().out)["occurrence"]["occurrence_id"] == "O4"


def test_insertion_title_entry_resolves_under_existing_lock(monkeypatch, tmp_path):
    import wikidebia_occurrence_insertion as insertion
    from test_occurrence_insertion import fixture

    inputs, normalization, client = fixture()
    monkeypatch.setattr(insertion, "exclusive_lock", lambda *a: nullcontext())
    monkeypatch.setattr(insertion, "_validated_inputs",
                        lambda *a: (tmp_path, {}, inputs, normalization))
    by_title = insertion.run_insertion(tmp_path, "test", "WORK-TEST",
                                       occurrence_titles=["French B", "French C"], client=client)
    by_id = insertion.run_insertion(tmp_path, "test", "WORK-TEST",
                                    occurrence_id="O4", client=client)
    assert by_title == by_id
    assert not by_title["publication_authorized"]
    with pytest.raises(RelevanceError):
        insertion.run_insertion(tmp_path, "test", "WORK-TEST", occurrence_id="O4",
                                occurrence_titles=["French B", "French C"], client=client)
    with pytest.raises(RelevanceError):
        insertion.run_insertion(tmp_path, "test", "WORK-TEST",
                                occurrence_titles=["French B", "French C"], client=client,
                                confirm_preview_sha256="a" * 64)


@pytest.mark.parametrize("command, option, titles, field", [
    ("corpus-workspace-translation-relevance", "--page-titles", ["French A"], "page_titles"),
    ("corpus-workspace-translation-relevance", "--standalone-page-titles", ["French C"], "standalone_page_titles"),
    ("corpus-workspace-translation-relevance", "--occurrence-titles", ["French B", "French C"], "occurrence_titles"),
    ("corpus-workspace-occurrence-insertion", "--occurrence-titles", ["French B", "French C"], "occurrence_titles"),
])
def test_management_cli_title_dispatch(command, option, titles, field, monkeypatch, tmp_path):
    import wikidebia_manage as manage
    calls = []

    def dispatch(root, debate_id, **kwargs):
        calls.append(kwargs)
        return 0

    monkeypatch.setattr(manage, command.replace("-", "_"), dispatch)
    assert manage.main(["--root", str(tmp_path), command, "test", "--work-id", "WORK-TEST",
                        option, *titles]) == 0
    assert calls[0][field] == titles
