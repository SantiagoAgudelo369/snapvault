from urllib.parse import parse_qs, urlsplit

from snapvault.extractors.article import ArticleParser, blocks
from snapvault.models import Note, fallback_title, fetch_warning
from snapvault.render import Link, Paragraph, Text

PRIORITY = 10


def item_id(url):
    parts = urlsplit(url)
    if parts.hostname != "news.ycombinator.com" or parts.path != "/item":
        return None
    value = parse_qs(parts.query).get("id", [""])[0]
    return value if value.isascii() and value.isdigit() else None


def matches(capture):
    return capture["kind"] == "url" and item_id(capture["url"]) is not None


def extract(capture, ctx):
    url = capture["url"]
    fallback = Note(fallback_title(url), [Paragraph([Link("Open item", url)])])
    try:
        fetched = ctx.get(f"https://hacker-news.firebaseio.com/v0/item/{item_id(url)}.json")
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        fallback.warnings.append(fetch_warning(exc))
        return fallback
    try:
        # Unknown items are a JSON null; deleted ones have no author.
        data = fetched.json()
        author = data["by"]
        title = f"Comment by {author}" if data.get("type") == "comment" else data["title"]
        if not all(isinstance(value, str) and value.strip() for value in (author, title)):
            raise ValueError("Invalid item")
        body = [Paragraph([Text(f"Posted by {author}")])]
        link, text = data.get("url"), data.get("text")
        if isinstance(link, str) and link.strip():
            body.append(Paragraph([Link(link, link)]))
        if isinstance(text, str):
            # Ask HN posts and comments carry their content as HTML.
            parser = ArticleParser()
            parser.feed(text)
            parser.close()
            body.extend(blocks(parser.root.children, url))
        return Note(title, body, {"author": author})
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
        fallback.warnings.append("parse failed: invalid item metadata")
        return fallback
