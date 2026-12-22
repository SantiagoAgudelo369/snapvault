from pathlib import Path

import pytest
import requests

from snapvault.extractors import extract, vimeo
from snapvault.models import Context, fallback_title
from snapvault.render import render_blocks

URL = "https://vimeo.com/12345678"
FIXTURE = Path(__file__).parent / "fixtures" / "vimeo.json"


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
    assert source == "vimeo"
    assert http.calls == [("https://vimeo.com/api/oembed.json", {"url": URL})]
    return note, render_blocks(note.blocks)


@pytest.mark.parametrize("url", [
    URL,
    URL + "/",
    "https://www.vimeo.com/12345678?share=copy",
])
def test_video(tmp_path, url):
    note, body = run(tmp_path, FIXTURE.read_text(), url)
    assert note.title == "Sample Vimeo video"
    assert note.metadata == {"author": "Example creator"}
    assert "Author: Example creator" in body
    assert "A short sample description." in body
    assert f"[Watch on Vimeo](<{URL}>)" in body
    assert note.warnings == []


def test_video_minimal_fields(tmp_path):
    note, body = run(tmp_path, '{"title": "Minimal video"}')
    assert note.title == "Minimal video"
    assert note.metadata == {}
    assert body == f"[Watch on Vimeo](<{URL}>)"


@pytest.mark.parametrize("url", [
    "https://vimeo.com/",
    "https://vimeo.com/channels/staffpicks",
    "https://vimeo.com/12345678/extra",
    "https://example.org/12345678",
])
def test_other_pages_do_not_match(url):
    assert not vimeo.matches({"kind": "url", "url": url})
    assert not vimeo.matches({"kind": "text", "text": URL})


@pytest.mark.parametrize("result,warning", [
    (http_error(403), "fetch failed: HTTP 403"),
    (http_error(404), "fetch failed: HTTP 404"),
    (OSError("offline"), "fetch failed: network error"),
    ('{"title": 42}', "parse failed: invalid video metadata"),
    ('{"title": "  "}', "parse failed: invalid video metadata"),
    ("[]", "parse failed: invalid video metadata"),
    ("not json", "parse failed: invalid video metadata"),
])
def test_fallback(tmp_path, result, warning):
    note, body = run(tmp_path, result)
    assert note.title == fallback_title(URL)
    assert body == f"[Open video](<{URL}>)"
    assert note.warnings == [warning]
