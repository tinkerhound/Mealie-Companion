"""The pages. Every page is only for Mealie's admins, unless it is in ``OPEN`` (no sign-in needed) or in
``NEEDS`` (what someone must be allowed to do on it, see ``people.py``)."""

from __future__ import annotations

import hashlib
import json
import secrets
from datetime import timezone
from pathlib import Path

from flask import Flask, Response, abort, g, redirect, render_template, request, url_for
from werkzeug.exceptions import HTTPException

from .. import access_keys as keys, actor, backup, easy, mealie_backup, merge, server
from ..config import ConfigError, SettingsChanged
from ..history import may_read, show_time
from ..httpclient import HttpError
from ..log import get_logger
from ..mealie import MealieClient
from ..measure_feature import MeasureSettings, no_percents
from ..options import BY_KEY, OPTIONS, TAGS
from ..plain_words import CHOICES, shown as shown_as
from ..people import (APPROVE, DELETE_TAGS, NO_ACCESS, SEE, SETTINGS, UNDO, TAGS as CHANGE_TAGS, PeopleChanged, PeopleDamaged,
                      PeopleError)
from ..state import State, iso
from ..store import Busy, own_trouble
from ..tag_sorting import sorting_notes
from ..tagsettings import TagSettingsError
from ..same_names import tidy
from ..waiting import FOOD_WORD, count_waiting
from . import easy_page as easy_pages
from . import ai_page, api, author_page, blanks_page, food_list_page, food_names_page, foods_page, history_page, home, import_page, links_page, merge_page, missing_page, my_page, older_page, people_page, photo_page, preview_page, real_steps, recipe_page as recipe_pages, repair_page, same_page, settings_page, tags_page, version_view, waiting_page
from .guard import code_matches, host_allowed, public_host, same_origin, split_host, visitor
from .site import SETUP_TRIES, SETUP_WAIT, STILL_BUSY, Refused, Site, _in_words

log = get_logger("web")

SESSION_COOKIE = "companion_session"
FORM_COOKIE = "companion_form"
THEME_COOKIE = "companion_theme"
THEMES = ("auto", "light", "dark")  # auto = as the device
YEAR = 365 * 24 * 3600
SETUP = {"setup", "setup_mealie", "setup_account"}
OPEN = {"static", "sign_in", "sign_out"} | SETUP
# One of these is enough to open the page. What its buttons need is checked there.
NEEDS = {"home_page": (SEE,), "dry_run_page": (SEE,), "history": (SEE,), "history_file": (SEE,), "view": (SEE,), "working": (SEE,), "background_work": (SETTINGS,), "picture": (SEE,), "waiting": (APPROVE, DELETE_TAGS),
         "easy_page": (APPROVE,), "import_files": (import_page.NEED,), "recipe_page": (APPROVE,), "older_recipes": (SETTINGS,), "whats_missing": (SETTINGS,), "source_links": (SETTINGS,), "new_foods": (SETTINGS,), "same_foods": (SETTINGS,), "blanks": (SETTINGS,), "food_names": (SETTINGS,), "food_list": (SETTINGS,), "food_list_file": (SETTINGS,), "food_originals": (SETTINGS,), "same_recipes": (SETTINGS,), "bad_imports": (APPROVE,), "bad_import": (APPROVE,), "author": (SETTINGS,), "photo": (SETTINGS,), "recipe_photo": (SETTINGS,),
         "my_notifications": (SEE,),
         "settings": (SETTINGS,), "settings_group": (SETTINGS,), "version_page": (SETTINGS,), "tags": (CHANGE_TAGS,),
         **{m["page"]: (CHANGE_TAGS,) for m in tags_page.MENU}}

# Only our own script file, no inline scripts, nothing from outside, never inside a frame.
CSP = ("default-src 'none'; style-src 'self'; img-src 'self'; script-src 'self'; connect-src 'self'; form-action 'self'; "
       "frame-ancestors 'none'; base-uri 'none'")
HEADERS = {
    "Content-Security-Policy": CSP,
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "X-Robots-Tag": "noindex, nofollow",
    "Referrer-Policy": "same-origin",  # not no-referrer: then browsers send "Origin: null" with forms
    "Cross-Origin-Opener-Policy": "same-origin",
}

MOVED = {"same": "This is the same Mealie at a new address. Nothing else changes.",
         "kept": "Saved. Companion keeps the history, the waiting list and the list of backups.",
         "fresh": "Saved. Companion starts fresh with this Mealie. What belonged to the old one is in the folder "
                  "old-servers in its data folder, nothing was deleted."}


