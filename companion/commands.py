"""One-off commands, run beside the service with ``docker exec mealie-companion companion ...``.

Exit codes: 0 done, 1 error (Mealie, token, settings), 3 refused (nothing changed).
"""

from __future__ import annotations

import collections
import functools
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable, TextIO

from . import server
from . import __version__, ai_foods, ai_pause, background, mealie_backup, release
from .catalog import Catalog
from .cleanup_feature import SuggestionStore
from .config import Config
from .health import evaluate, status_now
from .httpclient import AUTH, NETWORK, NOT_FOUND, TIMEOUT, HttpError
from .lines import ACCEPTED, REJECTED, SKIPPED, UNCHANGED
from .log import get_logger
from .loop import container_tz, run_self_test
from .mealie import MealieClient
from .measure_feature import MeasureSettings, name_of, no_percents, plan as plan_measures, steps_wait, write as write_measures, wrote
from .parse_feature import ALREADY_DONE, NOTHING_TO_DO, ParseSettings, process_recipe, rules_of
from .report import all_decisions, describe, legend, outcome_lines
from .state import (CUTOFF_REQUEST_FILE, STATUS_FILE, Busy, State, resume_writes, service_running, stop_writes,
                    cutoff_time, write_lock, writes_stopped)
from .store import SnapshotStore, utc_now, write_json
from .tag_cleanup import deleted_names
from .writer import EditedMeanwhile, LeftAlone, NotNoted, UndoRefused, VerifyError, take_back_undo, undo

log = get_logger("cmd")

OK, ERROR, REFUSED = 0, 1, 3
LOCK_WAIT = 120  # seconds a command waits for the service to finish the recipe it is on
APPROVED_GROUP_NAME = "approved"  # tag_names.APPROVED_GROUP


def _nobody_writes(command: Callable[..., int]) -> Callable[..., int]:
    """For a no: an approval that is being written now is finished first, so that "nothing was changed" is true."""
    @functools.wraps(command)
    def alone(config: Config, slug: str, out: TextIO, *args, **how) -> int:
        try:
            with write_lock(config.data_dir, timeout=LOCK_WAIT):
                return command(config, slug, out, *args, **how)
        except Busy as exc:
            print(f"Refused: {exc}. Try again in a minute.", file=out)
            return REFUSED
    return alone


def _part(name: str) -> Callable[[Callable[..., int]], Callable[..., int]]:
    """The command belongs to this part of DRY_RUN_PARTS: in a dry run when that is."""
    def of_part(command: Callable[..., int]) -> Callable[..., int]:
        @functools.wraps(command)
        def run(config: Config, *args, **how) -> int:
            return command(config.part(name), *args, **how)
        return run
    return of_part


def client_for(config: Config) -> MealieClient:
    return MealieClient(config.mealie_url, config.token, leave_alone=config.leave_alone_tags)


def settings_for(config: Config, *, dry_run: bool | None = None, parser: str | None = None) -> ParseSettings:
    return ParseSettings(parser=parser or config.parser, rules=rules_of(config),
                         review_tag=config.review_tag, done_tag=config.done_tag, dry_run=config.dry_run if dry_run is None else dry_run,
                         ai_foods=config.ai_foods and config.ai_on, ai_tag=config.ai_tag)


def _catalog(client: MealieClient) -> Catalog:
    return Catalog(client.list_foods(), client.list_units())


def _header(recipe: dict, out: TextIO) -> None:
    print(f"{recipe['name']}  ({recipe['slug']})", file=out)


# --- dry-run and process --------------------------------------------------------------


def dry_run(config: Config, slug: str, out: TextIO, client: MealieClient | None = None) -> int:
    client = client or client_for(config)
    recipe = client.get_recipe(slug)
    catalog = _catalog(client)
    chosen = ai_foods.choose(config, client, recipe, catalog, utc_now(), force=True)
    outcome = process_recipe(client, SnapshotStore(config.data_dir), recipe, catalog, settings_for(config, dry_run=True), force=True, chosen=chosen)
    _header(recipe, out)
    print("Dry run: nothing is changed in Mealie.", file=out)
    _print_outcome(outcome, out, dry_run=True)
    after = outcome.write.recipe if outcome.write else recipe
    more = plan_measures(after, MeasureSettings.of(config), wrote(SnapshotStore(config.data_dir), after), catalog.units)
    if more.said:
        print(f"The {name_of(more.said)} that would be added:", file=out)
        for text in more.said:
            print(f"  {text}", file=out)
    if why := "" if outcome.created_foods else no_percents(after, MeasureSettings.of(config)):
        print(why, file=out)
    _print_doubts(more.doubts, out)
    return OK


@_part("ingredients")
def process(config: Config, slug: str, out: TextIO, client: MealieClient | None = None, *,
            for_real: bool = False) -> int:
    """``for_real``: write this one recipe, also while DRY_RUN is on."""
    client = client or client_for(config)
    stopped = writes_stopped(config.data_dir)
    dry = config.dry_run and not for_real
    if stopped and not dry:
        print(f"Refused: writing is stopped ({stopped.get('reason')}). Run resume first.", file=out)
        return REFUSED
    # Before the lock, because the AI can take long. What does not fit any more after an edit in between is not used.
    chosen = ai_foods.choose(config, client, client.get_recipe(slug), _catalog(client), utc_now(), force=True) if config.ai_foods else None
    try:
        with write_lock(config.data_dir, timeout=LOCK_WAIT):
            recipe = client.get_recipe(slug)
            outcome = process_recipe(client, SnapshotStore(config.data_dir), recipe, _catalog(client),
                                     settings_for(config, dry_run=dry), force=True, chosen=chosen)
    except Busy as exc:
        print(f"Refused: {exc}. Try again in a minute.", file=out)
        return REFUSED
    except VerifyError as exc:
        stop_writes(config.data_dir, str(exc), utc_now())
        print(f"PROBLEM: {exc}\nWriting is now stopped. Check the recipe; `undo {slug}` restores it.", file=out)
        return ERROR
    from .preview import after_real
    after_real(config.data_dir, recipe, outcome)
    _header(recipe, out)
    if dry:
        print("Dry run is on: nothing is changed in Mealie. To write only this recipe: "
              f"process {recipe['slug']} --for-real", file=out)
    _print_outcome(outcome, out, dry_run=dry)
    if outcome.write and outcome.write.snapshot:
        print(f"Saved. Undo with: undo {recipe['slug']}", file=out)
    return OK


@_part("measurements")
def measure_cmd(config: Config, slug: str, out: TextIO, client: MealieClient | None = None, *, for_real: bool = False) -> int:
    """Add the other measurements to one recipe, also an older one or one that had them before."""
    settings = MeasureSettings.of(config)
    if not settings.on:
        print(f"Refused: {settings.why_nothing}, so there is nothing to add.", file=out)
        return REFUSED
    client = client or client_for(config)
    dry = config.dry_run and not for_real
    stopped = writes_stopped(config.data_dir)
    if stopped and not dry:
        print(f"Refused: writing is stopped ({stopped.get('reason')}). Run resume first.", file=out)
        return REFUSED
    suggestions = SuggestionStore(config.data_dir)
    try:
        with write_lock(config.data_dir, timeout=LOCK_WAIT):
            recipe = client.get_recipe(slug)
            if steps_wait(suggestions, recipe["id"], settings):
                print(f"Refused: new steps for this recipe wait for your OK. First: apply {recipe['slug']} or "
                      f"reject {recipe['slug']}", file=out)
                return REFUSED
            todo, result = write_measures(client, SnapshotStore(config.data_dir), suggestions, recipe, settings, dry_run=dry)
    except (Busy, EditedMeanwhile, LeftAlone) as exc:
        print(f"Refused: {exc}.", file=out)
        return REFUSED
    except VerifyError as exc:
        stop_writes(config.data_dir, str(exc), utc_now())
        print(f"PROBLEM: {exc}\nWriting is now stopped. Check the recipe; `undo {slug}` restores it.", file=out)
        return ERROR
    _header(recipe, out)
    if result is None:
        print("Nothing to add: no measurements, times or links, they are there already, or Mealie can convert the ingredient itself.", file=out)
        _print_doubts(todo.doubts, out)
        return OK
    for text in todo.said:
        print(f"  {text}", file=out)
    print("Dry run is on: nothing is changed in Mealie. To write only this recipe: "
          f"measure {recipe['slug']} --for-real" if dry else f"Saved. Undo with: undo {recipe['slug']}", file=out)
    _print_doubts(todo.doubts, out)
    return OK


def _print_doubts(doubts: list[str], out: TextIO) -> None:
    if doubts:
        print("Please check:", file=out)
    for text in doubts:
        print(f"  {text}", file=out)


def _print_outcome(outcome, out: TextIO, *, dry_run: bool) -> None:
    if outcome.outcome == NOTHING_TO_DO:
        print("Nothing to parse: every line is already parsed, a title, or empty.", file=out)
    elif outcome.outcome == ALREADY_DONE:
        print("Already processed.", file=out)
    print(legend(), file=out)
    for line in outcome_lines(outcome, dry_run=dry_run):
        print(line, file=out)


# --- undo -----------------------------------------------------------------------------


def undo_cmd(config: Config, slug: str, force: bool, out: TextIO, client: MealieClient | None = None, *,
             back: bool = False) -> int:
    """``back``: take back the last undo instead."""
    client = client or client_for(config)
    try:
        with write_lock(config.data_dir, timeout=LOCK_WAIT):
            result = take_back_undo(client, SnapshotStore(config.data_dir), slug) if back else undo(client, SnapshotStore(config.data_dir), slug, force=force,
                          deleted=deleted_names(config.data_dir))
    except Busy as exc:
        print(f"Refused: {exc}. Try again in a minute.", file=out)
        return REFUSED
    except UndoRefused as exc:
        print(f"Refused: {exc}", file=out)
        return REFUSED
    except VerifyError as exc:
        stop_writes(config.data_dir, str(exc), utc_now())
        print(f"PROBLEM: {exc}\nWriting is now stopped. Check the recipe in Mealie.", file=out)
        return ERROR
    except NotNoted as exc:
        print(f"PROBLEM: {exc}. Make room there, then run the same command again: it looks at the recipe first.", file=out)
        return ERROR
    if result.removed:
        print(f"Removed the copy {result.recipe['name']!r}. The original recipe was not changed.", file=out)
        return OK
    if back:
        print(f"Put back: {result.recipe['name']} is as it was before the undo.", file=out)
        return OK
    if "image" in result.body:
        print(f"Undone: the photo that Companion added to {result.recipe['name']} is removed.", file=out)
        return OK
    print(f"Undone: {result.recipe['name']} ({', '.join(sorted(result.body))} restored). "
          "Run undo again to go back one more change.", file=out)
    if result.foods_left:
        print(f"New foods stay in Mealie: {', '.join(result.foods_left)}. Delete them there if you don't want them.",
              file=out)
    if result.forgotten:
        print(result.forgotten, file=out)
    return OK


