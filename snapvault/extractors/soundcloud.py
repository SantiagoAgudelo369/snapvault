import re
from urllib.parse import urlsplit

from snapvault.extractors.article import ArticleParser, blocks
from snapvault.models import Note, fallback_title, fetch_warning
from snapvault.render import Link, Paragraph, Text

PRIORITY = 10
HOSTS = {"soundcloud.com", "www.soundcloud.com", "m.soundcloud.com"}
TRACK = re.compile(r"/([^/]+)/([^/]+)/?")
RESERVED_FIRST = {
    "charts", "discover", "imprint", "pages", "search", "stations", "terms-of-use", "upload", "you",
}
RESERVED_SECOND = {
    "albums", "comments", "followers", "following", "likes", "popular-tracks", "reposts", "sets",
    "tracks",
}


def track_url(url):
    """Return the canonical SoundCloud track URL, or None for profiles/playlists/other pages."""
    parts = urlsplit(url)
    if parts.hostname not in HOSTS:
        return None
    match = TRACK.fullmatch(parts.path)
    if not match:
        return None
    artist, slug = match[1], match[2]
    if artist.lower() in RESERVED_FIRST or slug.lower() in RESERVED_SECOND:
        return None
    return f"https://soundcloud.com/{artist}/{slug}"


def matches(capture):
    return capture["kind"] == "url" and track_url(capture["url"]) is not None


def extract(capture, ctx):
    url = track_url(capture["url"])
    fallback = Note(fallback_title(url), [Paragraph([Link("Open track", url)])])
    try:
        fetched = ctx.get("https://soundcloud.com/oembed", params={"format": "json", "url": url})
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        fallback.warnings.append(fetch_warning(exc))
        return fallback
    try:
        data = fetched.json()
        if not isinstance(data, dict):
            raise TypeError("Invalid track metadata")
        title = data.get("title")
        if not isinstance(title, str) or not title.strip():
            raise ValueError("Missing title")
        title = title.strip()
        artist = data.get("author_name", "")
        artist = artist.strip() if isinstance(artist, str) else ""
        description = data.get("description", "")

        body = []
        if artist:
            body.append(Paragraph([Text(f"Artist: {artist}")]))
        if isinstance(description, str) and description.strip():
            parser = ArticleParser()
            parser.feed(description)
            parser.close()
            body.extend(blocks(parser.root.children, url))
        body.append(Paragraph([Link("Listen on SoundCloud", url)]))

        metadata = {"artist": artist} if artist else {}
        return Note(title, body, metadata)
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
        fallback.warnings.append("parse failed: invalid track metadata")
        return fallback