def create_app(site: Site) -> Flask:
    here = Path(__file__).parent
    app = Flask("companion.web", root_path=str(here), static_folder="static", template_folder="templates")
    app.config.update(MAX_CONTENT_LENGTH=256 * 1024, MAX_FORM_PARTS=50)
    app.jinja_env.trim_blocks = app.jinja_env.lstrip_blocks = True
    # In the address of each file, so a browser gets the new one after an update.
    marks = {f.name: hashlib.sha256(f.read_bytes()).hexdigest()[:10] for f in (here / "static").iterdir()
             if f.is_file()}
    told: set[str] = set()  # proxies we have warned about

    # --- before and after every request ----------------------------------------------------

    @app.before_request
    def look_at_the_request():
        g.config = config = site.config()
        g.seen = site.mark()
        g.person, g.sid, g.can = None, "", frozenset()
        g.api = api.is_api(request.path, request.endpoint)  # for access keys; a sign-in does not count there
        public = config.public_address if config else ""
        g.browser = request.cookies.get(FORM_COOKIE, "")
        g.new_browser = not 20 <= len(g.browser) <= 100
        if g.new_browser:
            g.browser = secrets.token_urlsafe(32)
        head = request.headers
        g.visitor = v = visitor(request.remote_addr or "", head.get("X-Forwarded-For", ""),
                                head.get("X-Forwarded-Proto", ""), config.trusted_proxy if config else "",
                                forwarded=head.get("Forwarded", ""))
        at_public = bool(public) and split_host(request.host)[0] == public_host(public)
        g.https = v.https or (at_public and public.startswith("https://"))
        g.at_home = v.at_home and not at_public
        # For links only: at the public address, only if the proxy told us who is visiting.
        g.near = v.at_home and (not at_public or bool(head.get("X-Forwarded-For")) and not v.untrusted_proxy)
        if not host_allowed(request.host, public):
            return message("Unknown address", "Companion does not know the address you used. Open it with your "
                           "server's IP address, or put this address in PUBLIC_ADDRESS in settings.yml.", 421)
        if v.untrusted_proxy and v.untrusted_proxy not in told and len(told) < 5:
            told.add(v.untrusted_proxy)
            log.warning("Visitors come through a proxy at %s that is not in TRUSTED_PROXY. They all count as one "
                        "visitor for wrong passwords. If it is your proxy, add it in settings.yml", v.untrusted_proxy)
        if g.api:
            return check_key()
        if request.endpoint == "static":
            return None
        if request.endpoint == "import_files" and request.method == "POST" and site.may_send_files(request.cookies.get(SESSION_COOKIE, "")):
            request.max_content_length, request.max_form_parts = import_page.MAX_BODY, import_page.MAX_PARTS  # before the form is read
        if request.endpoint == "backup_page" and request.method == "POST" and site.may_send_backup(request.cookies.get(SESSION_COOKIE, "")):
            request.max_content_length = backup.MAX_BODY
        if request.method == "POST":
            if (not same_origin(head.get("Origin", ""), request.host, public)
                    or not site.forms.ok(g.browser, request.form.get("form_token", ""))):
                return message("Please try again", "This page was open for too long, or your browser blocks "
                               "cookies. Nothing was changed.", 400)
        if config is None:
            if request.endpoint not in SETUP:
                return redirect(url_for("setup"))
            if not g.at_home:
                return message("Not set up yet", "Setting up Companion only works from your home network, by the "
                               "server's IP address.", 403)
            return None
        if request.endpoint in SETUP:
            return redirect(url_for("sign_in"))
        g.sid = request.cookies.get(SESSION_COOKIE, "")
        try:
            g.person = site.person(g.sid, config)
        except Refused as exc:
            if request.endpoint not in OPEN:
                return message("Mealie is away", str(exc), exc.status)
        if request.endpoint in OPEN:
            return None
        if g.person is None:  # only a recipe is remembered, by its id: never an address to go to
            return redirect(url_for("sign_in", **({"recipe": str(request.view_args["recipe_id"])} if request.endpoint == "recipe_page" else {})))
        g.can = site.access(g.person)
        if not g.can:
            return render_template("no_access.html", title="You don't have access yet"), 403
        if not g.person.admin and request.endpoint is not None:
            if not g.can.intersection(NEEDS.get(request.endpoint, ())):
                return not_allowed()
        actor.act_as(actor.Actor(actor.WEB, g.person.name, g.person.user_id))
        return None

    @app.teardown_request
    def nobody(_exc) -> None:
        actor.act_as(actor.Actor())  # the next request in this thread is someone else's

    def not_allowed():
        return message("Not allowed", "You can't do this in Companion. A household admin can change that, under "
                       "People. Nothing was changed.", 403)

    def need(allowed: bool) -> None:
        """For a button that needs more than its page does."""
        if not allowed:
            abort(Response(*not_allowed()))

    @app.after_request
    def finish(response: Response) -> Response:
        response.headers.update(HEADERS)
        response.headers["Cache-Control"] = ({"static": "public, max-age=86400", "picture": "private, max-age=60"}.get(
            request.endpoint, "no-store") if response.status_code == 200 else "no-store")
        if g.get("new_browser") and request.endpoint != "static" and not g.get("api"):
            set_cookie(response, FORM_COOKIE, g.browser)
        return response

    def set_cookie(response: Response, name: str, value: str, max_age: int | None = None) -> None:
        # Lax, not Strict: with Strict you would look signed out after every link from another
        # page (Unraid, a message). Pages never change anything on a GET, and every form has a token.
        response.set_cookie(name, value, max_age=max_age, httponly=True, samesite="Lax", secure=g.https, path="/")

    @app.context_processor
    def for_every_page():
        config = g.get("config")
        browser = g.get("browser", "")
        theme = request.cookies.get(THEME_COOKIE)
        return {"theme": theme if theme in THEMES else "auto", "here": request.path,
                "waiting_count": waiting_count(), "can": g.get("can") or frozenset(),
                "new_people": new_people(), "people_menu": people_page.MENU,
                "settings_menu": settings_page.menu_for(bool(g.get("person")) and g.person.admin),
                "tags_menu": tags_page.MENU, "ai_on": bool(config and config.ai_on), "form_token": site.forms.make(browser), "person": g.get("person"),
                "dry_run_on": bool(config and "ingredients" in config.dry_parts), "easy_on": bool(config and config.easy), "page": request.endpoint,
                "elsewhere": site.remembered.others(g.person.user_id, g.sid) if g.get("person") else 0, "my_messages": bool(config and config.notify_people),
                "mealie_link": site.mealie_link(config, g.near) if config and g.get("person") else "",
                "asset": lambda name: url_for("static", filename=name, v=marks[name])}

    def waiting_count() -> int:
        """Only what this person can decide about."""
        try:
            return count_waiting(site.data_dir, waiting_page.kinds_for(g.get("can") or frozenset()))
        except Exception:  # a damaged file: the Waiting page says so
            return 0

    def new_people() -> int:
        try:
            return site.people.waiting_for_access() if g.get("person") and g.person.admin else 0
        except PeopleDamaged:  # the People page says so
            return 0

    def message(title: str, text: str, status: int):
        if g.get("api"):
            return api.error(status, {404: "not_found", 405: "not_found", 413: "too_much", 421: "unknown_address"}.get(
                status, "bad_request" if status < 500 else "went_wrong"), text)
        return render_template("message.html", title=title, text=text), status

    @app.errorhandler(HTTPException)
    def http_error(exc: HTTPException):
        if exc.code == 413 and request.endpoint == "import_files":
            return message("Too much at once", import_page.TOO_MUCH, 413)
        title = {404: "Page not found", 405: "Page not found", 413: "Too much text"}.get(exc.code, "That did not work")
        return message(title, "There is nothing here." if exc.code in (404, 405) else
                       "Go back and try again.", exc.code or 500)

    @app.errorhandler(Exception)
    def crash(exc: Exception):
        log.error("The web page had an error on %s", request.endpoint, exc_info=exc)
        if own_trouble(exc):  # a full disk, or a file with the wrong rights
            return message("Companion can't use its data folder", f"{exc.strerror or 'A file can not be used'}. The log of the container says which file. "
                           "Make room or repair the folder, then look under History what was done.", 500)
        return message("Something went wrong", "The log of the container says more. Companion keeps working on "
                       "your recipes.", 500)

    # --- sign in and out --------------------------------------------------------------------

    @app.route("/sign-in", methods=["GET", "POST"])
    def sign_in():
        recipe = recipe_pages.recipe_id(request.args.get("recipe", ""))
        after = url_for("recipe_page", recipe_id=recipe) if recipe else url_for("home_page")
        if g.person is not None:
            return redirect(after)
        error, status, name, remember = "", 200, "", request.form.get("remember") == "yes"
        if request.method == "POST":
            name = request.form.get("name", "")
            try:
                sid = site.sign_in(g.config, name, request.form.get("password", ""), g.visitor.address, remember)
            except Refused as exc:
                error, status = str(exc), exc.status
            else:
                response = redirect(after, 303)
                set_cookie(response, SESSION_COOKIE, sid, max_age=site.seconds_left(sid))
                return response
        return render_template("sign_in.html", error=error, name=name, finishing="done" in request.args,
                               remember=remember, remember_days=g.config.remember_days,
                               moved=MOVED.get(request.args.get("moved", ""), "")), status

    @app.post("/sign-out")
    def sign_out():
        if g.person and request.form.get("everywhere") == "yes":
            site.sign_out_everywhere(g.person.user_id)
        site.sign_out(g.sid)
        response = redirect(url_for("sign_in"), 303)
        response.delete_cookie(SESSION_COOKIE, path="/")
        return response

    @app.post("/view")
    def view():
        """Light or dark. Kept in this browser only."""
        pages = {url_for("connect"), url_for("dry_run_page"), url_for("whats_missing"), url_for("source_links"), url_for("new_foods"), url_for("same_foods"), url_for("blanks"), url_for("food_names"), url_for("food_list"), url_for("import_files"), url_for("same_recipes"), url_for("bad_imports"), url_for("author"), url_for("photo"), url_for("settings"), url_for("tags"), url_for("waiting"), url_for("history"),
                 url_for("my_notifications"), url_for("backup_page"), url_for("access_keys"), url_for("version_page"),
                 *(url_for(m["page"]) for m in (*tags_page.MENU, *people_page.MENU)),
                 *(url_for("settings_group", slug=slug) for slug in settings_page.SLUGS)}
        back = request.form.get("back", "")
        response = redirect(back if back in pages else url_for("home_page"), 303)
        if request.form.get("theme") in THEMES:
            set_cookie(response, THEME_COOKIE, request.form["theme"], max_age=YEAR)
        return response

    @app.get("/picture/<user_id>")
    def picture(user_id: str):
        """Someone's profile picture in Mealie: your own, and for admins everyone on the People page."""
        if user_id != g.person.user_id and not (g.person.admin and user_id in site.people.load()["people"]):
            abort(404)
        data, kind = site.pictures.get(g.config.mealie_url, user_id)
        return Response(data, content_type=kind)

    # --- home ---------------------------------------------------------------------------------

    @app.get("/")
    def home_page():
        config = g.config
        view = home.build(site.data_dir, config, now=site.now(), tz=site.tz, today=site.today_start(),
                          mealie=site.mealie_link(config, g.near), group=site.connection(config).get("groupSlug") or "",
                          kinds=waiting_page.kinds_for(g.can), may_undo=UNDO in g.can, progress=site.progress, sees=may_read_event,
                          jobs=site.jobs.waiting() + site.key_jobs.waiting())
        note, g.person.note = g.person.note, None
        return render_template("home.html", title="Home", note=note, connected="connected" in request.args,
                               moved=MOVED.get(request.args.get("moved", ""), ""),
                               asked=site.server_question(config) if g.person.admin else None,
                               may_open={m["slug"] for m in settings_page.menu_for(g.person.admin)} if SETTINGS in g.can else set(),
                               may_decide=bool(waiting_page.kinds_for(g.can)),
                               older=SETTINGS in g.can and not older_page.why_not(config) and older_page.left_before(config) != 0,
                               update=SETTINGS in g.can and bool(site.update_found(config).newer), **view)

    @app.get("/working")
    def working():
        """Only the part of Home that changes while Companion works, for page.js."""
        return render_template("live.html", live=home.live(site.data_dir, site.progress, site.now()))

    @app.post("/background")
    def background_work():
        """Stop or Continue on Home."""
        do = request.form.get("do")
        if do in ("stop", "continue"):
            g.person.note = site.stop_background() if do == "stop" else site.continue_background()
        return redirect(url_for("home_page"), 303)

    @app.route("/dry-run", methods=["GET", "POST"])
    def dry_run_page():
        config, ask = g.config.part("ingredients"), None
        mealie, group, now = site.mealie_link(config, g.near), site.connection(config).get("groupSlug") or "", site.now()
        words = {"at": lambda t: home.day_and_time(t, now, site.tz or timezone.utc),
                 "link": lambda slug: home.recipe_link(mealie, group, slug)}
        if request.method == "POST":
            need(SETTINGS in g.can)
            do, item, seen = (request.form.get(k, "") for k in ("do", "id", "seen"))
            try:
                if do == "ask":
                    ask = preview_page.question(config, item, seen, **words)
                elif do == "real":
                    chosen = request.form.getlist("on") if request.form.get("choose") == "yes" else None
                    g.person.note = site.do_for_real(config, item, seen, chosen)
            except waiting_page.CantDo as exc:
                g.person.note = {"text": str(exc), "lines": [], "bad": True}
            if ask is None:
                return redirect(url_for("dry_run_page"), 303)
        note, g.person.note = g.person.note, None
        _, shown = kind_and_shown(())
        try:
            view = None if ask else preview_page.build(config, shown=shown, **words)
        except Exception as exc:  # any shape of damage in the file
            log.error("The dry run list can't be shown", exc_info=exc)
            view = None
        return render_template("dry_run.html", title="Dry run", view=view, ask=ask, note=note, dry_run=config.dry_run, does_older=preview_page.does_older(config),
                               more=shown + waiting_page.SHOWN)

    @app.route("/older-recipes", methods=["GET", "POST"])
    def older_recipes():
        config = g.config.part("ingredients")
        if request.method == "POST":
            do = request.form.get("do")
            try:
                if backup_wanted("Before older recipes"):
                    pass
                elif do == "stop":
                    site.stop_older()
                elif do == "look":
                    site.look_at_older(config)
                elif do == "change":
                    site.do_older(config, request.form.get("seen", ""))
                elif do == "cancel":
                    site.jobs.forget(older_page.JOB)
            except Refused as exc:
                g.person.note = {"text": str(exc), "lines": [], "bad": True}
            return redirect(url_for("older_recipes"), 303)
        note, g.person.note = g.person.note, None
        job, why = site.jobs.of(older_page.JOB), older_page.why_not(config)
        ask = older_page.question(job, config)
        if "count" in request.args and not why and not (job and job.running):
            try:
                older_page.count(config, MealieClient(config.mealie_url, config.token, leave_alone=config.leave_alone_tags))
            except HttpError as exc:
                note = {"text": site._mealie_trouble(exc), "lines": [], "bad": True}
        return render_template("older.html", title="Older recipes", note=note, job=job, ask=ask, why=why, busy=site.jobs.busy(),
                               result=job.result if job and not job.running and (ask or not (job.result or {}).get("ask")) else None,
                               left=older_page.left_before(config), batch=older_page.BATCH, dry_run=config.dry_run,
                               measures=MeasureSettings.of(config).name if MeasureSettings.of(config).on else "", foods=config.makes_foods,
                               offer=site.backup_offer(config, day_and_time) if ask else None)

    @app.route("/whats-missing", methods=["GET", "POST"])
    def whats_missing():
        config = g.config
        if request.method == "POST":
            try:
                if request.form.get("do") == "stop":
                    site.stop_missing()
                elif request.form.get("do") == "look":
                    site.look_for_missing(config)
                elif request.form.get("do") in ("ask", "fill"):
                    rid, field, number, seen = (request.form.get(k, "") for k in ("id", "field", "number", "seen"))
                    kind, shown = kind_and_shown(missing_page.KINDS)
                    try:
                        if request.form.get("do") == "ask":
                            need(SETTINGS in g.can)
                            if site.jobs.busy():
                                raise waiting_page.CantDo(STILL_BUSY)
                            ask = missing_page.question(config, MealieClient(config.mealie_url, config.token, leave_alone=config.leave_alone_tags), rid, field, number)
                            return render_template("missing.html", title="What's missing", ask=ask, kind=kind, shown=shown,
                                                   sure=site.asked.make(asked(ask["id"], ask["field"], ask["number"], ask["seen"])))
                        g.person.note = site.fill_missing(config, rid, field, number, seen, real=said_yes(rid, field, number, seen))
                    except (waiting_page.CantDo, HttpError) as exc:
                        g.person.note = refusal(exc)
                    return redirect(url_for("whats_missing", kind=kind or None, show=shown if shown > waiting_page.SHOWN else None), 303)
            except Refused as exc:
                g.person.note = {"text": str(exc), "lines": [], "bad": True}
            return redirect(url_for("whats_missing"), 303)
        note, g.person.note = g.person.note, None
        mealie, group, now = site.mealie_link(config, g.near), site.connection(config).get("groupSlug") or "", site.now()
        kind, shown = kind_and_shown(missing_page.KINDS)
        why = server.question(config.data_dir)  # the last look was at the Mealie before this one
        return render_template("missing.html", title="What's missing", note=note, job=site.jobs.of(missing_page.JOB), busy=site.jobs.busy(), why=why, kind=kind, shown=shown, dry_run=config.dry_run,
                               more=shown + waiting_page.SHOWN, view=None if why else missing_page.build(
                                   config, kind=kind, shown=shown, at=lambda t: home.day_and_time(t, now, site.tz or timezone.utc),
                                   link=lambda slug: home.recipe_link(mealie, group, slug)))

    def asked(*what) -> str:
        """Stands for one question "Do this one for real?": who saw it, in which browser, and what it said."""
        return json.dumps([g.browser, g.person.user_id, request.endpoint, *what])

    def said_yes(*what) -> bool:
        """Did this form come from that question? Without one it counts as the normal button, which a dry run refuses. Raises CantDo."""
        sure = request.form.get("sure", "")
        if sure:
            need(SETTINGS in g.can)
            if not site.asked.ok(asked(*what), sure):
                raise waiting_page.CantDo(preview_page.DIFFERENT)
        return bool(sure)

    def refusal(exc: Exception) -> dict:
        return {"text": site._mealie_trouble(exc) if isinstance(exc, HttpError) else str(exc), "lines": [], "bad": True}

    @app.route("/source-links", methods=["GET", "POST"])
    def source_links():
        """Recipes whose web page is gone. Companion visits the pages in a job, and only when someone asks."""
        config = g.config
        if request.method == "POST":
            try:
                if request.form.get("do") == "stop":
                    site.stop_links()
                elif request.form.get("do") == "look":
                    site.look_at_links(config)
            except Refused as exc:
                g.person.note = {"text": str(exc), "lines": [], "bad": True}
            return redirect(url_for("source_links"), 303)
        note, g.person.note = g.person.note, None
        kind, shown = kind_and_shown(links_page.KINDS)
        mealie, group, now, job = site.mealie_link(config, g.near), site.connection(config).get("groupSlug") or "", site.now(), site.jobs.of(links_page.JOB)
        view, away, why = None, False, server.question(config.data_dir)
        if not why and not (job and job.running):
            try:
                view = links_page.build(config, MealieClient(config.mealie_url, config.token, leave_alone=config.leave_alone_tags), kind=kind, shown=shown,
                                        at=lambda t: home.day_and_time(t, now, site.tz or timezone.utc), link=lambda slug: home.recipe_link(mealie, group, slug))
            except HttpError as exc:
                away, note = True, note or {"text": site._mealie_trouble(exc), "lines": [], "bad": True}
        return render_template("links.html", title="Source links", note=note, why=why, job=job, busy=site.jobs.busy(), view=view, away=away, kind=kind, more=shown + waiting_page.SHOWN,
                               limit=links_page.LIMIT)

    @app.route("/new-foods", methods=["GET", "POST"])
    def new_foods():
        """What came into Mealie's lists of foods and units since a day. Mealie is only read."""
        config, now, tz = g.config, site.now(), site.tz or timezone.utc
        client, (kind, shown) = MealieClient(config.mealie_url, config.token, leave_alone=config.leave_alone_tags), kind_and_shown(foods_page.KINDS)
        today = now.astimezone(tz).date()
        since = foods_page.since_day(request.values.get("since", ""), today)
        if request.method == "POST":
            if request.form.get("do") in ("fine", "again"):
                try:
                    g.person.note = foods_page.put_away(config, client, request.form.get("id", ""), request.form["do"] == "fine")
                except (waiting_page.CantDo, HttpError, Busy) as exc:
                    g.person.note = refusal(exc)
            return redirect(url_for("new_foods", kind=kind or None, since=since, show=shown if shown > waiting_page.SHOWN else None), 303)
        note, g.person.note = g.person.note, None
        mealie, group, view, why = site.mealie_link(config, g.near), site.connection(config).get("groupSlug") or "", None, server.question(config.data_dir)
        if not why:
            try:
                view = foods_page.build(config, client, kind=kind, since=since, shown=shown, tz=tz, at=lambda t: home.day_and_time(t, now, tz),
                                        link=lambda slug: home.recipe_link(mealie, group, slug))
            except HttpError as exc:
                note = note or refusal(exc)
        return render_template("foods.html", title="New foods", note=note, why=why, view=view, kind=kind, since=since, today=today, shown=shown, more=shown + waiting_page.SHOWN,
                               foods_link=f"{mealie}/group/data/foods" if mealie else "", units_link=f"{mealie}/group/data/units" if mealie else "")

    @app.route("/same-recipes", methods=["GET", "POST"])
    def same_recipes():
        """Recipes that are possibly the same. Read in a job, only when someone asks; "Not the same" is kept in Companion only."""
        config = g.config
        kind, shown = kind_and_shown(same_page.KINDS)
        if request.method == "POST":
            do = request.form.get("do")
            try:
                if do == "stop":
                    site.stop_same_recipes()
                elif do == "look":
                    site.look_for_same_recipes(config)
                elif do in ("hide", "show"):
                    g.person.note = same_page.put_away(config, request.form.get("pair", ""), do == "hide", site.now())
                    return redirect(url_for("same_recipes", kind=kind or None, show=shown if shown > waiting_page.SHOWN else None), 303)
            except (Refused, waiting_page.CantDo) as exc:
                g.person.note = {"text": str(exc), "lines": [], "bad": True}
            return redirect(url_for("same_recipes"), 303)
        note, g.person.note = g.person.note, None
        mealie, group, now = site.mealie_link(config, g.near), site.connection(config).get("groupSlug") or "", site.now()
        why, job, view = server.question(config.data_dir), site.jobs.of(same_page.JOB), None
        try:
            if not why:
                view = same_page.build(config, kind=kind, shown=shown, at=lambda t: home.day_and_time(t, now, site.tz or timezone.utc),
                                       link=lambda slug: home.recipe_link(mealie, group, slug))
        except waiting_page.CantDo as exc:
            why = str(exc)
        return render_template("same_recipes.html", title="Same recipes", note=note, job=job, busy=site.jobs.busy(), why=why, kind=kind, shown=shown, more=shown + waiting_page.SHOWN, view=view)

    @app.route("/bad-imports", methods=["GET", "POST"])
    def bad_imports():
        """Recipes that look badly imported. Read in a job, only when someone asks."""
        config = g.config
        kind, shown = kind_and_shown(repair_page.KINDS)
        if request.method == "POST":
            try:
                if request.form.get("do") == "stop":
                    site.stop_bad_imports()
                elif request.form.get("do") == "look":
                    site.look_for_bad_imports(config)
            except Refused as exc:
                g.person.note = {"text": str(exc), "lines": [], "bad": True}
            return redirect(url_for("bad_imports"), 303)
        note, g.person.note = g.person.note, None
        now, why, job, view = site.now(), server.question(config.data_dir), site.jobs.of(repair_page.JOB), None
        try:
            view = None if why else repair_page.build(config, kind=kind, shown=shown, at=lambda t: home.day_and_time(t, now, site.tz or timezone.utc))
        except waiting_page.CantDo as exc:
            why = str(exc)
        return render_template("bad_imports.html", title="Repair an import", note=note, job=job, busy=site.jobs.busy(), why=why, kind=kind, more=shown + waiting_page.SHOWN, view=view)

    @app.route("/bad-imports/<uuid:recipe_id>", methods=["GET", "POST"])
    def bad_import(recipe_id):
        """One of them: choose the changes, see the whole recipe before and after, and say yes. Opening it starts nothing."""
        config, rid, form, asked, ask, view, why, status = g.config, str(recipe_id), request.form, None, None, None, "", 200
        again = request.values.get("again") == "1"
        client = MealieClient(config.mealie_url, config.token, leave_alone=config.leave_alone_tags)
        if request.method == "POST":
            do, asked = form.get("do"), {"keys": form.getlist("key"), "make": form.getlist("make"), "title": form.get("title", ""), "easy": form.get("copy") == "yes"}
            try:
                if do == "ask":
                    ask = repair_page.question(config, client, rid, asked)
                elif do == "yes":
                    g.person.note = repair_page.write(config, client, rid, asked, form.get("seen", ""), site.now)
                    return redirect(url_for("bad_imports"), 303)
                elif do in ("fine", "again"):
                    g.person.note = repair_page.put_away(config, client, rid, do == "fine", form.get("fine", ""), site.now())
                    return redirect(url_for("bad_imports") if do == "fine" else url_for("bad_import", recipe_id=rid), 303)
            except (waiting_page.CantDo, repair_page.CantRepair, HttpError) as exc:
                g.person.note = refusal(exc)
            if do != "ask":
                return redirect(url_for("bad_import", recipe_id=rid, again=1 if again else None), 303)
        note, g.person.note = g.person.note, None
        if not ask:
            try:
                view = repair_page.one(config, client, rid, asked, again)
            except waiting_page.CantDo as exc:
                why = str(exc)
                status = 404 if why == recipe_pages.GONE else 200
            except OSError as exc:
                log.error("Repair an import: %s", exc)
                why, status = repair_page.NO_FILES.format(""), 503
            except HttpError as exc:
                why, status = site._mealie_trouble(exc), 503
        return render_template("bad_import.html", title="Repair an import", note=None if note and note["text"] == why else note, why=why, ask=ask, view=view, again=again, recipe_id=rid,
                               link=lambda slug: home.recipe_link(site.mealie_link(config, g.near), site.connection(config).get("groupSlug") or "", slug)), status

    @app.route("/same-foods", methods=["GET", "POST"])
    def same_foods():
        """Foods and units that may be the same. Merging two of them can't be undone, so only an admin may, one pair at a time."""
        config = g.config
        kind, from_id, to_id = (request.values.get(k, "")[:100] for k in ("kind", "from", "to"))
        here = {"kind": kind, "from": from_id, "to": to_id}
        if request.method == "POST":
            do, back = request.form.get("do"), {}
            try:
                if "backup" in request.form:
                    need(g.person.admin)
                    back = here
                    if request.form["backup"] == "now":  # checked, whatever the setting says: a merge needs one that opens
                        site.backup_mealie_now(config, "Before merging", check=True)
                elif do == "look":
                    site.look_for_same(config)
                elif do == "stop":
                    site.stop_job(merge_page.JOB)
                elif do == "merge":
                    need(g.person.admin)
                    site.merge_same(config, kind, from_id, to_id, request.form.get("seen", ""))
                elif do == "settle":
                    need(g.person.admin)
                    site.settle_merge(config)
                elif site.jobs.busy():  # a look or a merge writes the same list
                    raise Refused(STILL_BUSY, 409)
                elif do == "looked":
                    need(g.person.admin)
                    said(merge.looked(site.data_dir))
                elif do == "start-over":
                    need(g.person.admin)
                    said(merge.start_hidden_over(site.data_dir))
                elif do == "hide":
                    said(merge.hide(site.data_dir, kind, from_id, to_id))
                elif do == "show":
                    said(merge.show_again(site.data_dir, from_id, to_id))
            except (Refused, merge.MergeRefused) as exc:
                said(str(exc), bad=True)
            return redirect(url_for("same_foods", **back), 303)
        note, g.person.note = g.person.note, None
        why, job, ask, offer = server.question(config.data_dir), site.jobs.of(merge_page.JOB), None, {}
        mealie, group = site.mealie_link(config, g.near), site.connection(config).get("groupSlug") or ""
        if from_id and not why and not (job and job.running):
            try:
                ask = merge_page.question(site.data_dir, kind, from_id, to_id, lambda slug: home.recipe_link(mealie, group, slug))
            except merge.MergeRefused as exc:
                note = {"text": str(exc), "lines": [], "bad": True}
        block = merge.dry_or_stopped(config) or ("An earlier merge has to be looked at first." if merge.open_record(site.data_dir) else "")
        if ask and g.person.admin and not (ask["refused"] or block):
            offer = site.backup_offer(config, day_and_time, opened=True)
        _, shown = kind_and_shown(())
        return render_template("same_foods.html", title="Foods that may be the same", note=note, why=why, job=job, busy=site.jobs.busy(), ask=ask, block=block, offer=offer,
                               ready=bool(offer.get("fresh")), dry_run=config.dry_run, more=shown + waiting_page.SHOWN,
                               view=None if why or ask else merge_page.build(site.data_dir, shown=shown, at=day_and_time))

    @app.route("/blanks", methods=["GET", "POST"])
    def blanks():
        """Units without a standard value and foods without a shop label. Only what is ticked, after a question, and only where it is empty."""
        config, ask, note = g.config, None, None
        client = MealieClient(config.mealie_url, config.token, leave_alone=config.leave_alone_tags)
        if request.method == "POST":
            do = request.form.get("do")
            try:
                if do == "ask":
                    if why := server.question(config.data_dir):
                        raise Refused(why, 409)
                    chosen = {k.removeprefix("label-"): v for k, v in request.form.items() if k.startswith("label-")}
                    ask = blanks_page.question(client, config, request.form.getlist("unit"), request.form.getlist("food"), chosen)
                elif do == "fill":
                    site.fill_blanks(config, blanks_page.picks(request.form.get("picks", "")))
                elif do == "undo":
                    need(UNDO in g.can)
                    site.undo_blanks(config, request.form.get("n", 0, type=int), request.form.get("id", ""))
                elif do == "ai":
                    site.ask_about_blanks(config)
                elif do == "stop":
                    site.stop_job(blanks_page.JOB)
            except (Refused, waiting_page.CantDo, HttpError) as exc:
                g.person.note = refusal(exc)
            except OSError as exc:
                log.error("Fill in the blanks: %s", exc)
                said(blanks_page.NO_FILE, bad=True)
            if ask is None:
                return redirect(url_for("blanks"), 303)
        else:
            note, g.person.note = g.person.note, None
        why, job, view = server.question(config.data_dir), site.jobs.of(blanks_page.JOB), None
        shown = min(max(request.args.get("show", 0, type=int), blanks_page.FIRST), blanks_page.MOST)
        if not (why or ask or job and job.running):
            try:
                view = blanks_page.build(config, client, shown=shown, at=day_and_time)
            except HttpError as exc:
                note = note or refusal(exc)
            except OSError as exc:
                log.error("Fill in the blanks: %s", exc)
                why = blanks_page.NO_FILE
        mealie = site.mealie_link(config, g.near)
        return render_template("blanks.html", title="Fill in the blanks", note=note, why=why, job=job, busy=site.jobs.busy(), ask=ask, view=view, block=blanks_page.why_not(config),
                               dry_run=config.dry_run, ai_on=config.ai_on, always=BY_KEY["MEASURE_LINES_ALWAYS"].label, more=shown + blanks_page.FIRST,
                               labels_link=f"{mealie}/group/data/labels" if mealie else "")

    @app.route("/food-names", methods=["GET", "POST"])
    def food_names():
        """Foods whose name is not written as FOOD_NAMES says. Only what is ticked, after a question, and only capitals."""
        config, ask, note = g.config, None, None
        client = MealieClient(config.mealie_url, config.token, leave_alone=config.leave_alone_tags)
        if request.method == "POST":
            do = request.form.get("do")
            try:
                if request.form.get("keep") or request.form.get("offer"):
                    g.person.note = food_names_page.keep(config, client, request.form.get("keep") or request.form["offer"], "keep" in request.form)
                elif do in ("ask", "ask-restore"):
                    need(do == "ask" or UNDO in g.can)
                    if why := server.question(config.data_dir):
                        raise Refused(why, 409)
                    ask = food_names_page.question(client, config, request.form.getlist("food")) if do == "ask" else food_names_page.question_back(client, config)
                elif do == "rename":
                    site.rename_foods(config, food_names_page.picks(request.form.get("picks", "")))
                elif do in ("ask-bare", food_names_page.BARE):
                    ask = site.food_names_bare(config, None if do == "ask-bare" else request.form.get("picks", ""))
                elif do == "undo":
                    need(UNDO in g.can)
                    site.undo_food_names(config, request.form.get("n", 0, type=int), request.form.get("id", ""))
                elif do == "restore":
                    need(UNDO in g.can)
                    site.restore_food_names(config, request.form.get("picks", ""))
                elif do == "stop":
                    site.stop_job(food_names_page.JOB)
            except (Refused, waiting_page.CantDo, HttpError) as exc:
                g.person.note = refusal(exc)
            except OSError as exc:
                log.error("Names of foods: %s", exc)
                said(str(exc) if isinstance(exc, food_names_page.FileBad) else food_names_page.NO_FILE, bad=True)
            if ask is None:
                return redirect(url_for("food_names"), 303)
        else:
            note, g.person.note = g.person.note, None
        why, job, view = server.question(config.data_dir), site.jobs.of(food_names_page.JOB), None
        shown = min(max(request.args.get("show", 0, type=int), food_names_page.FIRST), food_names_page.MOST)
        if not (why or ask or job and job.running):
            try:
                view = food_names_page.build(config, client, shown=shown, at=day_and_time)
            except HttpError as exc:
                note = note or refusal(exc)
            except OSError as exc:
                log.error("Names of foods: %s", exc)
                why = str(exc) if isinstance(exc, food_names_page.FileBad) else food_names_page.NO_FILE
        name, example = CHOICES["FOOD_NAMES"][config.food_names]
        return render_template("food_names.html", title="Names of foods", note=note, why=why, job=job, busy=site.jobs.busy(), ask=ask, view=view, block=food_names_page.why_not(config), style=name, example=example,
                               by_itself=config.rename_foods, as_written=config.food_names == food_names_page.AS_WRITTEN, dry_run=config.part("ingredients").dry_run, more=shown + food_names_page.FIRST)

    @app.get("/food-names/original.csv")
    def food_originals():
        """How the foods were called before Companion renamed any."""
        try:
            text = food_names_page.as_csv(site.data_dir)
        except OSError as exc:
            return message("No file", str(exc), 500)
        return Response(text, content_type="text/csv; charset=utf-8", headers={"Content-Disposition": 'attachment; filename="food-names-original.csv"'})

    @app.route("/food-list", methods=["GET", "POST"])
    def food_list():
        """Which foods Companion may make in Mealie, and what it learned about words. Recipes are never touched here."""
        config, form, ask, note = g.config, request.form, None, None
        client = MealieClient(config.mealie_url, config.token, leave_alone=config.leave_alone_tags)
        q, group, edit = tidy(request.values.get("q", ""))[:60], request.values.get("group", ""), request.args.get("edit", "")
        group = group if group in food_list_page.groups() else ""
        if request.method == "POST":
            do, name = form.get("do"), form.get("name", "")
            try:
                if do == "save":
                    name, g.person.note = food_list_page.save_food(config, name, [*form.get("others", "").split(","), *form.getlist("idea")], form.get("instead", ""))
                    if form.getlist("idea"):
                        site.used_food_names()
                elif do == "remove":
                    g.person.note = food_list_page.remove_food(config, form.get("instead", ""))
                elif do in ("block", "unblock"):
                    g.person.note = food_list_page.block(config, name, do == "block")
                elif do == "word":
                    g.person.note = food_list_page.change_word(config, form.get("key", ""), form.get("to", ""), site.now())
                elif do == "forget":
                    g.person.note = food_list_page.forget_word(config, form.get("key", ""))
                elif do == "fresh":
                    g.person.note = food_list_page.start_again(config)
                elif do == "ask-names":
                    site.ask_food_names(config, name)
                    edit = name
                elif do == "look":
                    sent = request.files.get("file")
                    if not sent or not sent.filename:
                        raise waiting_page.CantDo("Choose a file first.")
                    ask = food_list_page.look_at(config, sent.read(food_list_page.MOST_BYTES + 1))
                elif do == "import":
                    g.person.note = food_list_page.save_file(config, form.get("text", ""), form.get("seen", ""))
                elif do == "ask-group":
                    if why := server.question(config.data_dir):
                        raise Refused(why, 409)
                    ask = food_list_page.question(config, client, form.get("group", ""))
                elif do == "add-group":
                    site.add_food_group(config, form.get("group", ""), form.get("seen", ""))
                    group = ""
                elif do == "stop":
                    site.stop_job(food_list_page.JOB)
            except (Refused, waiting_page.CantDo, HttpError, Busy) as exc:
                g.person.note = refusal(exc)
                edit = form.get("instead", "")
            if ask is None:
                return redirect(url_for("food_list", q=q or None, group=group or None, edit=edit or None), 303)
        else:
            note, g.person.note = g.person.note, None
        names_job, shown = site.jobs.of(food_list_page.NAMES_JOB), min(max(request.args.get("show", 0, type=int), food_list_page.FIRST), 2000)
        ideas = names_job.result if names_job and not names_job.about.get("used") else None
        view = food_list_page.build(config, q=q, group=group, edit=edit, shown=shown, at=day_and_time, ideas=ideas)
        names_job = names_job if names_job and view["edit"] and names_job.about.get("id") == edit else None
        return render_template("food_list.html", title="Food list", note=note, ask=ask, view=view, q=q, group=group, job=site.jobs.of(food_list_page.JOB), names_job=names_job, busy=site.jobs.busy(), ai_on=config.ai_on,
                               mode=config.create_foods, block=food_list_page.why_not(config) if ask else "", more=shown + food_list_page.FIRST)

    @app.get("/food-list/own.txt")
    def food_list_file():
        """The own list, in the form of the list that comes with Companion."""
        try:
            text = food_list_page.as_text(g.config)
        except waiting_page.CantDo as exc:
            return message("No file", str(exc), 409)
        return Response(text, content_type="text/plain; charset=utf-8", headers={"Content-Disposition": 'attachment; filename="food-list.txt"'})

    @app.route(import_page.PATH, methods=["GET", "POST"])
    def import_files():
        """Recipes from PDFs and photos, made by Mealie's own AI: choose files, say yes to the list, see how each one went. Everyone has a list of their own."""
        config, me, ask, note = g.config, g.person.user_id, None, None

        def busy() -> bool:
            return site.importing(me)
        if request.method == "POST":
            do, item = request.form.get("do"), request.form.get("id", "")
            try:
                if do == "add":
                    sent = [(f.filename, f.stream) for f in request.files.getlist("file") if f.filename]
                    g.person.note = import_page.add(config, me, sent, together=request.form.get("how") == "together", tags=request.form.get("tags") == "yes", now=site.now())
                elif do == "start":
                    site.import_files(config, g.person, request.form.get("seen", ""))
                elif do == "stop" and busy():
                    site.stop_job(import_page.JOB)
                elif do == "ask":
                    ask = import_page.question(config.data_dir, me, item)
                elif do == "again":
                    seen = request.form.get("seen", "")
                    sure = site.asked.ok(asked(item, seen), request.form.get("sure", ""))
                    import_page.again(config.data_dir, me, item, sure=seen if sure else "", busy=busy)
                elif do == "remove":
                    import_page.remove(config.data_dir, me, item, busy=busy)
                if do in ("add", "again", "remove") and (last := site.jobs.of(import_page.JOB)) and last.about["who"] == me:
                    site.jobs.forget(import_page.JOB)  # the list is another one now than what the last run was about
            except (Refused, waiting_page.CantDo, Busy) as exc:
                g.person.note = refusal(exc)
            except OSError as exc:
                log.error("Import files: %s", exc)
                said(blanks_page.NO_FILE, bad=True)
            if ask is None:
                return redirect(url_for("import_files"), 303)
        else:
            note, g.person.note = g.person.note, None
        mealie, group = site.mealie_link(config, g.near), site.connection(config).get("groupSlug") or ""
        why, job, view = server.question(config.data_dir), site.jobs.of(import_page.JOB), None  # the job first: what it did is on the list then
        job = job if job and job.about["who"] == me else None
        running = bool(job and job.running)
        if not (why or ask or running):
            try:
                view = import_page.build(config.data_dir, me, lambda slug: home.recipe_link(mealie, group, slug), site.now())
            except OSError as exc:
                log.error("Import files: %s", exc)
                why = blanks_page.NO_FILE
        return render_template("import.html", title="Import files", narrowed=bool(config.only_tag or config.only_users), ai_paused=site.ai_pause_words(), note=note, why=why, job=job, running=running, busy=site.jobs.busy(), ask=ask, view=view, mealie=mealie, block=blanks_page.why_not(config), dry_run=config.dry_run,
                               sure=site.asked.make(asked(ask["id"], ask["seen"])) if ask else "", limits=import_page.LIMITS, days=import_page.KEEP.days,
                               most={"files": import_page.MAX_FILES, "one": import_page.MAX_FILE, "all": import_page.MAX_ALL})

    @app.route("/author", methods=["GET", "POST"])
    def author():
        """Who wrote a recipe, and what else its web page says. Looking a page up takes a while, so that is a job; keeping it is a second button."""
        config, rid = g.config.part("author"), request.values.get("id", "")[:100]
        client, mealie, group = MealieClient(config.mealie_url, config.token, leave_alone=config.leave_alone_tags), site.mealie_link(config, g.near), site.connection(config).get("groupSlug") or ""
        words = {"at": lambda t: home.day_and_time(t, site.now(), site.tz or timezone.utc), "link": lambda slug: home.recipe_link(mealie, group, slug)}
        if request.method == "POST":
            do, seen, on = request.form.get("do"), request.form.get("seen", ""), request.form.getlist("on")
            if do == "look":
                try:
                    site.look_up_author(config, rid)
                except Refused as exc:
                    g.person.note = {"text": str(exc), "lines": [], "bad": True}
            elif do == "ask":
                need(SETTINGS in g.can)
                try:
                    ask = author_page.question(config, client, rid, "add" if request.form.get("what") == "more" else "keep", seen, on, **words)
                    return render_template("author.html", title="From the recipe's page", ask=ask, sure=site.asked.make(asked(ask["do"], ask["id"], ask["seen"], sorted(ask["on"]))))
                except (waiting_page.CantDo, HttpError) as exc:
                    g.person.note = refusal(exc)
            elif do in ("keep", "add"):
                try:
                    g.person.note = site.keep_author(config, rid, seen, on if do == "add" else None, real=said_yes(do, rid, seen, sorted(on)))
                except waiting_page.CantDo as exc:
                    g.person.note = refusal(exc)
            return redirect(url_for("author", id=rid or None), 303)
        note, g.person.note = g.person.note, None
        find, view, recipes, why = request.args.get("find", "").strip()[:easy_pages.FIND_MAX], None, [], server.question(config.data_dir)
        job = site.jobs.of(author_page.JOB)
        try:
            if rid and not why:
                view = author_page.build(config, client, rid, **words)
            elif find and not why:
                recipes = author_page.found(client, find)
        except waiting_page.CantDo as exc:
            note = note or {"text": str(exc), "lines": [], "bad": True}
        except HttpError as exc:
            note = note or {"text": site._mealie_trouble(exc), "lines": [], "bad": True}
        return render_template("author.html", title="From the recipe's page", note=note, why=why, view=view, recipes=recipes, find=find, find_max=easy_pages.FIND_MAX,
                               job=job if job and job.about["id"] == rid else None, busy=site.jobs.busy(), dry_run=config.dry_run, always=config.keep_author)

    @app.route("/photo", methods=["GET", "POST"])
    def photo():
        """The photo on a recipe's own web page, for a recipe without one: a job looks it up, a second button adds it."""
        config, rid = g.config, request.values.get("id", "")[:100]
        if not rid:
            return redirect(url_for("whats_missing", kind="photo"), 303)
        client, mealie, group = MealieClient(config.mealie_url, config.token, leave_alone=config.leave_alone_tags), site.mealie_link(config, g.near), site.connection(config).get("groupSlug") or ""
        words = {"link": lambda slug: home.recipe_link(mealie, group, slug)}
        if request.method == "POST":
            do, seen = request.form.get("do"), request.form.get("seen", "")
            if do == "look":
                try:
                    site.look_up_photo(config, rid)
                except Refused as exc:
                    g.person.note = {"text": str(exc), "lines": [], "bad": True}
            elif do == "ask":
                need(SETTINGS in g.can)
                try:
                    ask = photo_page.question(config, client, rid, seen, **words)
                    return render_template("photo.html", title="Missing photo", ask=ask, sure=site.asked.make(asked(ask["id"], ask["seen"])))
                except (waiting_page.CantDo, HttpError) as exc:
                    g.person.note = refusal(exc)
            elif do == "add":
                try:
                    g.person.note = site.add_photo(config, rid, seen, real=said_yes(rid, seen))
                except waiting_page.CantDo as exc:
                    g.person.note = refusal(exc)
            return redirect(url_for("photo", id=rid), 303)
        note, g.person.note = g.person.note, None
        view, why, job = None, server.question(config.data_dir), site.jobs.of(photo_page.JOB)
        try:
            if not why:
                view = photo_page.build(config, client, rid, **words)
        except waiting_page.CantDo as exc:
            note = note or {"text": str(exc), "lines": [], "bad": True}
        except HttpError as exc:
            note = note or {"text": site._mealie_trouble(exc), "lines": [], "bad": True}
        return render_template("photo.html", title="Missing photo", note=note, why=why, view=view,
                               job=job if job and job.about["id"] == rid else None, busy=site.jobs.busy(), dry_run=config.dry_run)

    @app.get("/recipe-photo/<recipe_id>")
    def recipe_photo(recipe_id: str):
        data, kind = site.pictures.recipe(g.config.mealie_url, recipe_id, request.args.get("k", "")[:50])
        return Response(data, content_type=kind)

    @app.route("/connect", methods=["GET", "POST"])
    def connect():
        error, status, config = "", 200, g.config
        if request.method == "POST":
            do = request.form.get("do")
            try:
                if do == "cancel":
                    site.cancel_move(g.sid)
                    return redirect(url_for("connect"), 303)
                if do == "answer":
                    move, choice = site.waiting_move(g.sid), request.form.get("choice", "")
                    site.answer_move(config, g.sid, choice, g.person.user_id)
                    return moved(config, move["url"], "kept" if choice == "same" else "fresh")
                what = site.connect_again(config, request.form, g.visitor.address, g.sid)
                if what != "ask":
                    return moved(config, site.config().mealie_url, what)
            except Refused as exc:
                error, status = str(exc), exc.status
        move = site.waiting_move(g.sid)
        return render_template("connect.html", title="Connect again", error=error,
                               move=move, asked=None if move else site.server_question(config),
                               url=request.form.get("url", config.mealie_url),
                               name=request.form.get("name", "")), status

    def moved(config, url: str, what: str):
        """After connecting. At another address everyone signs in again, so the sign-in page says it."""
        if url != config.mealie_url:
            return redirect(url_for("sign_in", moved=what), 303)
        return redirect(url_for("home_page", connected=1, **({"moved": what} if what else {})), 303)

    @app.post("/server")
    def server_answer():
        """Same Mealie or another, after the address was changed by hand. Admins only: not in NEEDS."""
        try:
            site.answer_server(g.config, request.form.get("choice", ""), request.form.get("to", ""), g.person.user_id)
        except Refused as exc:
            return message("That did not work", str(exc), exc.status)
        return redirect(url_for("home_page", connected=1, moved="kept" if request.form["choice"] == "same" else "fresh"), 303)

    # --- waiting --------------------------------------------------------------------------------

    def kind_and_shown(kinds) -> tuple[str, int]:
        """The filter and how many to show, from the address or the form."""
        kind, shown = request.values.get("kind", ""), request.values.get("show", waiting_page.SHOWN, type=int)
        return kind if kind in kinds else "", min(max(shown, waiting_page.SHOWN), 1000)

    @app.route("/waiting", methods=["GET", "POST"])
    def waiting():
        config = g.config
        kinds = waiting_page.kinds_for(g.can)
        kind, shown = kind_and_shown(kinds)
        confirm = ask = None
        if request.method == "POST":
            do, item, seen = (request.form.get(k, "") for k in ("do", "id", "seen"))
            back = url_for("waiting", **({"kind": kind} if kind else {}),
                           **({"show": shown} if shown > waiting_page.SHOWN else {}))
            if do == "stop":  # who may approve these may also stop it
                running = site.jobs.of("all")
                need(running is None or running.about["what"] in kinds)
                site.stop_job("all")
                return redirect(back, 303)
            if do == "stop-again":  # who may ask for these may also stop it
                need(APPROVE in g.can)
                site.stop_job("again", item or None)
                return redirect(back, 303)
            need((request.form.get("all", "") if do == "all" else waiting_page.STEPS if do == "ask" else item.partition(":")[0]) in kinds)
            for done in ("again", "all"):  # its outcome has been read by now
                site.jobs.forget(done)
            try:
                if do == "all" and request.form.get("confirm") != "yes":
                    items, seen, left_out = site.waiting_of(config, request.form.get("all", ""))
                    if not items:
                        g.person.note = {"text": f"Nothing was changed. {left_out}", "lines": [], "bad": False} if left_out else g.person.note
                        return redirect(back, 303)
                    confirm = {"kind": items[0].kind, "seen": seen, "names": [i.title for i in items], "left_out": left_out,
                               "what": waiting_page.how_many(items[0].kind, len(items))}
                elif do == "all":
                    site.approve_all(config, request.form.get("all", ""), seen)
                elif do == "again":
                    site.suggest_again(config, item)
                elif do == "real":
                    need(SETTINGS in g.can)
                    chosen = request.form.getlist("on") if request.form.get("choose") == "yes" else None
                    ask = real_steps.question(config, MealieClient(config.mealie_url, config.token, leave_alone=config.leave_alone_tags), item, seen, chosen)
                elif item.partition(":")[0] == FOOD_WORD and do.startswith("word-"):
                    said = config, do, item, seen, request.form.get("name", ""), request.form.get("alias") == "yes"
                    if many := waiting_page.is_long(config, item, do):
                        site.answer_word_in_many(*said, many)
                    else:
                        g.person.note = site.answer_word(*said)
                elif do in ("approve", "reject", "as-is", "ask"):
                    chosen = request.form.getlist("on") if request.form.get("choose") == "yes" else None
                    card = request.form.get("card", "")
                    real = do == "approve" and said_yes(item, seen, card, chosen)
                    g.person.note = site.decide(config, do, item, seen, chosen, card=card if real else "")
            except Refused as exc:
                g.person.note = {"text": str(exc), "lines": [], "bad": True}
            except (waiting_page.CantDo, HttpError) as exc:
                if getattr(exc, "outdated", False):
                    site.outdated.add((item, seen))
                g.person.note = refusal(exc)
            if confirm is None and ask is None:
                return redirect(back, 303)
            if ask:
                return render_template("waiting_real.html", title="Waiting for you", ask=ask, kind=kind, shown=shown,
                                       sure=site.asked.make(asked(ask["id"], ask["seen"], ask["card"], ask["on"])))
        note, g.person.note = g.person.note, None
        mealie, group = site.mealie_link(config, g.near), site.connection(config).get("groupSlug") or ""
        now, again, all_of, held = site.now(), site.jobs.of("again"), site.jobs.of("all"), site.jobs.of_waiting("again")
        if all_of and not all_of.running:  # each person reads the outcome once
            if g.person.user_id in all_of.about["told"]:
                all_of = None
            else:
                all_of.about["told"].add(g.person.user_id)
        try:
            known = State.load(site.data_dir)

            def left_alone() -> dict[str, str]:
                return waiting_page.left_alone(config, MealieClient(config.mealie_url, config.token, timeout=5, retries=0))

            def foods() -> list[str]:
                return waiting_page.food_choices(config, MealieClient(config.mealie_url, config.token, timeout=5, retries=0))
            view = waiting_page.build(
                site.data_dir, config, left_alone=left_alone, foods=foods, kind=kind, shown=shown, outdated=site.outdated, versions=known.versions(), kinds=kinds, no_idea=known.ai_failed_list if config.ai_on else (), first=again.about["id"] if again else "",
                at=lambda t: home.day_and_time(t, now, site.tz or timezone.utc),
                link=lambda slug: home.recipe_link(mealie, group, slug))
        except Exception as exc:  # any shape of damage in a file
            log.error("The waiting list can't be shown", exc_info=exc)
            view = None
        return render_template("waiting.html", title="Waiting for you", view=view, kind=kind, shown=shown, note=note,
                               more=shown + waiting_page.SHOWN, confirm=confirm, again=again, held=held, held_ids={j.about["id"] for j in held},
                               all=all_of, ai_on=config.ai_on, dry_run=config.dry_run,
                               dry_kinds=[k for k, part in waiting_page.PART.items() if part in config.dry_parts], dry_parts=shown_as("DRY_RUN_PARTS", config.dry_run_parts))

    # --- easy to follow -------------------------------------------------------------------------

    @app.route("/easy", methods=["GET", "POST"])
    def easy_page():
        config = g.config
        need(APPROVE in g.can)
        if not config.easy:
            abort(404)
        if request.method == "POST":
            do = request.form.get("do")
            try:
                if do == "stop":
                    site.stop_easy()
                else:
                    site.jobs.forget(easy_pages.JOB)
                    if do == "make":
                        site.make_easy(config, request.form.get("id", ""), request.form.get("name", ""))
                    elif do == "older":
                        site.easy_older(config)
            except Refused as exc:
                g.person.note = {"text": str(exc), "lines": [], "bad": True}
            return redirect(url_for("easy_page"), 303)
        note, g.person.note = g.person.note, None
        find = request.args.get("find", "").strip()[:easy_pages.FIND_MAX]
        recipes, count, job = [], None, site.jobs.of(easy_pages.JOB)
        try:
            store = easy.EasyStore(site.data_dir)
            client = MealieClient(config.mealie_url, config.token, leave_alone=config.leave_alone_tags)
            if find:
                recipes = easy_pages.found(config, client, store, find)
            if "count" in request.args and not (job and job.running):
                count = easy_pages.counted(config, client, store)
        except HttpError as exc:
            note = {"text": site._mealie_trouble(exc), "lines": [], "bad": True}
        return render_template("easy.html", title="Easy to follow", note=note, find=find, recipes=recipes, count=count,
                               copies=easy_pages.copies(easy.EasyStore(site.data_dir), site.data_dir),
                               job=job, outcome=easy_pages.outcome(job, easy.EasyStore(site.data_dir)),
                               busy=site.jobs.busy(), ai_on=config.ai_on, may_wait=APPROVE in g.can,
                               find_max=easy_pages.FIND_MAX)

    # --- one recipe, from the button in Mealie --------------------------------------------------

    @app.route("/recipe/<uuid:recipe_id>", methods=["GET", "POST"])
    def recipe_page(recipe_id):
        """Opening it starts nothing: any web site can link to it."""
        config, rid = g.config, str(recipe_id)
        need(APPROVE in g.can)
        if request.method == "POST" and "archive" in request.form:
            inside, seen = request.form.get("inside") == "yes", request.form.get("seen", "")
            if request.form["archive"] == "yes":
                g.person.note = site.archive(config, rid, inside, seen)
            else:
                try:
                    client = MealieClient(config.mealie_url, config.token, leave_alone=config.leave_alone_tags)
                    return render_template("recipe.html", title="Archive", move=recipe_pages.move_question(config, client, rid, inside, seen), dry_run=config.dry_run)
                except (waiting_page.CantDo, HttpError) as exc:
                    g.person.note = refusal(exc)
            return redirect(url_for("recipe_page", recipe_id=rid), 303)
        if request.method == "POST" and request.form.get("do") == "stop":
            site.stop_job(recipe_pages.JOB, rid)
            return redirect(url_for("recipe_page", recipe_id=rid), 303)
        if request.method == "POST":
            site.jobs.forget(recipe_pages.JOB)  # its outcome has been read by now
            try:
                site.ask_about(config, request.form.get("kind", ""), rid)
            except Refused as exc:
                g.person.note = {"text": str(exc), "lines": [], "bad": True}
            return redirect(url_for("recipe_page", recipe_id=rid), 303)
        note, g.person.note = g.person.note, None
        job, status, recipe, why = site.jobs.of(recipe_pages.JOB, rid), 200, None, server.question(config.data_dir)
        try:
            recipe = None if why else recipe_pages.read(MealieClient(config.mealie_url, config.token, leave_alone=config.leave_alone_tags), rid)
            if recipe:
                why = recipe_pages.why_not(config, recipe, recipe_pages.left_as_is(config, recipe))
            elif not why:
                why, status = recipe_pages.GONE, 404
        except HttpError as exc:
            why, status = site._mealie_trouble(exc), 503
        return render_template("recipe.html", title="Ask about a recipe", note=note, name=recipe["name"] if recipe else "", why=why,
                               link=home.recipe_link(site.mealie_link(config, g.near), site.connection(config).get("groupSlug") or "", recipe["slug"]) if recipe else "",
                               rows=recipe_pages.rows(config, rid) if recipe and not why else [], job=job, outcome=recipe_pages.outcome(config, job),
                               busy=site.jobs.busy(), ai_on=config.ai_on, archive=recipe_pages.archive_card(config, recipe) if recipe else None,
                               bad_import=bool(recipe) and not server.question(config.data_dir) and repair_page.looks_wrong(config, recipe), recipe_id=rid,
                               no_percents=no_percents(recipe, MeasureSettings.of(config)) if recipe and not why else ""), status

    def backup_wanted(label: str) -> bool:
        """Was it a button of parts.backup_offer? Then the question is asked again: a backup never starts what comes after it."""
        if request.form.get("backup") == "now":
            need(g.person.admin)
            site.backup_mealie_now(g.config, label)  # (one that is being made already is fine too)
        return "backup" in request.form

    def may_read_event(event: dict) -> bool:
        return may_read(event, g.can, g.person.admin)

    # --- history --------------------------------------------------------------------------------

    @app.route("/history", methods=["GET", "POST"])
    def history():
        config, ask, status = g.config, None, 200
        kind, shown = kind_and_shown(history_page.FILTERS)
        find = request.values.get("find", "").strip()[:history_page.FIND_MAX]
        place = {"kind": kind or None, "find": find or None, "show": shown if shown > waiting_page.SHOWN else None}
        if request.method == "POST":
            need(UNDO in g.can)
            do, change = request.form.get("do"), request.form.get("id", "")
            try:
                if do == "ask":
                    ask = history_page.question(site.data_dir, change)
                elif do == "undo":
                    try:
                        g.person.note = site.undo(config, change, request.form.get("force") == "yes")
                    except history_page.NeedsForce:
                        ask, status = history_page.question(site.data_dir, change, edited=True), 409
            except waiting_page.CantDo as exc:
                g.person.note = {"text": str(exc), "lines": [], "bad": True}
            if ask is None:
                return redirect(url_for("history", **place), 303)
        note, g.person.note = g.person.note, None
        mealie, group, now = site.mealie_link(config, g.near), site.connection(config).get("groupSlug") or "", site.now()
        try:
            view = None if ask else history_page.build(
                site.data_dir, kind=kind, find=find, shown=shown, at=lambda t: home.day_and_time(t, now, site.tz or timezone.utc),
                link=lambda slug: home.recipe_link(mealie, group, slug), may_undo=UNDO in g.can, sees=may_read_event)
        except Exception as exc:  # any shape of damage in a file
            log.error("The history can't be shown", exc_info=exc)
            view = None
        return render_template("history.html", title="History", view=view, ask=ask, note=note, kind=kind, find=find,
                               shown=shown, place=place, more={**place, "show": shown + waiting_page.SHOWN},
                               find_max=history_page.FIND_MAX, dry_run=config.dry_run), status

    @app.get("/history/file")
    def history_file():
        """What the History page holds for this filter and search, as a file."""
        kind, find = kind_and_shown(history_page.FILTERS)[0], request.args.get("find", "").strip()[:history_page.FIND_MAX]
        form = "json" if request.args.get("type") == "json" else "csv"
        try:
            size, pieces = history_page.as_file(site.data_dir, form, kind=kind, find=find,
                                                at=lambda t: show_time(t, site.tz or timezone.utc), sees=may_read_event)
        except Exception as exc:  # any shape of damage in a file
            log.error("The history can't be written to a file", exc_info=exc)
            return message("No file", "The history can't be read. The log says more.", 500)
        name = f"companion-history-{site.now().astimezone(site.tz or timezone.utc):%Y-%m-%d}.{form}"
        return Response(pieces, content_type="application/json" if form == "json" else "text/csv; charset=utf-8",
                        headers={"Content-Disposition": f'attachment; filename="{name}"', "Content-Length": str(size)})

    # --- my notifications -------------------------------------------------------------------------

    def day_and_time(text: str) -> str:
        return home.day_and_time(text, site.now(), site.tz or timezone.utc)

    @app.route("/my-notifications", methods=["GET", "POST"])
    def my_notifications():
        """Only ever about the person who is signed in: there is no name or id in the address or the form."""
        config, me = g.config, g.person
        if not config.notify_people:
            return message("Switched off", "A household admin has switched off messages for everyone, under Settings, "
                           "Notifications.", 403)
        typed, errors, problem, status = None, {}, "", 200
        if request.method == "POST":
            do, seen = request.form.get("do"), request.form.get("seen", "")
            try:
                if do == "save":
                    typed, errors = my_page.read_form(request.form, g.can, me.admin)
                    if not errors:
                        site.save_mine(me, typed, seen)
                        said("Saved.")
                    status = 400 if errors else 200
                elif do == "address":
                    site.my_address(config, me, request.form.get("address", ""), seen)
                    said("Saved. Send a test to see if it arrives.")
                elif do == "make":
                    me.note = {"topic": site.my_topic(config, me, seen)}
                elif do == "show":
                    me.note = {"topic": site.show_topic(me)}
                elif do == "remove":
                    site.save_mine(me, {"url": ""}, seen)
                    said("Your address is removed. You get no more messages.")
                elif do == "test":
                    why = site.test_mine(config, me)
                    said(f"Not sent: {why}." if why else "Sent. It should be on your phone in a few seconds.", bad=bool(why))
            except Refused as exc:
                problem, status, typed = str(exc), exc.status, typed if exc.status == 400 else None
            if status == 200:
                return redirect(url_for("my_notifications"), 303)
        note, me.note = me.note, None
        topic = (note or {}).get("topic", "")
        mine, state = site.mine(me.user_id)
        return render_template("my_notifications.html", title="My notifications", note=None if topic else note, topic=topic,
                               problem=problem, my=my_page.view(mine, state, can=g.can, admin=me.admin, at=day_and_time,
                                                                servers=config.notify_servers, typed=typed, errors=errors)), status

    # --- settings -------------------------------------------------------------------------------

    @app.get("/settings")
    def settings():
        base = g.config.public_address.rstrip("/") or f"{'https' if g.https else 'http'}://{request.host}"
        return render_template("settings_list.html", title="Settings", button_address=base + "/recipe/${id}", items=[
            {**m, "url": url_for("settings_group", slug=m["slug"])} for m in settings_page.menu_for(g.person.admin)]
            + ([{"name": "Access keys", "part": settings_page.ACCESS,
                 "about": "Let a home dashboard, Home Assistant or a script read Companion.",
                 "url": url_for("access_keys")},
                {"name": "Backup", "part": settings_page.ACCESS, "about": "Keep a copy of how Companion is set up, or put one back.",
                 "url": url_for("backup_page")}] if g.person.admin else [])
            + [{"name": "Version", "part": "About", "about": "What you run, whether it is the latest, and what is new.",
                "url": url_for("version_page")}])

    @app.route("/settings/<slug>", methods=["GET", "POST"])
    def settings_group(slug: str):
        group = settings_page.SLUGS.get(slug)
        if group is None:
            abort(404)
        need(g.person.admin or group not in settings_page.ADMIN_GROUPS)
        config, typed, errors, problems, status, confirm, ends = g.config, None, {}, [], 200, "", ""
        off: dict = {}
        form, models, tested = request.form.to_dict(), {}, {}
        form.update({o.key: ", ".join(filter(None, request.form.getlist(o.key))) for o in OPTIONS if o.kind in settings_page.MANY and o.key in form})
        if slug == "ai" and form.get("pick_model"):  # chosen from the list of models, not typed
            form["AI_MODEL"] = form["pick_model"]
        if slug == "ai" and form.get("do") == "models":
            typed, changes = settings_page.read_form(group, form, config, g.person.admin)
            models = ai_page.models(config, typed, {k: v for k, v in changes.items() if k == "AI_API_KEY"}, site.make_ai)
            g.seen = form.get("seen", "")  # saving is still about the settings this form was made from
        elif slug == "ai" and form.get("do") == "helper":
            need(g.person.admin)
            typed, changes = settings_page.read_form(group, form, config, g.person.admin)
            tested = ai_page.test_helper(config, changes, site.ai_helper)
            g.seen = form.get("seen", "")
        elif request.method == "POST":
            typed, changes = settings_page.read_form(group, form, config, g.person.admin)
            if not changes:
                return redirect(url_for("settings_group", slug=slug), 303)
            asks = ("dry-run" if changes.get("DRY_RUN") == "false" else
                    "parts" if (ends := settings_page.dry_run_ends(config, changes)) else
                    "older" if changes.get("BACKFILL") == "true" and not config.dry_run else
                    "names" if site.rename_question(config, changes) else "")  # from here on it changes many recipes
            if asks and (backup_wanted({"older": "Before older recipes", "names": "Before renaming foods"}.get(asks, "Before turning the dry run off"))
                         or request.form.get("confirm") != "yes"):
                confirm = asks
                off = settings_page.dry_run_off(config, changes) if asks == "dry-run" else {}
            elif "PUBLIC_ADDRESS" in changes and not host_allowed(request.host, changes["PUBLIC_ADDRESS"]):
                errors, status = {"PUBLIC_ADDRESS": "You opened this page with this address, so changing it would "
                                  "lock you out. Open Companion with your server's IP address first."}, 400
            else:
                # changing recipes by itself needs a backup: it is switched on with it
                backup_too = changes.get("EASY_SYNC") == "auto" and config.mealie_backup == "off"
                if backup_too:
                    changes["MEALIE_BACKUP"] = "daily"
                try:
                    site.save_settings(changes, request.form.get("seen", ""))
                    return redirect(url_for("settings_group", slug=slug, saved=1, backup=1 if backup_too else None), 303)
                except SettingsChanged:
                    config, typed, status = site.config(), None, 409
                    g.seen = site.mark()
                    problems = ["Not saved: the settings were changed somewhere else in the meantime. These are the "
                                "new ones. Make your change again."]
                except ConfigError as exc:
                    errors, problems = settings_page.by_field(group, exc.problems)
                    status = 400
                except Refused as exc:
                    problems, status = [str(exc)], exc.status
        return render_template(
            "settings.html", title=settings_page.NAMES.get(group, group), slug=slug, about=settings_page.ABOUT[group], no_ai_needed=settings_page.needs_no_ai(group),
            fields=settings_page.fields(group, config, typed=typed, errors=errors, admin=g.person.admin, notes={
                "UNDO_DAYS": settings_page.about_undo(config.undo_days, site.undo_size())} if slug == "running" else ai_page.notes(config, site.ai_helper if g.person.admin else None, day_and_time) if slug == "ai" else None,
                people=site.people_to_choose(config) if slug == "running" else None), models=models, tested=tested, problems=problems, seen=g.seen, idle=settings_page.nothing_added(config) if slug == "measurements" else "",
            mealie_url=config.mealie_url if slug == "mealie" else "", confirm=confirm, renames=site.rename_question(config, changes) if confirm else "", dry_names=config.part("ingredients").dry_run, off=off, preview=preview_page.safe_summary(config, off["measurements"]) if off.get("ingredients") else None,
            offer=site.backup_offer(config, day_and_time) if confirm else None, ends=ends,
            saved="saved" in request.args and request.method == "GET", backup_on="backup" in request.args), status

    # --- version and release notes ----------------------------------------------------------------------

    @app.route("/version", methods=["GET", "POST"])
    def version_page():
        if request.method == "POST":
            site.look_for_update(by_hand=True)
            return redirect(url_for("version_page"), 303)
        return render_template("version.html", title="Version", v=version_view.view(
            site.updates.build, site.update_found(g.config), site.updates.notes(), on=g.config.update_check,
            at=lambda t: day_and_time(iso(t))))

    # --- access keys (admins only: not in NEEDS) ------------------------------------------------------

    @app.route("/access-keys", methods=["GET", "POST"])
    def access_keys():
        problem, status, draft = "", 200, None
        if request.method == "POST":
            do, kid = request.form.get("do"), request.form.get("id", "")
            name, can, outside = request.form.get("name", ""), request.form.getlist("can"), request.form.get("outside") == "yes"
            try:
                if do == "remove":
                    said(f"The key {site.remove_key(kid)} is removed. It does not work any more.")
                elif do == "save":
                    said(f"Saved. It counts for {site.save_key(kid, name, can, outside, request.form.get('seen', ''))} from now on.")
                elif do == "make":
                    name, text = site.make_key(name, can, outside)
                    g.person.note = {"text": "", "lines": [], "bad": False, "key": text, "name": name}
                return redirect(url_for("access_keys"), 303)
            except keys.KeyChanged as exc:
                said(str(exc), bad=True)
                return redirect(url_for("access_keys"), 303)
            except keys.KeyProblem as exc:  # keep what was typed
                problem, status, draft = str(exc), 400, {"id": kid if do == "save" else "", "name": name, "can": can,
                                                         "outside": outside}
        note, g.person.note = g.person.note, None
        made = note if note and note.get("key") else None
        rows = [{"id": k.id, "name": k.name, "can": k.can, "outside": k.outside, "seen": k.mark, "by": k.made_by,
                 "made": day_and_time(k.made_at), "last": day_and_time(k.last_at) if k.last_at else "",
                 **({**draft, "title": k.name, "open": True} if draft and draft["id"] == k.id else {"title": k.name})}
                for k in sorted(site.keys.load().values(), key=lambda k: k.name.casefold())]
        return render_template(
            "access_keys.html", title="Access keys", note=None if made else note, made=made, problem=problem, rows=rows,
            new=draft if draft and not draft["id"] else {"name": "", "can": (), "outside": False},
            tasks=[{"key": k, "name": name, "help": text} for k, (name, text) in keys.TASKS.items()],
            per_day=keys.ASK_PER_DAY, address=f"{'https' if g.https else 'http'}://{request.host}"), status

    @app.errorhandler(keys.KeysDamaged)
    def keys_damaged(exc: keys.KeysDamaged):
        log.error("%s. No access key works until it is right again", exc)
        return message("The list of access keys can't be read", "The file access_keys.json in Companion's data folder is "
                       "damaged. No key works until it is repaired or removed. Removing it removes all keys.", 500)

    # --- backup (admins only: not in NEEDS) -----------------------------------------------------------

    @app.route(backup.PATH, methods=["GET", "POST"])
    def backup_page():
        me, config = g.person, g.config

        def plan():
            return site.plan_restore(config, me.backup, lambda address: host_allowed(request.host, address))
        if request.method == "POST":
            do = request.form.get("do")
            try:
                if do == "look":
                    sent = request.files.get("file")
                    if not sent or not sent.filename:
                        raise backup.BadBackup("Choose a file first.")
                    sent = backup.read(sent.read(backup.MAX_BYTES + 1))
                    site.plan_restore(config, sent, lambda address: host_allowed(request.host, address))
                    me.backup = sent  # only now: the page plans again each time, and must never fail on a file that is kept
                elif do == "cancel":
                    me.backup = None
                elif do == "mealie-now":
                    if not site.backup_mealie_now(config, request.form.get("label", "")):
                        said(mealie_backup.BUSY, bad=True)
                elif do == "mealie-check":
                    if not site.check_mealie_backup(config, request.form.get("name", "")):
                        said(mealie_backup.BUSY, bad=True)
                elif do == "restore" and me.backup is not None:
                    todo, seen = plan()
                    parts = set(request.form.getlist("part")) & set(todo.lines)
                    if seen != request.form.get("seen"):
                        said("Nothing was changed: something was changed in the meantime. Please look again.", bad=True)
                    elif not parts:
                        said("Nothing was changed: choose at least one part.", bad=True)
                    else:
                        kept = site.restore(config, todo, parts)
                        me.backup = None
                        me.note = {"text": f"Restored: {', '.join(backup.NAMES[p] for p in backup.PARTS if p in parts)}.", "bad": False,
                                   "lines": [f"How it was before is saved as {kept} in Companion's data folder. You can restore "
                                             "that file in the same way."]}
            except (backup.BadBackup, Refused) as exc:
                said(str(exc), bad=True)
            return redirect(url_for("backup_page"), 303)
        note, me.note = me.note, None
        job = site.backup_jobs.of("mealie")
        if job and not job.running:
            note = {"text": job.error or job.result, "lines": [], "bad": bool(job.error)}
            site.backup_jobs.forget("mealie")
        todo, seen = plan() if me.backup is not None else (None, "")
        mealie = site.mealie_backups(config)
        mealie.update(last=day_and_time(mealie["last"]) if mealie["last"] else "",
                      next=day_and_time(mealie["next"]) if mealie["next"] else "",
                      made=[{**m, "at": day_and_time(m["at"])} for m in mealie["made"]])
        if job and job.error:
            mealie["problem"] = ""  # the message above says it already; after a reload this line does
        return render_template(
            "backup.html", title="Backup", note=note, mealie=mealie, left_out="" if todo else site.left_out_of_backup(), plan=todo, seen=seen, renames=site.rename_question(config, todo.food_names, todo.originals.after() if todo.originals else None) if todo else "", made=day_and_time(todo.made_at) if todo else "",
            rows=[{"id": p, "name": backup.NAMES[p], "lines": todo.lines.get(p), "problems": todo.problems.get(p),
                   "on": not (todo.other_mealie and p in (backup.PEOPLE, backup.MESSAGES) or p == backup.ORIGINALS_HERE)}
                   for p in backup.PARTS if p in todo.lines or p in todo.problems] if todo else [])

    @app.get("/backup/file")
    def backup_file():
        name, text = site.make_backup(g.config)
        return Response(text, mimetype="application/json", headers={
            "Content-Disposition": f'attachment; filename="{name}"', "Cache-Control": "no-store"})

    # --- tags ---------------------------------------------------------------------------------------

    CHANGED = "Not saved: the tags were changed somewhere else in the meantime. These are the new ones. Make your change again."

    def just(what: str) -> bool:
        return what in request.args and request.method == "GET"

    def tags_view(template: str, page: str, status: int = 200, **values):
        about = next(m for m in tags_page.MENU if m["page"] == page)
        return render_template(template, title=about["name"], about=about["about"], **values), status

    @app.get("/tags")
    def tags():
        return render_template("settings_list.html", title="Tags",
                               items=[{**m, "url": url_for(m["page"])} for m in tags_page.MENU])

    @app.route("/tags/options", methods=["GET", "POST"])
    def tags_options():
        """AI_TAGS and TAG_CLEANUP from settings.yml, with the options of tags.yml."""
        config, typed, errors, problems, status = g.config, None, {}, [], 200
        tag_typed, tag_errors = None, {}
        tags, seen = site.tags()
        if request.method == "POST":
            typed, changes = settings_page.read_form(TAGS, request.form, config)
            if DELETE_TAGS not in g.can and "TIDY_WITHOUT_AI_TAGS" not in request.form:  # their page does not have this switch, which looks like off
                changes.pop("TIDY_WITHOUT_AI_TAGS", None)
            need(not {"TAG_CLEANUP", "TIDY_WITHOUT_AI_TAGS"} & set(changes) or DELETE_TAGS in g.can)  # it can delete tags without asking
            tag_typed = tags_page.read_options(request.form)
            try:
                after = tags_page.with_options(tags, tag_typed)
                if request.form.get("seen_tags", "") != seen:
                    raise SettingsChanged(CHANGED)
                if changes:
                    site.save_settings(changes, request.form.get("seen", ""))
                if after != tags:
                    site.save_tags(lambda now: tags_page.with_options(now, tag_typed), seen)
                return redirect(url_for("tags_options", saved=1), 303)
            except SettingsChanged:
                config, typed, tag_typed, problems, status = site.config(), None, None, [CHANGED], 409
                g.seen = site.mark()
                tags, seen = site.tags()
            except TagSettingsError as exc:
                (tag_errors, problems), status = tags_page.by_option(exc.problems), 400
            except ConfigError as exc:
                (errors, problems), status = settings_page.by_field(TAGS, exc.problems), 400
            except Refused as exc:
                problems, status = [str(exc)], exc.status
        fields = ([f for f in settings_page.fields(TAGS, config, typed=typed, errors=errors)
                   if f["key"] not in ("TAG_CLEANUP", "TIDY_WITHOUT_AI_TAGS") or DELETE_TAGS in g.can]
                  + tags_page.option_fields(tags, typed=tag_typed, errors=tag_errors))
        for f in fields:
            f["part"] = "Tags already in Mealie" if f["key"] in tags_page.TIDYING else "New recipes"
        fields.sort(key=lambda f: f["key"] in tags_page.TIDYING)
        return tags_view("settings.html", "tags_options", status, fields=fields, problems=problems, seen=g.seen,
                         seen_tags=seen, saved=just("saved"))

    @app.route("/tags/list", methods=["GET", "POST"])
    def tags_list():
        problems, status = [], 200
        if request.method == "POST":
            on = request.form.getlist("on")
            try:
                site.save_tags(lambda now: tags_page.with_switched(now, on), request.form.get("seen_tags", ""))
                return redirect(url_for("tags_list", saved=1), 303)
            except SettingsChanged:
                problems, status = [CHANGED], 409
            except TagSettingsError as exc:
                problems, status = [tags_page.in_words(p) for p in exc.problems], 400
        tags, seen = site.tags()
        return tags_view("tags_list.html", "tags_list", status, groups=tags_page.tag_groups(tags), seen_tags=seen,
                         problems=problems, saved=just("saved"))

    @app.route("/tags/custom", methods=["GET", "POST"])
    def tags_own():
        config, problem, status, draft, edited = g.config, "", 200, None, None
        if request.form.get("do") == "stop":
            site.stop_job("try")
            return redirect(url_for("tags_own"), 303)
        if request.method == "POST":
            typed, do, new = tags_page.read_own(request.form), request.form.get("do"), request.form.get("new") == "yes"
            seen = request.form.get("seen_tags", "")
            try:
                if do == "try":
                    site.try_tag(config, typed, new)
                    return redirect(url_for("tags_own"), 303)
                if do == "remove":
                    site.save_tags(lambda now: tags_page.without_own(now, typed["name"]), seen)
                else:
                    site.save_tags(lambda now: tags_page.with_own(now, typed, new=new, reserved=config.own_tags), seen)
                site.jobs.forget("try")
                return redirect(url_for("tags_own", **{"removed" if do == "remove" else "saved": 1}), 303)
            except SettingsChanged:
                problem, status = CHANGED, 409
            except tags_page.TagProblem as exc:
                problem, status = str(exc), 400
            except TagSettingsError as exc:
                problem, status = "; ".join(tags_page.in_words(p) for p in exc.problems), 400
            except Refused as exc:
                problem, status = str(exc), exc.status
            draft, edited = (typed, None) if new else (None, typed)
        tags, seen = site.tags()
        job = site.jobs.of("try")
        if job and draft is None and edited is None:  # what was tried is still in the form
            draft, edited = (job.about["tag"], None) if job.about["new"] else (None, job.about["tag"])
        own = [{**t, **(edited if edited and edited["name"] == t["name"] else {}),
                "open": bool(edited and edited["name"] == t["name"])} for t in tags_page.own_tags(tags)]
        return tags_view("tags_own.html", "tags_own", status, own=own, modes=tags_page.MODES, seen_tags=seen, job=job,
                         draft=draft or {"name": "", "meaning": "", "mode": tags_page.AUTO}, problem=problem,
                         ai_on=config.ai_on, saved=just("saved"), removed=just("removed"))

    @app.route("/tags/existing", methods=["GET", "POST"])
    def tags_existing():
        config, problem, status = g.config, "", 200
        if request.form.get("do") == "stop":
            site.stop_job("sort")
            return redirect(url_for("tags_existing"), 303)
        tags, seen = site.tags()
        rows = tags_page.rows(tags, sorting_notes(site.data_dir))
        if request.method == "POST":
            do = request.form.get("do")
            try:
                if do == "sort":
                    site.sort_tags(config)
                    return redirect(url_for("tags_existing"), 303)
                if request.form.get("seen_tags", "") != seen:
                    raise SettingsChanged(CHANGED)
                rows = tags_page.read_rows(rows, request.form)
                site.save_tags(lambda now: tags_page.with_rows(now, rows, reviewed=do == "reviewed"), seen)
                site.jobs.forget("sort")
                return redirect(url_for("tags_existing", saved=1), 303)
            except SettingsChanged:
                problem, status = CHANGED, 409
                tags, seen = site.tags()
                rows = tags_page.rows(tags, sorting_notes(site.data_dir))
            except tags_page.TagProblem as exc:
                problem, status = str(exc), 400
            except TagSettingsError as exc:
                problem, status = "; ".join(tags_page.in_words(p) for p in exc.problems), 400
            except Refused as exc:
                problem, status = str(exc), exc.status
        notes = sorting_notes(site.data_dir)
        return tags_view("tags_existing.html", "tags_existing", status, state=tags.sorting, sections=tags_page.sections(rows),
                         without_ai=notes.get("withoutAi") is True, left=notes.get("leftAlone") or [],
                         names=[*tags.vocabulary(), *(r["name"] for r in rows if r["do"] == "leave" and r["kind"] == "tag")],
                         courses=[*tags.category_choices(), *(r["name"] for r in rows if r["do"] == "leave" and r["kind"] == "category")],
                         job=site.jobs.of("sort"), seen_tags=seen, problem=problem, ai_on=config.ai_on,
                         tidies=config.ai_tags or config.tidy_without_ai_tags, cleanup=config.tag_cleanup, dry_run="tags" in config.dry_parts, saved=just("saved"))

    # --- people (admins only: not in NEEDS) ----------------------------------------------------------

    def people_view(template: str, page: str, title: str = "", status: int = 200, **values):
        """``values`` are made from users.json by the caller; this adds what every People page has."""
        about = next(m for m in people_page.MENU if m["page"] == page)
        note, g.person.note = g.person.note, None
        return render_template(template, title=title or about["name"], about=about["about"], note=note, **values), status

    def said(text: str, bad: bool = False) -> None:
        g.person.note = {"text": text, "lines": [], "bad": bad}

    @app.errorhandler(PeopleDamaged)
    def people_damaged(exc: PeopleDamaged):
        log.error("%s. Only admins can use the web page until it is right again", exc)
        return message("The list of people can't be read", "The file users.json in Companion's data folder is damaged. "
                       "Until it is repaired or removed, only Mealie admins can use Companion. Removing it starts "
                       "with an empty list.", 500)

    @app.route("/people", methods=["GET", "POST"])
    def people():
        if request.method == "POST":
            try:
                name = site.change_people("another start group for new people",
                                          lambda p: p.start_in(request.form.get("start", "")))
                said(f"Saved. New people start in {name}.")
            except PeopleError as exc:
                said(str(exc), bad=True)
            return redirect(url_for("people"), 303)
        data, now = site.people.load(), site.now()
        return people_view("people.html", "people", groups=people_page.groups(data), start=data["newPeople"],
                           rows=people_page.everyone(data, lambda t: home.day_and_time(t, now, site.tz or timezone.utc),
                                                     g.person.user_id))

    @app.route("/people/person/<user_id>", methods=["GET", "POST"])
    def person(user_id: str):
        data, confirm, status = site.people.load(), False, 200
        if user_id not in data["people"]:
            said("That person is not on the list any more.", bad=True)
            return redirect(url_for("people"), 303)
        name = data["people"][user_id]["name"]
        if request.method == "POST":
            do, seen = request.form.get("do"), request.form.get("seen", "")
            try:
                if do == "no-messages":
                    site.no_messages(user_id)
                    said(f"The address is removed. {name} gets no more messages, until they set up a new one.")
                    return redirect(url_for("person", user_id=user_id), 303)
                if do == "forget" and request.form.get("confirm") != "yes":
                    confirm = True
                elif do == "forget":
                    site.change_people(f"{name} taken off the list", lambda p: p.forget(user_id, seen))
                    site.sign_out_everywhere(user_id)
                    site.no_messages(user_id)
                    if user_id == g.person.user_id:
                        return redirect(url_for("sign_in"), 303)
                    said(f"{name} is off the list.")
                    return redirect(url_for("people"), 303)
                else:
                    own = {} if do == "same" else people_page.read_own(request.form)
                    site.change_people(f"{name} has other rights", lambda p: p.save_person(
                        user_id, request.form.get("group", NO_ACCESS), own, seen))
                    said("Saved. It counts from now on.")
                    return redirect(url_for("person", user_id=user_id), 303)
            except PeopleChanged as exc:
                said(str(exc), bad=True)
                data, status = site.people.load(), 409
                if user_id not in data["people"]:
                    return redirect(url_for("people"), 303)
        return people_view("person.html", "people", name, status, messages=my_page.for_admin(
            *site.mine(user_id, strict=False), at=day_and_time), who=people_page.one_person(data, user_id),
                           groups=people_page.groups(data), confirm=confirm)

    @app.route("/people/groups", methods=["GET", "POST"])
    def people_groups():
        confirm, draft, problem, status = "", None, "", 200
        if request.method == "POST":
            do, gid, seen = (request.form.get(k, "") for k in ("do", "id", "seen"))
            name, can = request.form.get("name", ""), request.form.getlist("can")
            try:
                if do == "delete" and request.form.get("confirm") != "yes":
                    confirm = gid
                elif do == "delete":
                    old, moved = site.change_people("a group deleted", lambda p: p.delete_group(gid, seen))
                    said(f"{old} is deleted." + (f" {moved} {'person is' if moved == 1 else 'people are'} in No access "
                                                 "now." if moved else ""))
                    return redirect(url_for("people_groups"), 303)
                else:
                    site.change_people("a group saved", lambda p: p.save_group(gid, name, can, seen))
                    said("Saved. It counts from now on." if gid else f"{' '.join(name.split())} is added.")
                    return redirect(url_for("people_groups"), 303)
            except PeopleChanged as exc:
                problem, status = str(exc), 409
            except PeopleError as exc:  # keep what was typed
                problem, status, draft = str(exc), 400, {"id": gid, "name": name, "can": can, "open": True}
        data = site.people.load()
        rows = people_page.groups(data)
        for row in rows:
            row["open"] = row["id"] == confirm or bool(draft and draft["id"] == row["id"])
            if draft and draft["id"] == row["id"]:
                row.update(typed=draft["name"], can=draft["can"])
        new = draft if draft and not draft["id"] else {"id": "", "name": "", "can": [SEE]}
        return people_view("people_groups.html", "people_groups", status=status, groups=rows, new=new, problem=problem,
                           confirm=confirm, permissions=people_page.permissions(), start=data["newPeople"])

    @app.errorhandler(Refused)
    def refused(exc: Refused):
        return message("That did not work", str(exc), exc.status)

    # --- for access keys --------------------------------------------------------------------------

    check_key = api.add_to(app, site)

    # --- first start ----------------------------------------------------------------------------

    @app.route("/setup", methods=["GET", "POST"])
    def setup():
        error, status = "", 200
        if request.method == "POST":
            left = site.code_limit.start("", g.visitor.address, SETUP_TRIES, SETUP_WAIT)
            if left:
                error, status = f"Too many wrong codes. Try again in {_in_words(left)}.", 429
            elif not code_matches(request.form.get("code", ""), site.setup_code):
                log.warning("Wrong setup code from %s", g.visitor.address)
                error, status = "That is not the code. Look for the newest one in the log.", 401
            else:
                site.code_limit.refund("", g.visitor.address)
                g.browser, g.new_browser = secrets.token_urlsafe(32), True
                site.allow_setup(g.browser)
                return redirect(url_for("setup_mealie"), 303)
        return render_template("setup_code.html", error=error), status

    @app.route("/setup/mealie", methods=["GET", "POST"])
    def setup_mealie():
        current = site.setup(g.browser)
        if current is None:
            return redirect(url_for("setup"))
        error, status = "", 200
        if request.method == "POST":
            try:
                site.setup_address(current, request.form.get("url", ""))
                return redirect(url_for("setup_account"), 303)
            except Refused as exc:
                error, status = str(exc), exc.status
        return render_template("setup_mealie.html", error=error, url=current["url"]), status

    @app.route("/setup/account", methods=["GET", "POST"])
    def setup_account():
        current = site.setup(g.browser)
        if current is None:
            return redirect(url_for("setup"))
        if not current["checked"]:
            return redirect(url_for("setup_mealie"))
        error, status, dry_run = "", 200, site.dry_run_first
        if request.method == "POST":
            dry_run = request.form.get("dry_run") == "on"
            try:
                site.setup_account(current, request.form, g.visitor.address)
                return redirect(url_for("sign_in", done=1), 303)
            except Refused as exc:
                error, status = str(exc), exc.status
        return render_template("setup_account.html", error=error, url=current["url"], version=current["version"],
                               untested=site.untested(current["version"]), dry_run=dry_run,
                               name=request.form.get("name", "")), status

    return app