# --- resume and set-cutoff ------------------------------------------------------------


def resume(config: Config, out: TextIO) -> int:
    if resume_writes(config.data_dir):
        print("Writing allowed again. The service picks this up at its next cycle.", file=out)
    else:
        print("Writing was not stopped; nothing to do.", file=out)
    return OK


def set_cutoff(config: Config, at: str | None, all_recipes: bool, out: TextIO,
               client: MealieClient | None = None) -> int:
    if all_recipes:
        value = None
    elif at is not None:
        try:
            value = cutoff_time(at, utc_now())
        except ValueError as exc:
            print(f"Nothing was changed: {exc}.", file=out)
            return ERROR
    else:
        value = (client or client_for(config)).newest_created_at()
        try:
            cutoff_time(value, utc_now() + timedelta(days=1)) if value else None
        except ValueError as exc:
            print(f"Nothing was changed. The time of the newest recipe can't be used ({exc}). Give one with --at.", file=out)
            return ERROR
    shown = value or "the start (all recipes)"
    if value is None and not config.dry_run:
        print("This can change many recipes. To make a backup of Mealie first: mealie-backup now", file=out)
    state = State.load(config.data_dir)
    if state.usable and service_running(config.data_dir):
        # The service owns state.json while it runs: hand it the request.
        write_json(Path(config.data_dir) / CUTOFF_REQUEST_FILE, {"cutoff": value})
        print(f"Requested: only recipes created after {shown}. The service applies it at its next cycle.", file=out)
        return OK
    state.set_cutoff(value, reason="set-cutoff command")
    state.save()
    print(f"Cutoff set: only recipes created after {shown} are processed"
          + (" (BACKFILL is on, so it is ignored)" if config.backfill else "") + ".", file=out)
    return OK


# --- which Mealie ----------------------------------------------------------------------


def server_cmd(config: Config, answer: str | None, out: TextIO, client: MealieClient | None = None) -> int:
    """``server``: which Mealie Companion works for. ``same`` or ``new`` answers the question."""
    client = client or client_for(config)
    try:
        user = client.current_user()
    except HttpError as exc:
        print(f"Mealie at {config.mealie_url} can't be asked which it is ({exc}). Nothing was changed.", file=out)
        return ERROR
    present = server.identity(user)
    if not present:
        print("Companion could not read which Mealie this is. Nothing was changed.", file=out)
        return ERROR
    same = server.check(config.data_dir, user, utc_now())
    try:
        known = server.read(config.data_dir)
    except server.Damaged:
        known = None
        print(f"{server.SERVER_FILE} is damaged, so it is not known which Mealie Companion worked for.", file=out)
    if known:
        print(f"Known:  the Mealie with id {known['id']}, since {known.get('since', 'unknown')}", file=out)
    print(f"Now:    the Mealie at {config.mealie_url} has id {present}: "
          f"{'the same one' if same else 'not the known one'}", file=out)
    if server.unfinished(config.data_dir):  # nothing to choose any more
        answer = server.NEW
        print("A fresh start was cut off half way. Finishing it.", file=out)
    elif same:
        print("Nothing to answer.", file=out)
        return OK
    if answer is None:
        print("Nothing is changed in Mealie until you say which it is:\n"
              "  companion server same   the same Mealie (set up again, or another group): everything is kept\n"
              "  companion server new    another Mealie: what belongs to the old one is put aside, not deleted",
              file=out)
        return OK
    if answer == server.SAME:
        server.accept(config.data_dir, present, utc_now())
        print("Saved: it is the same Mealie. The history, the waiting list and the list of backups stay.", file=out)
        return OK
    try:
        with server.still(config.data_dir):
            folder = server.start_fresh(config.data_dir, present, utc_now())
    except Busy:
        print(server.BUSY, file=out)
        return REFUSED
    except OSError as exc:
        print(f"Companion can't write to its data folder: {exc}", file=out)
        return ERROR
    if folder is None:
        print("This was answered in the meantime. Nothing was moved.", file=out)
        return OK
    print(f"Saved: Companion starts fresh with this Mealie. What belonged to the old one is in {folder}", file=out)
    return OK


# --- status ---------------------------------------------------------------------------


def ai_status(config: Config, ai=None) -> str:
    """One line about the AI. Never an error: an asleep AI only makes recipes wait."""
    from .ai import AiClient, AiUnavailable
    if not config.ai_on:
        return "off (AI_BASE_URL and AI_MODEL not set); AI-only features are off"
    ai = ai or AiClient.from_config(config)
    try:
        return ai.check()
    except AiUnavailable as exc:
        return f"not reachable right now ({exc}); AI work waits, nothing else is affected"


def tags_status(config: Config) -> str:
    """One line about AI tags and tags.yml. Reads the file, never creates or changes it."""
    from .tagsettings import TAGS_FILE, TagSettingsError, load
    state = "on" if config.ai_tags else "off (AI_TAGS)"
    path = Path(config.data_dir) / TAGS_FILE
    if not path.exists():
        return f"{state}; tags.yml not made yet (tags sort makes it)"
    try:
        settings = load(config.data_dir, create=False)
    except TagSettingsError as exc:
        return f"{state}; tags.yml PROBLEM: " + "; ".join(exc.problems)
    except ImportError:
        return f"{state}; tags.yml cannot be read (PyYAML missing)"
    sorting = {"not-sorted": "existing tags not sorted yet (run: tags sort)",
               "proposed": "sorting proposed, waiting for your review in tags.yml",
               "reviewed": "sorting reviewed"}[settings.sorting]
    return f"{state}; tags.yml OK, {len(settings.vocabulary())} tags on the list, {sorting}"


def status(config: Config, out: TextIO, client: MealieClient | None = None, ai=None) -> int:
    client = client or client_for(config)
    code = OK
    print(f"Mealie Companion {release.in_short()}", file=out)

    print("\nLive checks", file=out)
    try:
        about = client.about()
        print(f"  Mealie:     {about['version']} at {config.mealie_url}", file=out)
        user = client.current_user()
        role = "admin" if user.get("admin") else "not admin"
        print(f"  Token:      accepted (user {user.get('username')!r}, {role})", file=out)
        problem = run_self_test(client, config.parser)
        print(f"  Self-test:  {'passed' if problem is None else 'FAILED: ' + problem} ({config.parser} parser)", file=out)
        if problem:
            code = ERROR
    except HttpError as exc:
        print(f"  FAILED: {exc}", file=out)
        code = ERROR
    print(f"  AI:         {ai_status(config, ai)}", file=out)
    print(f"  AI tags:    {tags_status(config)}", file=out)

    print("\nService", file=out)
    service = status_now(Path(config.data_dir) / STATUS_FILE)
    healthy, reasons = evaluate(service, utc_now())
    print(f"  Running:    {'yes' if service_running(config.data_dir) else 'no'}", file=out)
    print(f"  Health:     {'healthy' if healthy else 'UNHEALTHY'}", file=out)
    for reason in reasons:
        print(f"    - {reason}", file=out)
    if service:
        print(f"  Last good cycle: {service.get('lastGoodCycle') or 'none yet'}", file=out)
        if stopped := background.stopped(config.data_dir):
            print(f"  Background: stopped on the web page{f' by {stopped.by}' if stopped.by else ''} (Continue is on Home)", file=out)
        parts = f"only for {service['dryRunParts']}" if service.get("dryRunParts") else "no"
        print(f"  Dry run:    {'yes (nothing is changed in Mealie)' if service.get('dryRun') else parts}", file=out)
        ai = service.get("ai") or {}
        if (ai.get("stage") or "").startswith("paused"):
            print(f"  AI stage:   {ai['stage']}", file=out)
        if ai.get("stage") == "on":
            paused = ai_pause.current(config.data_dir, utc_now())
            failed = ai_pause.failed(config.data_dir)
            line = f"paused by a program{f': {paused.why}' if paused.why else ''}" if paused else \
                f"can't be started, says a program{f': {failed.why}' if failed.why else ''}" if failed else \
                "answering" if ai.get("answering") else f"NOT answering since {ai.get('downSince')}"
            print(f"  AI stage:   {line}; waiting {ai.get('waiting', 0)}, catch-up {ai.get('catchUp', 0)} "
                  f"(AI_UNAVAILABLE={ai.get('whenDown')})", file=out)
            if ai.get("asked"):
                print(f"  AI answers: asked {ai['asked']}", file=out)
        if service.get("suggestionsWaiting"):
            print(f"  Suggestions waiting for you: {service['suggestionsWaiting']} (see them with: waiting)", file=out)
        from .waiting import TagQueue
        queue = TagQueue(config.data_dir)
        names, deletes = len(queue.new_names()), len(queue.deletes())
        if names or deletes:
            print(f"  Tags waiting for you: {names} new, {deletes} unused (see them with: waiting)", file=out)
        for p in service.get("problems") or []:
            print(f"  Problem ({p.get('level')}): {p.get('message')}", file=out)
    stopped = writes_stopped(config.data_dir)
    if stopped:
        print(f"  WRITING STOPPED since {stopped.get('at')}: {stopped.get('reason')}", file=out)

    state = State.load(config.data_dir)
    if state.usable:
        cutoff = "all recipes (BACKFILL)" if config.backfill else (
            f"created after {state.cutoff or 'the start'}" if state.has_cutoff else "not chosen yet")
        print(f"  Recipes:    {cutoff}", file=out)
        print(f"  Handled:    {len(state.data['seen'])}   Skip list: {len(state.skip_list)}", file=out)
        for entry in list(state.skip_list.values())[:10]:
            print(f"    - {entry.get('name')}: {entry.get('reason')}", file=out)
    else:
        print(f"  State:      PROBLEM: {state.problem}", file=out)
    return code


# --- waiting and history (read only Companion's own files, so they work while Mealie is down) ---


