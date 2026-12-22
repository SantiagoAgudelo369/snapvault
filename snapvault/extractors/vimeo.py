import re
from urllib.parse import urlsplit

from snapvault.models import Note, fallback_title, fetch_warning
from snapvault.render import Link, Paragraph, Text

PRIORITY = 10
VIDEO = re.compile(r"/([0-9]+)/?")


def video_url(url):
    """Return the canonical Vimeo video URL for a vimeo.com/{id} link, or None."""
    parts = urlsplit(url)
    if parts.hostname not in {"vimeo.com", "www.vimeo.com"}:
        return None
    match = VIDEO.fullmatch(parts.path)
    return f"https://vimeo.com/{match[1]}" if match else None


def matches(capture):
    return capture["kind"] == "url" and video_url(capture["url"]) is not None


def extract(capture, ctx):
    url = video_url(capture["url"])
    fallback = Note(fallback_title(url), [Paragraph([Link("Open video", url)])])
    try:
        fetched = ctx.get("https://vimeo.com/api/oembed.json", params={"url": url})
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        fallback.warnings.append(fetch_warning(exc))
        return fallback
    try:
        data = fetched.json()
        if not isinstance(data, dict):
            raise TypeError("Invalid video metadata")
        title = data.get("title")
        if not isinstance(title, str) or not title.strip():
            raise ValueError("Missing title")
        title = title.strip()
        author = data.get("author_name", "")
        author = author.strip() if isinstance(author, str) else ""
        description = data.get("description", "")
        description = description.strip() if isinstance(description, str) else ""

        body = []
        if author:
            body.append(Paragraph([Text(f"Author: {author}")]))
        if description:
            body.append(Paragraph([Text(description)]))
        body.append(Paragraph([Link("Watch on Vimeo", url)]))

        metadata = {"author": author} if author else {}
        return Note(title, body, metadata)
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
        fallback.warnings.append("parse failed: invalid video metadata")
        return fallback
