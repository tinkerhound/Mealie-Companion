"""Command line: ``python -m companion <command>`` (in the image: ``companion <command>``).

Inside the container: ``docker exec mealie-companion companion status``.
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path
from typing import Mapping

from . import __version__, release
from .config import ConfigError, NotSetUp, data_dir_of, load_config
from .log import get_logger, setup_logging
from .options import CANT_SEND, can_be_sent
from .store import Busy


def _positive(text: str) -> int:
    if not text.isdecimal() or int(text) < 1:
        raise argparse.ArgumentTypeError("must be a whole number, 1 or more")
    return int(text)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="companion", description="Mealie Companion: parses ingredients of new "
                                                              "Mealie recipes so servings scaling works.")
    p.add_argument("--version", action="version", version=f"Mealie Companion {release.in_short()}")
    sub = p.add_subparsers(dest="command", metavar="command")
    sub.add_parser("run", help="the service: check Mealie every POLL_SECONDS and process new recipes")
    sub.add_parser("config", help="check the settings and print them, secrets hidden")
    sub.add_parser("status", help="check Mealie, the token and the parser now; show the service's state")
    sp = sub.add_parser("dry-run", help="show what processing one recipe would change (changes nothing)")
    sp.add_argument("slug", help="the recipe's slug, the last part of its address in Mealie")
    sp = sub.add_parser("process", help="process one recipe now, even if it was processed before")
    sp.add_argument("slug")
    sp.add_argument("--for-real", action="store_true", help="write this one recipe even while DRY_RUN is on")
    sp = sub.add_parser("measure", help="add the other measurements (°C with °F, grams with ounces) to one recipe, as set "
                                        "with MEASURE_STEPS, MEASURE_LINES, MEASURE_NOTE (where) and MEASURE_OTHER, "
                                        "MEASURE_SMALLER, MEASURE_BIGGER (what)")
    sp.add_argument("slug")
    sp.add_argument("--for-real", action="store_true", help="write this one recipe even while DRY_RUN is on")
    sp = sub.add_parser("undo", help="revert Companion's latest change to a recipe (again: the one before)")
    sp.add_argument("slug")
    sp.add_argument("--force", action="store_true", help="undo even if someone edited the recipe since")
    sp.add_argument("--back", action="store_true", help="take back the last undo instead")
    sp = sub.add_parser("eval", help="dry-run a list of recipes and write a report (changes nothing)")
    sp.add_argument("feature", choices=["parse", "cleanup", "tags"],
                    help="what to evaluate (cleanup and tags need the AI)")
    sp.add_argument("file", nargs="?", help="text file with one recipe slug (or recipe address) per line "
                                            "(tags: without it, the newest recipes)")
    sp.add_argument("--out", help="where to write the report (default: DATA_DIR/eval/)")
    sp.add_argument("--parser", choices=["nlp", "brute", "openai"], help="try another parser than PARSER")
    sp = sub.add_parser("set-cutoff", help="choose which recipes count as new (repairs a lost state file)")
    group = sp.add_mutually_exclusive_group()
    group.add_argument("--at", help="only recipes made after this date or time (UTC) are new, e.g. 2026-12-01 or 2026-12-01T18:30:00")
    group.add_argument("--all", action="store_true", help="every recipe counts as new")
    sub.add_parser("resume", help="allow writing again after it was stopped")
    sp = sub.add_parser("server", help="which Mealie Companion works for; say whether a changed one is the same or new")
    sp.add_argument("answer", nargs="?", choices=("same", "new"))
    sp = sub.add_parser("suggest", help="ask the AI for clearer steps for one recipe (changes nothing yet)")
    sp.add_argument("slug")
    sp = sub.add_parser("show", help="show a waiting step suggestion (no slug: list all waiting)")
    sp.add_argument("slug", nargs="?")
    sp = sub.add_parser("apply", help="write a waiting step suggestion to the recipe (undo works)")
    sp.add_argument("slug")
    sp = sub.add_parser("reject", help="drop a waiting step suggestion")
    sp.add_argument("slug")
    sp = sub.add_parser("tags", help="AI tags: sort (existing tags and categories into a proposal in tags.yml), "
                                     "suggest <slug>, show [slug], apply <slug>, tidy [slug], approve [name], "
                                     "reject <name or slug>")
    sp.add_argument("action", choices=["sort", "suggest", "show", "apply", "tidy", "approve", "reject"])
    sp.add_argument("slug", nargs="*", help="the recipe (suggest, show, apply), or a new name (approve, reject)")
    sp.add_argument("--again", action="store_true", help="sort again after you reviewed the last sorting")
    sp.add_argument("--apply", action="store_true", help="tidy: write the changes (without it they are only shown)")
    sp.add_argument("--deletes", action="store_true", help="approve: delete every unused tag that waits for your OK")
    sp = sub.add_parser("names", help="AI step names: suggest <slug>, show [slug], apply <slug>, reject <slug>")
    sp.add_argument("action", choices=["suggest", "show", "apply", "reject"])
    sp.add_argument("slug", nargs="?")
    sp = sub.add_parser("easy", help="Easy to follow copies: suggest, show, apply or reject <slug>, list, or sync")
    sp.add_argument("action", choices=["suggest", "show", "apply", "reject", "list", "sync"])
    sp.add_argument("slug", nargs="?", help="of the original (for sync: apply, leave, or the slug to look at)")
    sp.add_argument("other", nargs="?", help="sync apply / sync leave: the slug of the original")
    sp.add_argument("number", nargs="?", type=int, help="sync apply / sync leave: which change, when more than one waits")
    sp.add_argument("--to", choices=["copy", "original"], help="sync apply: which one gets the change, when both were edited")
    sp.add_argument("--replace", action="store_true", help="apply: replace the steps of the copy there already is")
    sp = sub.add_parser("titles", help="take listed words out of recipe names, and make names in capitals normal: check [slug], apply <slug>, reject <slug>")
    sp.add_argument("action", choices=["check", "apply", "reject"])
    sp.add_argument("slug", nargs="?")
    sub.add_parser("waiting", help="everything that waits for your OK, with the commands to say yes or no")
    sp = sub.add_parser("history", help="what Companion changed, newest first (all recipes, or one)")
    sp.add_argument("slug", nargs="?")
    sp.add_argument("--limit", type=_positive, default=20, help="how many to show (default 20)")
    sub.add_parser("backup", help="save the settings, tag list, people and their choices in one file (no secrets in it)")
    sp = sub.add_parser("mealie-backup", help="backups of Mealie itself: now (make one), list (what Mealie has)")
    sp.add_argument("action", choices=("now", "list"))
    sp.add_argument("--label", default="", help="now: your own name for it, shown only in Companion")
    sp = sub.add_parser("restore", help="show what a backup would change (changes nothing without --apply)")
    sp.add_argument("file", help="the backup, for example /data/backups/companion-backup-20261220T120000.json")
    sp.add_argument("--only", action="append", choices=("settings", "tags", "people", "messages", "originals", "originals-here"),
                    help="only this part (may be given more than once). originals-here: original names of foods also over other ones that are here; only when you ask for it")
    sp.add_argument("--apply", action="store_true", help="put it back")
    sub.add_parser("healthcheck", help="exit 0 if healthy (used by Docker's HEALTHCHECK)")
    sub.add_parser("test-notify", help="send one test message to NOTIFY_URL and say what is switched on")
    return p


# --- running as the right user -----------------------------------------------------------


def drop_privileges(env: Mapping[str, str], data_dir: Path | None = None) -> None:
    """In the container, start as root, then become PUID:PGID (Unraid: 99:100).

    With ``data_dir``, first give that user the data folder (the service does this at start;
    files a ``docker exec`` command creates afterwards already belong to it).
    Does nothing when not root (e.g. ``user:`` set in compose, or outside Docker).
    """
    if os.name != "posix" or os.geteuid() != 0:
        return
    try:
        uid = int(env.get("PUID") or 99)
        gid = int(env.get("PGID") or 100)
    except ValueError:
        raise SystemExit("PUID and PGID must be numbers (Unraid: 99 and 100)")
    if uid == 0:
        return  # the owner chose to run as root
    if data_dir is not None:
        data_dir.mkdir(parents=True, exist_ok=True)
        for root, dirs, files in os.walk(data_dir):
            for name in [root, *[os.path.join(root, n) for n in dirs + files]]:
                st = os.lstat(name)
                if (st.st_uid, st.st_gid) != (uid, gid):
                    os.lchown(name, uid, gid)
    os.setgroups([])
    os.setgid(gid)
    os.setuid(uid)


# --- commands -------------------------------------------------------------------------


def _settings_source(config) -> str:
    from . import settings
    if settings.exists(config.data_dir):
        return f"{settings.settings_path(config.data_dir)} and {settings.SECRETS_FILE}"
    return "Docker (copied to the data folder when the service starts)"


def healthcheck(env: Mapping[str, str] | None = None) -> int:
    """Docker HEALTHCHECK. Reads only files, so it needs no token and no network. Waiting for
    the first-start setup on the web page counts as healthy."""
    from .health import evaluate, status_now
    from .state import STATUS_FILE, service_running
    from .store import utc_now

    env = os.environ if env is None else env
    data_dir = data_dir_of(env)
    healthy, reasons = evaluate(status_now(data_dir / STATUS_FILE), utc_now())
    if not healthy and service_running(data_dir):
        try:
            load_config(env)
        except NotSetUp:
            print("not set up yet: open the web page")
            return 0
        except (ConfigError, Busy):
            pass
    print("healthy" if healthy else "unhealthy: " + "; ".join(reasons))
    return 0 if healthy else 1


def run(config, env: Mapping[str, str], not_set_up: NotSetUp | None = None) -> int:
    """The service. Without ``config`` (``not_set_up`` says what is missing) the web page asks
    for it first."""
    import signal
    import threading

    from .config import check_notify_url
    from .log import add_secrets
    from .loop import Companion, container_tz
    from .mealie import MealieClient
    from .state import AlreadyRunning, acquire_lock
    from .web import start_web, web_port
    from .web.site import Site

    log = get_logger()
    data_dir = data_dir_of(env)
    notifier = None
    try:
        port = web_port(env)
        if config is not None:
            notifier = check_notify_url(config)
    except ConfigError as exc:
        log.error("%s", "; ".join(exc.problems))
        return 1
    except ValueError as exc:
        log.error("%s", exc)
        return 1
    add_secrets(getattr(notifier, "secrets", []))
    try:
        lock = acquire_lock(data_dir)
    except AlreadyRunning as exc:
        log.error("%s; this copy exits", exc)
        return 1
    except OSError as exc:
        log.error("Cannot use the data folder %s: %s", data_dir, exc)
        return 1

    stop = threading.Event()

    def on_signal(signum, _frame):
        log.info("Stopping (signal %d); finishing the current recipe first", signum)
        stop.set()

    signal.signal(signal.SIGTERM, on_signal)
    signal.signal(signal.SIGINT, on_signal)
    web = None
    try:
        try:
            if config is not None:
                config = _settle_settings(config, env, log)
            site = Site(data_dir, start=not_set_up.start if not_set_up else None, tz=container_tz())
            web = start_web(site, port)
            if config is None:
                config = _wait_for_setup(site, web, not_set_up, stop, log)
                if config is None:
                    return 0 if stop.is_set() else 1
                notifier = check_notify_url(config)
                setup_logging(config.log_level, config.secrets() + list(getattr(notifier, "secrets", [])))
                config = _settle_settings(config, env, log)
        except (ConfigError, Busy, OSError) as exc:
            log.error("Cannot use the settings in %s: %s", data_dir, exc)
            return 1
        log.info("Settings:")
        for key, value in config.summary().items():
            log.info("  %-15s %s", key, value)
        if not can_be_sent(config.ai_api_key):
            log.warning("AI_API_KEY can't be used: %s", CANT_SEND)
        client = MealieClient(config.mealie_url, config.token, leave_alone=config.leave_alone_tags)
        Companion(config, client, notifier=notifier, stop=stop, check_now=site.check_now, progress=site.progress, helper=site.ai_helper).run()
    finally:
        if web is not None:
            web.stop()
        lock.close()
    return 0


def _wait_for_setup(site, web, not_set_up: NotSetUp, stop, log):
    """First start: wait until the connection to Mealie is set up, on the web page or by hand in
    settings.yml. None if the service was stopped, or if there is no web page to wait for."""
    from . import settings

    if web is None:
        log.error("%s", not_set_up)
        return None
    log.info("Not set up yet. Open the web page (port %d, unless you mapped another one) and type this code:", web.port)
    log.info("")
    log.info("    Setup code: %s", site.setup_code)
    log.info("")
    seen = settings.NO_FILES
    while not stop.is_set():
        now = settings.version(site.data_dir)
        if now[0] is not None and now != seen:
            seen = now
            config = site.config()
            if config is not None:
                return config
            log.warning("The settings in %s are not complete yet", site.data_dir)
        site.connected.wait(1)
        stop.wait(0.2)
    return None


def _settle_settings(config, env: Mapping[str, str], log):
    """First start: copy the Docker values into the data folder. Always: say which Docker values
    are ignored, and warn when one says something else than the files."""
    from . import settings
    from .config import copy_docker_values, leftover_docker_values, load_saved

    copied = copy_docker_values(config)
    settings.tighten(config.data_dir)
    if copied:
        config = load_saved(config.data_dir)
        log.info("First start with settings files: your Docker values, the token included, are copied to %s and %s. "
                 "Change settings there from now on.", settings.settings_path(config.data_dir), settings.SECRETS_FILE)
    left, differ = leftover_docker_values(env, config)
    if left:
        log.info("These Docker values are not used any more; you can remove them: %s", ", ".join(left))
    if differ:
        log.warning("Ignored, but different from the settings in use: %s. Change them in %s instead.",
                    ", ".join(differ), settings.settings_path(config.data_dir))
    return config


def test_notify(config) -> int:
    """Send one message, so the owner sees it arrive. Changes nothing else."""
    from .config import NOTIFY_EVENTS
    from .log import add_secrets
    from .notify import make_notifiers, notify_policy
    if not config.notify_url:
        print("NOTIFY_URL is not set: there is nowhere to send to.")
        return 1
    try:
        notifier = make_notifiers(config.notify_url)
    except ValueError as exc:
        print(f"NOTIFY_URL: {exc}")
        return 1
    add_secrets(getattr(notifier, "secrets", []))
    allowed = notify_policy(config)
    on = [e for e in NOTIFY_EVENTS if allowed(e)]
    bad = 0
    several = getattr(notifier, "each", None) or [("", notifier)]
    for name, one in several:  # each one says for itself whether it works
        try:
            one.send("Mealie Companion: test message",
                     f"This is a test. Level {config.notify_level}; also sent: {', '.join(on) or 'errors only'}.",
                     "warning")
        except Exception as exc:  # the address is never printed
            print(f"Sending FAILED{f' for {name}' if name else ''}: {exc}")
            bad += 1
        else:
            if name:
                print(f"Sent to {name}.")
    if bad:
        return 1
    print(f"Sent. Errors always go out; with NOTIFY_LEVEL={config.notify_level} also: {', '.join(on) or 'nothing else'}.")
    print("Daily summary: " + (f"on at {config.notify_summary_time}" if config.notify_summary else "off"))
    return 0


def _changes_something(command: str, args) -> bool:
    """Commands that write to Mealie, ask the AI about its recipes, or keep something about them. Not while it may
    be another Mealie."""
    action = getattr(args, "action", None)
    if command in ("process", "measure", "undo", "apply", "suggest", "set-cutoff", "dry-run", "eval"):
        return True
    if command == "mealie-backup":
        return action == "now"
    if command in ("names", "titles"):
        return action not in ("show", "reject")
    if command == "easy":
        return action not in ("show", "reject", "list") and not (action == "sync" and args.slug == "leave")
    return command == "tags" and action not in ("show", "reject")


def main(argv: list[str] | None = None, env: Mapping[str, str] | None = None) -> int:
    env = os.environ if env is None else env
    args = build_parser().parse_args(argv)
    command = args.command or "run"
    if command == "healthcheck":
        drop_privileges(env)
        return healthcheck(env)

    try:
        config = load_config(env)  # as root, so a root-only token file can still be read
    except NotSetUp as exc:
        if command != "run":
            print(f"{exc}\nOr open Companion's web page: it asks for them.", file=sys.stderr)
            return 1
        drop_privileges(env, data_dir_of(env))
        setup_logging("INFO")  # whatever LOG_LEVEL says: the log has the setup code
        return run(None, env, exc)
    except (ConfigError, Busy) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    drop_privileges(env, config.data_dir if command == "run" else None)

    setup_logging(config.log_level, config.secrets())
    if command == "config":
        print(f"Mealie Companion {__version__}: settings are valid")
        print(f"  {'Read from':<19} {_settings_source(config)}")
        for key, value in config.summary().items():
            print(f"  {key:<19} {value}")
        return 0
    if command == "run":
        return run(config, env)
    if command == "test-notify":
        return test_notify(config)

    from . import actor, commands as c, server
    from .easy import PairsUnreadable
    from .httpclient import HttpError
    from .store import own_trouble
    from .writer import LeftAlone, NotNoted

    actor.act_as(actor.Actor(actor.COMMAND))

    out = sys.stdout
    try:
        if command == "server":
            return c.server_cmd(config, args.answer, out)
        if _changes_something(command, args):
            why = server.confirm(config.data_dir, c.client_for(config))
            if why:
                print(f"Refused: {why}", file=out)
                return c.REFUSED
        if command == "dry-run":
            return c.dry_run(config, args.slug, out)
        if command == "process":
            return c.process(config, args.slug, out, for_real=args.for_real)
        if command == "measure":
            return c.measure_cmd(config, args.slug, out, for_real=args.for_real)
        if command == "undo":
            return c.undo_cmd(config, args.slug, args.force, out, back=args.back)
        if command == "status":
            return c.status(config, out)
        if command == "waiting":
            return c.waiting_cmd(config, out)
        if command == "history":
            return c.history_cmd(config, args.slug, args.limit, out)
        if command == "backup":
            return c.backup_cmd(config, out)
        if command == "mealie-backup":
            return c.mealie_backup_cmd(config, args.action, out, label=args.label)
        if command == "restore":
            return c.restore_cmd(config, Path(args.file), args.only, args.apply, out)
        if command == "eval" and args.file and not os.path.isfile(args.file):
            print(f"Can't find the list file {args.file[:200]!r}", file=sys.stderr)
            return 2
        if command == "eval" and args.feature == "tags":
            return c.eval_tags(config, Path(args.file) if args.file else None, out,
                               report_path=Path(args.out) if args.out else None)
        if command == "eval" and not args.file:
            print(f"eval {args.feature} needs a list file: one recipe slug per line", file=sys.stderr)
            return 2
        if command == "eval" and args.feature == "cleanup":
            return c.eval_cleanup(config, Path(args.file), out, report_path=Path(args.out) if args.out else None)
        if command == "eval":
            return c.eval_parse(config, Path(args.file), out, parser=args.parser,
                                report_path=Path(args.out) if args.out else None)
        if command == "set-cutoff":
            return c.set_cutoff(config, args.at, args.all, out)
        if command == "resume":
            return c.resume(config, out)
        if command == "suggest":
            return c.suggest_cmd(config, args.slug, out)
        if command == "show":
            return c.show_cmd(config, args.slug, out)
        if command == "apply":
            return c.apply_cmd(config, args.slug, out)
        if command == "reject":
            return c.reject_cmd(config, args.slug, out)
        if command == "easy":
            if args.action == "list":
                return c.easy_list_cmd(config, out)
            if args.action == "sync":
                if args.slug not in ("apply", "leave"):
                    return c.easy_sync_cmd(config, args.slug, out)
                if not args.other:
                    print(f"easy sync {args.slug} needs a recipe slug, like: easy sync {args.slug} my-recipe",
                          file=sys.stderr)
                    return 2
                if args.slug == "leave":
                    return c.easy_sync_leave_cmd(config, args.other, out, number=args.number)
                return c.easy_sync_apply_cmd(config, args.other, out, to=args.to, number=args.number)
            if not args.slug:
                print(f"easy {args.action} needs a recipe slug, like: easy {args.action} my-recipe", file=sys.stderr)
                return 2
            if args.action == "apply":
                return c.easy_apply_cmd(config, args.slug, out, replace=args.replace)
            easy_cmd = {"suggest": c.easy_suggest_cmd, "show": c.easy_show_cmd, "reject": c.easy_reject_cmd}[args.action]
            return easy_cmd(config, args.slug, out)
        if command == "names":
            if args.action != "show" and not args.slug:
                print(f"names {args.action} needs a recipe slug, like: names {args.action} my-recipe", file=sys.stderr)
                return 2
            names_cmd = {"suggest": c.names_suggest_cmd, "show": c.names_show_cmd, "apply": c.names_apply_cmd,
                   "reject": c.names_reject_cmd}[args.action]
            return names_cmd(config, args.slug, out)
        if command == "titles":
            if args.action != "check" and not args.slug:
                print(f"titles {args.action} needs a recipe slug, like: titles {args.action} my-recipe", file=sys.stderr)
                return 2
            titles_cmd = {"check": c.titles_check_cmd, "apply": c.titles_apply_cmd, "reject": c.titles_reject_cmd}
            return titles_cmd[args.action](config, args.slug, out)
        if command == "tags" and args.action == "sort":
            return c.tags_sort_cmd(config, args.again, out)
        target = " ".join(args.slug).strip() if command == "tags" else ""
        if command == "tags" and args.action == "show":
            return c.tags_show_cmd(config, target or None, out)
        if command == "tags" and args.action == "tidy":
            return c.tags_tidy_cmd(config, target or None, args.apply, out)
        if command == "tags" and args.action == "approve" and args.deletes:
            if target:
                print("Use a name or --deletes, not both", file=sys.stderr)
                return 2
            return c.tags_delete_cmd(config, None, out)
        if command == "tags" and args.action == "approve":
            return c.tags_approve_cmd(config, target or None, out)
        if command == "tags" and not target:
            print(f"tags {args.action} needs a recipe slug, like: tags {args.action} my-recipe", file=sys.stderr)
            return 2
        if command == "tags" and args.action == "suggest":
            return c.tags_suggest_cmd(config, target, out)
        if command == "tags" and args.action == "apply":
            return c.tags_apply_cmd(config, target, out)
        if command == "tags" and args.action == "reject":
            return c.tags_reject_any_cmd(config, target, out)
    except LeftAlone as exc:
        print(f"Nothing was changed: {exc}. {exc.way_out}.")
        return 1
    except HttpError as exc:
        get_logger().error("%s", exc)
        return 1
    except Busy as exc:
        print(f"Refused: {exc}. Try again in a minute.", file=out)
        return c.REFUSED
    except OSError as exc:
        if not own_trouble(exc):
            raise
        own_words = isinstance(exc, (NotNoted, PairsUnreadable))
        print(f"Stopped: {exc if own_words else f'Companion can not use a file in its data folder: {exc}'}", file=out)
        return c.ERROR
    finally:
        actor.act_as(actor.Actor())
    raise AssertionError(f"unhandled command {command}")


if __name__ == "__main__":
    sys.exit(main())