def waiting_cmd(config: Config, out: TextIO) -> int:
    """Everything that waits for the owner's OK, each with the commands to say yes or no."""
    from .history import show_time
    from .waiting import DELETE_TAG, FOOD_WORD, commands_for, list_waiting
    items = list_waiting(config.data_dir)
    if not items:
        print("Nothing is waiting for you.", file=out)
        return OK
    print(f"{len(items)} waiting for your OK, oldest first:", file=out)
    tz = container_tz()
    for item in items:
        look, yes, no = commands_for(item)
        print(f"\n{item.title}", file=out)
        if item.detail:
            print(f"  {item.detail}", file=out)
        print(f"  since {show_time(item.since, tz)}", file=out)
        for label, command in (("look:", look), ("yes:", yes), ("no:", no)):
            if command:
                print(f"  {label:<6}{command}", file=out)
        if item.kind == FOOD_WORD:
            print("  answer it on the page Waiting", file=out)
    if sum(i.kind == DELETE_TAG for i in items) > 1:
        print("\nDelete all the unused tags at once: tags approve --deletes", file=out)
    if config.dry_run:
        print("\nDry run is on: saying yes only shows what would happen.", file=out)
    return OK


def history_cmd(config: Config, slug: str | None, limit: int, out: TextIO) -> int:
    """What Companion did, newest first: all of it, or one recipe's changes."""
    from .history import show_time, timeline
    rows, total = timeline(Path(config.data_dir), slug=slug, limit=limit)
    if not rows:
        print(f"No changes by Companion found for {slug!r} (use the last part of the recipe's address in Mealie)."
              if slug else "Companion has not changed anything yet.", file=out)
        return OK
    tz = container_tz()
    print(f"Newest first, times in {tz}:", file=out)
    for at, text in rows:
        print(f"  {show_time(at, tz)}  {text}", file=out)
    if total > len(rows):
        print(f"{total - len(rows)} older not shown; see more with: history{f' {slug}' if slug else ''} "
              f"--limit {min(total, limit * 5)}", file=out)
    return OK


# --- eval -----------------------------------------------------------------------------


# Told about each recipe of an eval when it is done: (what was asked for, the name, the result in a few words, the
# report about it). What it raises ends the eval. With it no report file is written.
Each = Callable[[str, str, str, str], None]


def _save_report(config: Config, kind: str, report: str, report_path: Path | None) -> Path:
    if report_path is None:
        report_path = Path(config.data_dir) / "eval" / f"{kind}-{utc_now().strftime('%Y%m%dT%H%M%SZ')}.md"
    report_path.parent.mkdir(parents=True, exist_ok=True, mode=0o750)
    report_path.write_text(report, encoding="utf-8")
    report_path.chmod(0o640)
    return report_path


def read_slugs(path: Path) -> list[str]:
    slugs = []
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.split("#", 1)[0].strip()
        if line:
            slugs.append(line.rstrip("/").rsplit("/", 1)[-1])  # a pasted recipe URL works too
    return slugs


def eval_parse(config: Config, file: Path | None, out: TextIO, *, report_path: Path | None = None,
               parser: str | None = None, client: MealieClient | None = None, slugs: list[str] | None = None,
               each: Each | None = None) -> int:
    """Parse each listed recipe as a dry run and write a Markdown report. Changes nothing."""
    client = client or client_for(config)
    slugs = read_slugs(Path(file)) if slugs is None else slugs
    if not slugs:
        print(f"No recipe slugs in {file}", file=out)
        return ERROR
    settings = settings_for(config, dry_run=True, parser=parser)
    catalog = _catalog(client)
    store = SnapshotStore(config.data_dir)
    counts: collections.Counter = collections.Counter()
    reasons: collections.Counter = collections.Counter()
    sections: list[str] = []
    for slug in slugs:
        try:
            recipe = client.get_recipe(slug)
            outcome = process_recipe(client, store, recipe, catalog, settings, force=True)
        except HttpError as exc:
            sections.append(f"## {slug}\n\nCould not read: {exc}\n")
            counts["recipes failed"] += 1
            if each:
                each(slug, "", "could not be read", sections[-1])
            continue
        except LeftAlone as exc:  # only this one; the others are still looked at
            sections.append(f"## {slug}\n\nNot looked at: {exc}\n")
            counts["left alone"] += 1
            if each:
                each(slug, recipe["name"], "left alone", sections[-1])
            continue
        counts["recipes"] += 1
        counts["recipes needing review"] += int(outcome.review)
        rows = ["| | Line | Result |", "|---|---|---|"]
        for d in all_decisions(outcome):
            counts[d.status] += 1
            if d.status in (REJECTED, UNCHANGED, SKIPPED):
                reasons[f"{d.status}: {d.reason}"] += 1
            result = describe(d)
            rows.append(f"| {d.status} | {_md(d.text)} | {_md(result)} |")
        sections.append(f"## {recipe['name']} (`{recipe['slug']}`)\n\n" + "\n".join(rows) + "\n")
        if each:
            each(slug, recipe["name"], "would get the review tag" if outcome.review else "nothing to check", sections[-1])

    lines_total = sum(counts[s] for s in (ACCEPTED, REJECTED, UNCHANGED, SKIPPED))
    summary = [
        f"# Parse eval: {settings.parser} parser, {datetime.now().strftime('%Y-%m-%d %H:%M')}",
        "",
        f"Companion {__version__}, MIN_CONFIDENCE {config.min_confidence}, CREATE_FOODS "
        f"{config.create_foods}. Nothing was changed in Mealie.",
        "",
        f"- Recipes: {counts['recipes']} read, {counts['recipes failed']} could not be read, "
        f"{counts['recipes needing review']} would get the review tag"
        + (f", {counts['left alone']} left alone (LEAVE_ALONE_TAG, ARCHIVE_TAG)" if counts["left alone"] else ""),
        f"- Lines: {lines_total} — parsed {counts[ACCEPTED]}, left as text {counts[REJECTED]}, "
        f"nothing to gain {counts[UNCHANGED]}, not sent {counts[SKIPPED]}",
        "",
        "## Why lines were not parsed",
        "",
        *[f"- {n} × {reason}" for reason, n in reasons.most_common()],
        "",
    ]
    report = "\n".join(summary) + "\n" + "\n".join(sections)
    for line in summary[4:7]:
        print(line, file=out)
    if each is None:
        print(f"Full report: {_save_report(config, 'parse', report, report_path)}", file=out)
    return OK if counts["recipes"] else ERROR


def _md(text: str) -> str:
    return (text or "").replace("|", "\\|").replace("\n", " ")


# --- clean-up: suggest, show, apply, reject, eval -----------------------------------------


def _ai_or_refuse(config: Config, out: TextIO, ai=None):
    from .ai import AiClient
    if ai is not None:
        return ai
    if not config.ai_on:
        print("Refused: the AI is off. Set AI_BASE_URL and AI_MODEL to use clean-up.", file=out)
        return None
    return AiClient.from_config(config)


def suggest_cmd(config: Config, slug: str, out: TextIO, client: MealieClient | None = None, ai=None) -> int:
    """Ask the AI for clearer steps, check them, save the suggestion. Changes nothing in Mealie."""
    from .ai import AiBadReply, AiUnavailable
    from .cleanup_feature import CleanupRefused, NoChange, SuggestionRejected, SuggestionStore, describe, suggest
    ai = _ai_or_refuse(config, out, ai)
    if ai is None:
        return REFUSED
    client = client or client_for(config)
    recipe = client.get_recipe(slug)
    print(f"Asking the AI about {recipe['name']!r} (this can take a minute)...", file=out)
    try:
        s = suggest(ai, SuggestionStore(config.data_dir), recipe, level=config.cleanup_level, links=config.cleanup_links, keep_clear=config.cleanup_keep_clear)
    except NoChange as exc:
        print(f"{exc}. Nothing to suggest.", file=out)
        return OK
    except CleanupRefused as exc:
        print(f"Refused: {exc}", file=out)
        return REFUSED
    except AiUnavailable as exc:
        print(f"Not now: {exc}", file=out)
        return ERROR
    except AiBadReply as exc:
        print(f"Thrown away: {exc}. Try again; a long recipe may not fit the model.", file=out)
        return REFUSED
    except SuggestionRejected as exc:
        for line in describe(exc.data) if exc.data else [f"  - {p}" for p in exc.problems]:
            print(line, file=out)
        print(f"\nThrown away: {exc}. Nothing was saved or changed.", file=out)
        return REFUSED
    for line in describe(s.data):
        print(line, file=out)
    print(f"\nNothing is changed yet. Apply with: apply {recipe['slug']}   or drop it: reject {recipe['slug']}",
          file=out)
    return OK


def show_cmd(config: Config, slug: str | None, out: TextIO, client: MealieClient | None = None) -> int:
    from .cleanup_feature import SuggestionStore, describe
    store = SuggestionStore(config.data_dir)
    if not slug:
        waiting = store.waiting()
        if not waiting:
            print("No suggestions waiting.", file=out)
        for s in waiting:
            print(f"  {s.get('slug')}: {s.get('name')} ({len(s.get('oldSteps') or [])} -> "
                  f"{len(s.get('newSteps') or [])} steps, {s.get('createdAt', '')[:16]})", file=out)
        return OK
    recipe = (client or client_for(config)).get_recipe(slug)
    saved = store.get(recipe["id"])
    if not saved:
        print(f"No suggestion waiting for {recipe['name']!r}. Make one with: suggest {recipe['slug']}", file=out)
        return REFUSED
    for line in describe(saved):
        print(line, file=out)
    if saved["basedOnUpdatedAt"] != recipe["updatedAt"]:
        print("\nNOTE: the recipe changed after this suggestion was made; apply will refuse.", file=out)
    return OK


@_part("steps")
def apply_cmd(config: Config, slug: str, out: TextIO, client: MealieClient | None = None) -> int:
    from .cleanup_feature import CleanupRefused, SuggestionStore, apply_suggestion
    client = client or client_for(config)
    stopped = writes_stopped(config.data_dir)
    if stopped and not config.dry_run:
        print(f"Refused: writing is stopped ({stopped.get('reason')}). Run resume first.", file=out)
        return REFUSED
    try:
        with write_lock(config.data_dir, timeout=LOCK_WAIT):
            recipe = client.get_recipe(slug)
            result = apply_suggestion(client, SnapshotStore(config.data_dir), SuggestionStore(config.data_dir),
                                      recipe, dry_run=config.dry_run, ai_tag=config.ai_tag)
    except Busy as exc:
        print(f"Refused: {exc}. Try again in a minute.", file=out)
        return REFUSED
    except CleanupRefused as exc:
        print(f"Refused: {exc}", file=out)
        return REFUSED
    except LeftAlone:
        raise  # main() says what to do about the tag
    except EditedMeanwhile as exc:
        print(f"Refused: {exc}. Try again.", file=out)
        return REFUSED
    except VerifyError as exc:
        stop_writes(config.data_dir, str(exc), utc_now())
        print(f"PROBLEM: {exc}\nWriting is now stopped. Check the recipe; `undo {slug}` restores it.", file=out)
        return ERROR
    if config.dry_run:
        print(f"Dry run is on: nothing is changed in Mealie. {recipe['name']!r} would get "
              f"{len(result.body['recipeInstructions'])} new steps. The suggestion is kept.", file=out)
        return OK
    tagged = f" and the tag {config.ai_tag!r}" if config.ai_tag else ""
    print(f"Applied: {recipe['name']} has the new steps{tagged}. Undo with: undo {recipe['slug']}", file=out)
    return OK


