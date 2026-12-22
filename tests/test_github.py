from pathlib import Path

import pytest
import requests

from snapvault.extractors import extract, github
from snapvault.models import Context, fallback_title
from snapvault.render import render_blocks

URL = "https://github.com/example/sample"
FIXTURE = Path(__file__).parent / "fixtures" / "github.json"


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
    assert source == "github"
    assert http.calls == [("https://api.github.com/repos/example/sample", None)]
    return note, render_blocks(note.blocks)


@pytest.mark.parametrize("url", [
    URL, URL + "/", URL + ".git", URL + "?tab=readme-ov-file#install",
    "https://www.github.com/example/sample",
])
def test_repository(tmp_path, url):
    note, body = run(tmp_path, FIXTURE.read_text(), url)
    assert note.title == "example/sample"
    assert body == r"Sample \*repository\* description"
    assert note.warnings == []


@pytest.mark.parametrize("path", [
    "", "/example", "/example/sample/issues/1", "/example/sample/blob/main/README.md",
    "/topics/python", "/orgs/example", "/features/actions", "/Settings/tokens", "/example/..",
])
def test_other_pages_use_generic_extraction(path):
    assert not github.matches({"kind": "url", "url": "https://github.com" + path})
    assert not github.matches({"kind": "url", "url": "https://gist.github.com/example/sample"})
    assert not github.matches({"kind": "text", "text": URL})


def test_missing_description(tmp_path):
    note, body = run(tmp_path, '{"full_name": "example/sample", "description": null}')
    assert (note.title, body, note.warnings) == ("example/sample", "No description.", [])


@pytest.mark.parametrize("result,warning", [
    (http_error(403), "fetch failed: HTTP 403"),
    (http_error(429), "fetch failed: HTTP 429"),
    (http_error(404), "fetch failed: HTTP 404"),
    (OSError("offline"), "fetch failed: network error"),
    ('{"full_name": 42, "description": "x"}', "parse failed: invalid repository metadata"),
    ('{"message": "moved"}', "parse failed: invalid repository metadata"),
    ("[]", "parse failed: invalid repository metadata"),
    ("not json", "parse failed: invalid repository metadata"),
])
def test_fallback(tmp_path, result, warning):
    note, body = run(tmp_path, result)
    assert note.title == fallback_title(URL)
    assert body == f"[Open repository](<{URL}>)"
    assert note.warnings == [warning]
