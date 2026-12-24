"""Work that takes minutes (asking the AI about many recipes), outside the page that started it."""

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
    running: bool = True


class Jobs:
    """One at a time, so the AI server gets one question at a time. The last one is kept to show."""

    def __init__(self):
        self._lock = threading.Lock()
        self._job: Job | None = None

    def of(self, kind: str) -> Job | None:
        """How it is now. A copy: a job that ends while a page is made would be running at the top of it and not below.
        So ask before reading what the job writes."""
        job = self._job
        return replace(job) if job is not None and job.kind == kind else None

    def busy(self) -> bool:
        return self._job is not None and self._job.running

    def forget(self, kind: str) -> None:
        with self._lock:
            if self._job is not None and self._job.kind == kind and not self._job.running:
                self._job = None

    def start(self, kind: str, work: Callable[[Job], Any], **about: Any) -> bool:
        """False if another job is still running."""
        with self._lock:
            if self.busy():
                return False
            job = self._job = Job(kind, about)

        def run():
            try:
                job.result = work(job)
            except JobFailed as exc:
                job.error = str(exc)
            except Exception as exc:
                log.error("The job %r on the web page failed", kind, exc_info=exc)
                job.error = "Something went wrong. The log of the container says more."
            finally:
                job.running = False

        # With the context of this request, so the history knows who started it.
        threading.Thread(target=contextvars.copy_context().run, args=(run,), name=f"web-{kind}", daemon=True).start()
        return True
