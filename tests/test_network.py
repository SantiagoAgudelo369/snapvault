import json
import socket

import pytest
import requests

from snapvault.extractors import extract
from snapvault.models import (
    Context,
    FetchError,
    check_public_url,
    default_user_agent,
    fallback_title,
)
from snapvault.render import render_blocks


class Resp:
    def __init__(self, status=200, headers=None, chunks=(b"{}",)):
        self.status_code = status
        self.headers = headers or {}
        self.chunks = chunks
        self.closed = False

    def iter_content(self, chunk_size=1):
        yield from self.chunks

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(str(self.status_code))

    def close(self):
        self.closed = True


class Script:
    """Fake HTTP client that serves queued responses and records requests."""

    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls = []

    def get(self, url, **kwargs):
        self.calls.append((url, kwargs))
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


class Clock:
    def __init__(self, step):
        self.now, self.step = -step, step

    def __call__(self):
        self.now += self.step
        return self.now


def redirect(location):
    return Resp(302, {"Location": location})


@pytest.mark.parametrize("url", [
    "file:///etc/passwd", "ftp://example.org/", "gopher://example.org/", "javascript:alert(1)",
    "http://", "http://127.0.0.1/", "http://127.1.2.3:8080/", "http://[::1]/", "http://10.0.0.1/",
    "http://172.16.0.1/", "http://192.168.1.1/", "http://169.254.169.254/latest/meta-data",
    "http://0.0.0.0/", "http://224.0.0.1/", "http://240.0.0.1/", "http://100.64.0.1/",
    "http://[::ffff:127.0.0.1]/", "http://[fe80::1]/", "http://[fc00::1]/", "http://[ff02::1]/",
    "http://[2002:7f00:1::]/", "http://[64:ff9b::7f00:1]/",
    "http://[64:ff9b:1:7f00:0:100::]/", "http://[::127.0.0.1]/", "http://user:pass@93.184.216.34/", "http://93.184.216.34:99999/",
])
def test_unsafe_urls_are_refused(url):
    with pytest.raises(FetchError):
        check_public_url(url)


@pytest.mark.parametrize("url", [
    "http://93.184.216.34/", "https://93.184.216.34:8443/x", "http://[2606:2800:220:1::1]/",
])
def test_public_addresses_are_allowed(url):
    check_public_url(url)


def resolver_for(mapping):
    def resolve(host, port, type=0):
        if host not in mapping:
            raise socket.gaierror("unknown host")
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, port))
                for address in mapping[host]]
    return resolve


def test_dns_answers_are_checked():
    resolver = resolver_for({
        "good.example": ["93.184.216.34"],
        "internal.example": ["10.1.2.3"],
        "mixed.example": ["93.184.216.34", "127.0.0.1"],
        "empty.example": [],
        "decimal.example": ["2130706433"],
    })
    check_public_url("https://good.example/", resolver)
    for host in ("internal.example", "mixed.example", "empty.example", "missing.example", "decimal.example"):
        with pytest.raises(FetchError):
            check_public_url(f"https://{host}/", resolver)


def test_real_context_blocks_loopback_before_any_request(tmp_path):
    ctx = Context(tmp_path)
    assert ctx.http.trust_env is False
    for url in ("http://127.0.0.1:9/", "http://localhost:9/", "http://[::1]:9/"):
        with pytest.raises(FetchError):
            ctx.get(url)


def test_request_is_streamed_without_automatic_redirects(tmp_path):
    http = Script(Resp(chunks=(b'{"a": 1}',)))
    result = Context(tmp_path, http).get("https://example.org/x", params={"q": "1"})
    assert result.json() == {"a": 1}
    url, kwargs = http.calls[0]
    assert url == "https://example.org/x"
    assert kwargs["stream"] is True and kwargs["allow_redirects"] is False
    assert kwargs["params"] == {"q": "1"}
    assert all(0 < value <= 10 for value in kwargs["timeout"])


def test_redirect_to_private_address_is_blocked(tmp_path):
    http = Script(redirect("http://169.254.169.254/latest"), Resp())
    with pytest.raises(FetchError):
        Context(tmp_path, http).get("https://example.org/")
    assert len(http.calls) == 1


