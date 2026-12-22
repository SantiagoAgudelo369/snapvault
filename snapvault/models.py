import ipaddress
import json
import queue
import re
import socket
import threading
import time
from dataclasses import dataclass, field
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urljoin, urlsplit

import idna
import requests
from requests.structures import CaseInsensitiveDict

MAX_BYTES = 5_000_000
MAX_REDIRECTS = 5
TOTAL_TIMEOUT = 30.0
REDIRECT_CODES = {301, 302, 303, 307, 308}


def default_user_agent():
    try:
        release = version("snapvault")
    except PackageNotFoundError:
        release = "dev"
    return f"snapvault/{release} (+https://github.com/bilalfarukozdemir/snapvault)"


class FetchError(OSError):
    """A network fetch was refused or failed."""


def is_text_type(content_type):
    """Tell text formats from PDFs, images and other binary types; no header counts as text."""
    kind = content_type.split(";")[0].strip().lower()
    return not kind or kind.startswith("text/") or kind.endswith(("/xml", "+xml", "/json", "+json"))


@dataclass
class Note:
    title: str
    blocks: list
    metadata: dict[str, Any] = field(default_factory=dict)
    attachments: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def fallback_title(url):
    parts = urlsplit(url)
    host = parts.hostname or "Link"
    path = unquote(parts.path.rstrip("/").rsplit("/", 1)[-1]).replace("_", " ")
    path = " ".join(path.split())[:100]
    return f"{host} — {path}" if path else host


def fetch_warning(exc):
    # Exception text can contain credentials, URLs and pinned IP addresses.
    if isinstance(exc, (requests.Timeout, TimeoutError)):
        return "fetch failed: timeout"
    if isinstance(exc, requests.HTTPError) and exc.response is not None:
        status = exc.response.status_code
        if type(status) is int and 100 <= status <= 599:
            return f"fetch failed: HTTP {status}"
    if isinstance(exc, FetchError):
        message = str(exc)
        if message == "Total time limit exceeded":
            return "fetch failed: timeout"
        if message.startswith("Cannot resolve host:"):
            return "fetch failed: DNS resolution failed"
        if message in {"Response is too large", "Too many redirects",
                       "Redirect without a location", "Refusing to fetch a non-public address",
                       "Only HTTP(S) URLs with a host are allowed",
                       "URLs with credentials are not allowed", "Invalid URL port",
                       "Invalid DNS address", "Unsupported content type"}:
            return f"fetch failed: {message.lower()}"
        return "fetch failed: request refused or unavailable"
    return "fetch failed: network error"


META_CHARSET = re.compile(rb"""<meta\b[^>]*?\bcharset\s*=\s*["']?\s*([\w.:-]+)""", re.IGNORECASE)


def declared_charset(content):
    """Read the charset an HTML page declares in its first 1024 bytes, as browsers do."""
    head = content[:1024]
    match = META_CHARSET.search(head) if head.lstrip(b"\xef\xbb\xbf \t\r\n").startswith(b"<") else None
    charset = match[1].decode("ascii", errors="ignore") if match else "utf-8"
    # A readable meta tag proves the page is not UTF-16; the HTML standard says to use UTF-8.
    return "utf-8" if charset.lower().startswith("utf-16") else charset


@dataclass
class Fetched:
    content: bytes
    charset: str = ""  # from the Content-Type header; empty when the server sent none
    url: str = ""

    @property
    def text(self):
        try:
            charset = self.charset or declared_charset(self.content)
            return self.content.decode(charset, errors="replace")
        except LookupError:
            return self.content.decode("utf-8", errors="replace")

    def json(self):
        return json.loads(self.text)


def _blocked(address):
    if address.version == 6:
        if address.ipv4_mapped is not None:
            return _blocked(address.ipv4_mapped)
        if address.sixtofour is not None:
            return _blocked(address.sixtofour)
        if address.teredo is not None:
            return any(_blocked(ip) for ip in address.teredo)
        if address in ipaddress.ip_network("64:ff9b::/96") or int(address) >> 32 == 0:
            return _blocked(ipaddress.IPv4Address(int(address) & 0xffffffff))
        if address in ipaddress.ip_network("64:ff9b:1::/48"):
            # RFC 6052 /48 embedding straddles the reserved u octet.
            value = int(address)
            embedded = ((value >> 64) & 0xffff) << 16 | ((value >> 40) & 0xffff)
            return _blocked(ipaddress.IPv4Address(embedded))
    return (
        address.is_private or address.is_loopback or address.is_link_local
        or address.is_multicast or address.is_reserved or address.is_unspecified
        or not address.is_global
    )