@_nobody_writes
def reject_cmd(config: Config, slug: str, out: TextIO, client: MealieClient | None = None) -> int:
    from .cleanup_feature import CleanupRefused, SuggestionStore, reject_suggestion
    recipe = (client or client_for(config)).get_recipe(slug)
    try:
        reject_suggestion(SuggestionStore(config.data_dir), recipe)
    except CleanupRefused as exc:
        print(f"Refused: {exc}", file=out)
        return REFUSED
    print(f"Rejected: the suggestion for {recipe['name']!r} is removed. Nothing was changed in Mealie.", file=out)
    return OK


def eval_cleanup(config: Config, file: Path | None, out: TextIO, *, report_path: Path | None = None,
                 client: MealieClient | None = None, ai=None, slugs: list[str] | None = None,
                 each: Each | None = None) -> int:
    """Ask for a suggestion for each listed recipe and write a report. Saves no suggestions
    and changes nothing in Mealie."""
    import time
    from .ai import AiBadReply, AiUnavailable
    from .cleanup_feature import CleanupRefused, NoChange, SuggestionRejected, describe, make_suggestion
    ai = _ai_or_refuse(config, out, ai)
    if ai is None:
        return REFUSED
    client = client or client_for(config)
    slugs = read_slugs(Path(file)) if slugs is None else slugs
    if not slugs:
        print(f"No recipe slugs in {file}", file=out)
        return ERROR
    counts: collections.Counter = collections.Counter()
    sections: list[str] = []
    for slug in slugs:
        start = time.monotonic()
        try:
            recipe = client.get_recipe(slug)
        except HttpError as exc:
            sections.append(f"## {slug}\n\nCould not read: {exc}\n")
            counts["could not be read"] += 1
            if each:
                each(slug, "", "could not be read", sections[-1])
            continue
        print(f"  {recipe['name']}...", file=out)
        try:
            s = make_suggestion(ai, recipe, level=config.cleanup_level, links=config.cleanup_links, keep_clear=config.cleanup_keep_clear)
            result, body = "passed the checks", describe(s.data)
            counts["passed"] += 1
        except SuggestionRejected as exc:
            result = "failed the checks"
            body = describe(exc.data) if exc.data else ["Problems:"] + [f"  - {p}" for p in exc.problems]
            counts["failed the checks"] += 1
        except NoChange as exc:
            result, body = "no changes needed", [str(exc)]
            counts["no changes needed"] += 1
        except AiBadReply as exc:
            result, body = "unusable AI reply", [str(exc)]
            counts["unusable reply"] += 1
        except AiUnavailable as exc:
            print(f"Stopped: {exc}", file=out)
            counts["AI unreachable"] += 1
            if each:
                raise
            break
        except CleanupRefused as exc:
            result, body = "skipped", [str(exc)]
            counts["skipped"] += 1
        seconds = time.monotonic() - start
        sections.append(f"## {recipe['name']} (`{recipe['slug']}`): {result}, {seconds:.0f} s\n\n```\n"
                        + "\n".join(body) + "\n```\n")
        if each:
            each(slug, recipe["name"], result, sections[-1])
    summary = [f"# Clean-up eval: {getattr(ai, 'model', '?')}, {datetime.now().strftime('%Y-%m-%d %H:%M')}", "",
               f"Companion {__version__}. Nothing was changed in Mealie and no suggestion was saved.", "",
               "- " + ", ".join(f"{k}: {v}" for k, v in counts.items()), "",
               "Read every suggestion that passed: does it invent or drop anything the checks missed?", ""]
    report = "\n".join(summary) + "\n" + "\n".join(sections)
    print(summary[4], file=out)
    if each is None:
        print(f"Full report: {_save_report(config, 'cleanup', report, report_path)}", file=out)
    return OK if counts["passed"] + counts["failed the checks"] + counts["unusable reply"] \
        + counts["no changes needed"] else ERROR


# --- AI tags --------------------------------------------------------------------------------


def tags_sort_cmd(config: Config, again: bool, out: TextIO, client: MealieClient | None = None, ai=None) -> int:
    """Sort the tags and categories already in Mealie, as a proposal in tags.yml.
    Tags: keep / merge / remove. Categories: merge into a course / become a tag / keep / remove.
    Changes nothing in Mealie."""
    from .ai import AiBadReply, AiUnavailable
    from .tag_sorting import (AlreadyReviewed, describe, describe_categories, save_proposal, sort_categories,
                              sort_tags)
    from .tagsettings import TAGS_FILE, TagSettingsError, load
    ai = _ai_or_refuse(config, out, ai) if ai or config.ai_on else None  # none set up: only by the rules
    path = Path(config.data_dir) / TAGS_FILE
    try:
        settings = load(config.data_dir)
    except TagSettingsError as exc:
        print(f"Refused: {exc}", file=out)
        return REFUSED
    if settings.sorting == "reviewed" and not again:
        print(f"Refused: you already reviewed the sorting in {path}. To sort again, run: tags sort --again "
              "(it replaces keep / merge / remove for the tags it sorts, and asks for a new review).", file=out)
        return REFUSED
    client = client or client_for(config)
    tags = client.list_tags()
    categories = client.list_categories()
    recipes = list(client.iter_recipes())
    print(f"Asking the AI to sort {len(categories)} categories and {len(tags)} tags "
          "(this can take a minute)..." if ai else
          f"No AI is set up. Sorting {len(categories)} categories and {len(tags)} tags only by their spelling. An AI can judge the rest.", file=out)
    try:
        cat_result = sort_categories(ai, categories, recipes, settings)
        result = sort_tags(ai, tags, recipes, settings, own_tags=config.own_tags)
    except AiUnavailable as exc:
        print(f"Not now: {exc}", file=out)
        return ERROR
    except AiBadReply as exc:
        print(f"Thrown away: {exc}. Nothing was saved. Try again.", file=out)
        return REFUSED
    print("\nCategories", file=out)
    for line in describe_categories(cat_result):
        print(f"  {line}", file=out)
    print("\nTags", file=out)
    for line in describe(result):
        print(f"  {line}", file=out)
    try:
        if not save_proposal(config.data_dir, settings, cat_result, result, by="command"):
            print("\nNothing to write. Nothing in Mealie was changed.", file=out)
            return OK
    except AlreadyReviewed:
        print(f"\nNot saved: {path} was set to reviewed in the meantime. To sort again, run: tags sort --again", file=out)
        return REFUSED
    except TagSettingsError as exc:
        print(f"\nNot saved: the result would not pass the checks: {exc}", file=out)
        return REFUSED
    print(f"\nWritten to {path} as a proposal (sorting: proposed). Nothing in Mealie was changed.\n"
          "Read keep / merge / remove and the category_ lines there, fix anything, then change it to  "
          "sorting: reviewed", file=out)
    if cat_result.unsorted or result.unsorted:
        print("What is not sorted stays as it is. To change one, put it under merge or remove there, or choose on the page Tidy old tags.", file=out)
    return OK


def _tag_settings_or_refuse(config: Config, out: TextIO):
    from .tagsettings import TagSettingsError, load
    try:
        return load(config.data_dir)
    except TagSettingsError as exc:
        print(f"Refused: {exc}", file=out)
        return None


def tags_suggest_cmd(config: Config, slug: str, out: TextIO, client: MealieClient | None = None, ai=None) -> int:
    """Ask the AI for categories and tags for one recipe and save them as a suggestion.
    Changes nothing in Mealie (new names go on the waiting list)."""
    from .ai import AiBadReply, AiUnavailable
    from . import easy_notes
    from .tagging import NothingToAdd, TagSuggestionStore, describe, make_picks, queue_new_names, save_suggestion
    from .waiting import TagQueue
    if ai is None and not config.ai_on:
        print("Refused: the AI is off. Set AI_BASE_URL and AI_MODEL to use AI tags.", file=out)
        return REFUSED
    ai = _ai_or_refuse(config, out, ai)
    settings = _tag_settings_or_refuse(config, out)
    if settings is None:
        return REFUSED
    client = client or client_for(config)
    recipe = client.get_recipe(slug)
    queue = TagQueue(config.data_dir)
    print(f"Asking the AI about {recipe['name']!r} (this can take a minute)...", file=out)
    try:
        picks, model = make_picks(ai, recipe, settings, own_tags=config.own_tags,
                                  auto_left=queue.auto_left(settings.new_names_per_day))
    except AiUnavailable as exc:
        print(f"Not now: {exc}", file=out)
        return ERROR
    except AiBadReply as exc:
        print(f"Thrown away: {exc}. Try again.", file=out)
        return REFUSED
    easy_notes.remember(config.data_dir, recipe, picks.times)
    queue_new_names(queue, recipe, picks)
    for line in describe(recipe["name"], picks, model=model):
        print(line, file=out)
    try:
        save_suggestion(TagSuggestionStore(config.data_dir), recipe, picks, model)
    except NothingToAdd:
        print("\nNothing to add from the list. Nothing was saved or changed.", file=out)
        return OK
    print(f"\nNothing is changed yet. Apply with: tags apply {recipe['slug']}   or drop it: "
          f"tags reject {recipe['slug']}", file=out)
    return OK


EVAL_TAGS_MAX = 30  # without a list file: the newest recipes, so a big library doesn't take all night


