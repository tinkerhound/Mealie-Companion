"""Plain-text descriptions of what parsing did (or would do), for commands and eval."""

from __future__ import annotations

from .amounts import amount
from .lines import ACCEPTED, REJECTED, SKIPPED, UNCHANGED, Decision
from .parse_feature import ParseOutcome

MARK = {ACCEPTED: "OK  ", REJECTED: "TEXT", UNCHANGED: "SAME", SKIPPED: "SKIP"}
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
    return text + (f"  ({d.no_food})" if d.no_food else "") + ("  (food chosen by the AI)" if d.ai_food else "")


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
        reasons.append("some lines stay as text")
    if any(d.status == ACCEPTED and d.review for d in outcome.decisions):
        reasons.append("an amount was chosen from a range")
    if outcome.failed_foods:
        reasons.append("a new food could not be added")
    return "; ".join(reasons) or "see lines above"


def legend() -> str:
    return "  " + "   ".join(f"{MARK[s].strip()} = {WORDS[s]}" for s in (ACCEPTED, REJECTED, UNCHANGED, SKIPPED))
