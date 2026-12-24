"""Small JSON-over-HTTP client, shared by the Mealie client and (later) the AI client.

- Standard library only (urllib).
- Every failure becomes an ``HttpError`` with a ``kind`` the caller can act on.
- Retries with exponential backoff, only when the caller says the request is safe to
  repeat (GET by default). A POST that creates something is never retried blindly.
- Redirects are **not** followed: urllib would forward the Authorization header to the
  new address. A redirect is reported so the user can fix the base URL instead.
"""

from __future__ import annotations

import http.client
import json
import socket
import time
import urllib.error
import urllib.request
from typing import Any, Callable, Mapping
from urllib.parse import quote, urlencode, urlsplit

from . import __version__
from .log import get_logger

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


def _short(raw: bytes, limit: int = 300) -> str:
    text = raw.decode("utf-8", "replace").strip().replace("\n", " ")
    return text if len(text) <= limit else text[:limit] + "..."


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

    def __repr__(self) -> str:  # headers hold the token
        return f"JsonClient({self.base_url!r})"

    def request(self, method: str, path: str, *, params: Mapping[str, Any] | None = None,
                body: Any = None, form: Mapping[str, str] | None = None, retry: bool | None = None,
                timeout: float | None = None, before_retry: Callable[[], Any] | None = None) -> Any:
        """Send one request and return the decoded JSON (None for an empty body).

        ``retry`` defaults to True for GET only. Pass True for requests that change nothing
        or are safe to repeat (the same PATCH twice gives the same result).
        ``before_retry`` is called right before each new try. It may raise to give up, or return
        an answer (not None) to use instead of trying again.
        ``form`` is sent as a web form instead of JSON (Mealie's sign-in wants that).
        """
        method = method.upper()
        if retry is None:
            retry = method == "GET"
        attempts = self.retries + 1 if retry else 1
        for attempt in range(1, attempts + 1):
            try:
                return self._once(method, path, params, body, timeout or self.timeout, form)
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

    def _once(self, method: str, path: str, params, body, timeout: float, form=None) -> Any:
        raw = self._send(method, path, params, body, timeout, form)
        if not raw.strip():
            return None
        try:
            return json.loads(raw)
        except (ValueError, RecursionError):
            raise HttpError(BAD_RESPONSE, f"answer is not JSON: {_short(raw, 120)}", method=method, path=path) from None

    def _send(self, method: str, path: str, params, body, timeout: float, form=None, *, limit: int | None = None,
              take: Callable[[Any], Any] | None = None) -> Any:
        """The answer's body; with ``limit`` at most one byte more than that; with ``take`` what that makes of the answer."""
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
            return HttpError(kind, message, method=method, path=path, **kw)

        try:
            with self._opener.open(req, timeout=timeout) as resp:
                if take:
                    return take(resp)
                return resp.read() if limit is None else resp.read(limit + 1)
        except urllib.error.HTTPError as exc:
            status = exc.code
            kind = _kind_for_status(status)
            try:
                detail = _short(exc.read() or b"")
            except Exception:  # body unreadable; the status is enough
                detail = ""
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
