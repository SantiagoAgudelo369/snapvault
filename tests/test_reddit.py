from pathlib import Path

import pytest
import requests

from snapvault.extractors import extract, reddit
from snapvault.models import Context, fallback_title
from snapvault.render import render_blocks

URL = "https://www.reddit.com/r/example/comments/abc123/sample_post/"
FIXTURE = Path(__file__).parent / "fixtures" / "reddit.json"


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
    assert source == "reddit"
    assert http.calls == [("https://www.reddit.com/oembed", {"url": URL})]
    return note, render_blocks(note.blocks)


@pytest.mark.parametrize("url", [
    URL,
    "https://reddit.com/r/example/comments/abc123/sample_post/?utm_source=share",
    "https://old.reddit.com/r/example/comments/abc123/sample_post/",
])
def test_post(tmp_path, url):
    note, body = run(tmp_path, FIXTURE.read_text(), url)
    assert note.title == "Sample Reddit post"
    assert note.metadata == {"subreddit": "example", "author": "example_user"}
    assert "Posted by example_user in r/example" in body
    assert f"[Open post](<{URL}>)" in body
    assert note.warnings == []


def test_post_without_author(tmp_path):
    note, body = run(tmp_path, '{"title": "Sample Reddit post"}')
    assert note.title == "Sample Reddit post"
    assert note.metadata == {"subreddit": "example"}
    assert "Posted in r/example" in body


@pytest.mark.parametrize("url", [
    "https://www.reddit.com/r/example/",
    "https://www.reddit.com/r/example/s/share123",
    "https://www.reddit.com/user/example_user",
    "https://example.org/r/example/comments/abc123/sample_post/",
])
def test_other_pages_do_not_match(url):
    assert not reddit.matches({"kind": "url", "url": url})
    assert not reddit.matches({"kind": "text", "text": URL})


@pytest.mark.parametrize("result,warning", [
    (http_error(403), "fetch failed: HTTP 403"),
    (http_error(404), "fetch failed: HTTP 404"),
    (OSError("offline"), "fetch failed: network error"),
    ('{"title": 42}', "parse failed: invalid post metadata"),
    ('{"title": "   "}', "parse failed: invalid post metadata"),
    ("[]", "parse failed: invalid post metadata"),
    ("not json", "parse failed: invalid post metadata"),
])
def test_fallback(tmp_path, result, warning):
    note, body = run(tmp_path, result)
    assert note.title == fallback_title(URL)
    assert body == f"[Open post](<{URL}>)"
    assert note.warnings == [warning]
