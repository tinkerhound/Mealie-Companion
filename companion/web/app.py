"""The pages. Every page is only for Mealie's admins, unless it is in ``OPEN`` (no sign-in needed) or in
``NEEDS`` (what someone must be allowed to do on it, see ``people.py``)."""

from __future__ import annotations

import hashlib
import secrets
from datetime import timezone
from pathlib import Path

from flask import Flask, Response, abort, g, redirect, render_template, request, url_for
from werkzeug.exceptions import HTTPException

from .. import actor
from ..config import ConfigError, SettingsChanged
from ..log import get_logger
from ..options import TAGS
from ..people import (APPROVE, DELETE_TAGS, NO_ACCESS, SEE, SETTINGS, UNDO, TAGS as CHANGE_TAGS, PeopleChanged, PeopleDamaged,
                      PeopleError)
from ..tag_sorting import sorting_notes
from ..tagsettings import TagSettingsError
from ..waiting import count_waiting
from . import history_page, home, people_page, settings_page, tags_page, waiting_page
from .guard import code_matches, host_allowed, public_host, same_origin, split_host, visitor
from .site import SETUP_TRIES, SETUP_WAIT, Refused, Site, _in_words

log = get_logger("web")

SESSION_COOKIE = "companion_session"
FORM_COOKIE = "companion_form"
THEME_COOKIE = "companion_theme"
THEMES = ("auto", "light", "dark")  # auto = as the device
YEAR = 365 * 24 * 3600
SETUP = {"setup", "setup_mealie", "setup_account"}
OPEN = {"static", "sign_in", "sign_out"} | SETUP
# One of these is enough to open the page. What its buttons need is checked there.
NEEDS = {"home_page": (SEE,), "history": (SEE,), "view": (SEE,), "waiting": (APPROVE, DELETE_TAGS),
         "settings": (SETTINGS,), "settings_group": (SETTINGS,), "tags": (CHANGE_TAGS,),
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
        if request.endpoint == "static":
            return None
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
        g.person = site.person(g.sid, config)
        if request.endpoint in OPEN:
            return None
        if g.person is None:
            return redirect(url_for("sign_in"))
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
        response.headers["Cache-Control"] = ("public, max-age=86400" if request.endpoint == "static"
                                             and response.status_code == 200 else "no-store")
        if g.get("new_browser") and request.endpoint != "static":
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
                "tags_menu": tags_page.MENU, "form_token": site.forms.make(browser), "person": g.get("person"),
                "page": request.endpoint,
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
        return render_template("message.html", title=title, text=text), status

    @app.errorhandler(HTTPException)
    def http_error(exc: HTTPException):
        title = {404: "Page not found", 405: "Page not found", 413: "Too much text"}.get(exc.code, "That did not work")
        return message(title, "There is nothing here." if exc.code in (404, 405) else
                       "Go back and try again.", exc.code or 500)

    @app.errorhandler(Exception)
    def crash(exc: Exception):
        log.error("The web page had an error on %s", request.endpoint, exc_info=exc)
        return message("Something went wrong", "The log of the container says more. Companion keeps working on "
                       "your recipes.", 500)

    # --- sign in and out --------------------------------------------------------------------

    @app.route("/sign-in", methods=["GET", "POST"])
    def sign_in():
        if g.person is not None:
            return redirect(url_for("home_page"))
        error, status, name = "", 200, ""
        if request.method == "POST":
            name = request.form.get("name", "")
            try:
                sid = site.sign_in(g.config, name, request.form.get("password", ""), g.visitor.address)
            except Refused as exc:
                error, status = str(exc), exc.status
            else:
                response = redirect(url_for("home_page"), 303)
                set_cookie(response, SESSION_COOKIE, sid, max_age=site.seconds_left(sid))
                return response
        return render_template("sign_in.html", error=error, name=name, finishing="done" in request.args), status

    @app.post("/sign-out")
    def sign_out():
        site.sessions.drop(g.sid)
        response = redirect(url_for("sign_in"), 303)
        response.delete_cookie(SESSION_COOKIE, path="/")
        return response

    @app.post("/view")
    def view():
        """Light or dark. Kept in this browser only."""
        pages = {url_for("connect"), url_for("settings"), url_for("tags"), url_for("waiting"), url_for("history"),
                 *(url_for(m["page"]) for m in (*tags_page.MENU, *people_page.MENU)),
                 *(url_for("settings_group", slug=slug) for slug in settings_page.SLUGS)}
        back = request.form.get("back", "")
        response = redirect(back if back in pages else url_for("home_page"), 303)
        if request.form.get("theme") in THEMES:
            set_cookie(response, THEME_COOKIE, request.form["theme"], max_age=YEAR)
        return response

    # --- home ---------------------------------------------------------------------------------

    @app.get("/")
    def home_page():
        config = g.config
        view = home.build(site.data_dir, config, now=site.now(), tz=site.tz, today=site.today_start(),
                          mealie=site.mealie_link(config, g.near), group=site.connection(config).get("groupSlug") or "",
                          kinds=waiting_page.kinds_for(g.can), may_undo=UNDO in g.can)
        return render_template("home.html", title="Home", connected="connected" in request.args,
                               may_decide=bool(waiting_page.kinds_for(g.can)), **view)

    @app.route("/connect", methods=["GET", "POST"])
    def connect():
        error, status = "", 200
        if request.method == "POST":
            try:
                site.connect_again(g.config, request.form, g.visitor.address)
            except Refused as exc:
                error, status = str(exc), exc.status
            else:
                return redirect(url_for("home_page", connected=1), 303)
        return render_template("connect.html", title="Connect again", error=error,
                               url=request.form.get("url", g.config.mealie_url),
                               name=request.form.get("name", "")), status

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
        confirm = None
        if request.method == "POST":
            do, item, seen = (request.form.get(k, "") for k in ("do", "id", "seen"))
            back = url_for("waiting", **({"kind": kind} if kind else {}),
                           **({"show": shown} if shown > waiting_page.SHOWN else {}))
            need((request.form.get("all", "") if do == "all" else item.partition(":")[0]) in kinds)
            for done in ("again", "all"):  # its outcome has been read by now
                site.jobs.forget(done)
            try:
                if do == "all" and request.form.get("confirm") != "yes":
                    items, seen = site.waiting_of(config, request.form.get("all", ""))
                    if not items:
                        return redirect(back, 303)
                    confirm = {"kind": items[0].kind, "seen": seen, "names": [i.title for i in items],
                               "what": waiting_page.how_many(items[0].kind, len(items))}
                elif do == "all":
                    site.approve_all(config, request.form.get("all", ""), seen)
                elif do == "again":
                    site.suggest_again(config, item)
                elif do in ("approve", "reject"):
                    chosen = request.form.getlist("on") if request.form.get("choose") == "yes" else None
                    g.person.note = site.decide(config, do, item, seen, chosen)
            except Refused as exc:
                g.person.note = {"text": str(exc), "lines": [], "bad": True}
            if confirm is None:
                return redirect(back, 303)
        note, g.person.note = g.person.note, None
        mealie, group = site.mealie_link(config, g.near), site.connection(config).get("groupSlug") or ""
        now, again = site.now(), site.jobs.of("again")
        try:
            view = waiting_page.build(
                site.data_dir, config, kind=kind, shown=shown, outdated=site.outdated, kinds=kinds, first=again.about["id"] if again else "",
                at=lambda t: home.day_and_time(t, now, site.tz or timezone.utc),
                link=lambda slug: home.recipe_link(mealie, group, slug))
        except Exception as exc:  # any shape of damage in a file
            log.error("The waiting list can't be shown", exc_info=exc)
            view = None
        return render_template("waiting.html", title="Waiting for you", view=view, kind=kind, shown=shown, note=note,
                               more=shown + waiting_page.SHOWN, confirm=confirm, again=again,
                               all=site.jobs.of("all"), ai_on=config.ai_on, dry_run=config.dry_run)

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
                link=lambda slug: home.recipe_link(mealie, group, slug), may_undo=UNDO in g.can)
        except Exception as exc:  # any shape of damage in a file
            log.error("The history can't be shown", exc_info=exc)
            view = None
        return render_template("history.html", title="History", view=view, ask=ask, note=note, kind=kind, find=find,
                               shown=shown, place=place, more={**place, "show": shown + waiting_page.SHOWN},
                               find_max=history_page.FIND_MAX, dry_run=config.dry_run), status

    # --- settings -------------------------------------------------------------------------------

    @app.get("/settings")
    def settings():
        return render_template("settings_list.html", title="Settings", items=[
            {**m, "url": url_for("settings_group", slug=m["slug"])} for m in settings_page.menu_for(g.person.admin)])

    @app.route("/settings/<slug>", methods=["GET", "POST"])
    def settings_group(slug: str):
        group = settings_page.SLUGS.get(slug)
        if group is None:
            abort(404)
        need(g.person.admin or group not in settings_page.ADMIN_GROUPS)
        config, typed, errors, problems, status, confirm = g.config, None, {}, [], 200, False
        if request.method == "POST":
            typed, changes = settings_page.read_form(group, request.form, config)
            if not changes:
                return redirect(url_for("settings_group", slug=slug), 303)
            if changes.get("DRY_RUN") == "false" and request.form.get("confirm") != "yes":
                confirm = True
            elif "PUBLIC_ADDRESS" in changes and not host_allowed(request.host, changes["PUBLIC_ADDRESS"]):
                errors, status = {"PUBLIC_ADDRESS": "You opened this page with this address, so changing it would "
                                  "lock you out. Open Companion with your server's IP address first."}, 400
            else:
                try:
                    site.save_settings(changes, request.form.get("seen", ""))
                    return redirect(url_for("settings_group", slug=slug, saved=1), 303)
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
            "settings.html", title=group, slug=slug, about=settings_page.ABOUT[group],
            fields=settings_page.fields(group, config, typed=typed, errors=errors), problems=problems, seen=g.seen,
            mealie_url=config.mealie_url if slug == "mealie" else "", confirm=confirm,
            saved="saved" in request.args and request.method == "GET"), status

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
            need("TAG_CLEANUP" not in changes or DELETE_TAGS in g.can)  # it can delete tags without asking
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
                   if f["key"] != "TAG_CLEANUP" or DELETE_TAGS in g.can]
                  + tags_page.option_fields(tags, typed=tag_typed, errors=tag_errors))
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
                    site.save_tags(lambda now: tags_page.with_own(now, typed, new=new, reserved=(
                        config.ai_tag, config.review_tag)), seen)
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
                         names=tags.vocabulary(), courses=tags.category_choices(), left=notes.get("leftAlone") or [],
                         job=site.jobs.of("sort"), seen_tags=seen, problem=problem, ai_on=config.ai_on,
                         ai_tags=config.ai_tags, cleanup=config.tag_cleanup, dry_run=config.dry_run, saved=just("saved"))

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
                if do == "forget" and request.form.get("confirm") != "yes":
                    confirm = True
                elif do == "forget":
                    site.change_people(f"{name} taken off the list", lambda p: p.forget(user_id, seen))
                    site.sessions.drop_user(user_id)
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
        return people_view("person.html", "people", name, status, who=people_page.one_person(data, user_id),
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
                problem, status, draft = str(exc), 400, {"id": gid, "name": name, "can": can}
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
