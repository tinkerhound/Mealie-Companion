"""Plain-text descriptions of what parsing did (or would do), for commands and eval."""

from __future__ import annotations

import re
import unicodedata

from .amounts import amount
from .lines import ACCEPTED, REJECTED, SKIPPED, UNCHANGED, Decision
from .parse_feature import ParseOutcome

MARK = {ACCEPTED: "OK  ", REJECTED: "TEXT", UNCHANGED: "SAME", SKIPPED: "SKIP"}
LEFT = "some lines stay as text"
WORDS = {ACCEPTED: "parsed", REJECTED: "left as text, for review", UNCHANGED: "nothing to gain",
         SKIPPED: "not sent to the parser"}


def describe_line(line: dict | None, new_food: str | None = None) -> str:
    if not line:
        return ""
    food = (line.get("food") or {}).get("name") or (f"{new_food} (new food)" if new_food else "")
    unit = line.get("unit") or {}
    parts = [amount(line.get("quantity"), unit), unit.get("name") or "", food]
    text = " | ".join(p for p in parts if p)
    note = (line.get("note") or "").strip()
    if note:
        text += f"  (note: {note})" if text else f"(note: {note})"
    return text


def describe(d: Decision) -> str:
    """What becomes of a line, or why nothing does."""
    text = describe_line(d.line, d.create_food) if d.status == ACCEPTED else d.reason
    if d.second and d.status == ACCEPTED:
        text += f"  and a second line: {describe_line(d.second)}" + (f"  (linked in {d.steps} step{'' if d.steps == 1 else 's'} too)" if d.steps else "")
    return text + (f"  ({d.no_food})" if d.no_food else "") + ("  (food chosen by the AI)" if d.ai_food else "") + (
        f"  (substitute in Mealie: {', '.join(d.instead)})" if d.instead and d.status == ACCEPTED else "")


def all_decisions(outcome: ParseOutcome) -> list[Decision]:
    return sorted([*outcome.decisions, *outcome.skipped], key=lambda d: d.index)


def outcome_lines(outcome: ParseOutcome, *, dry_run: bool) -> list[str]:
    would = "would be " if dry_run else ""
    out = []
    for d in all_decisions(outcome):
        text = d.text or ("(section title)" if "title" in d.reason else "(empty)")
        out.append(f"  {MARK.get(d.status, '?   ')} {text[:60]:<60}  {describe(d)}")
    if not out:
        out.append("  (no ingredient lines)")
    if outcome.created_foods:
        out.append(f"  New foods {would}created: {', '.join(outcome.created_foods)}")
    if outcome.failed_foods:
        out.append(f"  Foods Mealie did not take (their names stay in the note): {', '.join(outcome.failed_foods)}")
    if outcome.review:
        out.append(f"  Review tag {would}added ({review_reason(outcome)})")
    return out


def review_reason(outcome: ParseOutcome) -> str:
    """Why the recipe gets the review tag: lines left as text, amounts chosen from ranges, or both."""
    reasons = []
    if any(d.status == REJECTED for d in outcome.decisions):
        reasons.append(LEFT)
    if any(d.status == ACCEPTED and d.review for d in outcome.decisions):
        reasons.append("an amount was chosen from a range")
    if outcome.failed_foods:
        reasons.append("a new food could not be added")
    return "; ".join(reasons) or "see lines above"


# The start or end of Decision.reason -> in words for a message. First match counts.
_PLAIN = ((r"confidence .*|parser gave no confidence", "Mealie was not sure enough"),
          (r"amount is a range.*", "the amount is a range"),
          (r".* two amounts and Mealie.*", "it has two amounts"),
          (r".* in the line would be lost", "part of the line would get lost"),
          (r"matched food .*|food .*", "the food did not fit"),
          (r"unit .*|matched unit .*|the amount in the line is in .*|the line has the unit .*", "the unit did not fit"),
          (r".* was not added to Mealie: the limit is .*", "too many new foods at once"),
          (r".*(amount|quantity).*", "the amount was not clear"))
NAMED, LETTERS = 2, 60  # lines named in a message, and the most of each


def _quoted(text: str) -> str:
    """A line of a recipe, short and safe in any message: no line breaks or odd signs, and no "@everyone" or "<!channel>"."""
    text = " ".join("".join(" " if unicodedata.category(c)[0] in "CZ" else c for c in text).split())
    text = text if len(text) <= LETTERS else text[:LETTERS - 1].rstrip() + "…"
    return "“" + re.sub(r"@(?=\w)|<(?=[!@#])", r"\g<0> ", text) + "”"


def lines_left(outcome: ParseOutcome, *, dry_run: bool) -> str:
    """For messages: which lines stay text, and why. "" when there are none."""
    left = [d for d in outcome.decisions if d.status == REJECTED]
    if not left:
        return ""
    named = [f"{_quoted(d.text)} ({next((words for pattern, words in _PLAIN if re.fullmatch(pattern, d.reason, re.S)), 'it was not clear')})"
             for d in left[:NAMED]]
    more = [f"{len(left) - NAMED} more"] if len(left) > NAMED else []
    *first, last = named + more
    stays = "would stay" if dry_run else "stays" if len(left) == 1 else "stay"
    return (f"{len(left)} of {len(outcome.decisions)} ingredient line{'' if len(outcome.decisions) == 1 else 's'} {stays} as written: "
            + (", ".join(first) + " and " if first else "") + last)


def message_reason(outcome: ParseOutcome, *, dry_run: bool) -> str:
    """``review_reason`` for a message, with the lines and what to do."""
    left = lines_left(outcome, dry_run=dry_run)
    others = [x for x in review_reason(outcome).split("; ") if x != LEFT]
    said = "; ".join([left, *others] if left else others) + "."
    if dry_run:
        return said + " Dry run: nothing was changed."
    count = sum(d.status == REJECTED for d in outcome.decisions)
    return said + (f" You can link {'it' if count == 1 else 'them'} by hand in Mealie." if left else "")


def legend() -> str:
    return "  " + "   ".join(f"{MARK[s].strip()} = {WORDS[s]}" for s in (ACCEPTED, REJECTED, UNCHANGED, SKIPPED))
