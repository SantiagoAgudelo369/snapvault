import re
from urllib.parse import urlsplit

from snapvault.models import Note, fallback_title, fetch_warning
from snapvault.render import Link, Paragraph, Text

PRIORITY = 10
REPOSITORY = re.compile(r"/([A-Za-z0-9-]+)/([A-Za-z0-9_.-]+?)(?:\.git)?/?")
# First path segments that belong to github.com itself, not to an account.
RESERVED = {
    "about", "apps", "collections", "contact", "customer-stories", "enterprise", "events",
    "explore", "features", "login", "marketplace", "notifications", "orgs", "organizations",
    "readme", "resources", "search", "security", "settings", "site", "solutions", "sponsors",
    "stars", "topics", "trending", "users",
}


def repository(url):
    """Return "owner/repo" for a repository home page, otherwise None."""
    parts = urlsplit(url)
    if parts.hostname not in {"github.com", "www.github.com"}:
        return None
    match = REPOSITORY.fullmatch(parts.path)
    if not match or match[1].lower() in RESERVED or match[2] in {".", ".."}:
        return None
    return f"{match[1]}/{match[2]}"


def matches(capture):
    return capture["kind"] == "url" and repository(capture["url"]) is not None


def extract(capture, ctx):
    url = capture["url"]
    fallback = Note(fallback_title(url), [Paragraph([Link("Open repository", url)])])
    try:
        fetched = ctx.get(f"https://api.github.com/repos/{repository(url)}")
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        fallback.warnings.append(fetch_warning(exc))
        return fallback
    try:
        data = fetched.json()
        # The API sends null when a repository has no description.
        name, description = data["full_name"], data["description"] or "No description."
        if not isinstance(name, str) or not isinstance(description, str) or not name.strip():
            raise TypeError("unexpected field types")
        return Note(name, [Paragraph([Text(description)])])
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
        fallback.warnings.append("parse failed: invalid repository metadata")
        return fallback