def test_redirect_to_private_dns_name_is_blocked(tmp_path):
    resolver = resolver_for({"example.org": ["93.184.216.34"], "evil.example": ["192.168.0.5"]})
    http = Script(redirect("https://evil.example/x"), Resp())
    with pytest.raises(FetchError):
        Context(tmp_path, http, resolver).get("https://example.org/")
    assert len(http.calls) == 1


def test_redirect_to_other_scheme_is_blocked(tmp_path):
    http = Script(redirect("file:///etc/passwd"), Resp())
    with pytest.raises(FetchError):
        Context(tmp_path, http).get("https://example.org/")


def test_relative_redirects_are_followed_up_to_five_times(tmp_path):
    http = Script(*[redirect(f"/{index}") for index in range(5)], Resp(chunks=(b"done",)))
    result = Context(tmp_path, http).get("https://example.org/start")
    assert result.text == "done"
    assert [call[0] for call in http.calls][-1] == "https://example.org/4"
    assert all(call[1]["params"] is None for call in http.calls[1:])


def test_more_than_five_redirects_fail(tmp_path):
    http = Script(*[redirect(f"/{index}") for index in range(6)], Resp())
    with pytest.raises(FetchError, match="redirects"):
        Context(tmp_path, http).get("https://example.org/start")
    assert len(http.calls) == 6


def test_international_host_names_are_sent_in_ascii(tmp_path):
    http = Script(redirect("https://\u015fehir.example:8443/yol"), Resp())
    result = Context(tmp_path, http).get("https://www.M\u00fcller.example/a?b=c")
    assert [url for url, _ in http.calls] == [
        "https://www.xn--mller-kva.example/a?b=c", "https://xn--ehir-45a.example:8443/yol",
    ]
    assert result.url == "https://xn--ehir-45a.example:8443/yol"


def test_international_host_name_reaches_tls_and_host_header_in_ascii(tmp_path, monkeypatch):
    sent = []

    def send(self, request, **kwargs):
        sent.append((self.hostname, request.headers["Host"]))
        raise requests.ConnectionError("stop")

    monkeypatch.setattr("snapvault.models.PinnedAdapter.send", send)
    context = Context(tmp_path, resolver=resolver_for({"xn--mller-kva.example": ["93.184.216.34"]}))
    with pytest.raises(requests.ConnectionError):
        context.get("https://m\u00fcller.example/")
    assert sent == [("xn--mller-kva.example", "xn--mller-kva.example")]


def test_invalid_international_host_name_falls_back(tmp_path):
    url = "https://\u0301\u0301.example/"
    note, _ = extract({"kind": "url", "url": url}, Context(tmp_path, Script()))
    assert note.warnings == ["fetch failed: DNS resolution failed"]


def test_redirect_without_location_fails(tmp_path):
    with pytest.raises(FetchError):
        Context(tmp_path, Script(Resp(302))).get("https://example.org/")


def test_error_status_raises_oserror(tmp_path):
    with pytest.raises(OSError):
        Context(tmp_path, Script(Resp(500))).get("https://example.org/")


def test_endless_response_is_cut_off_at_the_byte_ceiling(tmp_path):
    served = []

    def endless():
        while True:
            served.append(1)
            yield b"x" * 8192

    with pytest.raises(FetchError, match="too large"):
        Context(tmp_path, Script(Resp(chunks=endless()))).get("https://example.org/")
    assert len(served) * 8192 <= 5_000_000 + 8192


def test_declared_content_length_over_ceiling_is_rejected_early(tmp_path):
    response = Resp(headers={"Content-Length": "5000001"}, chunks=iter(()))
    with pytest.raises(FetchError, match="too large"):
        Context(tmp_path, Script(response)).get("https://example.org/")


def test_byte_ceiling_boundary_is_exact(tmp_path):
    ok = Context(tmp_path, Script(Resp(chunks=(b"x" * 10,))), max_bytes=10)
    assert len(ok.get("https://example.org/").content) == 10
    too_big = Context(tmp_path, Script(Resp(chunks=(b"x" * 5, b"x" * 6))), max_bytes=10)
    with pytest.raises(FetchError):
        too_big.get("https://example.org/")


