"""Alerts to ``NOTIFY_URL``.

Built in, no extra library:
- ``ntfy://`` and ``ntfys://`` (ntfy over http or https):
    ntfys://ntfy.sh/my-long-random-topic         public ntfy.sh
    ntfys://ntfy.example.com/alerts              self-hosted
    ntfys://tk_AccessToken@ntfy.example.com/alerts    with an access token
    ntfys://user:password@ntfy.example.com/alerts     with a user name and password
    ntfys://my-long-random-topic                 (no host: ntfy.sh)
  On public ntfy.sh anyone who knows the topic can read it: pick a long random name.
- ``http://`` and ``https://``: a plain webhook, sent a JSON POST
  ``{"title", "message", "level", "service", "version"}``.

Any other scheme (``discord://``, ``mailto://``, ``tgram://`` ...) is handed to Apprise,
which the Docker image includes.

The URL, its topic and any token are secrets: they are added to the log masking, and send
errors are logged without the address.
"""

from __future__ import annotations

import base64
from typing import Protocol
from urllib.parse import parse_qs, unquote, urlsplit

from . import __version__
from .httpclient import BAD_RESPONSE, TOO_BIG, HttpError, JsonClient
from .log import route_library_logger

NTFY_PRIORITY = {"hard": 5, "soft": 4, "warning": 3, "resolved": 3, "review": 3, "activity": 2, "summary": 2}
NTFY_TAGS = {"hard": ["rotating_light"], "soft": ["warning"], "warning": ["warning"],
             "resolved": ["white_check_mark"], "review": ["mag"], "activity": ["spoon"],
             "summary": ["calendar"]}


def notify_policy(config):
    """Which events are sent: errors always; others by their switch, else by NOTIFY_LEVEL."""
    from .config import NOTIFY_EVENTS, NOTIFY_LEVELS
    rank = NOTIFY_LEVELS.index(config.notify_level)

    def allowed(event: str) -> bool:
        if event == "errors":
            return True
        switch = config.notify_switches.get(event, "auto")
        if switch != "auto":
            return switch == "on"
        return NOTIFY_LEVELS.index(NOTIFY_EVENTS[event]) <= rank

    return allowed


class NotifyError(Exception):
    pass


class Notifier(Protocol):
    def send(self, title: str, message: str, level: str, link: str = "") -> None: ...


ANSWER_BYTES = 1_000_000  # nobody reads it


class _HttpNotifier:
    def __init__(self, base: str, path: str, headers: dict[str, str], timeout: float):
        self._client = JsonClient(base, headers, timeout=timeout, retries=0)
        self._path = path

    def _post(self, body: dict) -> None:
        try:
            self._client.request("POST", self._path, body=body, retry=False, total=self._client.timeout, limit=ANSWER_BYTES)
        except HttpError as exc:
            if exc.kind in (BAD_RESPONSE, TOO_BIG) and exc.status is None:
                return  # delivered (2xx); the reply just is not JSON, or very long, which is fine here
            # The message holds the path (it may hold a secret): report only the kind.
            raise NotifyError(f"{exc.kind}" + (f" (HTTP {exc.status})" if exc.status else "")) from None


class NtfyNotifier(_HttpNotifier):
    """Publishes as JSON to the server root, so the topic travels in the body, not the URL."""

    def __init__(self, url: str, timeout: float = 15):
        parts = urlsplit(url)
        https = parts.scheme == "ntfys"
        host = parts.hostname or ""
        port = f":{parts.port}" if parts.port else ""
        path = unquote(parts.path).strip("/")
        if path:
            server, topic = host + port, path
        else:  # ntfys://topic
            server, topic = "ntfy.sh", host
            https = True
        if not topic or "/" in topic:
            raise ValueError("an ntfy NOTIFY_URL needs exactly one topic, e.g. ntfys://ntfy.sh/my-topic")
        headers: dict[str, str] = {}
        token = (parse_qs(parts.query).get("token") or [None])[0]
        if parts.username and parts.password is not None:
            raw = f"{unquote(parts.username)}:{unquote(parts.password)}".encode()
            headers["Authorization"] = "Basic " + base64.b64encode(raw).decode()
        elif parts.username or token:
            headers["Authorization"] = f"Bearer {unquote(token or parts.username)}"
        self.topic = topic
        self.secrets = [s for s in (topic, token, parts.username, parts.password) if s]
        super().__init__(f"{'https' if https else 'http'}://{server}", "/", headers, timeout)

    def send(self, title: str, message: str, level: str, link: str = "") -> None:
        self._post({"topic": self.topic, "title": title, "message": message,
                    "priority": NTFY_PRIORITY.get(level, 3), "tags": NTFY_TAGS.get(level, []),
                    **({"click": link} if link else {})})  # where a tap on the message goes


class WebhookNotifier(_HttpNotifier):
    def __init__(self, url: str, timeout: float = 15):
        parts = urlsplit(url)
        path = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
        self.secrets = [s for s in (parts.path.strip("/"), parts.query, parts.username, parts.password)
                        if s and len(s) >= 4]
        super().__init__(f"{parts.scheme}://{parts.netloc}", path, {}, timeout)

    def send(self, title: str, message: str, level: str, link: str = "") -> None:
        self._post({"title": title, "message": message, "level": level, "service": "mealie-companion",
                    "version": __version__, **({"link": link} if link else {})})


class AppriseNotifier:
    def __init__(self, url: str):
        try:
            import apprise  # type: ignore[import-not-found]
        except ImportError:
            raise ValueError(f"NOTIFY_URL uses {urlsplit(url).scheme}://, which needs Apprise. It is in the "
                             "Docker image; outside it, install apprise or use ntfy:// or a https:// webhook") from None
        route_library_logger("apprise")  # its messages may hold the URL: mask them too
        self._apprise = apprise.Apprise()
        if not self._apprise.add(url):
            raise ValueError("Apprise does not accept this NOTIFY_URL (check its format)")
        self.secrets: list[str] = []

    def send(self, title: str, message: str, level: str, link: str = "") -> None:
        if not self._apprise.notify(title=title, body=f"{message}\n{link}" if link else message):
            raise NotifyError("Apprise could not deliver it (see Apprise's message above)")


def make_notifier(url: str, timeout: float = 15):
    """None when no URL is set. Raises ValueError for a URL that cannot work."""
    if not url:
        return None
    scheme = urlsplit(url).scheme.lower()
    if scheme in ("ntfy", "ntfys"):
        return NtfyNotifier(url, timeout)
    if scheme in ("http", "https"):
        return WebhookNotifier(url, timeout)
    if not scheme:
        raise ValueError("NOTIFY_URL must start with a scheme such as ntfys://, https:// or discord://")
    return AppriseNotifier(url)
