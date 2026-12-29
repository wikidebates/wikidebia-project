from copy import deepcopy

import pytest

from wikidebia_validator.selected_render import check_french_delta, _target_view
from wikidebia_validator.translation_relevance import RelevanceValidationError


def test_french_delta_allows_only_a_new_exact_interlanguage():
    before = b"{{Argument\n|summary=Unchanged text\n}}\n"
    after = b"{{Argument\n|summary=Unchanged text\n|interlangue={{Lien interlangue|langue=en|page=Target}}\n}}\n"
    assert check_french_delta(before, after, "Target") == "interlanguage_only"
    assert check_french_delta(after, after, "Target") == "unchanged"
    assert check_french_delta(before, before, None) == "unchanged"
    with pytest.raises(RelevanceValidationError, match="omitted French page changed"):
        check_french_delta(before, after, None)
    with pytest.raises(RelevanceValidationError, match="outside interlanguage"):
        check_french_delta(before, after.replace(b"Unchanged", b"Altered"), "Target")
    with pytest.raises(RelevanceValidationError, match="incorrect selected French link"):
        check_french_delta(before, after.replace(b"page=Target", b"page=Other"), "Target")


def test_french_delta_preserves_comments_and_existing_links():
    before = b"<!--historical-->{{Argument\n|summary=Text<!--internal-->\n|interlangue=\n}}\n"
    after = before.replace(b"|interlangue=\n", b"|interlangue=\n{{Lien interlangue|langue=en|page=Target}}")
    assert check_french_delta(before, after, "Target") == "interlanguage_only"
    with pytest.raises(RelevanceValidationError, match="outside interlanguage"):
        check_french_delta(before, after.replace(b"internal", b"changed!"), "Target")
    with pytest.raises(RelevanceValidationError, match="existing French link or bytes changed"):
        check_french_delta(after, after + b"\n", "Target")


def test_target_view_has_independent_relations_and_order():
    registry = {"graph": {"nodes": [{"id": n, "status": "active"} for n in "ABC"],
                          "edges": [{"id": "E1", "parent_node_id": "A", "child_node_id": "B"}],
                          "occurrences": [{"id": "O1"}]}}
    before = deepcopy(registry)
    target = {"node_ids": ["A", "C"], "relations": [
        {"id": "EN-1", "parent_node_id": "A", "child_node_id": "C", "relation": "objection"}],
        "occurrences": [{"id": "O2", "edge_id": "EN-1", "order": 2}]}
    view = _target_view(registry, target)
    assert [row["id"] for row in view["graph"]["nodes"]] == ["A", "C"]
    assert view["graph"]["edges"][0]["id"] == "EN-1"
    assert view["graph"]["edges"][0]["order"] == 2
    assert registry == before