def test_text_only_fake_response_is_size_checked(tmp_path):
    class Plain:
        text = "x" * 11

        def raise_for_status(self):
            pass

    with pytest.raises(FetchError):
        Context(tmp_path, Script(Plain()), max_bytes=10).get("https://example.org/")


@pytest.mark.parametrize("content_type", ["application/pdf", "image/png", "video/mp4; x=y"])
def test_binary_page_becomes_a_link_without_reading_the_body(tmp_path, content_type):
    def chunks():
        raise AssertionError("body must not be read")
        yield

    response = Resp(headers={"Content-Type": content_type}, chunks=chunks())
    url = "https://example.org/files/report.pdf"
    note, source = extract({"kind": "url", "url": url}, Context(tmp_path, Script(response)))
    assert source == "article"
    assert note.title == fallback_title(url)
    assert render_blocks(note.blocks) == f"[Open article](<{url}>)"
    assert note.warnings == ["fetch failed: unsupported content type"]
    assert response.closed


@pytest.mark.parametrize("content_type", [
    None, "text/html", "Text/HTML; charset=utf-8", "text/plain", "application/xhtml+xml",
    "application/xml", "application/json",
])
def test_text_pages_are_still_read(tmp_path, content_type):
    headers = {"Content-Type": content_type} if content_type else {}
    http = Script(Resp(headers=headers, chunks=(b"<p>Readable</p>",)))
    note, _ = extract({"kind": "url", "url": "https://example.org/"}, Context(tmp_path, http))
    assert render_blocks(note.blocks) == "Readable"
    assert note.warnings == []


def test_total_time_limit_applies_to_slow_streams(tmp_path):
    response = Resp(chunks=(b"a", b"b", b"c", b"d"))
    ctx = Context(tmp_path, Script(response), total_timeout=25, clock=Clock(10))
    with pytest.raises(FetchError, match="time limit"):
        ctx.get("https://example.org/")
    assert response.closed


def test_total_time_limit_applies_across_redirects(tmp_path):
    http = Script(redirect("/a"), redirect("/b"), Resp())
    ctx = Context(tmp_path, http, total_timeout=25, clock=Clock(10))
    with pytest.raises(FetchError, match="time limit"):
        ctx.get("https://example.org/")


def test_charset_header_is_honoured(tmp_path):
    response = Resp(headers={"Content-Type": 'text/html; charset="iso-8859-9"'},
                    chunks=("İ".encode("iso-8859-9"),))
    assert Context(tmp_path, Script(response)).get("https://example.org/").text == "İ"
    unknown = Resp(headers={"Content-Type": "text/html; charset=nonsense"}, chunks=(b"ok",))
    assert Context(tmp_path, Script(unknown)).get("https://example.org/").text == "ok"


# --- Extractors under failure ----------------------------------------------------------

URLS = [
    ("https://youtu.be/example", "youtube"),
    ("https://x.com/example/status/123", "x"),
    ("https://example.org/story", "article"),
]


@pytest.mark.parametrize("declaration", [
    '<meta charset="iso-8859-9">',
    "<META http-equiv='Content-Type' content='text/html; charset=windows-1254'>",
])
def test_charset_declared_in_the_page_is_used_without_a_header(tmp_path, declaration):
    text = "\u0130stanbul \u015fehri \u0131\u015f\u0131\u011f\u0131"
    page = f"<html><head>{declaration}<title>{text}</title></head><p>{text}</p>".encode("cp1254")
    http = Script(Resp(headers={"Content-Type": "text/html"}, chunks=(page,)))
    note, _ = extract({"kind": "url", "url": "https://example.org/"}, Context(tmp_path, http))
    assert note.title == text
    assert render_blocks(note.blocks) == text


@pytest.mark.parametrize("content_type,body,expected", [
    ("text/html; charset=utf-8", '<meta charset="iso-8859-9">\u015f', "\u015f"),
    ("text/html", "<p>\u015f</p>", "\u015f"),
    ("text/html", '<meta charset="utf-16">\u015f', "\u015f"),
    ("text/html", '<meta charset="no-such-charset">\u015f', "\u015f"),
    ("application/json", '"<meta charset=iso-8859-9>\u015f"', "\u015f"),
])
def test_header_and_utf8_win_over_an_unusable_declaration(tmp_path, content_type, body, expected):
    http = Script(Resp(headers={"Content-Type": content_type}, chunks=(body.encode(),)))
    assert expected in Context(tmp_path, http).get("https://example.org/").text


