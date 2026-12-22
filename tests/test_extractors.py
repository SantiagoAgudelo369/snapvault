import json
import time
from pathlib import Path

import pytest

from snapvault.extractors import extract
from snapvault.models import Context, fallback_title
from snapvault.render import render_blocks

FIXTURES = Path(__file__).parent / "fixtures"


class Response:
    def __init__(self, text):
        self.text = text

    def raise_for_status(self):
        pass

    def json(self):
        return json.loads(self.text)


class HTTP:
    def __init__(self, fixture=None):
        self.fixture = fixture

    def get(self, url, **kwargs):
        if self.fixture is None:
            raise OSError("offline")
        return Response((FIXTURES / self.fixture).read_text())


class StubHTTP:
    def __init__(self, text):
        self.text = text

    def get(self, url, **kwargs):
        return Response(self.text)


@pytest.mark.parametrize("url,fixture,source,title,body", [
    ("https://youtu.be/example", "youtube.json", "youtube", "Sample video", "Sample channel"),
    ("https://x.com/example/status/123", "x.json", "x", "Post by Example author", "Sample post"),
    ("https://example.org/story", "article.html", "article", "Sample article", "Readable paragraph"),
])
def test_remote_extractors(tmp_path, url, fixture, source, title, body):
    capture = {"kind": "url", "url": url}
    note, name = extract(capture, Context(tmp_path, HTTP(fixture)))
    assert name == source
    assert note.title == title
    assert body in render_blocks(note.blocks)
    assert "hidden" not in render_blocks(note.blocks)
    fallback, name = extract(capture, Context(tmp_path, HTTP()))
    assert name == source
    assert fallback.title == fallback_title(url)
    assert url in render_blocks(fallback.blocks) or "Transcript unavailable" in render_blocks(fallback.blocks)


def test_text(tmp_path):
    note, source = extract({"kind": "text", "text": "Hello\nworld"}, Context(tmp_path, HTTP()))
    assert (source, note.title, render_blocks(note.blocks)) == ("text", "Hello", "Hello  \nworld")


def test_file(tmp_path):
    note, source = extract(
        {"kind": "file", "files": [{"name": "image.png"}]}, Context(tmp_path, HTTP())
    )
    assert source == "file"
    assert note.attachments == ["image.png"]


def test_article_structure(tmp_path):
    html = (
        '<main><h2>Heading</h2><p>Before <strong>bold</strong> '
        '<a href="/story">story</a> <a href="javascript:x">bad</a></p>'
        '<ul><li>One</li><li>Two</li></ul><blockquote>Quote</blockquote>'
        '<pre>if x &lt; y:\n    print(`x`)</pre>'
        '<img src="/image.png" alt="picture"></main>'
    )

    class ArticleHTTP:
        def get(self, url, **kwargs):
            return Response(html)

    note, _ = extract({"kind": "url", "url": "https://example.org/"}, Context(tmp_path, ArticleHTTP()))
    body = render_blocks(note.blocks)
    assert "## Heading" in body
    assert "**bold**" in body
    assert "[story](<https://example.org/story>)" in body
    assert "javascript:" not in body and "bad" in body
    assert "- One\n- Two" in body and "> Quote" in body
    assert "```\nif x < y:\n    print(`x`)\n```" in body
    assert "[Image: picture](<https://example.org/image.png>)" in body


def test_wikipedia_article_noise(tmp_path):
    capture = {"kind": "url", "url": "https://example.org/wiki/Article"}
    note, source = extract(capture, Context(tmp_path, HTTP("wikipedia.html")))
    body = render_blocks(note.blocks)
    assert source == "article"
    assert note.title == "Sample encyclopedia article"
    assert "## History" in body
    assert "Readable text" in body
    assert "[related article](<https://example.org/article>)" in body
    assert "Ordinary paragraph." in body
    assert "- Visible item" in body
    assert "hidden" not in body
    assert "#cite" not in body
    assert "[1]" not in body


