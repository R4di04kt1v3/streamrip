"""`streamrip web`: downloads, search, the playlist tools and every login, in
a browser on this computer.

Its security: only the names it is configured for are answered — loopback names,
plus what `STREAMRIP_TRUSTED_HOSTS` adds, so no DNS rebinding — changes from
another website are refused (no CSRF), and the pages run only their own scripts.
"""

import contextlib
import ipaddress
import os
import secrets
from urllib.parse import urlsplit

import aiohttp
import click
from flask import Flask, Response, abort, jsonify, render_template, request
from werkzeug.exceptions import HTTPException, SecurityError

from ..client.spotify import SpotifyAuthError
from ..config import APP_DIR
from ..exceptions import (
    APIError,
    AuthenticationError,
    FFmpegNotFoundError,
    MissingCredentialsError,
    NonStreamableError,
)
from ..rip.spotify_login import SpotifyLoginError
from ..sync.errors import SyncError
from ..sync.services import Services
from .accounts import accounts_pages
from .common import get_config, get_jobs
from .jobs import JobManager, activity, explain
from .library import library_pages
from .runner import AccountPausedError, Runner
from .settings import settings_pages
from .views import pages, playlist_pages
lazy from ..config import Config
lazy from .navidrome import navidrome_pages
lazy from .navidrome_api import navidrome_api

# Failures whose message is for the user, in a job or a request: a service
# that refused or could not be reached, a full disk, a login that is missing.
EXPLAINED = (
    aiohttp.ClientError,
    OSError,
    SyncError,
    AuthenticationError,
    MissingCredentialsError,
    FFmpegNotFoundError,
    NonStreamableError,
    APIError,
    SpotifyLoginError,
    SpotifyAuthError,
    AccountPausedError,
    click.ClickException,  # what the command line says too: a database that cannot be made
)

# The pages use only their own scripts and styles, and nothing inline; covers
# come from the services' own servers. Should a track or playlist name ever get
# past the escaping, the browser still refuses to run it.
CONTENT_SECURITY_POLICY = (
    "default-src 'self'; img-src 'self' https:; object-src 'none'; base-uri 'none'; "
    "form-action 'self'; frame-ancestors 'none'"
)

#: The host names answered without configuration: this computer, under the names
#: a browser on it uses.
TRUSTED_HOSTS = ("127.0.0.1", "localhost", "[::1]")
#: Comma-separated further host names, for a deployment reached by name.
TRUSTED_HOSTS_ENV = "STREAMRIP_TRUSTED_HOSTS"


def trusted_hosts() -> list[str]:
    """The host names this server answers: the loopback ones, then configured ones.

    A reverse proxy forwards the browser's own `Host`, which the DNS-rebinding
    check refuses unless the name is listed. `STREAMRIP_TRUSTED_HOSTS` lists
    further names, comma-separated; what it holds is **added** to the loopback
    names, never replaces them, so a deployment cannot widen the check into
    answering every name.

    Only a bare host name is accepted, in the ASCII form a `Host` header carries:
    no scheme, path or port, no wildcard and no leading dot — a suffix rule would
    trust every name under it. A name that is not one host name is refused when
    the server starts, rather than ignored: a mistyped allow-list is otherwise an
    outage to find in a proxy's log.
    """
    hosts = list(TRUSTED_HOSTS)
    for item in os.environ.get(TRUSTED_HOSTS_ENV, "").split(","):
        if (name := _host_name(item)) and name not in hosts:
            hosts.append(name)
    return hosts


def _host_name(item: str) -> str | None:
    """One configured host name, normalised as a `Host` header carries it.

    None for an empty item — a trailing comma or a list spread over lines should
    not be refused for its punctuation.
    """

    def refused() -> click.ClickException:
        return click.ClickException(
            f"{TRUSTED_HOSTS_ENV}: {item.strip()!r} is not a host name. Give the "
            "names the browser uses, comma-separated, without a scheme, a port, "
            "a path or a wildcard."
        )

    name = item.strip().lower()
    if not name:
        return None
    if name.startswith("["):  # an IPv6 literal, which a Host header brackets
        if not name.endswith("]"):
            raise refused()
        try:
            ipaddress.IPv6Address(name[1:-1])
        except ValueError:
            raise refused() from None
        return name
    if any(bad in name for bad in "*:/@?#") or name.startswith("."):
        raise refused()
    try:
        ascii_name = name.encode("idna").decode("ascii")
    except UnicodeError:  # a name idna cannot carry cannot reach us either
        raise refused() from None
    if len(ascii_name) > 253 or not all(
        label
        and len(label) <= 63
        and label[0] != "-"
        and label[-1] != "-"
        and all(character.isalnum() or character == "-" for character in label)
        for label in ascii_name.split(".")
    ):
        raise refused()
    return ascii_name


