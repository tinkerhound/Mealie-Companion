"""One part of the tests, so that GitHub can run the parts at the same time: ``python -m tests.group 1 8`` is the first of eight.

Every test file is in exactly one group, also a new one (``tests/test_group.py``). A file is never split.
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

# Seconds, roughly: only to make the groups about as long. A file that is not here counts as OTHER, and is run all the same.
SLOW = {"test_easy_sync_match": 129, "test_web_older": 108, "test_merge": 76, "test_easy_sync_places": 68, "test_web_waiting": 63, "test_server": 54,
        "test_dry_parts": 53, "test_easy_sync": 50, "test_preview": 47, "test_measure_again": 37, "test_notify_services": 37, "test_easy_sync_each": 35,
        "test_same_recipes": 35, "test_ai": 30}
OTHER = 7


def files() -> list[str]:
    return sorted(p.stem for p in Path(__file__).parent.glob("test*.py"))  # the same pattern as ``unittest discover``


def groups(of: int) -> list[list[str]]:
    """The longest first, each to the group that has the least to do."""
    parts: list[list[str]] = [[] for _ in range(of)]
    load = [0] * of
    for name in sorted(files(), key=lambda n: (-SLOW.get(n, OTHER), n)):
        least = load.index(min(load))
        parts[least].append(name)
        load[least] += SLOW.get(name, OTHER)
    return parts


if __name__ == "__main__":
    number, of = int(sys.argv[1]), int(sys.argv[2])
    if not 1 <= number <= of:
        sys.exit(f"There is no group {number} of {of}.")
    names = groups(of)[number - 1]
    print(f"Group {number} of {of}: {len(names)} of {len(files())} files", flush=True)
    unittest.main(module=None, argv=["tests.group", *(f"tests.{n}" for n in names)])