def parse_article(html):
    from snapvault.extractors.article import ArticleParser, blocks, plain

    parser = ArticleParser()
    parser.feed(html)
    parser.close()
    title = "".join(plain(child) for child in parser.title.children) if parser.title else ""
    return title, render_blocks(blocks((parser.main or parser.root).children, "https://example.org/"))


@pytest.mark.parametrize(("attribute", "expected"), [
    ('start="5"', "5. five\n6. six"),
    ('start="  +0000000005  "', "5. five\n6. six"),
    ('start="0"', "0. five\n1. six"),
    ("", "1. five\n2. six"),
    ("start", "1. five\n2. six"),
    ('start="-5"', "1. five\n2. six"),
    ('start="5.0"', "1. five\n2. six"),
    ('start="1000000000"', "1. five\n2. six"),
])
def test_article_ordered_list_start(attribute, expected):
    _, body = parse_article(f"<main><ol {attribute}><li>five</li><li>six</li></ol></main>")
    assert body == expected


def test_article_hidden_content_and_title():
    title, body = parse_article(
        "<head><title>Real title</title></head><body><nav><article>hidden</article></nav>"
        "<aside><article>hidden</article></aside><main><title>fake</title>"
        "<svg><title>wrong</title></svg><iframe>hidden</iframe><object>hidden</object>"
        "<template>hidden</template><form>hidden</form><a href='/'>visible<script>hidden</script>"
        "<style>hidden</style></a><pre>first<br/>second<script>hidden</script></pre>"
        "<img src=''><img alt='missing'></main></body>"
    )
    assert title == "Real title"
    assert body == "[visible](<https://example.org/>)\n\n```\nfirst\nsecond\n```"
    assert parse_article("<title>fake</title><p>visible") == ("", "visible")


def test_decorative_images_are_skipped():
    _, body = parse_article(
        "<main><p>Text</p><img src='/spacer.gif' alt=''><img src='/bare.gif' alt>"
        "<img src='/chart.png' alt='Chart'><img src='/unknown.png'></main>"
    )
    assert "spacer" not in body and "bare" not in body
    assert "[Image: Chart](<https://example.org/chart.png>)" in body
    assert "(<https://example.org/unknown.png>)" in body


def test_article_depth_and_optional_end_tags():
    _, body = parse_article(
        "<main>" + "<div>" * 40 + "<br/><img/></unknown></br>" + "</div>" * 40
        + "<p>paragraph" * 40 + "<ul>" + "<li>item" * 40 + "</ul><p>last</main>"
    )
    assert body.count("paragraph") == 40
    assert body.count("- item") == 40
    assert body.endswith("last")


@pytest.mark.parametrize("flood", ["<h1>x</h1>", "<li>x</li>", "<p>x</p>"])
def test_hostile_nesting_finishes_quickly_with_fallback(tmp_path, flood):
    html = "<main>" + "<span>" * 250 + flood * 9000 + "<span>" * 300
    started = time.monotonic()
    note, source = extract(
        {"kind": "url", "url": "https://example.org/bad"}, Context(tmp_path, StubHTTP(html))
    )
    assert time.monotonic() - started < 2
    assert source == "article"
    assert note.warnings == ["parse failed: invalid article"]
    assert "https://example.org/bad" in render_blocks(note.blocks)


@pytest.mark.parametrize("html,expected", [
    ('<pre><code class="hljs language-python">\nprint(1)\n</code></pre>', "```python\nprint(1)\n```"),
    ('<pre class="lang-JavaScript">x</pre>', "```js\nx\n```"),
    ('<pre><code class="language-brainfuck">x</code></pre>', "```\nx\n```"),
    ('<pre><code class="slang-python">  x\n\n  y</code></pre>', "```\n  x\n\n  y\n```"),
    ("<pre>x</pre>", "```\nx\n```"),
])
def test_code_block_language(html, expected):
    assert parse_article(f"<main>{html}</main>")[1] == expected


