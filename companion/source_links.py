"""Is the web page a recipe came from (its source link, ``orgURL``) still there? This module visits one address and says so.

Everywhere else Mealie visits web pages for Companion (``author.py``, ``photo.py``). Here it can't: Mealie's "test-scrape-url" gives the
same sentence for a page that is gone, a page without a recipe and a site that keeps programs out, and it reads the whole page. So
Companion asks the site itself, and carefully, because anyone can have written the address:

- Only http(s), and only public addresses (``photo.usable``). Every address the site's name has must be public; Companion then connects
  to exactly one of those, so the name can't mean something else a moment later. The same again after each redirect, ``HOPS`` at most.
  Only the usual ports, 80 and 443.
- Nothing goes along: no cookies, no token, nothing about the recipe or about Companion; ``AGENT`` names no one.
- Only the head of the answer is read, never the page, with a limit on its size and on the time.
- One request at a time, and ``PAUSE`` seconds between two to the same site.

A wrong "gone" is worse than none, so ``GONE`` is only 404, 410, or a name that does not exist. All else that is no page is ``UNSURE``, and
so is a 404 that a browser might not get: from another site we were sent to (consent, sign-in), or when the name can be written in two ways.
Whether to believe one answer is up to who asks (``web/links_page.py``). A ``Visitor`` that visits an address again does so at another of the
site's internet addresses, when there is one: they can be different machines.
"""

from __future__ import annotations

import ipaddress
import re
import socket
import ssl
import time
from dataclasses import dataclass
from itertools import zip_longest
from typing import Callable
from urllib.parse import SplitResult, quote, urldefrag, urljoin, urlsplit

from .photo import site, usable

FINE, GONE, UNSURE = "fine", "gone", "unsure"
AGENT = "Mozilla/5.0 (compatible; link check)"
SECONDS, CONNECT = 10, 3  # for one answer, and of those for one of the site's addresses
PAUSE = 2.0
HOPS = 5
HEAD = 64 * 1024
_NAME = re.compile(r"[a-z0-9._-]+")
_FRONT = re.compile(r"/*(?:(?:index|default)\.\w{2,5}|home|[a-z]{2}(?:[-_][a-z]{2})?)?/*", re.I)  # also "/en/"

NOT_THERE = {404: "The site says this page does not exist (404).", 410: "The site says this page was removed (410)."}
NO_NAME = "The site itself is gone: its name does not exist any more."
NO_LOOKUP = "The site's name could not be looked up."
PRIVATE = "This is not a public web address, so Companion did not visit it."
NO_CONTACT, SLOW = "The site could not be reached.", "The site took too long to answer."
NOT_SECURE = "The secure connection to the site failed, for example because of its certificate."
PORT = "The address has an unusual port, so Companion did not visit it."
TWO_WAYS = "The site's name can be written in more than one way, and Companion did not find the page."
ELSEWHERE = "The site sends you on to another site, and the page is not there."
ODD = "The site gave an answer Companion does not understand."
FRONT = "The site sends you to its front page instead."
AWAY, AROUND = "The site sends you on to an address Companion does not visit.", "The site keeps sending you on to another address."


@dataclass(frozen=True)
class Answer:
    result: str
    why: str = ""
    status: int = 0  # the last one a site gave; 0: none answered
    trouble: bool = False  # about the site and not about this page


class Stopped(Exception):
    """The person pressed Stop."""


class _Odd(Exception):
    pass


def address(recipe: dict) -> str:
    """The recipe's source link without "#...", "" when it is not a web address. It can still be one that can't be visited."""
    text = str(recipe.get("orgURL") or "").strip()
    if not re.match(r"https?://", text, re.I):
        return ""
    try:
        return urldefrag(text)[0].replace(" ", "%20")
    except ValueError:  # "http://[x"
        return text


def site_of(url: str) -> str:
    try:
        return site(url)
    except ValueError:
        return ""


