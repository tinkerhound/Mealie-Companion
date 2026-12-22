"""Starts and stops the web server, in its own threads beside the recipe loop."""

from __future__ import annotations

import threading
from typing import Mapping

from ..log import get_logger, route_library_logger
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

        from .app import create_app

        for name in ("waitress", "waitress.queue"):
            route_library_logger(name, "ERROR")
        self.site = site
        self._server = create_server(
            create_app(site), host=host, port=port, threads=6, ident=None, connection_limit=100,
            channel_timeout=30, max_request_header_size=32 * 1024, max_request_body_size=MAX_BODY,
            # guard.visitor reads the forwarding headers itself: TRUSTED_PROXY can change while running.
            clear_untrusted_proxy_headers=False)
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
        while not self._stop.wait(RENEW_EVERY):
            try:
                self.site.renew_sign_ins()
            except Exception:  # try again next time
                log.exception("Renewing the remembered sign-ins failed")
            self._look_for_update()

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
