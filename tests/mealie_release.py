"""Which releases of Mealie to test, and what to tell the owner about one. For ``.github/workflows/mealie-release.yml``.

    python -m tests.mealie_release plan      which versions, as ``versions=[...]`` for the next job
    python -m tests.mealie_release report <folder>   the results (real_mealie.py --result) as issues

One issue for each version of Mealie, found again by its exact title. Nothing is said twice, and nothing is committed:
a person adds the version to TESTED_MEALIE_VERSIONS. GitHub is asked through ``gh``.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

from companion import TESTED_MEALIE_VERSIONS
from tests.real_mealie import FAILED, PASSED, headline, markdown

MEALIE = "mealie-recipes/mealie"
BOT = "github-actions[bot]"  # who the workflow is; anyone can open an issue with the same title


def is_version(text: object) -> bool:
    """A normal release. It ends up in the name of an image, so nothing else gets through."""
    return isinstance(text, str) and re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+", text) is not None


def number(version: str) -> tuple[int, ...]:
    return tuple(int(n) for n in version[1:].split("."))


def titles(version: str) -> dict[str, str]:
    return {PASSED: f"Mealie {version} works with Companion: add it to the tested versions",
            FAILED: f"Mealie {version} does not work with Companion yet"}


def find_issue(version: str, issues: list[dict]) -> dict | None:
    """The issue about this version, open or closed, whatever it says."""
    return next((i for i in issues if i["title"] in titles(version).values() and "pull_request" not in i and (i.get("user") or {}).get("login") == BOT), None)


def versions_to_test(event: str, latest: str, asked: str, issues: list[dict], tested: tuple[str, ...] = TESTED_MEALIE_VERSIONS) -> list[str]:
    """A push tests the newest release and the newest tested one: is the test itself still right? A version that a person
    asks for is always tested. Else only a release that was not tested before."""
    for version in (asked,) if asked else (latest,):
        if not is_version(version):
            raise ValueError("that is not a version like v3.33.0")
    if event == "push":
        return sorted({latest, max(tested, key=number)}, key=number)
    if asked:
        return [asked]
    return [] if latest in tested or find_issue(latest, issues) else [latest]


def body(result: dict, run_url: str) -> str:
    version = result["version"]
    todo = (f"To do: add `{version}` to `TESTED_MEALIE_VERSIONS` in `companion/__init__.py`. Until then Companion says that this version was not tested."
            if result["outcome"] == PASSED else
            f"To do: look at what failed, and change Companion (or the test, if only that is wrong). Then run the workflow again for `{version}`: this issue is then changed.")
    return f"{markdown(result)}\n{todo}\n\nTested by itself on a new, empty Mealie that is thrown away afterwards: [the run]({run_url}).\n"


def report(result: dict, issues: list[dict], run_url: str, tested: tuple[str, ...] = TESTED_MEALIE_VERSIONS) -> dict | None:
    """What to send to GitHub: {"number" (None: a new issue), "fields"}. None: there is nothing to say, or it was said."""
    version, outcome = result.get("version"), result.get("outcome")
    if not is_version(version) or outcome not in (PASSED, FAILED):
        return None  # it could not run: that says nothing about Companion
    title, found = titles(version)[outcome], find_issue(version, issues)
    if found and found["title"] == title or not found and outcome == PASSED and version in tested:
        return None
    fields = {"title": title, "body": body(result, run_url), "labels": ["enhancement" if outcome == PASSED else "bug"]}
    if found:  # tested again, with another result
        fields["labels"] += [x["name"] for x in found.get("labels") or [] if x["name"] not in ("bug", "enhancement")]
        return {"number": found["number"], "fields": {**fields, "state": "closed" if outcome == PASSED and version in tested else "open"}}
    return {"number": None, "fields": fields}


# --- GitHub --------------------------------------------------------------------------------------


def gh(*args: str, send: dict | None = None):
    done = subprocess.run(["gh", "api", *args, *(["--input", "-"] if send is not None else [])], input=json.dumps(send) if send is not None else None,
                          capture_output=True, text=True, timeout=120)
    if done.returncode:
        raise SystemExit(f"GitHub did not answer as expected: {done.stderr.strip()[:300]}")
    return json.loads(done.stdout)


def all_issues(repo: str) -> list[dict]:
    return [issue for page in gh("--paginate", "--slurp", f"repos/{repo}/issues?state=all&per_page=100") for issue in page]


def main(argv: list[str], env=os.environ) -> int:
    repo = env["GITHUB_REPOSITORY"]
    if argv == ["plan"]:
        event, asked = env["GITHUB_EVENT_NAME"], env.get("ASKED", "").strip()
        latest = "" if asked else gh(f"repos/{MEALIE}/releases/latest")["tag_name"]  # never a pre-release or a draft
        try:
            versions = versions_to_test(event, latest, asked, all_issues(repo) if event != "push" and not asked else [])
        except ValueError as exc:
            print(f"Nothing is tested: {exc}")
            return 1
        print("To test: " + (", ".join(versions) or f"nothing, there is a result for {latest}"))
        with open(env["GITHUB_OUTPUT"], "a", encoding="utf-8") as f:
            f.write(f"versions={json.dumps(versions)}\n")
        return 0
    if len(argv) == 2 and argv[0] == "report":
        run_url = f"{env['GITHUB_SERVER_URL']}/{repo}/actions/runs/{env['GITHUB_RUN_ID']}"
        issues = all_issues(repo)
        for path in sorted(Path(argv[1]).rglob("*.json")):
            result = json.loads(path.read_text(encoding="utf-8"))
            todo = report(result, issues, run_url)
            print(headline(result), "No issue." if todo is None else "Changing the issue." if todo["number"] else "Making an issue.")
            if todo:
                gh("-X", "PATCH" if todo["number"] else "POST", f"repos/{repo}/issues" + (f"/{todo['number']}" if todo["number"] else ""), send=todo["fields"])
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