@pytest.mark.parametrize("url,source", URLS)
@pytest.mark.parametrize("error", [
    requests.exceptions.Timeout("slow"), requests.exceptions.ConnectionError("down"),
    requests.exceptions.ReadTimeout("slow"), FetchError("blocked"), OSError("offline"),
])
def test_network_errors_fall_back_to_a_plain_note(tmp_path, url, source, error):
    note, name = extract({"kind": "url", "url": url}, Context(tmp_path, Script(error)))
    assert name == source
    assert note.title == fallback_title(url)


@pytest.mark.parametrize("url,source", URLS)
def test_blocked_redirect_falls_back(tmp_path, url, source):
    http = Script(redirect("http://127.0.0.1/"))
    note, name = extract({"kind": "url", "url": url}, Context(tmp_path, http))
    assert (name, note.title) == (source, fallback_title(url))


@pytest.mark.parametrize("url,source", URLS)
def test_oversized_response_falls_back(tmp_path, url, source):
    http = Script(Resp(headers={"Content-Length": "999999999"}))
    note, name = extract({"kind": "url", "url": url}, Context(tmp_path, http))
    assert (name, note.title) == (source, fallback_title(url))


def serve(tmp_path, url, payload):
    body = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
    return extract({"kind": "url", "url": url}, Context(tmp_path, Script(Resp(chunks=(body,)))))


@pytest.mark.parametrize("payload", [
    [], None, "text", 5, {}, {"title": 5}, {"title": ""}, {"title": ["x"]}, b"not json",
    {"title": "T", "author_name": 7}, {"title": "T", "author_name": ["a"]},
])
def test_youtube_survives_malformed_api_data(tmp_path, payload):
    note, name = serve(tmp_path, "https://youtu.be/example", payload)
    assert name == "youtube"
    assert isinstance(note.title, str) and isinstance(note.blocks, list)
    assert isinstance(note.metadata["channel"], str)
    if isinstance(payload, dict) and payload.get("title") == "T":
        assert note.title == "T" and note.metadata["channel"] == ""
    else:
        assert note.title == "youtu.be — example"


@pytest.mark.parametrize("payload", [
    [], None, "text", {}, {"tweet": None}, {"tweet": []}, {"tweet": "x"}, {"tweet": {}},
    {"tweet": {"author": "x", "text": "y"}}, {"tweet": {"author": None, "text": "y"}},
    {"tweet": {"author": {"name": 5}, "text": "t"}},
    {"tweet": {"author": {"name": "n"}, "text": None}},
    {"tweet": {"author": {"name": "n"}, "text": 12}},
    {"tweet": {"author": {"name": "n"}, "text": ["t"]}},
    {"tweet": {"author": {"name": ""}, "text": "t"}}, b"{broken",
])
def test_x_survives_malformed_api_data(tmp_path, payload):
    url = "https://x.com/example/status/123"
    note, name = serve(tmp_path, url, payload)
    assert name == "x"
    assert note.title == fallback_title(url)
    assert url in render_blocks(note.blocks)


def test_x_ignores_non_string_screen_name(tmp_path):
    payload = {"tweet": {"author": {"name": "N", "screen_name": 5}, "text": "t"}}
    note, _ = serve(tmp_path, "https://x.com/example/status/123", payload)
    assert note.title == "Post by N" and note.metadata == {"author": ""}


def test_x_status_without_id_makes_no_request(tmp_path):
    http = Script()
    note, name = extract({"kind": "url", "url": "https://x.com/example"}, Context(tmp_path, http))
    assert name == "x" and http.calls == []
    assert note.title == "x.com — example"


def test_article_decodes_character_references_as_text(tmp_path):
    html = (b"<title>t</title><p>&lt;script&gt;alert(1)&lt;/script&gt; ok</p>"
            b"<script>hidden</script>")
    note, name = serve(tmp_path, "https://example.org/story", html)
    assert name == "article"
    assert r"&lt;script&gt;alert(1)&lt;/script&gt; ok" in render_blocks(note.blocks)
    assert "hidden" not in render_blocks(note.blocks)


