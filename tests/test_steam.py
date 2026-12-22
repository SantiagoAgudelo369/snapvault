from pathlib import Path

import pytest
import requests

from snapvault.extractors import extract, steam
from snapvault.models import Context, fallback_title
from snapvault.render import render_blocks

URL = "https://store.steampowered.com/app/12345"
FIXTURE = Path(__file__).parent / "fixtures" / "steam.json"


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
    assert source == "steam"
    assert http.calls == [("https://store.steampowered.com/api/appdetails", {"appids": "12345"})]
    return note, render_blocks(note.blocks)


@pytest.mark.parametrize("url", [
    URL,
    URL + "/",
    URL + "/Sample_Game/?utm_source=test",
])
def test_game(tmp_path, url):
    note, body = run(tmp_path, FIXTURE.read_text(), url)
    assert note.title == "Sample Game"
    assert note.metadata == {
        "developers": ["Example Studio"],
        "genres": ["Action", "Adventure"],
        "release_date": "Jan 15, 2024",
    }
    assert 'A "sample" puzzle &amp; adventure game.' in body
    assert "Developers: Example Studio" in body
    assert "Genres: Action, Adventure" in body
    assert "Release date: Jan 15, 2024" in body
    assert f"[Open on Steam](<{URL}>)" in body
    assert note.warnings == []


@pytest.mark.parametrize("url", [
    "https://store.steampowered.com/sub/12345/",
    "https://store.steampowered.com/app/",
    "https://store.steampowered.com/app/abc/",
    "https://example.org/app/12345",
])
def test_other_pages_do_not_match(url):
    assert not steam.matches({"kind": "url", "url": url})
    assert not steam.matches({"kind": "text", "text": URL})


@pytest.mark.parametrize("result,warning", [
    (http_error(429), "fetch failed: HTTP 429"),
    (http_error(404), "fetch failed: HTTP 404"),
    (OSError("offline"), "fetch failed: network error"),
    ('{"12345": {"success": false}}', "parse failed: invalid game metadata"),
    ('{"12345": {"success": true, "data": {"name": ""}}}', "parse failed: invalid game metadata"),
    ('{"12345": {"success": true, "data": {"name": 42}}}', "parse failed: invalid game metadata"),
    ("[]", "parse failed: invalid game metadata"),
    ("not json", "parse failed: invalid game metadata"),
])
def test_fallback(tmp_path, result, warning):
    note, body = run(tmp_path, result)
    assert note.title == fallback_title(URL)
    assert body == f"[Open on Steam](<{URL}>)"
    assert note.warnings == [warning]
