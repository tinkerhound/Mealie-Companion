"""Small JSON-over-HTTP client, shared by the Mealie client and (later) the AI client.

- Standard library only (urllib).
- Every failure becomes an ``HttpError`` with a ``kind`` the caller can act on.
- Retries with exponential backoff, only when the caller says the request is safe to
  repeat (GET by default). A POST that creates something is never retried blindly.
- Redirects are **not** followed: urllib would forward the Authorization header to the
  new address. A redirect is reported so the user can fix the base URL instead.
- What a server says back can repeat the token or key we sent: it is taken out of every error,
  before the text is cut.
- ``timeout`` is for each wait on its own. A server that sends a byte now and then can take for
  ever, so a request someone is waiting for has a ``total`` too.
"""

from __future__ import annotations

import http.client
import json
import socket
import sys
import threading
import time
import urllib.error
import urllib.request
from typing import Any, Callable, Mapping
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


def _keep(base: type, line: list, until: float) -> urllib.request.BaseHandler:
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
    return Keeping()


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
        self._opener = urllib.request.build_opener(_NoRedirect)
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
        ``total``: seconds for the whole request, however slowly the answer comes in. ``limit``: its most bytes.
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

    def download(self, path: str, *, limit: int) -> bytes:
        """A file as it is, tried once. More than ``limit`` bytes is an error."""
        raw = self._send("GET", path, None, None, self.timeout, limit=limit)
        if len(raw) > limit:
            raise HttpError(BAD_RESPONSE, f"the file is bigger than {limit} bytes", method="GET", path=path)
        return raw

    def fetch(self, path: str, take: Callable[[Any], Any], *, params: Mapping[str, Any] | None = None) -> Any:
        """A big file, tried once: ``take`` gets the open answer and reads it bit by bit. What ``take`` raises comes through,
        except network errors. ``params`` may hold a secret, so nothing the server says about it goes into the error."""
        try:
            return self._send("GET", path, params, None, self.timeout, take=take)
        except HttpError as exc:
            raise HttpError(exc.kind, f"HTTP {exc.status}" if exc.status else "no whole answer", status=exc.status,
                            method="GET", path=path) from None

    def _once(self, method: str, path: str, params, body, timeout: float, form=None, total: float | None = None,
              limit: int | None = None) -> Any:
        if total:
            raw = self._in_time(total, lambda **how: self._send(method, path, params, body, min(timeout, total), form, limit=limit, **how),
                                method, path)
        else:
            raw = self._send(method, path, params, body, timeout, form, limit=limit)
        if limit is not None and len(raw) > limit:
            raise HttpError(TOO_BIG, f"the answer is bigger than {limit} bytes", method=method, path=path)
        if not raw.strip():
            return None
        try:
            return json.loads(raw)
        except (ValueError, RecursionError):
            raise HttpError(BAD_RESPONSE, f"answer is not JSON: {self._short(raw, 120)}", method=method, path=path) from None

    def _in_time(self, total: float, send: Callable[..., bytes], method: str, path: str) -> bytes:
        """``send``, or a TIMEOUT after ``total`` seconds: then the connection is hung up, so that nothing goes on behind it."""
        line: list[http.client.HTTPConnection] = []
        out: list[tuple[bytes | None, BaseException | None]] = []

        def work() -> None:
            try:
                out.append((send(line=line, until=time.monotonic() + total), None))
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

    def _send(self, method: str, path: str, params, body, timeout: float, form=None, *, limit: int | None = None,
              take: Callable[[Any], Any] | None = None, line: list | None = None, until: float | None = None) -> Any:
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
        req = urllib.request.Request(url, data=data, method=method, headers=headers)

        def fail(kind: str, message: str, **kw) -> HttpError:
            return HttpError(kind, hide(message, self._secrets), method=method, path=path, **kw)

        opener = self._opener if line is None else urllib.request.build_opener(
            _NoRedirect, _keep(urllib.request.HTTPHandler, line, until), _keep(urllib.request.HTTPSHandler, line, until))
        try:
            try:
                answer = opener.open(req, timeout=timeout)
            except ValueError as exc:  # its message can have the key in it
                if isinstance(exc, UnicodeError) or any(set(value) & set("\r\n") for value in headers.values()):
                    raise fail(NOT_SENT, "the address, or the key or token, has a character in it that can't be sent") from None
                raise fail(BAD_RESPONSE, "the answer can't be read") from None
            with answer as resp:
                if take:
                    return take(resp)
                if until is not None:
                    return _read(resp, sys.maxsize if limit is None else limit, until)
                return resp.read() if limit is None else resp.read(limit + 1)
        except urllib.error.HTTPError as exc:
            status = exc.code
            kind = _kind_for_status(status)
            try:
                detail = self._short((exc.read(MAX_ERROR + 1) if until is None else _read(exc, MAX_ERROR, until)) or b"")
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
            if isinstance(exc.reason, (TimeoutError, socket.timeout)):
                raise fail(TIMEOUT, f"no answer within {timeout:g} s") from None
            raise fail(NETWORK, f"cannot connect ({exc.reason})") from None
        except (TimeoutError, socket.timeout):
            raise fail(TIMEOUT, f"no answer within {timeout:g} s") from None
        except (ConnectionError, http.client.HTTPException, OSError) as exc:
            raise fail(NETWORK, f"connection failed ({type(exc).__name__})") from None
