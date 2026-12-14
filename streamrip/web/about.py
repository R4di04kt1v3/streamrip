"""What this build is, and whether a newer release is out.

The answer is the same one the command line's update notice uses: the check in
`utils/version.py`, tried once an hour and remembered. A failed check is not an
error for the page -- it says so and offers to try again.
"""

from __future__ import annotations

import asyncio
import logging
import threading
import time

from .. import FORK, FORK_REVISION, UPSTREAM_VERSION, __version__
from ..utils.version import (
    GITHUB_HOST,
    OPENCOMMIT_HOST,
    REPOSITORY,
    is_newer_version,
    is_same_version,
    latest_streamrip_version,
    update_check_disabled,
)

logger = logging.getLogger("streamrip")

REPO = f"https://{OPENCOMMIT_HOST}/{REPOSITORY}"
CHECK_EVERY = 3600.0  # seconds


class _Cache:
    """One release check, shared by every request, refreshed once an hour."""

    def __init__(self) -> None:
        self.at = 0.0
        self.found: tuple[str, str | None, bool, str, str | None] | None = None
        self.error = "not checked yet"
        self.lock = threading.Lock()

    def read(self, *, fresh: bool = False):
        with self.lock:
            if fresh or self.found is None or time.monotonic() - self.at > CHECK_EVERY:
                try:
                    self.found = asyncio.run(latest_streamrip_version())
                    self.error = ""
                except Exception as e:  # the page still has to answer
                    self.found = None
                    # The message can name hosts, paths and ports: it goes to
                    # the log, and the page says the check failed (CodeQL).
                    logger.debug("Could not check for updates: %s", e)
                    self.error = "the release check did not answer"
                self.at = time.monotonic()
            return self.found, self.error


_cache = _Cache()


def _identity() -> dict[str, object]:
    """This build, named for what it is: the fork, its revision, its base.

    The same three values `streamrip --version` and the command line's update
    notice are built from, so the page cannot describe a different build from
    the one installed.
    """
    return {
        "name": "streamrip",
        "version": __version__,
        "fork": FORK,
        "revision": FORK_REVISION,
        "upstream_base": UPSTREAM_VERSION,
        "is_fork": bool(FORK),
    }


def about(*, fresh: bool = False) -> dict[str, object]:
    """The page's whole answer: this build, the newest release, and the order."""
    identity = _identity()
    if update_check_disabled():
        # The switch is honoured here too: a page that made the request anyway
        # would report a newer release on an installation told not to ask.
        return {
            **identity,
            "latest": "",
            "release": REPO,
            "repo": REPO,
            "wheel": "",
            "is_release": False,
            "status": "off",
            "error": "",
        }
    found, error = _cache.read(fresh=fresh)
    tag, is_release, host = "", False, GITHUB_HOST
    wheel = None
    if found is not None:
        tag, _notes, is_release, host, wheel = found
    if not tag:
        status = "unknown"
    elif is_same_version(tag):
        status = "current"
    elif is_newer_version(tag):
        status = "behind"
    else:
        status = "ahead"
    return {
        **identity,
        "latest": tag,
        "release": f"https://{host}/{REPOSITORY}/releases/tag/v{tag}" if tag else REPO,
        "repo": REPO,
        # A fork never offers upstream's wheel: installing it would replace
        # this build with one that has none of the integration. Its own releases
        # are where its upgrades come from, as the command line says.
        "wheel": "" if identity["is_fork"] else (wheel or ""),
        "is_release": is_release,
        "status": status,
        "error": error,
    }
