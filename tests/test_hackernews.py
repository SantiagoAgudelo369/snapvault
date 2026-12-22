import json
from pathlib import Path

import pytest

from snapvault.extractors import extract, hackernews
from snapvault.models import Context, fallback_title
from snapvault.render import render_blocks

FIXTURE = Path(__file__).parent / "fixtures" / "hackernews.json"
URL = "https://news.ycombinator.com/item?id=123"
CAPTURE = {"kind": "url", "url": URL}


class Response:
    def __init__(self, text, status_code=200):
        self.text = text
        self.status_code = status_code

    def raise_for_status(self):
        pass


class HTTP:
    def __init__(self, text=None, status_code=200):
        self.text = text
        self.status_code = status_code
        self.urls = []

    def get(self, url, **kwargs):
        self.urls.append(url)
        if self.text is None:
            raise OSError("offline")
        return Response(self.text, self.status_code)


@pytest.mark.parametrize("url,expected", [
    (URL, True),
    ("https://news.ycombinator.com/item?id=123&p=2#124", True),
    ("https://news.ycombinator.com/item", False),
    ("https://news.ycombinator.com/item?id=", False),
    ("https://news.ycombinator.com/item?id=../user/x", False),
    ("https://news.ycombinator.com/item?id=%C2%B2", False),
    ("https://news.ycombinator.com/user?id=123", False),
    ("https://news.ycombinator.com/", False),
    ("https://example.org/item?id=123", False),
])
def test_matches(url, expected):
    assert hackernews.matches({"kind": "url", "url": url}) is expected


def test_does_not_match_text():
    assert not hackernews.matches({"kind": "text", "text": URL})


def test_story(tmp_path):
    http = HTTP(FIXTURE.read_text())
    note, source = extract(CAPTURE, Context(tmp_path, http))
    assert source == "hackernews"
    assert http.urls == ["https://hacker-news.firebaseio.com/v0/item/123.json"]
    assert note.title == "Sample story"
    assert note.metadata == {"author": "example_user"}
    assert note.warnings == []
    body = render_blocks(note.blocks)
    assert "Posted by example_user" in body
    assert "(<https://example.org/story>)" in body


def test_ask_hn_text_without_url(tmp_path):
    item = {
        "by": "example_user", "type": "story", "title": "Ask HN: Sample?",
        "text": 'First &amp; foremost<p>See <a href="https:&#x2F;&#x2F;example.org&#x2F;a">this</a>'
                '<script>hidden</script>',
    }
    note = hackernews.extract(CAPTURE, Context(tmp_path, HTTP(json.dumps(item))))
    assert note.title == "Ask HN: Sample?"
    assert render_blocks(note.blocks) == (
        "Posted by example_user\n\nFirst &amp; foremost\n\nSee [this](<https://example.org/a>)"
    )


def test_comment(tmp_path):
    item = {"by": "example_user", "type": "comment", "parent": 1, "text": "Sample reply"}
    note = hackernews.extract(CAPTURE, Context(tmp_path, HTTP(json.dumps(item))))
    assert note.title == "Comment by example_user"
    assert "Sample reply" in render_blocks(note.blocks)


@pytest.mark.parametrize("text,status_code,warning", [
    (None, 200, "fetch failed: network error"),
    ("", 503, "fetch failed: HTTP 503"),
    ("null", 200, "parse failed: invalid item metadata"),
    ("not json", 200, "parse failed: invalid item metadata"),
    ("[]", 200, "parse failed: invalid item metadata"),
    ('{"deleted": true, "id": 123, "type": "story"}', 200, "parse failed: invalid item metadata"),
    ('{"by": "example_user", "type": "story"}', 200, "parse failed: invalid item metadata"),
    ('{"by": "example_user", "title": 42}', 200, "parse failed: invalid item metadata"),
    ('{"by": " ", "title": "Sample"}', 200, "parse failed: invalid item metadata"),
])
def test_fallback(tmp_path, text, status_code, warning):
    note = hackernews.extract(CAPTURE, Context(tmp_path, HTTP(text, status_code)))
    assert note.title == fallback_title(URL)
    assert URL in render_blocks(note.blocks)
    assert note.warnings == [warning]
