import re
from urllib.parse import parse_qs, urlsplit

from snapvault.models import Note, fallback_title, fetch_warning
from snapvault.render import Link, Paragraph, Text

PRIORITY = 10
SHOW = re.compile(r"(?:/[a-z]{2})?/podcast/(?:[^/]+/)?id([0-9]+)/?")


def show_id(url):
    """Return the Apple Podcasts show ID, or None for episode links and other pages."""
    parts = urlsplit(url)
    if parts.hostname != "podcasts.apple.com":
        return None
    if "i" in parse_qs(parts.query):
        return None
    match = SHOW.fullmatch(parts.path)
    return match[1] if match else None


def matches(capture):
    return capture["kind"] == "url" and show_id(capture["url"]) is not None


def extract(capture, ctx):
    sid = show_id(capture["url"])
    url = f"https://podcasts.apple.com/podcast/id{sid}"
    fallback = Note(fallback_title(url), [Paragraph([Link("Open podcast", url)])])
    try:
        fetched = ctx.get("https://itunes.apple.com/lookup", params={"id": sid})
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        fallback.warnings.append(fetch_warning(exc))
        return fallback
    try:
        payload = fetched.json()
        if not isinstance(payload, dict):
            raise TypeError("Invalid podcast payload")
        count = payload.get("resultCount")
        results = payload.get("results")
        if not isinstance(count, int) or count <= 0 or not isinstance(results, list) or not results:
            raise ValueError("Show not found")
        show = results[0]
        if not isinstance(show, dict):
            raise TypeError("Invalid show entry")
        name = show.get("collectionName") or show.get("trackName")
        if not isinstance(name, str) or not name.strip():
            raise ValueError("Missing show name")
        name = name.strip()

        publisher = show.get("artistName", "")
        publisher = publisher.strip() if isinstance(publisher, str) else ""
        genre = show.get("primaryGenreName", "")
        genre = genre.strip() if isinstance(genre, str) else ""
        feed_url = show.get("feedUrl", "")
        feed_url = feed_url.strip() if isinstance(feed_url, str) else ""

        body = []
        details = []
        if publisher:
            details.append(f"Publisher: {publisher}")
        if genre:
            details.append(f"Genre: {genre}")
        if details:
            body.append(Paragraph([Text("\n".join(details))]))
        if feed_url:
            body.append(Paragraph([Link("RSS feed", feed_url)]))
        body.append(Paragraph([Link("Open in Apple Podcasts", url)]))

        metadata = {}
        if publisher:
            metadata["publisher"] = publisher
        if genre:
            metadata["genre"] = genre
        if feed_url:
            metadata["feed_url"] = feed_url
        return Note(name, body, metadata)
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
        fallback.warnings.append("parse failed: invalid podcast metadata")
        return fallback
