from pathlib import Path

import pytest
import requests

from snapvault.extractors import extract, soundcloud
from snapvault.models import Context, fallback_title
from snapvault.render import render_blocks

URL = "https://soundcloud.com/example-artist/sample-track"
FIXTURE = Path(__file__).parent / "fixtures" / "soundcloud.json"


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
    assert source == "soundcloud"
    assert http.calls == [("https://soundcloud.com/oembed", {"format": "json", "url": URL})]
    return note, render_blocks(note.blocks)


@pytest.mark.parametrize("url", [
    URL,
    URL + "/",
    "https://www.soundcloud.com/example-artist/sample-track?si=tracking",
    "https://m.soundcloud.com/example-artist/sample-track#t=0:30",
])
def test_track(tmp_path, url):
    note, body = run(tmp_path, FIXTURE.read_text(), url)
    assert note.title == "Sample Track by Example Artist"
    assert note.metadata == {"artist": "Example Artist"}
    assert "Artist: Example Artist" in body
    assert "First line &amp; details." in body
    assert "[notes](<https://example.org/notes>)" in body
    assert "hidden" not in body
    assert f"[Listen on SoundCloud](<{URL}>)" in body
    assert note.warnings == []


def test_track_without_description(tmp_path):
    note, body = run(tmp_path, '{"title": "Minimal Track", "author_name": "Example Artist"}')
    assert note.title == "Minimal Track"
    assert "Artist: Example Artist" in body
    assert f"[Listen on SoundCloud](<{URL}>)" in body


@pytest.mark.parametrize("url", [
    "https://soundcloud.com/example-artist",
    "https://soundcloud.com/example-artist/sets/my-playlist",
    "https://soundcloud.com/example-artist/tracks",
    "https://soundcloud.com/discover/sets/weekly",
    "https://example.org/example-artist/sample-track",
])
def test_other_pages_do_not_match(url):
    assert not soundcloud.matches({"kind": "url", "url": url})
    assert not soundcloud.matches({"kind": "text", "text": URL})


@pytest.mark.parametrize("result,warning", [
    (http_error(403), "fetch failed: HTTP 403"),
    (http_error(404), "fetch failed: HTTP 404"),
    (OSError("offline"), "fetch failed: network error"),
    ('{"title": 42}', "parse failed: invalid track metadata"),
    ('{"title": ""}', "parse failed: invalid track metadata"),
    ("[]", "parse failed: invalid track metadata"),
    ("not json", "parse failed: invalid track metadata"),
])
def test_fallback(tmp_path, result, warning):
    note, body = run(tmp_path, result)
    assert note.title == fallback_title(URL)
    assert body == f"[Open track](<{URL}>)"
    assert note.warnings == [warning]
