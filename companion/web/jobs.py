"""Work that takes minutes (asking the AI about many recipes), outside the page that started it.

A job that needs the AI while a program has paused it waits (``waits``), and goes on after the pause: ``Site.through_pauses``. Meanwhile it
holds nothing: other jobs start and end as if it were not there. Everything is in memory: a restart forgets the jobs, also those that wait.
"""

from __future__ import annotations

import contextvars
import threading
from dataclasses import dataclass, field, replace
from typing import Any, Callable

from ..log import get_logger

log = get_logger("web")


class JobFailed(Exception):
    """Something for the person to read."""


@dataclass
class Job:
    kind: str
    about: dict[str, Any] = field(default_factory=dict)  # what it was started with, for the page
    done: int = 0
    total: int = 0  # 0: not known
    result: Any = None
    error: str = ""
    running: bool = True  # also while it waits
    waits: str = ""  # for the AI: why, in words
    kept: dict[str, Any] = field(default_factory=dict)  # what is done already, for when it goes on after a pause


class Jobs:
    """One at a time, so the AI server gets one question at a time; those that wait for the AI don't count. The last one is kept to show."""

    def __init__(self):
        self._lock = threading.Lock()
        self._jobs: list[Job] = []  # the one that runs, those that wait, and what ended since the last start

    def of(self, kind: str, about_id: str | None = None) -> Job | None:
        """How it is now. A copy: a job that ends while a page is made would be running at the top of it and not below.
        So ask before reading what the job writes. The newest one; ``about_id``: only of those started with this ``id``."""
        job = next((j for j in reversed(self._jobs) if j.kind == kind and about_id in (None, j.about.get("id"))), None)
        return replace(job) if job is not None else None

    def busy(self) -> bool:
        return any(j.running and not j.waits for j in self._jobs)

    def waiting(self) -> int:
        """How many wait for the AI."""
        return sum(j.running and bool(j.waits) for j in self._jobs)

    def of_waiting(self, kind: str) -> list[Job]:
        """Copies of those of this kind that wait for the AI, the oldest first."""
        return [replace(j) for j in self._jobs if j.kind == kind and j.running and j.waits]

    def go_on(self, job: Job) -> bool:
        """It waited long enough. False while another one runs."""
        with self._lock:
            if self.busy():
                return False
            job.waits = ""
            return True

    def forget(self, kind: str) -> None:
        with self._lock:
            self._jobs = [j for j in self._jobs if j.kind != kind or j.running]

    def start(self, kind: str, work: Callable[[Job], Any], waits: str = "", **about: Any) -> bool:
        """False if another job is still running, or the same one waits already. ``waits``: it starts with waiting for the AI."""
        with self._lock:
            if self.busy() or any(j.running and j.kind == kind and j.about.get("id") == about.get("id") for j in self._jobs):
                return False
            job = Job(kind, about, waits=waits)
            self._jobs = [*(j for j in self._jobs if j.running), job]

        def run():
            try:
                job.result = work(job)
            except JobFailed as exc:
                job.error = str(exc)
            except Exception as exc:
                log.error("The job %r on the web page failed", kind, exc_info=exc)
                job.error = "Something went wrong. The log of the container says more."
            finally:
                job.running, job.waits = False, ""

        # With the context of this request, so the history knows who started it.
        threading.Thread(target=contextvars.copy_context().run, args=(run,), name=f"web-{kind}", daemon=True).start()
        return True
