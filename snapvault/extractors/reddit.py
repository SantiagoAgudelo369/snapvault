import re
from urllib.parse import urlsplit

from snapvault.models import Note, fallback_title, fetch_warning
from snapvault.render import Link, Paragraph, Text

PRIORITY = 10
HOSTS = {"reddit.com", "www.reddit.com", "old.reddit.com", "np.reddit.com", "m.reddit.com"}
POST = re.compile(r"/r/([A-Za-z0-9_]+)/comments/([A-Za-z0-9]+)(?:/.*)?")


def post_info(url):
    """Return (canonical_url, subreddit) for a Reddit post URL, or None."""
    parts = urlsplit(url)
    if parts.hostname not in HOSTS:
        return None
    match = POST.fullmatch(parts.path)
    if not match:
        return None
    canonical = f"https://www.reddit.com{parts.path}"
    return canonical, match[1]


def matches(capture):
    return capture["kind"] == "url" and post_info(capture["url"]) is not None


def extract(capture, ctx):
    info = post_info(capture["url"])
    url, subreddit = info
    fallback = Note(fallback_title(url), [Paragraph([Link("Open post", url)])])
    try:
        fetched = ctx.get("https://www.reddit.com/oembed", params={"url": url})
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        fallback.warnings.append(fetch_warning(exc))
        return fallback
    try:
        data = fetched.json()
        if not isinstance(data, dict):
            raise TypeError("Invalid post metadata")
        title = data.get("title")
        if not isinstance(title, str) or not title.strip():
            raise ValueError("Missing title")
        author = data.get("author_name", "")
        author = author.strip() if isinstance(author, str) else ""
        summary = f"Posted by {author} in r/{subreddit}" if author else f"Posted in r/{subreddit}"
        body = [Paragraph([Text(summary)]), Paragraph([Link("Open post", url)])]
        metadata = {"subreddit": subreddit}
        if author:
            metadata["author"] = author
        return Note(title, body, metadata)
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
        fallback.warnings.append("parse failed: invalid post metadata")
        return fallback
