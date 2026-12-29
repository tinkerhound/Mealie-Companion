"""Small JSON-over-HTTP client, shared by the Mealie client and (later) the AI client.

- Standard library only (urllib).
- Every failure becomes an ``HttpError`` with a ``kind`` the caller can act on.
- Retries with exponential backoff, only when the caller says the request is safe to
  repeat (GET by default). A POST that creates something is never retried blindly.
- Redirects are **not** followed: urllib would forward the Authorization header to the
  new address. A redirect is reported so the user can fix the base URL instead.
- What a server says back can repeat the token or key we sent: it is taken out of every error,
  before the text is cut.
- ``timeout`` is for each wait on its own. A server that sends a byte now and then could take for
  ever, so every request has a ``total`` too: its longest wait and 3 times the client's ``timeout``, if the
  caller names none. After that it is a TIMEOUT like any other: what was asked may have been done all the same.
"""

from __future__ import annotations

import errno
import http.client
import json
import secrets
import socket
import ssl
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable, Iterator, Mapping
from urllib.parse import quote, urlencode, urlsplit

from . import __version__
from .log import get_logger, hide

log = get_logger("http")
pause = time.sleep  # between two tries; tests that only wait for it replace this

USER_AGENT = f"mealie-companion/{__version__}"

# kinds
NETWORK = "network"  # could not connect, connection dropped
TIMEOUT = "timeout"
AUTH = "auth"  # 401: token missing, wrong or expired
FORBIDDEN = "forbidden"  # 403: token is fine, this action is not allowed
NOT_FOUND = "not_found"
CLIENT = "client"  # other 4xx, e.g. 422 for a body Mealie rejects
SERVER = "server"  # 5xx
RATE_LIMITED = "rate_limited"  # 429
REDIRECT = "redirect"
BAD_RESPONSE = "bad_response"  # not JSON, or not the shape we expect
TOO_BIG = "too_big"  # more than the ``limit`` of this request
NOT_SENT = "not_sent"  # the address or the token has a character in it that can't be sent
MAX_ERROR = 64 * 1024  # bytes read of an error page

_RETRYABLE = {NETWORK, TIMEOUT, SERVER, RATE_LIMITED}


class HttpError(Exception):
    def __init__(self, kind: str, message: str, *, status: int | None = None,
                 method: str = "", path: str = "", retry_after: float | None = None, detail: str = ""):
        self.kind = kind
        self.status = status
        self.detail = detail  # the server's own answer body (shortened), when it sent one
        self.method = method
        self.path = path
        self.retry_after = retry_after
        where = f"{method} {path}".strip()
        super().__init__(f"{where}: {message}" if where else message)

    @property
    def retryable(self) -> bool:
        return self.kind in _RETRYABLE


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None  # urllib then raises HTTPError with the 3xx code


def _kind_for_status(status: int) -> str:
    if status == 401:
        return AUTH
    if status == 403:
        return FORBIDDEN
    if status == 404:
        return NOT_FOUND
    if status == 429:
        return RATE_LIMITED
    if 300 <= status < 400:
        return REDIRECT
    if status >= 500:
        return SERVER
    return CLIENT


def _keep(base: type, line: list, until: float, **more: Any) -> urllib.request.BaseHandler:
    """urllib's handler, which also puts its connection in ``line``, and sends nothing when ``until`` is over."""
    class Keeping(base):
        def do_open(self, http_class, req, **how):
            class Kept(http_class):
                kept = None  # ``sock`` is gone once the headers are in, but the answer still comes through it

                def connect(self):
                    super().connect()  # looking up the name can take long, and has no time limit of its own
                    self.kept = self.sock
                    if time.monotonic() > until:
                        raise TimeoutError()

            def connection(*args, **more):
                line.append(Kept(*args, **more))
                return line[-1]
            return super().do_open(connection, req, **how)
    return Keeping(**more)


