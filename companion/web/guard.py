"""Who is asking, and may they: visitor address, proxy and host checks, sign-in limit, sessions.

Nothing here knows about Flask or Mealie. All of it is in memory: a restart signs everyone out, except who chose
"Remember me" (``remember.py``).
"""

from __future__ import annotations

import hashlib
import hmac
import ipaddress
import secrets
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime
from urllib.parse import urlsplit

from ..options import networks

# --- addresses --------------------------------------------------------------------------


def parse_ip(text: str):
    """An IP address as proxies write it ("1.2.3.4", "1.2.3.4:5678", "[::1]:80"); None if it isn't one."""
    text = (text or "").strip().strip('"')
    if text.startswith("["):
        text = text[1:].partition("]")[0]
    elif text.count(":") == 1:
        text = text.partition(":")[0]
    try:
        ip = ipaddress.ip_address(text.partition("%")[0])
    except ValueError:
        return None
    return getattr(ip, "ipv4_mapped", None) or ip


def _in(ip, trusted: list) -> bool:
    return any(ip in n if hasattr(n, "prefixlen") else ip == n for n in trusted)


@dataclass(frozen=True)
class Visitor:
    address: str  # for the sign-in limit and the log
    https: bool  # the trusted proxy says the visitor uses https
    at_home: bool  # every address we know of is a private one
    untrusted_proxy: str = ""  # a proxy that is not in TRUSTED_PROXY passed this request on


def visitor(peer: str, forwarded_for: str, forwarded_proto: str, trusted_proxy: str, *, forwarded: str = "") -> Visitor:
    """Read the forwarding headers, but believe them only from a proxy in TRUSTED_PROXY: anybody
    can send them."""
    trusted = networks(trusted_proxy)
    peer_ip = parse_ip(peer)
    chain = [parse_ip(p) for p in forwarded_for.split(",")] if forwarded_for.strip() else []
    home = all(ip is not None and _private(ip) for ip in (peer_ip, *chain)) and not forwarded.strip()
    if peer_ip is None or not _in(peer_ip, trusted):
        return Visitor(str(peer_ip or "unknown"), False, home, str(peer_ip) if chain and peer_ip else "")
    address = peer_ip
    for ip in reversed(chain):  # the last one was added by our proxy; earlier ones can be made up
        if ip is None:
            break
        address = ip
        if not _in(ip, trusted):
            break
    return Visitor(str(address), forwarded_proto.split(",")[-1].strip().lower() == "https", home)


def _private(ip) -> bool:
    return ip.is_private or ip.is_loopback or ip.is_link_local


_HOME_NAMES = (".local", ".lan", ".home", ".internal", ".home.arpa", ".localdomain", ".localhost")


def split_host(host: str) -> tuple[str, str]:
    """("name", "port") of a Host header, in lower case."""
    host = host.strip().lower()
    if host.startswith("["):
        name, _, rest = host[1:].partition("]")
        return name, rest.lstrip(":")
    name, _, port = host.partition(":")
    return name.rstrip("."), port


def public_host(public_address: str) -> str:
    return split_host(urlsplit(public_address).netloc)[0] if public_address else ""


def host_allowed(host: str, public_address: str) -> bool:
    """Only addresses nobody else can own: an IP address, a name inside the home network, or
    PUBLIC_ADDRESS. Stops a web site from reaching Companion through a name of its own (DNS
    rebinding)."""
    name, _ = split_host(host)
    if not name:
        return False
    return (parse_ip(name) is not None or "." not in name or name.endswith(_HOME_NAMES)
            or name == public_host(public_address))


def same_origin(origin: str, host: str, public_address: str) -> bool:
    """The form was sent from one of our own pages. No Origin header: the form's token decides."""
    if not origin:
        return True
    if public_address and origin.lower().rstrip("/") == public_address.lower():
        return True
    parts = urlsplit(origin)
    if parts.scheme not in ("http", "https"):
        return False
    (a, a_port), (b, b_port) = split_host(parts.netloc), split_host(host)
    return a == b and (a_port == b_port or not b_port)  # some proxies drop the port


# --- sign-in limit -------------------------------------------------------------------------

# Mealie locks an account after 5 wrong passwords, and only a good sign-in sets its count back:
# waiting does not. So Companion passes on at most 4 wrong ones per name in a day.
MEALIE_LIMIT = 4
DAY = 24 * 3600
MAX_ENTRIES = 5000


@dataclass
class _Tries:
    wrong: int = 0  # since the last wait
    total: int = 0  # since the last good sign-in, at most a day back (names only)
    last: float = 0.0
    until: float = 0.0