def _secret_key() -> str:
    """The key that signs the session cookie: made once, kept next to the config."""
    path = APP_DIR / "web-secret-key"
    with contextlib.suppress(OSError):
        if key := path.read_text(encoding="utf-8").strip():
            return key
    key = secrets.token_hex(32)
    with contextlib.suppress(OSError):  # a folder we cannot write: it lasts the run
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(key)
    return key


def _reject_cross_origin():
    """Refuse changes started by another website (CSRF). Browsers say where a
    request came from (Sec-Fetch-Site, Origin) and page scripts cannot forge
    that, so no tokens are needed."""
    if request.method in {"GET", "HEAD", "OPTIONS"}:
        return
    site = request.headers.get("Sec-Fetch-Site")
    if site is not None:
        # "none": the user typed the address or used a bookmark.
        allowed = site in {"same-origin", "none"}
    else:
        # Browsers from before 2023 only send Origin. A request with neither
        # does not come from a web page (curl, the tests).
        origin = request.headers.get("Origin")
        allowed = origin is None or urlsplit(origin).netloc == request.host
    if not allowed:
        abort(403, "Request from another website refused.")


def _follow_files():
    """Go on with what a command or an editor changed in the config or the
    logins since, unless a job runs on what was read before."""
    if get_jobs().running() is None and get_config().reload_if_changed():
        activity.info("The config or the logins changed on disk: read them again.")


def _security_headers(response: Response) -> Response:
    response.headers["Content-Security-Policy"] = CONTENT_SECURITY_POLICY
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


def _report(e: Exception) -> tuple[Response | str, int]:
    """An explained failure or an HTTP error: JSON for the page's own fetch()
    calls, else an error page with a way back."""
    if isinstance(e, HTTPException):
        status, message = e.code or 500, e.description or ""
    elif isinstance(e, EXPLAINED):
        network = isinstance(e, APIError | aiohttp.ClientError)
        status = getattr(e, "http_status", 502 if network else 400)
        message = explain(e)
    else:
        raise e
    if request.accept_mimetypes.best == "application/json":
        return jsonify(status="error", message=message), status
    return render_template("error.html", message=message, status=status), status


def _unknown_host(_e: SecurityError) -> Response:
    """A Host header that is not ours. Flask cannot build URLs for it."""
    return Response("Unknown host name.", status=400, mimetype="text/plain")


def create_app(
    config: Config,
    *,
    services: Services | None = None,
    runner: Runner | None = None,
    secret_key: str | None = None,
) -> Flask:
    app = Flask(__name__)
    app.config.update(
        SECRET_KEY=secret_key or _secret_key(),
        # Only answer to the names this server is for, so a page on another site
        # cannot reach us under its own name (DNS rebinding).
        TRUSTED_HOSTS=trusted_hosts(),
        # Lax still sends the cookie on the redirect back from a login.
        SESSION_COOKIE_SAMESITE="Lax",
        MAX_CONTENT_LENGTH=5 * 1024 * 1024,  # a CSV of thousands of tracks is far less
    )
    app.extensions["config"] = config
    app.extensions["services"] = services or Services(config)
    app.extensions["runner"] = runner or Runner(config)
    app.extensions["jobs"] = JobManager(EXPLAINED)
    app.extensions["logins"] = {}

    app.before_request(_reject_cross_origin)
    app.before_request(_follow_files)
    app.after_request(_security_headers)
    app.register_error_handler(SecurityError, _unknown_host)
    for error in (*EXPLAINED, HTTPException):
        app.register_error_handler(error, _report)
    app.register_blueprint(pages)
    app.register_blueprint(accounts_pages)
    app.register_blueprint(library_pages)
    app.register_blueprint(playlist_pages)
    app.register_blueprint(settings_pages)
    # The Navidrome tab: pages rendered by the blueprint, from the same modules
    # the `navidrome` commands use. One page of the interface, not an app.
    app.register_blueprint(navidrome_pages)
    app.register_blueprint(navidrome_api)
    return app