def check_public_url(url, resolver=None):
    """Reject non-HTTP(S) URLs and hosts that resolve to non-public addresses."""
    parts = urlsplit(url)
    host = parts.hostname
    if parts.scheme not in {"http", "https"} or not host:
        raise FetchError("Only HTTP(S) URLs with a host are allowed")
    if parts.username or parts.password:
        raise FetchError("URLs with credentials are not allowed")
    try:
        port = parts.port or (443 if parts.scheme == "https" else 80)
    except ValueError as exc:
        raise FetchError("Invalid URL port") from exc
    try:
        addresses = [ipaddress.ip_address(host.split("%")[0])]
    except ValueError:
        if resolver is None:
            return
        try:
            infos = resolver(host, port, type=socket.SOCK_STREAM)
        except OSError as exc:
            raise FetchError(f"Cannot resolve host: {host}") from exc
        try:
            addresses = [ipaddress.ip_address(info[4][0].split("%")[0]) for info in infos]
        except ValueError as exc:
            raise FetchError("Invalid DNS address") from exc
        if not addresses:
            raise FetchError(f"Cannot resolve host: {host}")
    for address in addresses:
        if _blocked(address):
            raise FetchError("Refusing to fetch a non-public address")
    return list(dict.fromkeys(addresses))


def ascii_host(url):
    """Convert an international host name to the ASCII form used by TLS and HTTP headers."""
    parts = urlsplit(url)
    if not parts.hostname or parts.hostname.isascii():
        return url
    userinfo, at, address = parts.netloc.rpartition("@")
    host, colon, port = address.partition(":")
    try:
        host = idna.encode(host, uts46=True).decode("ascii")
    except idna.IDNAError as exc:
        raise FetchError(f"Cannot resolve host: {host}") from exc
    return parts._replace(netloc=userinfo + at + host + colon + port).geturl()


def bounded(call, timeout):
    if timeout <= 0:
        raise FetchError("Total time limit exceeded")
    result = queue.Queue(maxsize=1)

    def work():
        try:
            result.put((True, call()))
        except BaseException as exc:  # noqa: BLE001 - forward worker exceptions
            result.put((False, exc))

    threading.Thread(target=work, daemon=True).start()
    try:
        ok, value = result.get(timeout=timeout)
    except queue.Empty:
        raise FetchError("Total time limit exceeded") from None
    if not ok:
        raise value
    return value


class PinnedAdapter(requests.adapters.HTTPAdapter):
    def __init__(self, hostname):
        self.hostname = hostname
        super().__init__(max_retries=0)

    def init_poolmanager(self, *args, **kwargs):
        kwargs.update(assert_hostname=self.hostname, server_hostname=self.hostname)
        super().init_poolmanager(*args, **kwargs)


def pinned_get(session, url, address, params, timeout, *, first_origin=True, **kwargs):
    parts = urlsplit(url)
    host = parts.hostname
    literal = f"[{address}]" if address.version == 6 else str(address)
    if parts.port is not None:
        literal += f":{parts.port}"
    pinned = parts._replace(netloc=literal).geturl()
    request = requests.Request("GET", pinned, params=params, **kwargs)
    prepared = session.prepare_request(request) if first_origin else request.prepare()
    prepared.headers["Host"] = parts.netloc
    adapter = PinnedAdapter(host) if parts.scheme == "https" else requests.adapters.HTTPAdapter()
    try:
        response = adapter.send(prepared, stream=True, timeout=timeout, proxies={})
    except BaseException:
        adapter.close()
        raise
    return response, adapter



