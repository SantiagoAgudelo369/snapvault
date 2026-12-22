from pathlib import Path

import pytest
import requests

from snapvault.extractors import extract, wikipedia
from snapvault.models import Context, fallback_title
from snapvault.render import render_blocks

URL = "https://en.wikipedia.org/wiki/Sample_article"
FIXTURE = Path(__file__).parent / "fixtures" / "wikipedia_api.json"


class Response:
    def __init__(self, text):
        self.text = text

    def raise_for_status(self):
        pass


class HTTP:
    """Fake client: serves one body, or raises when given an exception."""

    def __init__(self, result):
        self.result = result
        self.calls = []

    def get(self, url, **kwargs):
        self.calls.append((url, kwargs.get("params")))
        if isinstance(self.result, Exception):
            raise self.result
        return Response(self.result)


def http_error(status):
    response = requests.Response()
    response.status_code = status
    return requests.HTTPError(response=response)


def run(tmp_path, result, url=URL):
    http = HTTP(result)
    note, source = extract({"kind": "url", "url": url}, Context(tmp_path, http))
    assert source == "wikipedia"
    (address, params), = http.calls
    assert address == "https://en.wikipedia.org/w/api.php"
    assert params["titles"] == "Sample article"
    assert params["exintro"] == params["explaintext"] == params["redirects"] == "1"
    return note, render_blocks(note.blocks)


@pytest.mark.parametrize("url", [
    URL, URL + "#History", "https://en.m.wikipedia.org/wiki/Sample%20article",
])
def test_introduction(tmp_path, url):
    note, body = run(tmp_path, FIXTURE.read_text(), url)
    assert note.title == "Sample article"
    assert body == "First paragraph.\n\nSecond paragraph."
    assert note.warnings == []


@pytest.mark.parametrize("path,title", [
    ("AC/DC", "AC/DC"), ("Caf%C3%A9", "Caf\u00e9"), ("2001:_A_Space_Odyssey", "2001: A Space Odyssey"),
])
def test_article_titles(path, title):
    assert wikipedia.article_title(f"https://en.wikipedia.org/wiki/{path}") == title


@pytest.mark.parametrize("url", [
    "https://en.wikipedia.org/", "https://en.wikipedia.org/wiki/",
    "https://en.wikipedia.org/w/index.php?title=Sample", "https://en.wikipedia.org/wiki/Special:Random",
    "https://en.wikipedia.org/wiki/File:Sample.png", "https://en.wikipedia.org/wiki/User_talk:Example",
    "https://en.wikipedia.org/wiki/A%7CB", "https://tr.wikipedia.org/wiki/Sample",
])
def test_other_pages_use_generic_extraction(url):
    assert not wikipedia.matches({"kind": "url", "url": url})
    assert not wikipedia.matches({"kind": "text", "text": URL})


@pytest.mark.parametrize("result,warning", [
    (http_error(429), "fetch failed: HTTP 429"),
    (OSError("offline"), "fetch failed: network error"),
    ('{"query": {"pages": [{"title": "x", "missing": true}]}}', "parse failed: article not found"),
    ('{"query": {"pages": []}}', "parse failed: invalid article metadata"),
    ('{"query": {"pages": [{"title": "x", "extract": ""}]}}', "parse failed: invalid article metadata"),
    ('{"query": {"pages": [{"title": "x", "extract": 42}]}}', "parse failed: invalid article metadata"),
    ('{"error": {"code": "ratelimited"}}', "parse failed: invalid article metadata"),
    ("not json", "parse failed: invalid article metadata"),
])
def test_fallback(tmp_path, result, warning):
    note, body = run(tmp_path, result)
    assert note.title == fallback_title(URL)
    assert body == f"[Open article](<{URL}>)"
    assert note.warnings == [warning]
