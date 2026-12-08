# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

"""The web side of deep research: Tavily search and SSRF-safe page reads.

Pages come from search results, and search results are steered by model
output and by the web itself, so a read must never reach the machine's own
networks. Every hop is checked where the connection is made: the host name is
resolved here, every address it resolves to must be public, and the socket is
opened to that vetted address (with the original name kept for the Host header,
SNI and certificate checks), so a name can't answer public for the check and
private for the connection. Redirects are followed by hand and each one is
checked again. Reads time out and stop at a size cap.
"""

import ipaddress
import re
import socket
import time
from typing import List, Optional, Tuple
from urllib.parse import urljoin, urlsplit

import certifi
import requests
import urllib3
from bs4 import BeautifulSoup

TAVILY_SEARCH_URL = "https://api.tavily.com/search"
USER_AGENT = "Mozilla/5.0 (X11; Linux x86_64) TT-Studio-Research"
MAX_PAGE_BYTES = 3 * 1024 * 1024
MAX_REDIRECTS = 5
CONNECT_TIMEOUT_S = 5
READ_TIMEOUT_S = 15
PAGE_DEADLINE_S = 30
READABLE_TYPES = ("text/html", "application/xhtml+xml", "text/plain")
# Page furniture that never carries the article.
_DROP_TAGS = [
    "script",
    "style",
    "noscript",
    "svg",
    "nav",
    "footer",
    "header",
    "aside",
    "form",
    "iframe",
    "template",
]


class UnsafeURL(ValueError):
    """The URL points somewhere research must not read."""


class FetchError(RuntimeError):
    """The page couldn't be read."""


def is_public_ip(ip) -> bool:
    """Whether ``ip`` is a public unicast address (never loopback, private,
    link-local, CGNAT, multicast, reserved, or an IPv4 one of those wrapped in
    IPv6)."""
    if isinstance(ip, str):
        ip = ipaddress.ip_address(ip)
    if isinstance(ip, ipaddress.IPv6Address):
        embedded = ip.ipv4_mapped
        if embedded is None and ip in ipaddress.IPv6Network("64:ff9b::/96"):
            embedded = ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)  # NAT64
        if embedded is None and ip.sixtofour is not None:
            embedded = ip.sixtofour
        if embedded is None and int(ip) >> 32 == 0:
            embedded = ipaddress.IPv4Address(
                int(ip) & 0xFFFFFFFF
            )  # IPv4-compatible ::a.b.c.d
        if embedded is not None and not is_public_ip(embedded):
            return False
    return bool(ip.is_global) and not ip.is_multicast and not ip.is_reserved


def resolve_public(host: str, port: int) -> List[str]:
    """Every address ``host`` resolves to, refusing the lot if any is not public."""
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except (socket.gaierror, UnicodeError) as e:
        raise FetchError(f"couldn't resolve {host}") from e
    addrs = []
    for info in infos:
        addr = info[4][0].split("%", 1)[0]
        if addr not in addrs:
            addrs.append(addr)
    if not addrs:
        raise FetchError(f"couldn't resolve {host}")
    for addr in addrs:
        if not is_public_ip(addr):
            raise UnsafeURL(f"{host} is not a public address")
    return addrs


def check_url(url: str) -> Tuple[str, str, int, str]:
    """Split ``url`` into (scheme, host, port, path+query), refusing anything
    that isn't plain public http(s)."""
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError as e:
        raise UnsafeURL("not a valid URL") from e
    scheme = (parts.scheme or "").lower()
    if scheme not in ("http", "https"):
        raise UnsafeURL("only http and https pages are read")
    if parts.username or parts.password:
        raise UnsafeURL("URLs with credentials are not read")
    host = (parts.hostname or "").rstrip(".")
    if not host:
        raise UnsafeURL("the URL has no host")
    port = port or (443 if scheme == "https" else 80)
    path = parts.path or "/"
    if parts.query:
        path = f"{path}?{parts.query}"
    return scheme, host, port, path


