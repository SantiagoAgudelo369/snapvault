# Good first issues

The current dedicated URL extractors handle YouTube, X and Hacker News. Other
URLs use the HTML article fallback. Each new extractor should follow the
[contributor guide](../CONTRIBUTING.md), include an anonymized fixture, and test
matching, successful extraction and fallback offline.

## GitHub repository summaries

- Why: generic HTML includes repository navigation and may miss the description.
- Files: new `snapvault/extractors/github.py`, `tests/test_github.py` and JSON fixture.
- Done when: public `github.com/owner/repo` URLs produce a title and description
  from `GET https://api.github.com/repos/{owner}/{repo}`. Issue and file URLs
  still go to generic extraction. The anonymous primary quota is 60 requests per
  hour per IP. Test rate-limit fallback offline.
  See [repository API](https://docs.github.com/en/rest/repos/repos#get-a-repository)
  and [rate limits](https://docs.github.com/en/rest/using-the-rest-api/rate-limits-for-the-rest-api).

## Spotify track metadata

- Why: generic HTML often lacks readable music metadata.
- Files: new `snapvault/extractors/spotify.py`, `tests/test_spotify.py` and JSON fixture.
- Done when: public `open.spotify.com/track/...` URLs use public oEmbed metadata
  from `GET https://open.spotify.com/oembed?url=<encoded-track-url>` for a
  title and link. Spotify's [oEmbed reference](https://developer.spotify.com/documentation/embeds/reference/oembed)
  specifies no anonymous numeric quota. Test HTTP 429 fallback offline.
  Albums and playlists are out of scope.

## Wikipedia introduction

- Why: the existing article extractor saves the full readable article. A brief summary
  would make encyclopedia captures easier to browse.
- Files: new `snapvault/extractors/wikipedia.py`, `tests/test_wikipedia.py` and fixture.
- Done when: English Wikipedia article URLs produce the title and introductory
  paragraphs via `https://en.wikipedia.org/w/api.php?action=query&prop=extracts&exintro=1&explaintext=1&redirects=1&format=json&formatversion=2&titles=<encoded-title>`.
  Other Wikipedia paths retain the generic fallback. The anonymous quota is
  10 requests/minute for unidentified clients or 200/minute with a compliant
  User-Agent. Test rate-limit fallback offline.
  See [TextExtracts](https://www.mediawiki.org/wiki/Extension:TextExtracts#API)
  and [Wikimedia rate limits](https://www.mediawiki.org/wiki/Wikimedia_APIs/Rate_limits).

## Skip decorative article images

- Why: the HTML parser currently produces an image link for every visible `img`
  with a source, including decorative spacers with an explicitly empty alt attribute.
- Files: `snapvault/extractors/article.py`, `tests/test_extractors.py`.
- Done when: an image with `alt=""` is omitted from extracted article content,
  while images with descriptive alt text or no alt attribute still render.

## Preserve text capture content in YAML

- Why: `{{body_yaml}}` currently serializes Markdown-escaped text in text captures.
- Files: `snapvault/processor.py`, `tests/test_processor.py`.
- Done when: YAML round-trips literal text such as `a*b & c_d` without Markdown
  escapes, while `{{body}}` remains safely escaped and YAML safety checks pass.

## Larger ideas

- Reddit post metadata extractor with reliable access and blocked-request fallback.
