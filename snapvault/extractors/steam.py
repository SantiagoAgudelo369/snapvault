import html
import re
from urllib.parse import urlsplit

from snapvault.models import Note, fallback_title, fetch_warning
from snapvault.render import Link, Paragraph, Text

PRIORITY = 10
APP = re.compile(r"/app/([0-9]+)(?:/.*)?")


def app_id(url):
    """Return the Steam app ID for a store.steampowered.com/app/{id} URL, or None."""
    parts = urlsplit(url)
    if parts.hostname != "store.steampowered.com":
        return None
    match = APP.fullmatch(parts.path)
    return match[1] if match else None


def matches(capture):
    return capture["kind"] == "url" and app_id(capture["url"]) is not None


def _string_list(values):
    if not isinstance(values, list):
        return []
    return [value.strip() for value in values if isinstance(value, str) and value.strip()]


def _genre_list(values):
    if not isinstance(values, list):
        return []
    genres = []
    for item in values:
        if isinstance(item, dict):
            desc = item.get("description")
            if isinstance(desc, str) and desc.strip():
                genres.append(desc.strip())
    return genres


def extract(capture, ctx):
    aid = app_id(capture["url"])
    url = f"https://store.steampowered.com/app/{aid}"
    fallback = Note(fallback_title(url), [Paragraph([Link("Open on Steam", url)])])
    try:
        fetched = ctx.get("https://store.steampowered.com/api/appdetails", params={"appids": aid})
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        fallback.warnings.append(fetch_warning(exc))
        return fallback
    try:
        payload = fetched.json()
        if not isinstance(payload, dict):
            raise TypeError("Invalid game payload")
        entry = payload.get(aid)
        if not isinstance(entry, dict) or entry.get("success") is not True:
            raise ValueError("Unsuccessful game lookup")
        game = entry.get("data")
        if not isinstance(game, dict):
            raise TypeError("Invalid game data")
        name = game.get("name")
        if not isinstance(name, str) or not name.strip():
            raise ValueError("Missing game name")
        name = name.strip()

        raw_desc = game.get("short_description", "")
        description = html.unescape(raw_desc).strip() if isinstance(raw_desc, str) else ""
        developers = _string_list(game.get("developers"))
        genres = _genre_list(game.get("genres"))
        release_info = game.get("release_date")
        release_date = (
            release_info.get("date").strip()
            if isinstance(release_info, dict) and isinstance(release_info.get("date"), str)
            else ""
        )

        body = []
        if description:
            body.append(Paragraph([Text(description)]))
        details = []
        if developers:
            details.append(f"Developers: {', '.join(developers)}")
        if genres:
            details.append(f"Genres: {', '.join(genres)}")
        if release_date:
            details.append(f"Release date: {release_date}")
        if details:
            body.append(Paragraph([Text("\n".join(details))]))
        body.append(Paragraph([Link("Open on Steam", url)]))

        metadata = {}
        if developers:
            metadata["developers"] = developers
        if genres:
            metadata["genres"] = genres
        if release_date:
            metadata["release_date"] = release_date
        return Note(name, body, metadata)
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
        fallback.warnings.append("parse failed: invalid game metadata")
        return fallback
