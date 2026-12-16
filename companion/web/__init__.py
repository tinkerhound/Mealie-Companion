"""The web page: first-start setup, sign-in with a Mealie account, and Home.

``server.start_web`` runs it in its own threads beside the recipe loop. The two share only the
files in the data folder, so a problem in one never stops the other.

* ``server.py``  starts and stops the web server (waitress)
* ``site.py``    what the pages need: settings, Mealie calls, sign-in, setup
* ``guard.py``   who is asking: address, proxy and host checks, sign-in limit, sessions
* ``home.py``    the content of Home, from status.json, the waiting list and the history
* ``app.py``     the pages (Flask)
"""

from .server import WebServer, start_web, web_port  # noqa: F401