@dataclass
class Context:
    folder: Path
    http: Any = None
    resolver: Any = None
    max_bytes: int = MAX_BYTES
    max_redirects: int = MAX_REDIRECTS
    total_timeout: float = TOTAL_TIMEOUT
    clock: Any = time.monotonic
    user_agent: str = field(default_factory=default_user_agent)

    def __post_init__(self):
        if self.http is None:
            # Real network access: ignore proxy variables and always resolve hosts
            # ourselves so every hop can be checked against public address rules.

            self.http = requests.Session()
            self.http.trust_env = False
            if self.resolver is None:
                self.resolver = socket.getaddrinfo

    def get(self, url, **kwargs):
        """Fetch a public URL with redirect, size and total time limits."""
        if isinstance(self.http, requests.Session):
            return bounded(lambda: self._get(url, **kwargs), self.total_timeout)
        return self._get(url, **kwargs)

    def _get(self, url, text_only=False, **kwargs):
        deadline = self.clock() + self.total_timeout
        params = kwargs.pop("params", None)
        url = ascii_host(url)
        origin = urlsplit(url)
        if isinstance(self.http, requests.Session) and self.resolver is None:
            raise FetchError("A resolver is required with a requests Session")
        for _ in range(self.max_redirects + 1):
            addresses = check_public_url(url, self.resolver) if self.resolver is None else bounded(
                lambda url=url: check_public_url(url, self.resolver), deadline - self.clock()
            )
            remaining = deadline - self.clock()
            if remaining <= 0:
                raise FetchError("Total time limit exceeded")
            timeout = (min(5, remaining), min(10, remaining))
            adapter = None
            current = urlsplit(url)
            first_origin = (current.scheme, current.netloc) == (origin.scheme, origin.netloc)
            hop_kwargs = dict(kwargs) if first_origin else {}
            headers = CaseInsensitiveDict(hop_kwargs.get("headers") or {})
            headers["User-Agent"] = self.user_agent
            hop_kwargs["headers"] = headers
            if isinstance(self.http, requests.Session):
                for address in addresses:
                    remaining = deadline - self.clock()
                    if remaining <= 0:
                        raise FetchError("Total time limit exceeded")
                    timeout = (min(5, remaining), min(10, remaining))
                    try:
                        response, adapter = pinned_get(
                            self.http, url, address, params, timeout,
                            first_origin=first_origin, **hop_kwargs,
                        )
                        break
                    except (requests.ConnectionError, requests.Timeout):
                        if address == addresses[-1]:
                            raise
            else:
                response = self.http.get(url, params=params, timeout=timeout,
                                         stream=True, allow_redirects=False, **hop_kwargs)
            try:
                headers = getattr(response, "headers", None) or {}
                if getattr(response, "status_code", 200) in REDIRECT_CODES:
                    location = headers.get("Location")
                    if not location:
                        raise FetchError("Redirect without a location")
                    url, params = ascii_host(urljoin(url, location)), None
                    continue
                status = getattr(response, "status_code", 200)
                if 400 <= status <= 599:
                    raise requests.HTTPError(response=response)
                response.raise_for_status()
                if text_only and not is_text_type(headers.get("Content-Type") or ""):
                    raise FetchError("Unsupported content type")
                return self._read(response, headers, url, deadline)
            finally:
                close = getattr(response, "close", None)
                if close:
                    close()
                if adapter is not None:
                    adapter.close()
        raise FetchError("Too many redirects")

    def _read(self, response, headers, url, deadline):
        declared = headers.get("Content-Length")
        if declared and str(declared).isdigit() and int(declared) > self.max_bytes:
            raise FetchError("Response is too large")
        match = [part.strip()[8:] for part in headers.get("Content-Type", "").split(";")
                 if part.strip().lower().startswith("charset=")]
        charset = match[0].strip("\"'") if match else ""
        iterator = getattr(response, "iter_content", None)
        if iterator is None:
            content = response.text.encode("utf-8")
            if len(content) > self.max_bytes:
                raise FetchError("Response is too large")
            return Fetched(content, "utf-8", url)
        chunks, total = [], 0
        for chunk in iterator(chunk_size=8192):
            total += len(chunk)
            if total > self.max_bytes:
                raise FetchError("Response is too large")
            if self.clock() > deadline:
                raise FetchError("Total time limit exceeded")
            chunks.append(chunk)
        return Fetched(b"".join(chunks), charset, url)
