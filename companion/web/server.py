"""Starts and stops the web server, in its own threads beside the recipe loop."""

from __future__ import annotations

import copy
import threading
from typing import Mapping

from .. import backup
from ..log import get_logger, route_library_logger
from . import import_page
from .site import Site

log = get_logger("web")

DEFAULT_PORT = 9926
MAX_BODY = 64 * 1024
RENEW_EVERY = 300  # seconds between two looks at the remembered sign-ins


def web_port(env: Mapping[str, str]) -> int | None:
    """WEB_PORT, a Docker setting because it is needed before the settings can be read.
    None = no web page. Raises ValueError with a message for the owner."""
    raw = (env.get("WEB_PORT") or "").strip().lower()
    if not raw:
        return DEFAULT_PORT
    if raw in ("0", "off", "false", "no"):
        return None
    if not raw.isdecimal() or not 1 <= int(raw) <= 65535:
        raise ValueError(f"WEB_PORT must be a port number (1 to 65535) or off, got {raw!r}")
    return int(raw)


class WebServer:
    def __init__(self, site: Site, port: int, host: str = "0.0.0.0"):
        from waitress import create_server
        from waitress.channel import HTTPChannel
        from waitress.parser import HTTPRequestParser
        from waitress.utilities import RequestEntityTooLarge
        from werkzeug.http import parse_cookie

        from .app import SESSION_COOKIE, create_app

        class Parser(HTTPRequestParser):
            """MAX_BODY for everything, but room for files on the one page that takes them, for who may use it. Decided when the headers are in,
            before the rest is read."""

            def parse_header(self, header_plus):
                super().parse_header(header_plus)
                if self.command == "POST" and self.path == import_page.PATH and site.may_send_files(
                        parse_cookie(self.headers.get("COOKIE", "")).get(SESSION_COOKIE, "")):
                    self.adj = copy.copy(self.adj)
                    self.adj.max_request_body_size = import_page.MAX_BODY
                elif self.command == "POST" and self.path == backup.PATH and site.may_send_backup(
                        parse_cookie(self.headers.get("COOKIE", "")).get(SESSION_COOKIE, "")):
                    self.adj = copy.copy(self.adj)
                    self.adj.max_request_body_size = backup.MAX_BODY

            def received(self, data):
                used = super().received(data)
                if isinstance(self.error, RequestEntityTooLarge) and self.adj.max_request_body_size == import_page.MAX_BODY:
                    self.error.body = import_page.TOO_MUCH
                return used

        class Channel(HTTPChannel):
            parser_class = Parser

        for name in ("waitress", "waitress.queue"):
            route_library_logger(name, "ERROR")
        self.site = site
        self._server = create_server(
            create_app(site), host=host, port=port, threads=6, ident=None, connection_limit=100,
            channel_timeout=30, max_request_header_size=32 * 1024, max_request_body_size=MAX_BODY,
            # guard.visitor reads the forwarding headers itself: TRUSTED_PROXY can change while running.
            clear_untrusted_proxy_headers=False)
        self._server.channel_class = Channel
        self.port = int(self._server.effective_port)
        self._stopping = False
        self._thread = threading.Thread(target=self._run, name="web", daemon=True)
        self._thread.start()
        self._stop = threading.Event()
        threading.Thread(target=self._renew, name="web-sign-ins", daemon=True).start()

    def _run(self) -> None:
        try:
            self._server.run()
        except Exception:  # the recipe loop goes on without the page
            if self._stopping:  # stop() closes the socket while the server still waits on it
                return
            log.exception("The web page stopped. Restart the container to get it back")

    def _renew(self) -> None:
        self._look_for_update()  # so that the page is right soon after an update
        self._clean_files()
        while not self._stop.wait(RENEW_EVERY):
            try:
                self.site.renew_sign_ins()
            except Exception:  # try again next time
                log.exception("Renewing the remembered sign-ins failed")
            self._look_for_update()
            self._clean_files()

    def _clean_files(self) -> None:
        try:
            self.site.clean_files()
        except Exception:
            log.exception("Deleting old files of Import files failed")

    def _look_for_update(self) -> None:
        try:
            self.site.look_for_update()  # knows itself when it is time to
        except Exception:
            log.exception("Looking for a newer version failed")

    def stop(self) -> None:
        self._stopping = True
        self._stop.set()
        try:
            self._server.close()
            self._server.task_dispatcher.shutdown(timeout=2)
        except Exception as exc:  # we are stopping anyway
            log.debug("Stopping the web page: %s", exc)


def start_web(site: Site, port: int | None) -> WebServer | None:
    """The running web page, or None (switched off, or it could not start: the log says why)."""
    if port is None:
        log.info("Web page: off (WEB_PORT)")
        return None
    try:
        server = WebServer(site, port)
    except ImportError as exc:
        log.error("Web page: not started, a package is missing (%s)", exc.name)
    except OSError as exc:
        log.error("Web page: cannot use port %d (%s). Set WEB_PORT to another port", port, exc.strerror or exc)
    except Exception:
        log.exception("Web page: not started")
    else:
        log.info("Web page: on port %d", server.port)
        return server
    return None
