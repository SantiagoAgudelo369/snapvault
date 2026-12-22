# Contributing

## Add a site extractor in about 20 minutes

From the repository root, create a Python 3.11+ virtual environment and install
the development dependencies:

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -e '.[dev]'
```

### 1. Write the extractor

Create `snapvault/extractors/example_site.py` with the code below. The module
filename (without `.py`) becomes the note's `source_type`. Modules are discovered
by `snapvault.extractors.extract`, which calls `matches(capture)` and then
`extract(capture, ctx)` on the first matching module. Lower `PRIORITY` values run
first; generic fallbacks use 100.

This example uses a fictional JSON endpoint. Replace the host and fields for
your target site when implementing a real extractor.

```python
from urllib.parse import urlsplit

from snapvault.models import Note, fallback_title, fetch_warning
from snapvault.render import Link, Paragraph, Text

PRIORITY = 20


def matches(capture):
    return (
        capture["kind"] == "url"
        and urlsplit(capture["url"]).hostname == "example.invalid"
    )


def extract(capture, ctx):
    url = capture["url"]
    fallback = Note(fallback_title(url), [Paragraph([Link("Open source", url)])])
    try:
        response = ctx.get(url)
    except (OSError, ValueError) as exc:
        fallback.warnings.append(fetch_warning(exc))
        return fallback
    try:
        data = response.json()
        title, description = data["title"], data["description"]
        if not isinstance(title, str) or not isinstance(description, str):
            raise TypeError("unexpected field types")
        return Note(title, [Paragraph([Text(description)])])
    except (OSError, ValueError, KeyError, TypeError):
        fallback.warnings.append("parse failed: invalid metadata")
        return fallback
```

`Context(folder, http=None)` holds the capture directory and HTTP client. Always
use `ctx.get(url, **kwargs)` for network access. It returns a `Fetched` object
with `.text`, `.json()` and `.url`. It fetches public HTTP(S) hosts only, follows
up to five redirects and limits the response to 5 MB and 30 seconds. Pass
`text_only=True` to refuse PDFs, images and other binary responses before their
body is read. Fetch violations raise an `OSError` subclass.

Return a `Note` with a title, typed blocks, optional metadata, attachment names
and warnings. Use `Text` for literal content and `Link` for validated links.
The renderer escapes literal text and rejects raw Markdown strings as note
bodies. The processor preserves manifest attachments. Handle expected network
and data failures with a link fallback and a safe warning.

### 2. Write an offline test

Save this fixture as `tests/fixtures/example_site.json`.

```json
{"title": "Sample story", "description": "Sample description"}
```

Save the following as `tests/test_example_site.py`. The HTTP fake accepts
`get(url, **kwargs)` and returns a response with `.text` and `raise_for_status()`.
`Context` wraps it in a `Fetched` object that supplies `.json()` to the extractor.
No requests reach the network.

```python
from pathlib import Path

from snapvault.extractors import example_site, extract
from snapvault.models import Context, fallback_title
from snapvault.render import render_blocks


class Response:
    def __init__(self, text):
        self.text = text

    def raise_for_status(self):
        pass


class HTTP:
    def __init__(self, text=None):
        self.text = text

    def get(self, url, **kwargs):
        if self.text is None:
            raise OSError("offline")
        return Response(self.text)


def test_example_site(tmp_path):
    url = "https://example.invalid/story"
    capture = {"kind": "url", "url": url}
    fixture = Path(__file__).parent / "fixtures" / "example_site.json"
    assert example_site.matches(capture)
    assert not example_site.matches({"kind": "text", "text": "hello"})
    note, source = extract(capture, Context(tmp_path, HTTP(fixture.read_text())))
    assert source == "example_site"
    assert note.title == "Sample story"
    assert render_blocks(note.blocks) == "Sample description"
    for response in (None, '{"title": 42, "description": "text"}'):
        fallback = example_site.extract(capture, Context(tmp_path, HTTP(response)))
        assert fallback.title == fallback_title(url)
        assert url in render_blocks(fallback.blocks)
        assert fallback.warnings
```

### 3. Check your work

```sh
pytest -q tests/test_example_site.py
ruff check snapvault/extractors/example_site.py tests/test_example_site.py
```

For a real contribution, add a representative anonymized fixture and run the
full suite and lint checks before opening a pull request:

```sh
pytest -q
ruff check .
```

See [existing extractor tests](tests/test_extractors.py) for more examples and
[good first issues](docs/good-first-issues.md) for site ideas.