def eval_tags(config: Config, file: Path | None, out: TextIO, *, report_path: Path | None = None,
              client: MealieClient | None = None, ai=None, slugs: list[str] | None = None,
              each: Each | None = None) -> int:
    """Ask the AI for tags for each listed recipe (no file: the newest ones) and write a report.
    Saves no suggestion, puts no name on the waiting list and changes nothing in Mealie.

    Each recipe is treated as a new one would be: tidied first (only in memory), then tagged."""
    import time
    from .ai import AiBadReply, AiUnavailable
    from .tag_cleanup import plan_recipe, tidied_copy
    from .tagging import describe, make_picks
    from .tagsettings import name_key
    if ai is None and not config.ai_on:
        print("Refused: the AI is off. Set AI_BASE_URL and AI_MODEL to use AI tags.", file=out)
        return REFUSED
    ai = _ai_or_refuse(config, out, ai)
    settings = _tag_settings_or_refuse(config, out)
    if settings is None:
        return REFUSED
    client = client or client_for(config)
    if slugs is not None or file is not None:
        wanted = read_slugs(Path(file)) if slugs is None else slugs
        if not wanted:
            print(f"No recipe slugs in {file}", file=out)
            return ERROR
    else:
        found = list(client.iter_recipes())
        wanted = [r["id"] for r in found[-EVAL_TAGS_MAX:]]
        if not wanted:
            print("No recipes in Mealie", file=out)
            return ERROR
        if len(found) > len(wanted):
            print(f"Only the newest {len(wanted)} of {len(found)} recipes; give a list file to choose others.", file=out)
    own = config.own_tags
    own_keys = {name_key(n) for n in own if n}
    tidy = config.tag_cleanup != "off" and settings.cleanup_allowed
    counts: collections.Counter = collections.Counter()
    used: collections.Counter = collections.Counter()  # "Easy" -> how many recipes would have it
    asked_for: collections.Counter = collections.Counter()  # new names
    sections: list[str] = []
    for key in wanted:
        try:
            recipe = client.get_recipe(key)
        except HttpError as exc:
            if exc.kind in (NETWORK, TIMEOUT, AUTH):
                raise
            print(f"{key}\n  Could not read: {exc}", file=out)
            sections.append(f"## {key}\n\nCould not read: {exc}\n")
            counts["could not be read"] += 1
            if each:
                each(key, "", "could not be read", sections[-1])
            continue
        body: list[str] = []
        if tidy:
            plan = plan_recipe(recipe, settings, own_tags=own)
            if not plan.empty:
                body += ["  Tidied first:      " + "; ".join(plan.lines)]
                recipe = tidied_copy(recipe, plan)
        has_cats, has_tags = ([x.get("name") or "" for x in recipe.get(k) or []] for k in ("recipeCategory", "tags"))
        has_tags = [n for n in has_tags if name_key(n) not in own_keys]
        body.append("  Already has:       " + (", ".join(has_cats + has_tags) or "nothing"))
        start = time.monotonic()
        try:
            picks, _ = make_picks(ai, recipe, settings, own_tags=own, auto_left=settings.new_names_per_day)
        except AiUnavailable as exc:
            print(f"Stopped: {exc}", file=out)
            counts["AI unreachable"] += 1
            if each:
                raise
            break
        except AiBadReply as exc:
            body.append(f"  Unusable AI reply: {exc}")
            counts["unusable reply"] += 1
            result = "unusable AI reply"
        else:
            body += describe(recipe["name"], picks)[1:]
            cats = has_cats + picks.categories + [a["name"] for a in picks.auto if a["kind"] == "category"]
            tags = has_tags + picks.tags + picks.ask + [a["name"] for a in picks.auto if a["kind"] == "tag"]
            used.update(set(cats + tags))
            asked_for.update(f"{n['name']} ({n['kind']})" for n in picks.new_names)
            result = "would be tagged" if not picks.empty else "nothing to add"
            counts[result] += 1
            if not cats:
                body.append("  CHECK: no category")
                counts["without a category"] += 1
        title = f"{recipe['name']} ({recipe['slug']}), {time.monotonic() - start:.0f} s"
        print("\n".join([title, *body]), file=out)
        sections.append(f"## {title}\n\n```\n" + "\n".join(body) + "\n```\n")
        if each:
            each(key, recipe["name"], result, sections[-1])

    def listed(c: collections.Counter) -> str:
        return ", ".join(f"{n} {v}x" for n, v in sorted(c.items(), key=lambda x: (-x[1], x[0].casefold()))) or "none"

    summary = [", ".join(f"{k}: {v}" for k, v in counts.items()), f"Names in use after this: {listed(used)}",
               f"New names the AI asked for: {listed(asked_for)}"]
    report = "\n".join([f"# Tag eval: {getattr(ai, 'model', '?')}, {utc_now().strftime('%Y-%m-%d %H:%M')} UTC", "",
                        f"Companion {__version__}. Nothing was changed in Mealie and nothing was saved.", "",
                        *(f"- {line}" for line in summary), "",
                        "For each recipe: is the course right, is any tag wrong, is an obvious one missing?", "",
                        *sections])
    print("\n" + "\n".join(summary), file=out)
    if each is None:
        print(f"Nothing was changed or saved in Mealie. Full report: {_save_report(config, 'tags', report, report_path)}", file=out)
    return OK if counts["would be tagged"] + counts["nothing to add"] + counts["unusable reply"] else ERROR


def easy_suggest_cmd(config: Config, slug: str, out: TextIO, client: MealieClient | None = None, ai=None) -> int:
    """Ask the AI for an Easy to follow version and save it. Changes nothing in Mealie."""
    from . import easy
    from .ai import AiBadReply, AiUnavailable
    from .cleanup_feature import CleanupRefused, SuggestionRejected
    if ai is None and not config.ai_on:
        print("Refused: the AI is off. Set AI_BASE_URL and AI_MODEL to use Easy to follow.", file=out)
        return REFUSED
    ai = _ai_or_refuse(config, out, ai)
    client = client or client_for(config)
    recipe = client.get_recipe(slug)
    print(f"Asking the AI about {recipe['name']!r} (this can take a minute)...", file=out)
    try:
        saved = easy.suggest(ai, easy.EasyStore(config.data_dir), recipe, style=config.easy_style, notes=config.easy_notes)
    except AiUnavailable as exc:
        print(f"Not now: {exc}", file=out)
        return ERROR
    except (AiBadReply, SuggestionRejected) as exc:
        print(f"Thrown away: {exc}. Try again.", file=out)
        return REFUSED
    except CleanupRefused as exc:
        print(f"Nothing to suggest: {exc}. Nothing was changed.", file=out)
        return OK
    for line in easy.describe(saved):
        print(line, file=out)
    print(f"\nNothing is changed yet. Make the copy with: easy apply {recipe['slug']}   or drop it: "
          f"easy reject {recipe['slug']}", file=out)
    return OK


def easy_list_cmd(config: Config, out: TextIO) -> int:
    from .easy import EasyStore
    store = EasyStore(config.data_dir)
    waiting, pairs = store.waiting(), store.pairs()
    for s in waiting:
        print(f"  waiting: {s.get('slug')}: {s.get('name')} ({len(s.get('items') or [])} steps)", file=out)
    for p in pairs.values():
        print(f"  copy: {p.get('copySlug')}: {(p.get('names') or ['', ''])[1]}", file=out)
    if not waiting and not pairs:
        print("No Easy to follow versions yet.", file=out)
    return OK


def _sync_pair(config: Config, slug: str, number: int | None = None) -> str:
    """The original's id for a slug: of the original or of the copy, without asking Mealie. ``number``: the key of
    that one of its changes."""
    from .easy import EasyStore
    from .easy_sync import SyncStore
    for item in SyncStore(config.data_dir).waiting():
        if slug in (item.get("slug"), item.get("copySlug")):
            return item["recipeId"] + (f".{number}" if number else "")
    return next((rid for rid, p in EasyStore(config.data_dir).pairs().items() if p.get("copySlug") == slug), "")


def easy_sync_cmd(config: Config, slug: str | None, out: TextIO, client: MealieClient | None = None) -> int:
    """Which recipes and their easy copies differ. Changes nothing."""
    from . import easy, easy_sync
    store, queue = easy.EasyStore(config.data_dir), easy_sync.SyncStore(config.data_dir)
    pairs = store.pairs()
    client = client or client_for(config)
    if slug:
        rid = _sync_pair(config, slug) or client.get_recipe(slug)["id"]
        if rid not in pairs:
            print(f"{slug!r} has no Easy to follow copy.", file=out)
            return REFUSED
        pairs = {rid: pairs[rid]}
    found = 0
    for rid, pair in pairs.items():
        name = (pair.get("names") or [rid])[0]
        items = queue.of(rid)
        for item in items:
            found += 1
            for line in easy_sync.describe(item):
                print(line, file=out)
            which = item["slug"] if len(items) == 1 else f"{item['slug']} {item['no']}"
            print(f"Yes: easy sync apply {which}   No: easy sync leave {which}\n", file=out)
        if items:
            continue
        if pair.get("gone") or not pair.get("sync"):
            continue
        try:
            original, copied = client.get_recipe(rid), client.get_recipe(pair["copyId"])
        except HttpError as exc:
            if exc.kind != NOT_FOUND:
                raise
            print(f"  {name}: one of the two is not in Mealie any more.", file=out)
            continue
        base = easy_sync._upgraded(pair["sync"])
        both = easy_sync.carried(base, easy_sync.snap(original), easy_sync.snap(copied))
        changes = [f"{side}: {x}" for side in ("original", "copy")
                   for x in easy_sync.differences(base[side], both[side])]
        if changes:
            found += 1
            print(f"{original['slug']}: {original.get('name')} was changed: {'; '.join(changes)}. Companion looks at it "
                  "at its next check.", file=out)
        elif pair.get("differs"):
            found += 1
            print(f"{original['slug']}: {original.get('name')} and its copy were left different.", file=out)
    if not found:
        print("No differences to hand on.", file=out)
    return OK


@_part("easy")
def easy_sync_apply_cmd(config: Config, slug: str, out: TextIO, client: MealieClient | None = None, *,
                        to: str | None = None, number: int | None = None) -> int:
    from . import easy, easy_sync
    from .cleanup_feature import CleanupRefused
    client = client or client_for(config)
    stopped = writes_stopped(config.data_dir)
    if stopped and not config.dry_run:
        print(f"Refused: writing is stopped ({stopped.get('reason')}). Run resume first.", file=out)
        return REFUSED
    try:
        with write_lock(config.data_dir, timeout=LOCK_WAIT):
            done = easy_sync.approve(client, SnapshotStore(config.data_dir), easy.EasyStore(config.data_dir),
                                     easy_sync.SyncStore(config.data_dir), _sync_pair(config, slug, number),
                                     way=f"to-{to}" if to else "", dry_run=config.dry_run)
    except Busy as exc:
        print(f"Refused: {exc}. Try again in a minute.", file=out)
        return REFUSED
    except ValueError:  # no such pair
        print(f"Refused: nothing is waiting about {slug!r}.", file=out)
        return REFUSED
    except (CleanupRefused, EditedMeanwhile) as exc:
        print(f"Refused: {exc}", file=out)
        return REFUSED
    except VerifyError as exc:
        stop_writes(config.data_dir, str(exc), utc_now())
        print(f"PROBLEM: {exc}\nWriting is now stopped. Check the recipe in Mealie.", file=out)
        return ERROR
    if not done["way"]:
        print("Done: Companion goes on from how the two are now.", file=out)
    elif config.dry_run:
        print(f"Dry run is on: nothing is changed in Mealie. {done['targetName']!r} would get the change.", file=out)
    else:
        print(f"{done['targetName']!r} has the change. Undo with: undo {done['targetSlug']}", file=out)
    return OK