def public(ip: str) -> bool:
    try:
        x = ipaddress.ip_address(ip)
    except ValueError:  # "fe80::1%en0"
        return False
    if x.version == 6 and (x not in ipaddress.ip_network("2000::/3") or x.sixtofour or x.teredo):  # the others can stand for an address at home
        return False
    return x.is_global and not x.is_multicast


def _lookup(host: str, port: int) -> list[str]:
    """The addresses of a name, each once. With a dot at the end, so nothing like ".lan" is tried after it. The system's resolver has its own time limit."""
    try:
        ipaddress.ip_address(host)
    except ValueError:
        host += "."
    return list(dict.fromkeys(x[4][0] for x in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)))


def _connect(ip: str, port: int, timeout: float) -> socket.socket:
    return socket.create_connection((ip, port), timeout)


def _in_turn(ips: list[str], was: str) -> list[str]:
    """IPv6 and IPv4 by turns, so that one of the two that does not work here can't use up the time. The one that was asked before comes last,
    and the other kind first."""
    kinds: dict[bool, list[str]] = {}
    for ip in sorted(ips, key=lambda ip: ip == was):
        kinds.setdefault(":" in ip, []).append(ip)
    turns = [kinds[k] for k in sorted(kinds, key=lambda k: bool(was) and k == (":" in was))]
    return [ip for some in zip_longest(*turns) for ip in some if ip]


def _path(path: str) -> str:
    """As a browser asks for it: "/a/../b" is "/b"."""
    out, parts = [], path.split("/")[1:]
    for n, part in enumerate(parts, 1):
        dots = part.lower().replace("%2e", ".")
        if dots not in (".", ".."):
            out.append(part)
            continue
        if dots == "..":
            out = out[:-1]
        if n == len(parts):
            out.append("")
    return "/" + "/".join(out)


def _front(url: str) -> bool:
    parts = urlsplit(url)
    return not parts.query and _FRONT.fullmatch(_path(parts.path)) is not None


