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

``NOTIFY_URL`` can hold several addresses with a space between them (``make_notifiers``). ``problems=`` or
``news=`` right before one: only that kind goes there. People's own addresses are always one, for everything.

The URL, its topic and any token are secrets: they are added to the log masking, and send
errors are logged without the address.
"""

from __future__ import annotations

import base64
import re
from concurrent.futures import ThreadPoolExecutor
from typing import Protocol
from urllib.parse import parse_qs, unquote, urlsplit

from . import __version__
from .httpclient import BAD_RESPONSE, TOO_BIG, HttpError, JsonClient
from .log import get_logger, route_library_logger

log = get_logger("notify")
MAX_ADDRESSES = 5
NEWS = ("review", "activity", "summary")  # the levels of news=; every other one is a problem, or that it is over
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
        self._lib, self._apprise = apprise, apprise.Apprise()
        if not self._apprise.add(url):
            raise ValueError("Apprise does not accept this NOTIFY_URL (check its format)")
        if "overflow=" not in url.lower():  # services refuse a message over their limit: send it in parts
            for service in self._apprise:
                service.overflow_mode = apprise.OverflowMode.SPLIT
        self.secrets: list[str] = []

    def send(self, title: str, message: str, level: str, link: str = "") -> None:
        lib = self._lib
        kind = {"hard": lib.NotifyType.FAILURE, "soft": lib.NotifyType.WARNING, "warning": lib.NotifyType.WARNING,
                "resolved": lib.NotifyType.SUCCESS}.get(level, lib.NotifyType.INFO)
        # TEXT: Telegram and email read HTML, so a "<" in a recipe's name would be refused or swallowed.
        if not self._apprise.notify(title=title, body=f"{message}\n{link}" if link else message,
                                    body_format=lib.NotifyFormat.TEXT, notify_type=kind):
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


def targets(text: str) -> list[tuple[str, str]]:
    """(what for, address) for each one in NOTIFY_URL; "" = everything. Only a space with a new address behind it separates two:
    some have a space in them."""
    parts = re.split(r"\s+(?=(?:(?:problems|news)=)?[a-z][a-z0-9+.-]*://)", text.strip(), flags=re.I) if text.strip() else []
    found = [re.match(r"(?:(problems|news)=)?(.*)", part, re.I | re.S) for part in parts]
    return [((m[1] or "").lower(), m[2]) for m in found]


def addresses(text: str) -> list[str]:
    """Only the addresses in NOTIFY_URL."""
    return [url for _, url in targets(text)]


class SeveralNotifiers:
    """One message to every address, all at once, so that a slow one holds up no other. It counts as sent when it arrived anywhere:
    trying again would give the others the same message twice. What did not arrive is in the log.

    An address for one kind only gets no others. A message that no address is for is one nobody asked for, so it is not a failure."""

    def __init__(self, wanted: list[tuple[str, str]], timeout: float = 15):
        self.each, self.kinds = [], [kind for kind, _ in wanted]
        for n, (kind, url) in enumerate(wanted, 1):
            try:
                self.each.append((f"address {n} ({urlsplit(url).scheme.lower()}{f', {kind}' if kind else ''})", make_notifier(url, timeout)))
            except ValueError as exc:
                raise ValueError(f"address {n}: {exc}") from None
        self.secrets = [s for _, notifier in self.each for s in notifier.secrets]

    def send(self, title: str, message: str, level: str, link: str = "") -> None:
        def one(notifier) -> str:
            try:
                notifier.send(title, message, level, link)
            except NotifyError as exc:
                return str(exc)
            except Exception as exc:  # its words can hold the address
                return type(exc).__name__
            return ""

        this = "news" if level in NEWS else "problems"
        to = [each for each, kind in zip(self.each, self.kinds) if kind in ("", this)]
        if not to:
            return
        with ThreadPoolExecutor(len(to)) as pool:
            said = list(pool.map(one, [notifier for _, notifier in to]))
        failed = [f"{name}: {why}" for (name, _), why in zip(to, said) if why]
        if len(failed) == len(to):
            raise NotifyError("; ".join(failed))
        if failed:
            log.warning("A message did not arrive everywhere: %s", "; ".join(failed))


def make_notifiers(text: str, timeout: float = 15):
    """For NOTIFY_URL, with one or more addresses. None when it is empty. Raises ValueError when one of them cannot work."""
    wanted, urls = targets(text), addresses(text)
    if len(urls) > MAX_ADDRESSES:
        raise ValueError(f"at most {MAX_ADDRESSES} addresses, with a space between them")
    if any(not url or re.search(r"(^|\s)(problems|news)=|(^|\s)\w+=[a-z][a-z0-9+.-]*://", url, re.I) for url in urls):
        raise ValueError("only problems= or news= can be before an address, with no space between them")
    if any(url.endswith(",") for url in urls[:-1]):
        raise ValueError("only a space goes between two addresses, no comma")
    if len(set(urls)) < len(urls):
        raise ValueError("the same address is in it twice")
    return SeveralNotifiers(wanted, timeout) if len(urls) > 1 or any(kind for kind, _ in wanted) else make_notifier(urls[0] if urls else "", timeout)