def _read(resp: Any, limit: int, until: float) -> bytes:
    """At most one byte more than ``limit``, and not longer than ``until``."""
    parts, size = [], 0
    while size <= limit:
        if time.monotonic() > until:
            raise TimeoutError()
        part = resp.read1(min(64 * 1024, limit + 1 - size))
        if not part:
            if resp.length:  # it promised more
                raise http.client.IncompleteRead(b"")
            break
        parts.append(part)
        size += len(part)
    return b"".join(parts)


def path_part(value: str) -> str:
    """Quote one path segment (a slug or id)."""
    return quote(str(value), safe="")


def _pieces(path: Path) -> Iterator[bytes]:
    with open(path, "rb") as f:
        while piece := f.read(256 * 1024):
            yield piece


def _occurs(what: bytes, path: Path) -> bool:
    end = b""
    for piece in _pieces(path):
        if what in end + piece:
            return True
        end = piece[-len(what):]
    return False


def multipart(fields: Mapping[str, str], files: list[tuple[str, str, str, Path]]) -> tuple[str, int, Iterator[bytes]]:
    """A web form with files, (field, name, type, path) each: (its content type, its size, its bytes piece by piece)."""
    while True:
        boundary = f"companion-{secrets.token_hex(24)}"
        if not any(boundary in value for value in fields.values()) and not any(_occurs(boundary.encode(), path) for *_, path in files):
            break

    def quoted(text: str) -> str:  # as browsers do it
        return text.replace('"', "%22").replace("\r", "%0D").replace("\n", "%0A")
    heads = [f'--{boundary}\r\nContent-Disposition: form-data; name="{quoted(k)}"\r\n\r\n{v}\r\n'.encode() for k, v in fields.items()]
    parts = [(f'--{boundary}\r\nContent-Disposition: form-data; name="{quoted(field)}"; filename="{quoted(name)}"\r\nContent-Type: {kind}\r\n\r\n'.encode("utf-8", "replace"), path)
             for field, name, kind, path in files]
    last = f"--{boundary}--\r\n".encode()

    def body() -> Iterator[bytes]:
        yield from heads
        for head, path in parts:
            yield head
            yield from _pieces(path)
            yield b"\r\n"
        yield last
    size = sum(map(len, heads)) + sum(len(head) + path.stat().st_size + 2 for head, path in parts) + len(last)
    return f"multipart/form-data; boundary={boundary}", size, body()