@_nobody_writes
def easy_sync_leave_cmd(config: Config, slug: str, out: TextIO, *, number: int | None = None) -> int:
    from . import easy, easy_sync
    from .cleanup_feature import CleanupRefused
    try:
        item = easy_sync.leave(easy.EasyStore(config.data_dir), easy_sync.SyncStore(config.data_dir),
                               _sync_pair(config, slug, number))
    except CleanupRefused as exc:
        print(f"Refused: {exc}.", file=out)
        return REFUSED
    except (Busy, ValueError):
        print(f"Refused: nothing is waiting about {slug!r}, or Companion is busy.", file=out)
        return REFUSED
    print(easy_sync.left_text(item), file=out)
    return OK


def easy_show_cmd(config: Config, slug: str, out: TextIO, client: MealieClient | None = None) -> int:
    from .easy import EasyStore, describe
    recipe = (client or client_for(config)).get_recipe(slug)
    saved = EasyStore(config.data_dir).get(recipe["id"])
    if not saved:
        print(f"No Easy to follow version waiting for {recipe['name']!r}. Make one with: easy suggest "
              f"{recipe['slug']}", file=out)
        return REFUSED
    for line in describe(saved):
        print(line, file=out)
    return OK


@_part("easy")
def easy_apply_cmd(config: Config, slug: str, out: TextIO, client: MealieClient | None = None, *,
                   replace: bool = False) -> int:
    from . import easy
    from .cleanup_feature import CleanupRefused
    client = client or client_for(config)
    stopped = writes_stopped(config.data_dir)
    if stopped and not config.dry_run:
        print(f"Refused: writing is stopped ({stopped.get('reason')}). Run resume first.", file=out)
        return REFUSED
    try:
        with write_lock(config.data_dir, timeout=LOCK_WAIT):
            recipe = client.get_recipe(slug)
            done = easy.apply(client, SnapshotStore(config.data_dir), easy.EasyStore(config.data_dir), recipe,
                              dry_run=config.dry_run, replace=replace, suffix=config.easy_name, tag=config.easy_tag,
                              cookbook=config.easy_cookbook, ai_tag=config.ai_tag)
    except Busy as exc:
        print(f"Refused: {exc}. Try again in a minute.", file=out)
        return REFUSED
    except (CleanupRefused, EditedMeanwhile) as exc:
        print(f"Refused: {exc}", file=out)
        return REFUSED
    except VerifyError as exc:
        stop_writes(config.data_dir, str(exc), utc_now())
        print(f"PROBLEM: {exc}\nWriting is now stopped. Check the copy in Mealie.", file=out)
        return ERROR
    if done.dry_run:
        what = f"the steps of {done.name!r} would be replaced" if done.replaced else f"{done.name!r} would be made"
        print(f"Dry run is on: nothing is changed in Mealie. {what}, with {done.steps} steps. The suggestion is kept.",
              file=out)
        return OK
    print(f"{'Replaced the steps of' if done.replaced else 'Made'} {done.name!r}. The original is unchanged. "
          f"Undo with: undo {done.slug}", file=out)
    for line in done.notes:
        print(line, file=out)
    return OK


@_nobody_writes
def easy_reject_cmd(config: Config, slug: str, out: TextIO, client: MealieClient | None = None) -> int:
    from . import easy
    from .cleanup_feature import CleanupRefused
    recipe = (client or client_for(config)).get_recipe(slug)
    try:
        easy.reject(easy.EasyStore(config.data_dir), recipe)
    except CleanupRefused as exc:
        print(f"Refused: {exc}", file=out)
        return REFUSED
    print(f"Rejected: the version of {recipe['name']!r} is removed. Nothing was changed in Mealie.", file=out)
    return OK


def names_suggest_cmd(config: Config, slug: str, out: TextIO, client: MealieClient | None = None, ai=None) -> int:
    """Ask the AI for step names for one recipe and save them as a suggestion. Changes nothing in Mealie."""
    from . import step_names
    from .ai import AiBadReply, AiUnavailable
    from .cleanup_feature import CleanupRefused
    if ai is None and not config.ai_on:
        print("Refused: the AI is off. Set AI_BASE_URL and AI_MODEL to use step names.", file=out)
        return REFUSED
    ai = _ai_or_refuse(config, out, ai)
    client = client or client_for(config)
    recipe = client.get_recipe(slug)
    on = config.step_names != "off"
    print(f"Asking the AI about {recipe['name']!r} (this can take a minute)...", file=out)
    try:
        saved = step_names.suggest(ai, step_names.NameSuggestionStore(config.data_dir), recipe,
                                   mode=config.step_names if on else "missing", sections=on and config.step_sections)
    except AiUnavailable as exc:
        print(f"Not now: {exc}", file=out)
        return ERROR
    except AiBadReply as exc:
        print(f"Thrown away: {exc}. Try again.", file=out)
        return REFUSED
    except CleanupRefused as exc:
        print(f"Nothing to suggest: {exc}. Nothing was changed.", file=out)
        return OK
    for line in step_names.describe(saved):
        print(line, file=out)
    print(f"\nNothing is changed yet. Apply with: names apply {recipe['slug']}   or drop it: "
          f"names reject {recipe['slug']}", file=out)
    return OK


def names_show_cmd(config: Config, slug: str | None, out: TextIO, client: MealieClient | None = None) -> int:
    from .step_names import NameSuggestionStore, describe
    store = NameSuggestionStore(config.data_dir)
    if not slug:
        waiting = store.waiting()
        if not waiting:
            print("No step names waiting.", file=out)
        for s in waiting:
            print(f"  {s.get('slug')}: {s.get('name')} ({len(s.get('names') or {})} names)", file=out)
        return OK
    recipe = (client or client_for(config)).get_recipe(slug)
    saved = store.get(recipe["id"])
    if not saved:
        print(f"No step names waiting for {recipe['name']!r}. Make them with: names suggest {recipe['slug']}", file=out)
        return REFUSED
    for line in describe(saved):
        print(line, file=out)
    return OK


@_part("steps")
def names_apply_cmd(config: Config, slug: str, out: TextIO, client: MealieClient | None = None) -> int:
    from . import step_names
    from .cleanup_feature import CleanupRefused
    client = client or client_for(config)
    stopped = writes_stopped(config.data_dir)
    if stopped and not config.dry_run:
        print(f"Refused: writing is stopped ({stopped.get('reason')}). Run resume first.", file=out)
        return REFUSED
    try:
        with write_lock(config.data_dir, timeout=LOCK_WAIT):
            recipe = client.get_recipe(slug)
            step_names.apply(client, SnapshotStore(config.data_dir), step_names.NameSuggestionStore(config.data_dir),
                             recipe, dry_run=config.dry_run, ai_tag=config.ai_tag)
    except Busy as exc:
        print(f"Refused: {exc}. Try again in a minute.", file=out)
        return REFUSED
    except CleanupRefused as exc:
        print(f"Refused: {exc}", file=out)
        return REFUSED
    except LeftAlone:
        raise  # main() says what to do about the tag
    except EditedMeanwhile as exc:
        print(f"Refused: {exc}. Try again.", file=out)
        return REFUSED
    except VerifyError as exc:
        stop_writes(config.data_dir, str(exc), utc_now())
        print(f"PROBLEM: {exc}\nWriting is now stopped. Check the recipe; `undo {slug}` restores it.", file=out)
        return ERROR
    if config.dry_run:
        print(f"Dry run is on: nothing is changed in Mealie. {recipe['name']!r} would get the step names. "
              "The suggestion is kept.", file=out)
        return OK
    print(f"Applied: {recipe['name']} has the new step names. Undo with: undo {recipe['slug']}", file=out)
    return OK


@_nobody_writes
def names_reject_cmd(config: Config, slug: str, out: TextIO, client: MealieClient | None = None) -> int:
    from . import step_names
    from .cleanup_feature import CleanupRefused
    recipe = (client or client_for(config)).get_recipe(slug)
    try:
        step_names.reject(step_names.NameSuggestionStore(config.data_dir), recipe)
    except CleanupRefused as exc:
        print(f"Refused: {exc}", file=out)
        return REFUSED
    print(f"Rejected: the step names for {recipe['name']!r} are removed; the service will not ask again until the "
          "steps change. Nothing was changed in Mealie.", file=out)
    return OK


def titles_check_cmd(config: Config, slug: str | None, out: TextIO, client: MealieClient | None = None) -> int:
    """Show which names the rules would change. Changes and saves nothing."""
    from .titles import TAKEN, new_title
    from .easy import EasyStore
    from .writer import left_alone_by, name_taken
    if not config.titles_on:
        print("Nothing to check: TITLE_REMOVE_WORDS is empty and TITLE_TIDY is off.", file=out)
        return REFUSED
    client = client or client_for(config)
    found, copies = 0, EasyStore(config.data_dir)
    for r in [client.get_recipe(slug)] if slug else client.iter_recipes():
        name = r.get("name") or ""
        new = new_title(name, config)
        if not slug and new != name:  # the list of recipes has no extras, so ask for the whole one
            r = client.get_recipe(r["slug"])
        if new == name or copies.is_copy(r):
            if slug:
                print(f"{name!r} stays as it is.", file=out)
            continue
        found += 1
        tag = left_alone_by(r, config.leave_alone_tags)
        note = f"  (left alone: it has your {'archive' if tag == config.archive_tag else 'leave alone'} tag)" if tag else ""
        if not note and name_taken(client, r, new):
            note = f"  ({TAKEN.lower()})"
        print(f"  {r['slug']}: {name} -> {new}{note}", file=out)
    if not slug:
        print(f"{found} name{'s' if found != 1 else ''} would change. Change one with: titles apply <slug>", file=out)
    return OK


