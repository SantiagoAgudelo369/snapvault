from pathlib import Path

import pytest
import requests

from snapvault.extractors import apple_podcasts, extract
from snapvault.models import Context, fallback_title
from snapvault.render import render_blocks

URL = "https://podcasts.apple.com/us/podcast/sample-show/id123456789"
CANONICAL = "https://podcasts.apple.com/podcast/id123456789"
FIXTURE = Path(__file__).parent / "fixtures" / "apple_podcasts.json"


class Response:
    def __init__(self, text):
        self.text = text

    def raise_for_status(self):
        pass


class HTTP:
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
    assert source == "apple_podcasts"
    assert http.calls == [("https://itunes.apple.com/lookup", {"id": "123456789"})]
    return note, render_blocks(note.blocks)


@pytest.mark.parametrize("url", [
    URL,
    URL + "/",
    "https://podcasts.apple.com/podcast/id123456789",
    "https://podcasts.apple.com/gb/podcast/sample-show/id123456789?l=en",
])
def test_show(tmp_path, url):
    note, body = run(tmp_path, FIXTURE.read_text(), url)
    assert note.title == "Sample Podcast Show"
    assert note.metadata == {
        "publisher": "Example Publisher",
        "genre": "News",
        "feed_url": "https://example.org/podcast/feed.xml",
    }
    assert "Publisher: Example Publisher" in body
    assert "Genre: News" in body
    assert "[RSS feed](<https://example.org/podcast/feed.xml>)" in body
    assert f"[Open in Apple Podcasts](<{CANONICAL}>)" in body
    assert note.warnings == []


@pytest.mark.parametrize("url", [
    "https://podcasts.apple.com/us/podcast/sample-show/id123456789?i=1000600000000",
    "https://podcasts.apple.com/us/podcast/",
    "https://podcasts.apple.com/us/artist/example/123456",
    "https://example.org/us/podcast/sample-show/id123456789",
])
def test_other_pages_do_not_match(url):
    assert not apple_podcasts.matches({"kind": "url", "url": url})
    assert not apple_podcasts.matches({"kind": "text", "text": URL})


@pytest.mark.parametrize("result,warning", [
    (http_error(403), "fetch failed: HTTP 403"),
    (http_error(404), "fetch failed: HTTP 404"),
    (OSError("offline"), "fetch failed: network error"),
    ('{"resultCount": 0, "results": []}', "parse failed: invalid podcast metadata"),
    ('{"resultCount": 1, "results": [{"collectionName": ""}]}', "parse failed: invalid podcast metadata"),
    ('{"resultCount": 1, "results": [{"collectionName": 42}]}', "parse failed: invalid podcast metadata"),
    ("[]", "parse failed: invalid podcast metadata"),
    ("not json", "parse failed: invalid podcast metadata"),
])
def test_fallback(tmp_path, result, warning):
    note, body = run(tmp_path, result)
    assert note.title == fallback_title(CANONICAL)
    assert body == f"[Open podcast](<{CANONICAL}>)"
    assert note.warnings == [warning]