class Visitor:
    """Visits addresses one after the other. ``stop``: True once the person wants it to end."""

    def __init__(self, stop: Callable[[], object]):
        self.stop, self.tls = stop, ssl.create_default_context()
        self.last: dict[str, float] = {}  # site -> when it was last asked
        self.asked: dict[tuple[str, str], str] = {}  # (address, host) -> which of the host's internet addresses was asked

    def wait(self, seconds: float) -> None:
        """Raises Stopped."""
        until = time.monotonic() + seconds
        while not self.stop():
            left = until - time.monotonic()
            if left <= 0:
                return
            time.sleep(min(left, 0.2))
        raise Stopped()

    def visit(self, first: str) -> Answer:
        url, status, doubt = first, 0, ""  # doubt: why a page that is not there does not count
        for hop in range(HOPS + 1):
            if not usable(url):
                return Answer(UNSURE, AWAY if hop else PRIVATE, status)
            parts = urlsplit(url)
            port = parts.port if parts.port is not None else 443 if parts.scheme == "https" else 80
            if port not in (80, 443):
                return Answer(UNSURE, AWAY if hop else PORT, status)
            try:
                host = parts.hostname.encode("idna").decode().lower().rstrip(".")
                if not _NAME.fullmatch(host):  # "caf%C3%A9.example.com", or a letter that stands for "(1)"
                    return Answer(UNSURE, TWO_WAYS, status)
                if not parts.hostname.isascii() and host.encode().decode("idna") != parts.hostname.rstrip("."):  # "straße" is "strasse" here, and not in a browser
                    doubt = TWO_WAYS
                ips = _lookup(host, port)
            except socket.gaierror as exc:
                if exc.errno == socket.EAI_NONAME and not hop:
                    return Answer(UNSURE, doubt) if doubt else Answer(GONE, NO_NAME)
                return Answer(UNSURE, NO_LOOKUP, status, True)
            except (OSError, ValueError):
                return Answer(UNSURE, NO_LOOKUP, status, True)
            if not ips or not all(map(public, ips)):
                return Answer(UNSURE, AWAY if hop else PRIVATE, status)
            self.wait(self.last.get(site(url), float("-inf")) + PAUSE - time.monotonic())
            try:
                status, to = self._ask(parts, host, port, _in_turn(ips, self.asked.get((first, host), "")), first)
            except TimeoutError:
                return Answer(UNSURE, SLOW, status, True)
            except ssl.SSLError:
                return Answer(UNSURE, NOT_SECURE, status, True)
            except OSError:
                return Answer(UNSURE, NO_CONTACT, status, True)
            except (_Odd, ValueError):
                return Answer(UNSURE, ODD, status, True)
            finally:
                self.last[site(url)] = time.monotonic()
            if status in NOT_THERE:
                return Answer(UNSURE, doubt, status) if doubt else Answer(GONE, NOT_THERE[status], status)
            if 200 <= status < 300:
                return Answer(FINE, "", status)
            if status not in (301, 302, 303, 307, 308) or not to:
                why = {401: "The site wants you to sign in (401).", 403: "The site did not let Companion look (403).", 429: "The site asked for fewer visits (429)."}.get(
                    status, f"The site has a problem of its own ({status})." if status >= 500 else f"The site gave an unexpected answer ({status}).")
                return Answer(UNSURE, why, status, status in (401, 403, 429) or status >= 500)
            if "\ufffd" in to:  # not UTF-8: no telling where to
                return Answer(UNSURE, ODD, status)
            try:
                url = urldefrag(urljoin(url, to.replace(" ", "%20")))[0]
            except ValueError:
                url = ""
            if url and _front(url) and not _front(first):
                return Answer(UNSURE, FRONT, status)
            if site_of(url) != site(first):
                doubt = ELSEWHERE
        return Answer(UNSURE, AROUND, status)

    def _ask(self, parts: SplitResult, host: str, port: int, ips: list[str], first: str) -> tuple[int, str]:
        """(the status, where it sends us). Reads no more than the head of the answer: a page without an end costs nothing."""
        until = time.monotonic() + SECONDS

        def left() -> float:
            if (seconds := until - time.monotonic()) <= 0:
                raise TimeoutError
            return seconds
        for n, ip in enumerate(ips, 1):
            try:
                sock = _connect(ip, port, min(left(), CONNECT))
                self.asked[first, host] = ip
                break
            except OSError:  # a home without IPv6, for one
                if n == len(ips):
                    raise
        try:
            sock.settimeout(left())
            if parts.scheme == "https":
                sock = self.tls.wrap_socket(sock, server_hostname=host)
            path = quote(_path(parts.path), safe="/%:@!$&'()*+,;=~") + ("?" + quote(parts.query, safe="/%:@!$&'()*+,;=~?[]") if parts.query else "")
            at = host if port == (443 if parts.scheme == "https" else 80) else f"{host}:{port}"
            sock.sendall(f"GET {path} HTTP/1.1\r\nHost: {at}\r\nUser-Agent: {AGENT}\r\nAccept: text/html,*/*;q=0.8\r\nAccept-Language: en\r\n"
                         "Accept-Encoding: identity\r\nConnection: close\r\n\r\n".encode("ascii"))
            got = b""
            while True:
                head, *rest = re.split(rb"\r?\n\r?\n", got, maxsplit=1)
                if rest:
                    found = re.match(rb"HTTP/1\.[01] ([1-5]\d\d)\b", head)
                    if not found:
                        raise _Odd
                    if found[1].startswith(b"1"):  # "early hints": the answer itself comes after it
                        got = rest[0]
                        continue
                    to = re.search(rb"^location:([^\r\n]*)", head, re.I | re.M)
                    return int(found[1]), to[1].decode("utf-8", "replace").strip() if to else ""
                if len(got) > HEAD:
                    raise _Odd
                sock.settimeout(left())
                more = sock.recv(8192)
                if not more:
                    raise _Odd
                got += more
        finally:
            sock.close()
