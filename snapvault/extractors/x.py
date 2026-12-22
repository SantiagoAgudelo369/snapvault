import re
from urllib.parse import urlsplit

from snapvault.models import Note, fallback_title, fetch_warning
from snapvault.render import Image, Link, Paragraph, Text

PRIORITY = 10


def matches(capture):
    return capture["kind"] == "url" and urlsplit(capture["url"]).hostname in {
        "x.com", "www.x.com", "twitter.com", "www.twitter.com", "mobile.twitter.com"
    }


def photos(tweet):
    media = tweet.get("media")
    items = media.get("photos") if isinstance(media, dict) else None
    result = []
    for item in items if isinstance(items, list) else []:
        url = item.get("url") if isinstance(item, dict) else None
        if isinstance(url, str) and url:
            alt = item.get("altText")
            result.append(Paragraph([Image(url, alt if isinstance(alt, str) and alt else "Photo")]))
    return result


def extract(capture, ctx):
    url = capture["url"]
    fallback = Note(fallback_title(url), [Paragraph([Link("Open post", url)])])
    match = re.search(r"/status/(\d+)", urlsplit(url).path)
    if not match:
        fallback.warnings.append("parse failed: missing post ID")
        return fallback
    try:
        fetched = ctx.get(f"https://api.fxtwitter.com/status/{match[1]}")
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        fallback.warnings.append(fetch_warning(exc))
        return fallback
    try:
        data = fetched.json()
        tweet = data["tweet"]
        author, text = tweet["author"], tweet["text"]
        name = author["name"]
        if not all(isinstance(value, str) for value in (name, text)) or not name.strip():
            raise ValueError("Invalid post")
        screen_name = author.get("screen_name", "")
        body = [Paragraph([Text(text)])] if text.strip() else []
        return Note(f"Post by {name}", body + photos(tweet), {
            "author": screen_name if isinstance(screen_name, str) else ""
        })
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
        fallback.warnings.append("parse failed: invalid post metadata")
        return fallback