@_part("titles")
def titles_apply_cmd(config: Config, slug: str, out: TextIO, client: MealieClient | None = None) -> int:
    """Also for older recipes, which the service does not look at."""
    from . import titles
    from .cleanup_feature import CleanupRefused
    from .easy import EasyStore
    client = client or client_for(config)
    stopped = writes_stopped(config.data_dir)
    if stopped and not config.dry_run:
        print(f"Refused: writing is stopped ({stopped.get('reason')}). Run resume first.", file=out)
        return REFUSED
    store = titles.TitleStore(config.data_dir)
    try:
        with write_lock(config.data_dir, timeout=LOCK_WAIT):
            recipe = client.get_recipe(slug)
            name = recipe.get("name") or ""
            if EasyStore(config.data_dir).is_copy(recipe):
                print(f"Refused: {name!r} is an Easy to follow copy; Companion leaves its name alone.", file=out)
                return REFUSED
            saved = store.get(recipe["id"])
            if not saved or saved.get("name") != name:
                new = titles.new_title(name, config)
                if new == name:
                    print(f"Nothing to change: with TITLE_REMOVE_WORDS and TITLE_TIDY as they are, {name!r} stays.", file=out)
                    return REFUSED
                saved = titles.suggestion(recipe, new, utc_now())
            result = titles.apply(client, SnapshotStore(config.data_dir), store, recipe, saved, dry_run=config.dry_run)
    except Busy as exc:
        print(f"Refused: {exc}. Try again in a minute.", file=out)
        return REFUSED
    except CleanupRefused as exc:
        print(f"Refused: {exc}", file=out)
        return REFUSED
    except VerifyError as exc:
        stop_writes(config.data_dir, str(exc), utc_now())
        print(f"PROBLEM: {exc}\nWriting is now stopped. Check the recipe; `undo {slug}` restores it.", file=out)
        return ERROR
    if config.dry_run:
        print(f"Dry run is on: nothing is changed in Mealie. {name!r} would be called {saved['newName']!r}.", file=out)
        return OK
    print(f"Applied: {name} is now called {saved['newName']}. Undo with: undo {result.recipe['slug']}", file=out)
    return OK


@_nobody_writes
def titles_reject_cmd(config: Config, slug: str, out: TextIO, client: MealieClient | None = None) -> int:
    from . import titles
    from .cleanup_feature import CleanupRefused
    recipe = (client or client_for(config)).get_recipe(slug)
    try:
        titles.reject(titles.TitleStore(config.data_dir), recipe)
    except CleanupRefused as exc:
        print(f"Refused: {exc}", file=out)
        return REFUSED
    print(f"Rejected: the new title for {recipe['name']!r} is removed; the service will not ask again until the name "
          "changes. Nothing was changed in Mealie.", file=out)
    return OK


def tags_show_cmd(config: Config, slug: str | None, out: TextIO, client: MealieClient | None = None) -> int:
    from .tagging import Picks, TagSuggestionStore, describe
    store = TagSuggestionStore(config.data_dir)
    if not slug:
        waiting = store.waiting()
        if not waiting:
            print("No tag suggestions waiting.", file=out)
        for s in waiting:
            names = (s.get("categories") or []) + (s.get("tags") or [])
            print(f"  {s.get('slug')}: {s.get('name')} ({', '.join(names) or 'new names only'})", file=out)
        return OK
    recipe = (client or client_for(config)).get_recipe(slug)
    saved = store.get(recipe["id"])
    if not saved:
        print(f"No tag suggestion waiting for {recipe['name']!r}. Make one with: tags suggest {recipe['slug']}",
              file=out)
        return REFUSED
    for line in describe(recipe["name"], Picks.from_data(saved), model=saved.get("model", ""),
                         based_on=saved.get("basedOnUpdatedAt", "")):
        print(line, file=out)
    return OK


@_part("tags")
def tags_apply_cmd(config: Config, slug: str, out: TextIO, client: MealieClient | None = None) -> int:
    from .tagging import TagsRefused, TagSuggestionStore, apply_suggestion, remember_auto_names
    client = client or client_for(config)
    stopped = writes_stopped(config.data_dir)
    if stopped and not config.dry_run:
        print(f"Refused: writing is stopped ({stopped.get('reason')}). Run resume first.", file=out)
        return REFUSED
    settings = _tag_settings_or_refuse(config, out)
    if settings is None:
        return REFUSED
    try:
        with write_lock(config.data_dir, timeout=LOCK_WAIT):
            recipe = client.get_recipe(slug)
            result, picks = apply_suggestion(client, SnapshotStore(config.data_dir),
                                             TagSuggestionStore(config.data_dir), recipe,
                                             dry_run=config.dry_run, ai_tag=config.ai_tag, settings=settings)
            if not config.dry_run:
                remember_auto_names(config.data_dir, settings, picks, recipe, by="command")
    except Busy as exc:
        print(f"Refused: {exc}. Try again in a minute.", file=out)
        return REFUSED
    except TagsRefused as exc:
        print(f"Refused: {exc}", file=out)
        return REFUSED
    except LeftAlone:
        raise  # main() says what to do about the tag
    except EditedMeanwhile as exc:
        print(f"Refused: {exc}. Try again.", file=out)
        return REFUSED
    except VerifyError as exc:
        stop_writes(config.data_dir, str(exc), utc_now())
        print(f"PROBLEM: {exc}\nWriting is now stopped. Check the recipe; `undo {slug}` restores it.", file=out)
        return ERROR
    names = ", ".join(picks.categories + picks.tags + [a["name"] for a in picks.auto])
    if config.dry_run:
        print(f"Dry run is on: nothing is changed in Mealie. {recipe['name']!r} would get: {names}. "
              "The suggestion is kept.", file=out)
        return OK
    tagged = f" and the tag {config.ai_tag!r}" if config.ai_tag else ""
    print(f"Applied: {recipe['name']} got {names}{tagged}. Undo with: undo {recipe['slug']}", file=out)
    return OK


def tags_reject_cmd(config: Config, slug: str, out: TextIO, client: MealieClient | None = None) -> int:
    from .tagging import TagsRefused, TagSuggestionStore, reject_suggestion
    recipe = (client or client_for(config)).get_recipe(slug)
    try:
        reject_suggestion(TagSuggestionStore(config.data_dir), recipe)
    except TagsRefused as exc:
        print(f"Refused: {exc}", file=out)
        return REFUSED
    print(f"Rejected: the tag suggestion for {recipe['name']!r} is removed; the service will not ask again "
          "for this recipe (tags suggest still works). Nothing was changed in Mealie.", file=out)
    return OK


@_part("tags")
def tags_approve_cmd(config: Config, name: str | None, out: TextIO, client: MealieClient | None = None) -> int:
    """Approve a new name the AI asked for, or the delete of an unused tag (no name: list both)."""
    from .tag_cleanup import describe_deletes, find_deletes
    from .tag_names import NameRefused, approve_name, describe_waiting, waiting_names
    from .tagsettings import TagSettingsError, name_key
    from .waiting import TagQueue
    if not name:
        queue = TagQueue(config.data_dir)
        for line in describe_waiting(waiting_names(config.data_dir)) + describe_deletes(queue.deletes()):
            print(line, file=out)
        return OK
    deletes = find_deletes(config.data_dir, name)
    if deletes and name_key(name) not in TagQueue(config.data_dir).new_names():
        return tags_delete_cmd(config, [d["id"] for d in deletes], out, client)
    stopped = writes_stopped(config.data_dir)
    if stopped and not config.dry_run:
        print(f"Refused: writing is stopped ({stopped.get('reason')}). Run resume first.", file=out)
        return REFUSED
    settings = _tag_settings_or_refuse(config, out)
    if settings is None:
        return REFUSED
    mode = settings.write
    if mode == "follow-cleanup":
        mode = "direct" if config.cleanup else "suggest"
    client = client or client_for(config)
    try:
        with write_lock(config.data_dir, timeout=LOCK_WAIT):
            r = approve_name(client, config.data_dir, name, write_mode=mode, ai_tag=config.ai_tag,
                             dry_run=config.dry_run)
    except Busy as exc:
        print(f"Refused: {exc}. Try again in a minute.", file=out)
        return REFUSED
    except (NameRefused, TagSettingsError) as exc:
        print(f"Refused: {exc}", file=out)
        return REFUSED
    except VerifyError as exc:
        stop_writes(config.data_dir, str(exc), utc_now())
        print(f"PROBLEM: {exc}\nWriting is now stopped. Check the recipe; undo restores it.", file=out)
        return ERROR
    if config.dry_run:
        print(f"Dry run is on: nothing is changed (not tags.yml, not Mealie). Approving the {r.kind} {r.name!r} "
              "would:", file=out)
    else:
        print(f"Approved the {r.kind} {r.name!r}.", file=out)
    if r.added_to_list:
        where = "categories" if r.kind == "category" else f"the '{APPROVED_GROUP_NAME}' tag group"
        print(f"  {'Add it' if config.dry_run else 'Added it'} to {where} in tags.yml", file=out)
    for label, items in (("Write to" if config.dry_run else "Written to (undo works)", r.written), ("Added to the waiting tag suggestion of", r.suggested),
                         ("Skipped", r.skipped), ("FAILED (still waiting; approve again to retry)", r.failed)):
        if items:
            print(f"  {label}: " + "; ".join(items), file=out)
    return ERROR if r.failed else OK


@_nobody_writes
def tags_reject_any_cmd(config: Config, target: str, out: TextIO, client: MealieClient | None = None) -> int:
    """``tags reject``: a waiting new name if one matches, else an unused tag waiting to be
    deleted (it stays in Mealie), else the tag suggestion of a recipe."""
    from .tag_cleanup import find_deletes, reject_deletes
    from .tag_names import NameRefused, reject_name
    from .tagsettings import TagSettingsError, name_key
    from .waiting import TagQueue
    if name_key(target) in TagQueue(config.data_dir).new_names():
        try:
            item = reject_name(config.data_dir, target)
        except (NameRefused, TagSettingsError) as exc:
            print(f"Refused: {exc}", file=out)
            return REFUSED
        print(f"Rejected the new {item.get('kind', 'tag')} {item['name']!r}: it is on your never list in tags.yml "
              "now, so the AI will not use or ask for it again. Nothing was changed in Mealie.", file=out)
        return OK
    deletes = find_deletes(config.data_dir, target)
    if deletes:
        reject_deletes(config.data_dir, deletes)
        print(f"Kept: {deletes[0]['name']!r} stays in Mealie and will not be offered for deletion again.", file=out)
        return OK
    return tags_reject_cmd(config, target, out, client)


# --- tag clean-up ---------------------------------------------------------------------------


def _tidy_refused(config: Config, settings, out: TextIO) -> bool:
    if config.tag_cleanup == "off":
        print("Refused: TAG_CLEANUP=off, so nothing is tidied.", file=out)
        return True
    if not settings.cleanup_allowed:
        print("Refused: the sorting in tags.yml is not reviewed yet. Run tags sort, check the result there, then "
              "change it to  sorting: reviewed", file=out)
        return True
    return False