def test_real_adapter_pins_address_and_does_not_read_redirect(tmp_path, monkeypatch):
    calls = []

    class UnreadableRedirect(Resp):
        def iter_content(self, chunk_size=1):
            pytest.fail("Redirect body must not be consumed")

    first = UnreadableRedirect(302, {"Location": "https://other.example/next"})

    def send(adapter, request, **kwargs):
        calls.append((adapter.hostname, request.url, request.headers["Host"], kwargs))
        return first if len(calls) == 1 else Resp(chunks=(b"ok",))

    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", send)
    resolver = resolver_for({"example.org": ["93.184.216.34"],
                             "other.example": ["8.8.8.8"]})
    assert Context(tmp_path, resolver=resolver).get("https://example.org/").text == "ok"
    assert first.closed
    assert calls[0][:3] == ("example.org", "https://93.184.216.34/", "example.org")
    assert calls[1][:3] == ("other.example", "https://8.8.8.8/next", "other.example")


def test_pinned_fallback_and_cross_origin_headers(tmp_path, monkeypatch):
    calls = []

    def send(adapter, request, **kwargs):
        calls.append(request)
        if len(calls) == 1:
            raise requests.ConnectionError("IPv6 unavailable")
        if len(calls) == 2:
            return redirect("https://other.example/")
        return Resp(chunks=(b"ok",))

    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", send)
    resolver = resolver_for({"example.org": ["2606:4700::1111", "8.8.8.8"],
                             "other.example": ["1.1.1.1"]})
    session = requests.Session()
    session.headers["X-Session-Token"] = "private"
    ctx = Context(tmp_path, session, resolver)
    assert ctx.get("https://example.org/", headers={"Authorization": "private"}).text == "ok"
    assert [request.url for request in calls] == [
        "https://[2606:4700::1111]/", "https://8.8.8.8/", "https://1.1.1.1/",
    ]
    assert calls[1].headers["Authorization"] == "private"
    assert "Authorization" not in calls[2].headers
    assert "X-Session-Token" not in calls[2].headers
    assert all(request.headers["User-Agent"] == default_user_agent() for request in calls)


def test_session_without_resolver_has_clear_error(tmp_path):
    with pytest.raises(FetchError, match="resolver is required"):
        Context(tmp_path, requests.Session()).get("https://example.org/")


@pytest.mark.parametrize("url,source", URLS)
@pytest.mark.parametrize("response,warning", [
    (Resp(403), "fetch failed: HTTP 403"),
    (requests.Timeout("https://10.0.0.1/?token=secret"), "fetch failed: timeout"),
    (requests.ConnectionError("https://10.0.0.1/?token=secret"), "fetch failed: network error"),
])
def test_safe_fallback_warning(tmp_path, url, source, response, warning):
    note, name = extract({"kind": "url", "url": url}, Context(tmp_path, Script(response)))
    assert name == source
    assert note.warnings == [warning]


@pytest.mark.parametrize("url,source", URLS)
def test_parse_fallback_warning(tmp_path, url, source):
    note, name = serve(tmp_path, url, b"<script>secret</script>")
    assert name == source
    assert len(note.warnings) == 1
    assert note.warnings[0].startswith("parse failed:")
    assert "secret" not in note.warnings[0]


def test_user_agent_on_mock_redirects(tmp_path):
    http = Script(redirect("https://other.example/next"), Resp())
    Context(tmp_path, http, user_agent="Custom/1").get(
        "https://example.org/", headers={"Authorization": "private", "user-agent": "wrong"}
    )
    assert dict(http.calls[0][1]["headers"]) == {
        "Authorization": "private", "User-Agent": "Custom/1"
    }
    assert dict(http.calls[1][1]["headers"]) == {"User-Agent": "Custom/1"}


def test_user_agent_version_metadata(monkeypatch):
    from snapvault import models

    monkeypatch.setattr(models, "version", lambda name: "9.8.7")
    assert default_user_agent() == (
        "snapvault/9.8.7 (+https://github.com/bilalfarukozdemir/snapvault)"
    )

    def missing(name):
        raise models.PackageNotFoundError(name)

    monkeypatch.setattr(models, "version", missing)
    assert default_user_agent().startswith("snapvault/dev ")
