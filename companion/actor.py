"""Who is making the changes right now: the service itself, a command, or a person on the web page.

Set once, at the start of a command or a web request. ``writer.apply_change`` and ``ActivityLog.add`` put
it in what they store, so no function in between has to pass it on. Work the web page does in the
background keeps the person who started it (see ``web/jobs.py``).
"""

from __future__ import annotations

from contextvars import ContextVar
from dataclasses import dataclass

SERVICE, COMMAND, WEB = "service", "command", "web"


@dataclass(frozen=True)
class Actor:
    by: str = SERVICE
    name: str = ""  # of the person on the web page, as it was then
    user_id: str = ""  # their id in Mealie

    def stamp(self) -> dict[str, str]:
        """For a snapshot: who made this change."""
        return {"by": self.by, **self.person()}

    def person(self) -> dict[str, str]:
        return {"who": self.name, "whoId": self.user_id} if self.name else {}


_now: ContextVar[Actor] = ContextVar("companion_actor", default=Actor())


def current() -> Actor:
    return _now.get()


def act_as(actor: Actor) -> None:
    """From here on, in this thread. ``act_as(Actor())`` = the service again."""
    _now.set(actor)