class TryLimit:
    """Counts wrong passwords per name and per visitor. A try counts from the moment it starts, so
    many at the same time can't slip through; ``refund`` takes it back if the password was not wrong."""

    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self._lock = threading.Lock()
        self._tries: dict[tuple[str, str], _Tries] = {}
        self._names: dict[str, str] = {}  # username and email of one account -> its id

    def start(self, name: str, address: str, tries: int, wait: float) -> float:
        """0 = go ahead (counted as wrong until told otherwise), else the seconds to wait."""
        now = self.clock()
        with self._lock:
            self._forget(now, wait)
            keys = self._keys(name, address)
            left = max((self._tries[k].until - now for k in keys if k in self._tries), default=0)
            if left > 0:
                return left
            for key in keys:
                t = self._tries.setdefault(key, _Tries())
                if t.until:  # the wait is over
                    t.wrong, t.until = 0, 0.0
                t.wrong, t.total, t.last = t.wrong + 1, t.total + 1, now
                if t.wrong >= tries:
                    t.until = now + wait
                if key[0] == "name" and t.total >= MEALIE_LIMIT:
                    t.until = now + max(DAY, wait)
            return 0

    def waiting(self, name: str, address: str) -> float:
        now = self.clock()
        with self._lock:
            return max([0.0, *(self._tries[k].until - now for k in self._keys(name, address) if k in self._tries)])

    def refund(self, name: str, address: str) -> None:
        """Mealie did not answer, or the password was right: this try was not a wrong one."""
        with self._lock:
            for key in self._keys(name, address):
                t = self._tries.get(key)
                if t:
                    t.wrong, t.total, t.until = max(0, t.wrong - 1), max(0, t.total - 1), 0.0

    def succeeded(self, name: str, address: str, account: str = "", also: tuple[str, ...] = ()) -> None:
        """A good sign-in: Mealie's own count is back to 0 too. The visitor's other wrong tries
        stay counted. From now on every name of the account counts as one."""
        self.refund(name, address)
        with self._lock:
            self._tries.pop(("name", self._name(name)), None)
            if account:
                if len(self._names) > MAX_ENTRIES:
                    self._names.clear()
                for n in (name, *also):
                    if n:
                        self._names[_plain(n)] = account
                self._tries.pop(("name", account), None)

    def _keys(self, name: str, address: str) -> list[tuple[str, str]]:
        ip = parse_ip(address)
        if ip is not None and ip.version == 6:  # one visitor has a whole /64
            address = str(ipaddress.ip_network(f"{ip}/64", strict=False))
        return ([("name", self._name(name))] if name else []) + [("address", address)]

    def _name(self, name: str) -> str:
        return self._names.get(_plain(name), _plain(name))

    def _forget(self, now: float, wait: float) -> None:
        for key, t in list(self._tries.items()):
            if now < t.until:
                continue
            if now - t.last > DAY:
                del self._tries[key]
            elif now - t.last > wait:
                t.wrong, t.until = 0, 0.0
                if key[0] == "address":
                    del self._tries[key]
        if len(self._tries) > MAX_ENTRIES:  # a flood of made-up names: drop the oldest free ones
            free = sorted((t.last, k) for k, t in self._tries.items() if now >= t.until)
            for _, key in free[:len(self._tries) - MAX_ENTRIES]:
                del self._tries[key]


def _plain(name: str) -> str:
    return name.strip().casefold()


# --- sessions ------------------------------------------------------------------------------

CHECK_EVERY = 300  # seconds between two looks in Mealie whether the person is still allowed
RETRY_AFTER = 60  # ... when Mealie did not answer


@dataclass
class Session:
    user_id: str
    name: str
    admin: bool
    token: str = field(repr=False)  # the person's Mealie session: in memory, and encrypted on disk with "Remember me"
    mealie_url: str
    expires: float
    checked: float
    lock: threading.Lock = field(default_factory=threading.Lock, repr=False)
    note: dict | None = None  # what their last click did: shown once, on the next page
    backup: dict | None = field(default=None, repr=False)  # a file they sent, while they look at what it would change
    # Only with "Remember me":
    since: datetime | None = None  # when they signed in with their password
    key: bytes = field(default=b"", repr=False)  # opens what is kept on disk; never written there
    ends_at: float = 0.0  # when the Mealie session does
    lasts: float = 0.0  # seconds a new one is valid


class Sessions:
    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self._lock = threading.Lock()
        self._sessions: dict[str, Session] = {}

    def add(self, *, user_id: str, name: str, admin: bool, token: str, mealie_url: str, seconds: float,
            sid: str = "", **remembered) -> str:
        """Returns the random id for the cookie; only its hash is kept. ``sid``: one that was remembered."""
        now = self.clock()
        sid = sid or secrets.token_urlsafe(32)
        with self._lock:
            for key in [k for k, s in self._sessions.items() if s.expires <= now]:
                del self._sessions[key]
            self._sessions[_hash(sid)] = Session(user_id, name, admin, token, mealie_url, now + seconds, now, **remembered)
        return sid

    def get(self, sid: str) -> Session | None:
        with self._lock:
            s = self._sessions.get(_hash(sid)) if sid else None
        return s if s and s.expires > self.clock() else None

    def drop(self, sid: str) -> None:
        with self._lock:
            self._sessions.pop(_hash(sid), None)

    def kept(self) -> list[tuple[str, Session]]:
        """The ones with "Remember me", by the hash of their id."""
        with self._lock:
            return [(k, s) for k, s in self._sessions.items() if s.since]

    def drop_kept(self, key: str) -> None:
        with self._lock:
            self._sessions.pop(key, None)

    def drop_user(self, user_id: str) -> None:
        with self._lock:
            for key in [k for k, s in self._sessions.items() if s.user_id == user_id]:
                del self._sessions[key]


def _hash(sid: str) -> str:
    return hashlib.sha256(sid.encode("utf-8", "replace")).hexdigest()


class FormTokens:
    """The hidden token in every form: it belongs to one browser (its cookie) and one start of
    Companion."""

    def __init__(self):
        self._key = secrets.token_bytes(32)

    def make(self, browser: str) -> str:
        return hmac.new(self._key, browser.encode("utf-8", "replace"), hashlib.sha256).hexdigest()

    def ok(self, browser: str, token: str) -> bool:
        return bool(browser) and hmac.compare_digest(self.make(browser).encode(), (token or "").encode("utf-8", "replace"))


# --- setup code ------------------------------------------------------------------------------

_LETTERS = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"  # none that look alike


def new_setup_code() -> str:
    code = "".join(secrets.choice(_LETTERS) for _ in range(8))
    return f"{code[:4]}-{code[4:]}"


def code_matches(typed: str, code: str) -> bool:
    plain = "".join(c for c in (typed or "").upper() if c.isalnum())
    return hmac.compare_digest(plain.encode("utf-8"), code.replace("-", "").encode())
