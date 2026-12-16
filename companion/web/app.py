"""The pages. Every page needs a signed-in Mealie admin, unless it is in ``OPEN``."""

from __future__ import annotations

import hashlib
import secrets
from pathlib import Path

from flask import Flask, Response, abort, g, redirect, render_template, request, url_for
from werkzeug.exceptions import HTTPException

from ..config import ConfigError, SettingsChanged
from ..log import get_logger
from . import home, settings_page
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
    app.config.update(MAX_CONTENT_LENGTH=64 * 1024, MAX_FORM_PARTS=50)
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
        g.person, g.sid = None, ""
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
        if not g.person.admin:
            return render_template("no_access.html", title="You don't have access yet"), 403
        return None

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
                "settings_menu": settings_page.MENU, "form_token": site.forms.make(browser), "person": g.get("person"), "page": request.endpoint,
                "mealie_link": site.mealie_link(config, g.near) if config and g.get("person") else "",
                "asset": lambda name: url_for("static", filename=name, v=marks[name])}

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
        pages = {url_for("connect"), url_for("settings"),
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
                          mealie=site.mealie_link(config, g.near), group=site.connection(config).get("groupSlug") or "")
        return render_template("home.html", title="Home", connected="connected" in request.args, **view)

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

    # --- settings -------------------------------------------------------------------------------

    @app.get("/settings")
    def settings():
        return render_template("settings_list.html", title="Settings")

    @app.route("/settings/<slug>", methods=["GET", "POST"])
    def settings_group(slug: str):
        group = settings_page.SLUGS.get(slug)
        if group is None:
            abort(404)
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
            "settings.html", title="Settings", slug=slug, group=group, about=settings_page.ABOUT[group],
            fields=settings_page.fields(group, config, typed=typed, errors=errors), problems=problems, seen=g.seen,
            mealie_url=config.mealie_url if slug == "mealie" else "", confirm=confirm,
            saved="saved" in request.args and request.method == "GET"), status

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
