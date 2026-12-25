"""Which releases of Mealie to test, and what to tell the owner about one. For ``.github/workflows/mealie-release.yml``.

    python -m tests.mealie_release plan      which versions, as ``versions=[...]`` for the next job
    python -m tests.mealie_release test <file>       start Mealie $VERSION, test it, throw it away; the result in this file
    python -m tests.mealie_release report <folder>   those results as issues

What fails is tested again on a second new Mealie, and only what fails both times counts: a request that got lost is not a finding.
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
from tests import real_mealie as real
from tests.real_mealie import FAILED, NOT_RUN, PASSED, SKIPPED, WRONG, headline, markdown

MEALIE = "mealie-recipes/mealie"
IMAGE = "ghcr.io/mealie-recipes/mealie"
CONTAINER, PORT = "companion-mealie-test", 9925
START_WITHIN = 240  # seconds
BOT = "github-actions[bot]"  # who the workflow is; anyone can open an issue with the same title


def is_version(text: object) -> bool:
    """A normal release. It ends up in the name of an image, so nothing else gets through."""
    return isinstance(text, str) and re.fullmatch(r"v[0-9]{1,4}\.[0-9]{1,4}\.[0-9]{1,4}", text) is not None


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


def failed_checks(result: dict) -> list[str]:
    return sorted(c["name"] for c in result["checks"] if c["result"] == WRONG)


def both(first: dict, second: dict) -> dict:
    """One result out of two tries, after the first one failed."""
    again = set(failed_checks(first)) & set(failed_checks(second)) if second["outcome"] == FAILED else set()
    if not again:
        what = f"the second time it stopped: {second['why']}" if second["why"] else "it was not the same twice"
        return {**first, "outcome": NOT_RUN, "why": f"{', '.join(failed_checks(first))} failed on one new Mealie, and on a second one {what}"}
    checks, earlier = [], {c["name"]: c for c in first["checks"]}
    for c in second["checks"]:
        once = next((x for x in (c, earlier.get(c["name"], c)) if x["result"] == WRONG), None)
        checks.append({**c, "result": SKIPPED, "why": f"failed one time of two: {once['why']}"} if once and c["name"] not in again else c)
    return {**second, "checks": checks, "twice": True}


def marker(result: dict) -> str:
    """In the text of an issue, not shown: what failed, to see later whether that changed."""
    return f"<!-- failed: {'; '.join(failed_checks(result))} -->"


def body(result: dict, run_url: str) -> str:
    version = result["version"]
    todo = (f"To do: add `{version}` to `TESTED_MEALIE_VERSIONS` in `companion/__init__.py`. Until then Companion says that this version was not tested."
            if result["outcome"] == PASSED else
            f"To do: look at what failed, and change Companion (or the test, if only that is wrong). Then run the workflow again for `{version}`: this issue is then changed.")
    return f"{markdown(result)}\n{todo}\n\nTested by itself on a new, empty Mealie that is thrown away afterwards{', two times' if result['outcome'] == FAILED else ''}: [the run]({run_url}).\n{marker(result)}\n"


def report(result: dict, issues: list[dict], run_url: str, tested: tuple[str, ...] = TESTED_MEALIE_VERSIONS) -> dict | None:
    """What to send to GitHub: {"number" (None: a new issue), "fields"}. None: there is nothing to say, or it was said."""
    version, outcome = result.get("version"), result.get("outcome")
    if not is_version(version) or outcome not in (PASSED, FAILED):
        return None  # it could not run: that says nothing about Companion
    if outcome == FAILED and not result.get("twice"):
        return None
    title, found = titles(version)[outcome], find_issue(version, issues)
    same = found and found["title"] == title
    if same and (outcome == PASSED or marker(result) in (found.get("body") or "")) or not found and outcome == PASSED and version in tested:
        return None
    fields = {"title": title, "body": body(result, run_url), "labels": ["enhancement" if outcome == PASSED else "bug"]}
    if found:  # tested again, with another result
        fields["labels"] += [x["name"] for x in found.get("labels") or [] if x["name"] not in ("bug", "enhancement")]
        if same:  # other checks fail now; whoever closed it had a reason
            return {"number": found["number"], "fields": fields}
        return {"number": found["number"], "fields": {**fields, "state": "closed" if outcome == PASSED and version in tested else "open"}}
    return {"number": None, "fields": fields}


# --- the container -------------------------------------------------------------------------------


def docker(*args: str) -> bool:
    return subprocess.run(["docker", *args], timeout=900).returncode == 0


def test_version(version: str) -> dict:
    def once() -> dict:
        docker("rm", "-f", "-v", CONTAINER)  # only one with this name: ours, from before
        try:
            if not docker("run", "-d", "--name", CONTAINER, "-p", f"127.0.0.1:{PORT}:9000", f"{IMAGE}:{version}"):
                return {"version": version, "outcome": NOT_RUN, "why": "its container could not be started", "checks": [], "notes": []}
            result = real.run(f"http://127.0.0.1:{PORT}", throwaway=True, expected=version, wait=START_WITHIN,
                              say=lambda line: print(line, flush=True))
            if result["outcome"] != PASSED:
                docker("logs", "--tail", "300", CONTAINER)
            return result
        finally:
            docker("rm", "-f", "-v", CONTAINER)

    first = once()
    if first["outcome"] != FAILED:
        return first
    print("Something failed. Once more, on another new Mealie:", flush=True)
    return both(first, once())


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
    if len(argv) == 2 and argv[0] == "test":
        version = env.get("VERSION", "")
        if not is_version(version):
            print("Nothing is tested: VERSION is not a version like v3.33.0")
            return 1
        result = test_version(version)
        print(headline(result))
        Path(argv[1]).write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
        if env.get("GITHUB_STEP_SUMMARY"):
            with open(env["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as f:
                f.write(markdown(result) + "\n")
        return 0 if result["outcome"] == PASSED else 1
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
        issues, code = all_issues(repo), 0
        for path in sorted(Path(argv[1]).rglob("*.json")):
            try:
                result = json.loads(path.read_text(encoding="utf-8"))
                todo, words = report(result, issues, run_url), headline(result)
            except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
                print(f"{path.name} is not a result that can be read ({type(exc).__name__})")
                code = 1
                continue
            print(words, "No issue." if todo is None else "Changing the issue." if todo["number"] else "Making an issue.")
            if todo:
                gh("-X", "PATCH" if todo["number"] else "POST", f"repos/{repo}/issues" + (f"/{todo['number']}" if todo["number"] else ""), send=todo["fields"])
        return code
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