def test_moderate_overflow_still_parses():
    _, body = parse_article(
        "<main><p>kept</p>" + "<div>" * 40 + "<h1>x</h1>" * 100 + "</div>" * 40 + "<p>after</main>"
    )
    assert "kept" in body
    assert body.endswith("after")


def test_content_hidden_by_the_page_is_skipped():
    _, body = parse_article(
        "<main hidden><p>secret</p></main><main><p>Text<span hidden>secret</span></p>"
        "<div hidden><p>secret</p></div><div hidden=''>secret</div>"
        "<select><option>secret</option></select><textarea>secret</textarea>"
        "<div hidden='until-found'><p>Collapsed answer</p></div>"
        "</main>"
    )
    assert body == "Text\n\nCollapsed answer"


@pytest.mark.parametrize("html", [
    "<body aria-hidden='true'><main><p>whole page</p></main></body>",
    ("<body><div id=root aria-hidden='true'><main><p>whole page</p></main></div>"
     "<div role=dialog>cookies</div></body>"),
])
def test_page_behind_an_open_dialog_is_kept(html):
    assert parse_article(html)[1] == "whole page"


def test_article_blocks_inside_wrappers():
    _, body = parse_article(
        "<main><table><tr><td><pre>code</pre></td></tr></table>"
        "<figure><h2>Heading</h2></figure><details><ul><li>item</li>"
        "<div>extra</div></ul></details><span><pre>more</pre></span></main>"
    )
    assert "```\ncode\n```" in body and "```\nmore\n```" in body
    assert "## Heading" in body and "- item\n- extra" in body


def test_empty_blocks_are_dropped():
    _, body = parse_article(
        "<main><h1></h1><h2><b> </b><br></h2><blockquote><p> </p></blockquote><ul><li></li></ul>"
        "<pre>\n</pre><p>Text</p><ol><li>One</li><li></li><li>Three</li></ol></main>"
    )
    assert body == "Text\n\n1. One\n2. \n3. Three"


def test_page_with_only_empty_blocks_is_reported(tmp_path):
    html = "<body><div id='root'><h1></h1></div></body>"
    note, _ = extract({"kind": "url", "url": "https://example.org/app"},
                      Context(tmp_path, StubHTTP(html)))
    assert note.warnings == ["parse failed: no article content"]
    assert render_blocks(note.blocks) == "[Open article](<https://example.org/app>)"


@pytest.mark.parametrize("html,expected", [
    ("<p>foo<a href='javascript:x'> </a>bar</p>", "foo bar"),
    ("<p>a</p><p><img src='data:image/png;base64,AA'></p><p>b</p>", "a\n\nb"),
])
def test_dropped_links_and_images_leave_clean_text(html, expected):
    assert parse_article(html)[1] == expected


def test_long_ancestor_class_is_parsed_once():
    from snapvault.extractors.article import ArticleParser

    class CountingClass(str):
        calls = 0

        def lower(self):
            self.calls += 1
            return super().lower()

    classes = CountingClass("navbox " + "word " * 30000)
    parser = ArticleParser()
    parser.handle_starttag("div", [("class", classes)])
    parser.feed("<main>hidden</main>" * 5000 + "</div><main>visible</main>")
    assert classes.calls == 1
    assert parser.main.children == ["visible"]


def test_links_without_text():
    _, body = parse_article(
        "<main><p><a name='top'></a>Start <a id='x'><b>here</b></a></p>"
        "<p><a href='/full.png'><img src='/small.png' alt='Diagram'></a></p>"
        "<p><a href='/full.png'><img src='/small.png' alt='Diagram'> Caption</a></p></main>"
    )
    assert body == (
        "Start **here**\n\n[Diagram](<https://example.org/full.png>)\n\n"
        "[Caption](<https://example.org/full.png>)"
    )


def test_deep_svg_preserves_article_text():
    _, body = parse_article(
        "<main><p>before</p><svg>" + "<g>" * 300 + "<text>hidden</text>"
        + "</g>" * 300 + "</svg><p>after</p></main>"
    )
    assert body == "before\n\nafter"