@_part("tags")
def tags_tidy_cmd(config: Config, slug: str | None, apply: bool, out: TextIO,
                  client: MealieClient | None = None) -> int:
    """Show what tag clean-up would change (one recipe, or all), or do it with ``apply``."""
    from .as_is import AsIsStore
    from .tag_cleanup import find_unused, look_for_unused, plan_recipe, was_undone, write_plan
    from .waiting import TagQueue
    from .writer import EditedMeanwhile
    settings = _tag_settings_or_refuse(config, out)
    if settings is None or _tidy_refused(config, settings, out):
        return REFUSED
    if not slug and settings.existing_recipes == "never":
        print("Refused: existing_recipes is never in tags.yml. One recipe still works: tags tidy <slug>", file=out)
        return REFUSED
    write = apply and not config.dry_run
    stopped = writes_stopped(config.data_dir)
    if stopped and write:
        print(f"Refused: writing is stopped ({stopped.get('reason')}). Run resume first.", file=out)
        return REFUSED
    client = client or client_for(config)
    own = config.own_tags
    summaries = [client.get_recipe(slug)] if slug else list(client.iter_recipes())
    counts = collections.Counter()
    after: dict[str, dict] = {}  # recipe id -> its tags and categories once tidied
    as_is = {} if slug else AsIsStore(config.data_dir).all()
    for s in summaries:
        if s["id"] in as_is or plan_recipe(s, settings, own_tags=own).empty:
            continue
        label = f"{s.get('name')} ({s['slug']})"
        try:
            if write:
                # Read again under the lock: the service may have just written it.
                with write_lock(config.data_dir, timeout=LOCK_WAIT):
                    recipe = client.get_recipe(s["id"])
                    plan = plan_recipe(recipe, settings, own_tags=own)
                    skip = was_undone(recipe) and not slug
                    if not skip and not plan.empty:
                        write_plan(client, config.data_dir, recipe, plan, settings)
            else:
                recipe = client.get_recipe(s["id"])
                plan = plan_recipe(recipe, settings, own_tags=own)
                skip = was_undone(recipe) and not slug
        except VerifyError as exc:
            stop_writes(config.data_dir, str(exc), utc_now())
            print(f"PROBLEM: {exc}\nWriting is now stopped. Check the recipe; `undo {s['slug']}` restores it.", file=out)
            return ERROR
        except Busy as exc:
            print(f"Stopped: {exc}. Run the same command again in a minute for the rest.", file=out)
            return REFUSED
        except (EditedMeanwhile, HttpError) as exc:
            if isinstance(exc, HttpError) and exc.kind in (NETWORK, TIMEOUT, AUTH):
                raise
            print(f"{label}\n  FAILED: {exc}", file=out)
            counts["failed"] += 1
            continue
        if plan.empty:
            continue
        print(label, file=out)
        if skip:
            print(f"  left alone: you undid this before (tidy it with: tags tidy {s['slug']} --apply)", file=out)
            counts["undone"] += 1
            continue
        for line in plan.lines:
            print(f"  {line}", file=out)
        counts["tidied"] += 1
        after[s["id"]] = {"id": s["id"], "tags": plan.keep_tags, "recipeCategory": plan.keep_categories}
    n = f"{counts['tidied']} recipe{'s' if counts['tidied'] != 1 else ''}"
    failed = f" {counts['failed']} failed; run it again to retry." if counts["failed"] else ""
    if not counts["tidied"]:
        print("Nothing to tidy." + failed, file=out)
    elif write:
        print(f"\nTidied {n}. Undo one with: undo <slug>.{failed}", file=out)
    elif apply:
        print(f"\nDry run is on: nothing is changed in Mealie. {n} would be tidied.", file=out)
    else:
        print(f"\nNothing is changed yet: {n} would be tidied. Do it with: tags tidy"
              + (f" {slug}" if slug else "") + " --apply", file=out)
    if config.tag_cleanup in ("approve", "auto"):
        if write:
            with write_lock(config.data_dir, timeout=LOCK_WAIT):
                unused = look_for_unused(client, settings, own_tags=own)
                queue = TagQueue(config.data_dir)
                queue.set_deletes(unused)
                unused = [u for u in unused if u.id in queue.deletes()]
        else:
            now_on = list(client.iter_recipes()) if slug else summaries
            uses = collections.Counter(x.get("id") for r in now_on for key in ("tags", "recipeCategory")
                                       for x in r.get(key) or [])
            # Mealie's own count is from before: take off the uses we can see, so that what is
            # left over means a recipe Companion cannot see.
            tags, categories = ([{**x, "recipeCount": max(0, (x.get("recipeCount") or 0) - uses[x["id"]])}
                                 for x in items] for items in (client.list_tags(), client.list_categories()))
            recipes = [after.get(r["id"], r) for r in now_on]
            kept = TagQueue(config.data_dir).kept_tags()
            unused = [u for u in find_unused(tags, categories, recipes, settings, own_tags=own)
                      if u.id not in kept]
        if unused:
            names = ", ".join(f"{u.name} ({u.kind})" for u in unused)
            if config.tag_cleanup == "auto":
                print(f"On no recipe {'now' if write else 'after that'}: {names}. The service deletes them from Mealie "
                      "(TAG_CLEANUP=auto).", file=out)
            elif write:
                print(f"On no recipe now: {names}. Delete them from Mealie with: tags approve --deletes", file=out)
            else:
                print(f"On no recipe after that, so you could delete them from Mealie: {names}", file=out)
    return ERROR if counts["failed"] else OK


@_part("tags")
def tags_delete_cmd(config: Config, ids: list[str] | None, out: TextIO, client: MealieClient | None = None) -> int:
    """Delete unused tags the owner approved (None: all that wait). Each is checked again first."""
    from .tag_cleanup import approve_deletes
    from .waiting import TagQueue
    settings = _tag_settings_or_refuse(config, out)
    if settings is None or _tidy_refused(config, settings, out):
        return REFUSED
    if config.tag_cleanup == "recipes":
        print("Refused: with TAG_CLEANUP=recipes nothing is deleted from Mealie.", file=out)
        return REFUSED
    ids = list(TagQueue(config.data_dir).deletes()) if ids is None else ids
    if not ids:
        print("No unused tags waiting.", file=out)
        return OK
    client = client or client_for(config)
    try:
        with write_lock(config.data_dir, timeout=LOCK_WAIT):
            r = approve_deletes(client, config.data_dir, settings, ids, own_tags=config.own_tags,
                                dry_run=config.dry_run)
    except Busy as exc:
        print(f"Refused: {exc}. Try again in a minute.", file=out)
        return REFUSED
    if config.dry_run:
        print("Dry run is on: nothing is deleted.", file=out)
    for label, items in (("Would delete" if config.dry_run else "Deleted from Mealie", r.deleted),
                         ("Skipped", r.skipped), ("FAILED (still waiting)", r.failed)):
        if items:
            print(f"{label}: " + "; ".join(items), file=out)
    return ERROR if r.failed else OK


# --- backup -----------------------------------------------------------------------------------------


def _mealie_group(config: Config) -> str:
    try:
        client = MealieClient(config.mealie_url, config.token, timeout=5, retries=0)  # not worth waiting for
        return str(client.current_user().get("groupId") or "")
    except HttpError:
        return ""  # only used to notice a backup from another Mealie


def mealie_backup_cmd(config: Config, action: str, out: TextIO, client: MealieClient | None = None,
                      *, label: str = "") -> int:
    client = client or client_for(config)
    if action == "now":
        print("Asking Mealie for a backup. This can take a few minutes.", file=out, flush=True)
        outcome = mealie_backup.backup_now(config.data_dir, client, keep=config.mealie_backup_keep, tz=container_tz(),
                                           label=label, check=config.mealie_backup_check)
        print(outcome.message, file=out)
        return REFUSED if outcome.result == mealie_backup.FAILED else OK
    try:
        ours = {} if server.confirm(config.data_dir, client) else {
            m["name"]: m["label"] for m in mealie_backup.load(config.data_dir)["made"]}
    except mealie_backup.Damaged:
        print(mealie_backup.DAMAGED, file=out)
        ours = {}
    listed = client.list_backups()
    for item in listed:
        print(f"{item['name']}  {item['size']}  {'made by Companion: ' + ours[item['name']] if item['name'] in ours else ''}".rstrip(), file=out)
    if not listed:
        print("Mealie has no backups.", file=out)
    return OK


def backup_cmd(config: Config, out: TextIO) -> int:
    from . import backup
    try:
        data = backup.make(config.data_dir, config, mealie_group=_mealie_group(config))
        path = backup.save_here(config.data_dir, data, "companion-backup", utc_now())
    except Exception as exc:
        if isinstance(exc, Busy):
            raise
        print(f"No backup was made: {exc}", file=out)
        return ERROR
    print(f"Saved: {path}\nNot in it: the Mealie token, NOTIFY_URL, the AI key and people's own message addresses. "
          "It does have the names of people.", file=out)
    if why := backup.left_out(data):
        print(f"Also not in it: the original names of foods. {why}", file=out)
    return OK


def restore_cmd(config: Config, file: Path, only: list[str] | None, apply: bool, out: TextIO) -> int:
    from . import backup
    try:
        with open(file, "rb") as f:
            data = backup.read(f.read(backup.MAX_BYTES + 1))
        group = _mealie_group(config)
        plan = backup.plan(config.data_dir, config, data, mealie_group=group)
    except (backup.BadBackup, OSError) as exc:
        print(f"Refused: {exc}", file=out)
        return REFUSED
    print(f"Backup made {plan.made_at[:16]} with Companion {plan.version}", file=out)
    if plan.other_mealie:
        print("  ! It comes from another Mealie: its people are probably not yours (leave them out with --only)", file=out)
    if plan.dry_run_off:
        print("  ! The dry run goes off with these settings", file=out)
    for note in plan.notes:
        print(f"  {note}", file=out)
    parts = [p for p in backup.PARTS if not only or p in only]
    for part in parts:
        for line in plan.problems.get(part, []):
            print(f"  {backup.NAMES[part]}, can't be restored: {line}", file=out)
        if part in plan.lines:
            print(f"{backup.NAMES[part]}:", file=out)
            for line in plan.lines[part]:
                print(f"  {line}", file=out)
    todo = {p for p in parts if p in plan.lines and (only or p != backup.ORIGINALS_HERE)}
    if not only and backup.ORIGINALS_HERE in plan.lines:
        print(f"The part “{backup.NAMES[backup.ORIGINALS_HERE]}” is left out. To put it back too: --only {backup.ORIGINALS_HERE}", file=out)
    if not todo:
        print("Nothing to restore.", file=out)
        return OK
    if not apply:
        print("\nNothing is changed yet. Restore it with the same command and --apply", file=out)
        return OK
    before = backup.restore(config.data_dir, plan, todo, mealie_group=group)
    print(f"\nRestored. How it was before: {before}", file=out)
    return OK
