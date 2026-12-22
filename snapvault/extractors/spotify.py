import re
from urllib.parse import urlsplit

from snapvault.models import Note, fallback_title, fetch_warning
from snapvault.render import Link, Paragraph

PRIORITY = 10
# Links shared from the app can carry a locale prefix such as /intl-tr/.
TRACK = re.compile(r"(?:/intl-[A-Za-z-]+)?/track/([A-Za-z0-9]+)/?")


def track_url(url):
    """Return the track URL without locale and tracking parameters, or None."""
    parts = urlsplit(url)
    match = TRACK.fullmatch(parts.path) if parts.hostname == "open.spotify.com" else None
    return f"https://open.spotify.com/track/{match[1]}" if match else None


def matches(capture):
    return capture["kind"] == "url" and track_url(capture["url"]) is not None


def extract(capture, ctx):
    url = track_url(capture["url"])
    fallback = Note(fallback_title(url), [Paragraph([Link("Open track", url)])])
    try:
        fetched = ctx.get("https://open.spotify.com/oembed", params={"url": url})
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        fallback.warnings.append(fetch_warning(exc))
        return fallback
    try:
        title = fetched.json()["title"]
        if not isinstance(title, str) or not title.strip():
            raise ValueError("Missing title")
        return Note(title, [Paragraph([Link(title, url)])])
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
        fallback.warnings.append("parse failed: invalid track metadata")
        return fallback
