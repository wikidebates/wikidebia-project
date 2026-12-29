"""Bounded anonymous backlink inventory."""
import pytest


def test_anonymous_backlinks_follow_continuation_and_refuse_partial_results(monkeypatch):
    import json
    from urllib.parse import parse_qs, urlsplit
    from wikidebia_public_visibility import AnonymousMediaWiki, PublicUnavailable
    reader = AnonymousMediaWiki()
    requests = []

    def read(language, url):
        params = parse_qs(urlsplit(url).query)
        requests.append(params)
        if "blcontinue" not in params:
            data = {"query": {"backlinks": [{"pageid": 1, "ns": 0, "title": "First"}]},
                    "continue": {"continue": "-||", "blcontinue": "0|2"}}
        else:
            assert params["blcontinue"] == ["0|2"]
            data = {"query": {"backlinks": [{"pageid": 2, "ns": 0, "title": "Second"}]}}
        return json.dumps(data).encode()

    monkeypatch.setattr(reader, "_read", read)
    assert reader.backlinks("en", "Parent") == ["First", "Second"]
    assert len(requests) == 2 and requests[0]["bltitle"] == ["Parent"]
    with pytest.raises(PublicUnavailable, match="oversized"):
        reader.backlinks("en", "Parent", max_pages=1)
    monkeypatch.setattr(reader, "_read", lambda *args: b'{"query":{}}')
    with pytest.raises(PublicUnavailable, match="Incomplete"):
        reader.backlinks("en", "Parent")