class JsonClient:
    def __init__(self, base_url: str, headers: Mapping[str, str] | None = None, *,
                 timeout: float = 30, retries: int = 3, backoff: float = 2.0,
                 max_delay: float = 60, sleep: Callable[[float], None] | None = None):
        self.base_url = base_url.rstrip("/")
        self.headers = {"Accept": "application/json", "User-Agent": USER_AGENT, **(headers or {})}
        self.timeout = timeout
        self.retries = retries
        self.backoff = backoff
        self.max_delay = max_delay
        self.sleep = sleep or pause
        self._tls = None  # made once: reading the certificates takes a while
        if self.base_url.lower().startswith("https:"):
            self._tls = ssl.create_default_context()
            self._tls.set_alpn_protocols(["http/1.1"])
        self._secrets = self.headers.get("Authorization", "").split()[-1:]

    def __repr__(self) -> str:  # headers hold the token
        return f"JsonClient({self.base_url!r})"

    def request(self, method: str, path: str, *, params: Mapping[str, Any] | None = None,
                body: Any = None, form: Mapping[str, str] | None = None, retry: bool | None = None,
                timeout: float | None = None, before_retry: Callable[[], Any] | None = None,
                total: float | None = None, limit: int | None = None) -> Any:
        """Send one request and return the decoded JSON (None for an empty body).

        ``retry`` defaults to True for GET only. Pass True for requests that change nothing
        or are safe to repeat (the same PATCH twice gives the same result).
        ``before_retry`` is called right before each new try. It may raise to give up, or return
        an answer (not None) to use instead of trying again.
        ``form`` is sent as a web form instead of JSON (Mealie's sign-in wants that).
        ``total``: seconds for one try as a whole, however slowly the answer comes in. ``limit``: its most bytes.
        """
        method = method.upper()
        if retry is None:
            retry = method == "GET"
        attempts = self.retries + 1 if retry else 1
        for attempt in range(1, attempts + 1):
            try:
                return self._once(method, path, params, body, timeout or self.timeout, form, total, limit)
            except HttpError as exc:
                if not exc.retryable or attempt >= attempts:
                    raise
                delay = min(self.backoff * 2 ** (attempt - 1), self.max_delay)
                if exc.retry_after is not None:
                    delay = min(max(delay, exc.retry_after), self.max_delay)
                log.warning("%s; retrying in %.0f s (attempt %d of %d)", exc, delay, attempt + 1, attempts)
                self.sleep(delay)
                answer = before_retry() if before_retry else None
                if answer is not None:
                    return answer
        raise AssertionError("unreachable")

    def download(self, path: str, *, limit: int, total: float | None = None) -> bytes:
        """A file as it is, tried once. More than ``limit`` bytes is an error."""
        raw = self._in_time("GET", path, None, None, self.timeout, total=total, limit=limit)
        if len(raw) > limit:
            raise HttpError(BAD_RESPONSE, f"the file is bigger than {limit} bytes", method="GET", path=path)
        return raw

    def fetch(self, path: str, take: Callable[[Any], Any], *, params: Mapping[str, Any] | None = None, total: float) -> Any:
        """A big file, tried once: ``take`` gets the open answer and reads it bit by bit, in a thread of its own. What ``take`` raises comes
        through, except network errors. ``params`` may hold a secret, so nothing the server says about it goes into the error."""
        try:
            return self._in_time("GET", path, params, None, self.timeout, total=total, take=take)
        except HttpError as exc:
            raise HttpError(exc.kind, f"HTTP {exc.status}" if exc.status else "no whole answer", status=exc.status,
                            method="GET", path=path) from None

    def send_files(self, path: str, fields: Mapping[str, str], files: list[tuple[str, str, str, Path]], *, total: float) -> Any:
        """POST a web form with files (see ``multipart``), never tried again, and return the decoded JSON."""
        return self._once("POST", path, None, None, total, total=total, upload=multipart(fields, files))

    def _once(self, method: str, path: str, params, body, timeout: float, form=None, total: float | None = None,
              limit: int | None = None, upload: tuple[str, int, Iterator[bytes]] | None = None) -> Any:
        raw = self._in_time(method, path, params, body, timeout, form, total=total, limit=limit, upload=upload)
        if limit is not None and len(raw) > limit:
            raise HttpError(TOO_BIG, f"the answer is bigger than {limit} bytes", method=method, path=path)
        if not raw.strip():
            return None
        try:
            return json.loads(raw)
        except (ValueError, RecursionError):
            raise HttpError(BAD_RESPONSE, f"answer is not JSON: {self._short(raw, 120)}", method=method, path=path) from None

    def _in_time(self, method: str, path: str, params, body, timeout: float, form=None, *, total: float | None, **how) -> Any:
        """``_send``, or a TIMEOUT after ``total`` seconds: then the connection is hung up, so that nothing goes on behind it."""
        total = total or timeout + 3 * self.timeout
        line: list[http.client.HTTPConnection] = []
        out: list[tuple[Any, BaseException | None]] = []

        def work() -> None:
            try:
                out.append((self._send(method, path, params, body, min(timeout, total), form, line=line, until=time.monotonic() + total, **how), None))
            except BaseException as exc:  # raised again below
                out.append((None, exc))

        thread = threading.Thread(target=work, name="http", daemon=True)
        thread.start()
        thread.join(total)
        if not out:
            for sock in filter(None, (connection.kept or connection.sock for connection in line)):
                try:
                    sock.shutdown(socket.SHUT_RDWR)
                except OSError:  # gone already
                    pass
            raise HttpError(TIMEOUT, f"no whole answer within {total:g} s", method=method, path=path)
        raw, exc = out[0]
        if exc:
            raise exc
        return raw

    def _short(self, raw: bytes, limit: int = 300) -> str:
        """The start of what the server said, without the token or key we sent."""
        text = hide(raw[:MAX_ERROR].decode("utf-8", "replace").replace("\0", ""), self._secrets)
        if len(raw) > MAX_ERROR:  # cut there: the end can be a part of the key
            text = text[:max(0, len(text) - 20 * sum(map(len, self._secrets)))]
        text = text.strip().replace("\n", " ")
        return text if len(text) <= limit else text[:limit] + "..."

    def _send(self, method: str, path: str, params, body, timeout: float, form=None, *, line: list, until: float,
              limit: int | None = None, take: Callable[[Any], Any] | None = None, upload: tuple[str, int, Iterator[bytes]] | None = None) -> Any:
        """The answer's body; with ``limit`` at most one byte more than that; with ``take`` what that makes of the answer.
        ``line`` and ``until`` are for ``_in_time``."""
        url = self.base_url + path
        if params:
            url += "?" + urlencode({k: v for k, v in params.items() if v is not None}, doseq=True)
        headers = dict(self.headers)
        data = None
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        elif form is not None:
            data = urlencode(form).encode("ascii")
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        elif upload is not None:
            headers["Content-Type"], size, data = upload
            headers["Content-Length"] = str(size)
        req = urllib.request.Request(url, data=data, method=method, headers=headers)

        def fail(kind: str, message: str, **kw) -> HttpError:
            return HttpError(kind, hide(message, self._secrets), method=method, path=path, **kw)

        opener = urllib.request.build_opener(_NoRedirect, _keep(urllib.request.HTTPHandler, line, until),
                                             _keep(urllib.request.HTTPSHandler, line, until, context=self._tls))
        try:
            try:
                answer = opener.open(req, timeout=timeout)
            except ValueError as exc:  # its message can have the key in it
                if isinstance(exc, UnicodeError) or any(set(value) & set("\r\n") for value in headers.values()):
                    raise fail(NOT_SENT, "the address, or the key or token, has a character in it that can't be sent") from None
                raise fail(BAD_RESPONSE, "the answer can't be read", detail="unreadable") from None
            with answer as resp:
                if take:
                    return take(resp)
                return _read(resp, sys.maxsize if limit is None else limit, until)
        except urllib.error.HTTPError as exc:
            status = exc.code
            kind = _kind_for_status(status)
            try:
                detail = self._short(_read(exc, MAX_ERROR, until))
            except Exception:  # body unreadable; the status is enough
                detail = ""
            exc.close()
            if kind == REDIRECT:
                target = urlsplit(exc.headers.get("Location", "") or "")
                where = f"{target.scheme}://{target.netloc}{target.path}" if target.netloc else target.path
                raise fail(REDIRECT, f"HTTP {status}, redirects to {where or 'an unknown address'}; "
                                     "set the base URL to the final address", status=status) from None
            retry_after = None
            if kind == RATE_LIMITED:
                try:
                    retry_after = float(exc.headers.get("Retry-After", ""))
                except ValueError:
                    pass
            message = f"HTTP {status}" + (f": {detail}" if detail else "")
            raise fail(kind, message, status=status, retry_after=retry_after, detail=detail) from None
        except urllib.error.URLError as exc:
            if getattr(exc.reason, "errno", None) == errno.ETIMEDOUT:  # the system gave up by itself, before our own limit
                raise fail(NETWORK, "cannot connect (no answer from that address)") from None
            if isinstance(exc.reason, (TimeoutError, socket.timeout)):
                raise fail(TIMEOUT, f"no answer within {timeout:g} s") from None
            raise fail(NETWORK, f"cannot connect ({exc.reason})") from None
        except (TimeoutError, socket.timeout):
            raise fail(TIMEOUT, f"no answer within {timeout:g} s") from None
        except (ConnectionError, http.client.HTTPException, OSError) as exc:
            raise fail(NETWORK, f"connection failed ({type(exc).__name__})") from None