def _open(scheme: str, host: str, port: int, path: str, budget: float = PAGE_DEADLINE_S):
    """One request to a vetted address of ``host``: (pool, response); the caller closes both.

    No single connect or read waits longer than ``budget`` seconds.
    """
    addrs = resolve_public(host, port)
    timeout = urllib3.Timeout(
        connect=min(CONNECT_TIMEOUT_S, budget), read=min(READ_TIMEOUT_S, budget)
    )
    if scheme == "https":
        pool = urllib3.HTTPSConnectionPool(
            addrs[0],
            port,
            timeout=timeout,
            retries=False,
            maxsize=1,
            cert_reqs="CERT_REQUIRED",
            ca_certs=certifi.where(),
            server_hostname=host,
            assert_hostname=host,
        )
    else:
        pool = urllib3.HTTPConnectionPool(
            addrs[0], port, timeout=timeout, retries=False, maxsize=1
        )
    default_port = 443 if scheme == "https" else 80
    host_header = f"[{host}]" if ":" in host else host
    if port != default_port:
        host_header = f"{host_header}:{port}"
    try:
        return pool, pool.urlopen(
            "GET",
            path,
            headers={
                "Host": host_header,
                "User-Agent": USER_AGENT,
                "Accept": "text/html,application/xhtml+xml,text/plain;q=0.9,*/*;q=0.1",
                # the size cap counts what arrives; no compressed bombs
                "Accept-Encoding": "identity",
            },
            redirect=False,
            preload_content=False,
            assert_same_host=False,
        )
    except urllib3.exceptions.HTTPError as e:
        pool.close()
        raise FetchError(f"couldn't reach {host}") from e


def fetch(url: str, max_bytes: int = MAX_PAGE_BYTES) -> Tuple[str, str, bytes]:
    """GET ``url`` safely: returns (final_url, content_type, body).

    ``PAGE_DEADLINE_S`` covers the whole fetch, redirects included: every hop
    starts only with time left, and its timeouts are capped at what remains.
    """
    deadline = time.monotonic() + PAGE_DEADLINE_S
    for _ in range(MAX_REDIRECTS + 1):
        scheme, host, port, path = check_url(url)
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise FetchError("the page took too long")
        pool, resp = _open(scheme, host, port, path, remaining)
        try:
            if resp.status in (301, 302, 303, 307, 308):
                location = resp.headers.get("Location")
                if not location:
                    raise FetchError("redirect without a location")
                url = urljoin(url, location)
                continue
            if resp.status >= 400:
                raise FetchError(f"the page answered {resp.status}")
            ctype = (
                (resp.headers.get("Content-Type") or "")
                .split(";", 1)[0]
                .strip()
                .lower()
            )
            if ctype not in READABLE_TYPES:
                raise FetchError(f"not a readable page ({ctype or 'no content type'})")
            body = bytearray()
            for chunk in resp.stream(64 * 1024):
                body.extend(chunk)
                if len(body) > max_bytes:
                    raise FetchError("the page is too large")
                if time.monotonic() > deadline:
                    raise FetchError("the page took too long")
            return url, ctype, bytes(body)
        except urllib3.exceptions.HTTPError as e:
            raise FetchError(f"couldn't read {host}") from e
        finally:
            resp.release_conn()
            pool.close()
    raise FetchError("too many redirects")


def html_to_text(html) -> Tuple[Optional[str], str]:
    """A page's title and readable text: its <article>/<main> when it has one,
    without scripts, navigation and markup."""
    soup = BeautifulSoup(html, "html.parser")
    title = soup.title.get_text(" ", strip=True) if soup.title else None
    for tag in soup(_DROP_TAGS):
        tag.decompose()
    body = soup.find("article") or soup.find("main") or soup.body or soup
    lines = (
        re.sub(r"\s+", " ", line).strip() for line in body.get_text("\n").splitlines()
    )
    return (title or None), "\n".join(line for line in lines if len(line) > 1)


def read_page(url: str, max_chars: int = 16_000) -> Tuple[str, Optional[str], str]:
    """(final_url, title, text) of a public page, text clipped to ``max_chars``."""
    final_url, ctype, body = fetch(url)
    if ctype == "text/plain":
        title, text = None, body.decode("utf-8", errors="replace")
    else:
        title, text = html_to_text(body)
    text = text.strip()
    if not text:
        raise FetchError("the page has no readable text")
    return final_url, title, text[:max_chars]


def tavily_search(query: str, max_results: int, api_key: str) -> List[dict]:
    """[{url, title}] for ``query`` from Tavily; http(s) results only."""
    resp = requests.post(
        TAVILY_SEARCH_URL,
        json={
            "query": query,
            "max_results": max_results,
            "search_depth": "basic",
        },
        headers={"Authorization": f"Bearer {api_key}"},
        timeout=(5, 30),
    )
    if resp.status_code != 200:
        raise FetchError(f"search answered {resp.status_code}")
    hits = []
    for r in (resp.json() or {}).get("results", []) or []:
        url = (r or {}).get("url") or ""
        if url.startswith(("http://", "https://")):
            hits.append({"url": url, "title": (r.get("title") or "").strip()})
    return hits[:max_results]
