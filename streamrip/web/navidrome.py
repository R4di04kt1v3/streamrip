"""The Navidrome tab: a library against a music service, in the browser.

What this module is not: a second application. Every page is rendered here from
the same modules the commands use — `report`, `selection`, `download`, `scan`,
`inventory`, `catalog` — so the terminal and the browser cannot disagree about
what a report says, what may be chosen, or what a download did. Nothing in
`streamrip/navidrome/` imports Flask; this is the only half that knows about
requests, forms and templates.

Three rules it keeps, which the pages spell out where they matter:

* **Reading needs nobody.** A report, a plan and an execution record are files
  under the configuration directory. Opening one asks no Navidrome server and no
  provider, and the page says when it was written.
* **A report is never a promise.** Everything on screen that came from an older
  scan is labelled with its date, and a download re-checks the library and the
  provider before it fetches anything.
* **Long work is a job.** A scan, a preview and a download run on the downloads'
  own event loop and in its turn (`Runner.exclusive`), never inside a request,
  so a page can be reloaded, followed from another tab, and cancelled.

Security: this blueprint adds no authentication, because the interface has none
of its own — it answers only to the names it is configured for (loopback names,
plus what `STREAMRIP_TRUSTED_HOSTS` lists) and refuses changes started by
another site (`streamrip/web/__init__.py`). What it adds is narrow: every
change is a POST, every identifier is checked by the module that reads it, every
confirmation of a download is a token this process issued after showing what it
would do, and no credential is ever put in a template.
"""

import contextlib
import hashlib
import json
import logging
import secrets
import sqlite3
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from functools import cache
from pathlib import Path

import click
from flask import (
    Blueprint,
    Response,
    abort,
    current_app,
    jsonify,
    redirect,
    render_template,
    request,
    url_for,
)

from ..console import plural
from ..exceptions import AuthenticationError, MissingCredentialsError
from ..navidrome import discover as discovery
from ..navidrome import download as downloads
from ..navidrome import report as reports
from ..navidrome import scan as scans
from ..navidrome import selection as selections
from ..navidrome.api import NavidromeClient, NavidromeError
from ..navidrome.cache import Cache, CacheError, cache_path
from ..navidrome.catalog import (
    CatalogError,
    check_source,
    client_for,
    find_artists,
    scope_for,
)
from ..navidrome.compare import LibraryIndex, Policy
from ..navidrome.config import NavidromeConfigError, config_path, load
from ..navidrome.inventory import all_artists
from ..navidrome.models import AlbumState, Coverage, TrackState
from .common import get_config, get_jobs, get_runner, payload, spa
lazy from .jobs import Job

logger = logging.getLogger("streamrip")

navidrome_pages = Blueprint("navidrome", __name__, url_prefix="/navidrome")

#: The pages of the interface, as `frontend/src/lib/Shell.svelte` names them, so
#: the tab this blueprint draws sits in the same row as the others and marks
#: itself as the one in view. The interface itself is the Svelte app; these
#: pages are its Navidrome tab.
NAV = (
    ("/", "Download"),
    ("/playlists", "Playlists"),
    ("/accounts", "Accounts"),
    ("/library", "Library"),
    ("/navidrome", "Navidrome"),
    ("/settings", "Settings"),
)

#: The sections of this tab, in the order the interface shows them: the two the
#: interface itself renders (discovery, and the local artists), then the pages
#: for everything a run leaves behind.
SECTIONS = (
    ("/navidrome", "Discover"),
    ("/navidrome/artists", "Artists"),
    ("/navidrome/scan", "Scans"),
    ("/navidrome/reports", "History"),
    ("/navidrome/settings", "Settings"),
)

#: How long a preview may be confirmed for. A preview describes the library and
#: the provider as they were; the longer ago it was, the less it means, and the
#: execution revalidates anyway.
PREVIEW_TTL = 15 * 60

#: What one page of a report lists, so a scan of a whole library stays readable.
PAGE_SIZE = 50

#: The states a release and a recording may be in, as the pages group them.
ALBUM_STATES = tuple(state.value for state in AlbumState)
TRACK_STATES = tuple(state.value for state in TrackState)

#: Tones for the badges, by state: the words are the report's, the colour is the
#: interface's (`frontend/src/lib/ui/Badge.svelte`).
TONE = {
    "complete": "ok",
    "equivalent_edition": "free",
    "missing_album": "error",
    "partial_album": "warn",
    "additional_tracks": "warn",
    "uncertain_match": "warn",
    "unavailable": "plain",
    "scan_error": "error",
    "confirmed": "ok",
    "missing": "error",
    "ambiguous": "warn",
    "unknown": "warn",
    "downloaded": "ok",
    "already_present": "ok",
    "skipped_by_history": "plain",
    "failed": "error",
    "cancelled": "warn",
    "not_attempted": "plain",
    "unsupported": "plain",
    "ready": "ok",
    "uncertain": "warn",
    "partial": "warn",
    "nothing_to_do": "plain",
}


class RefusalError(Exception):
    """Something the page asked for that cannot be done, in words to show."""


#: The failures a job may hit whose message is for the reader: everything the
#: Navidrome modules raise to say what cannot be done.
TOLD = (
    RefusalError,
    AuthenticationError,
    MissingCredentialsError,
    downloads.DownloadError,
    reports.ReportError,
    selections.SelectionError,
    NavidromeConfigError,
    CatalogError,
    NavidromeError,
    CacheError,
)


# -- what the pages are rendered from ------------------------------------------


@cache
def app_css() -> str:
    """The interface's own stylesheet, as the build named it.

    Its tokens, its components (`.card`, `.btn`, `.label`) and its dark palette
    are what make these pages look like the rest; the name carries a hash, so it
    is looked up rather than written down.
    """
    found = sorted(
        (Path(current_app.static_folder) / "app" / "assets").glob("index-*.css")
    )
    return found[0].name if found else ""


def _extension(name: str, factory) -> object:
    """A store this blueprint keeps on the app, made when first asked for."""
    store = current_app.extensions.get(name)
    if store is None:
        store = current_app.extensions[name] = factory()
    return store


def previews() -> dict:
    """Previews a page has shown, by the token its confirmation form carries."""
    return _extension("navidrome_previews", dict)


def cancels() -> dict:
    """The cancel flag of each running Navidrome job, by job id."""
    return _extension("navidrome_cancels", dict)


def _connections() -> dict:
    """What the last explicit connection check found, and when."""
    return _extension("navidrome_connection", dict)


def directory() -> Path:
    """Where this configuration keeps its cache, reports, plans and executions."""
    return config_path(get_config().path).parent


def settings(*, credentials: bool = False):
    """The Navidrome settings, or None and what to say instead of them."""
    try:
        return load(get_config().path, credentials=credentials), ""
    except NavidromeConfigError as e:
        return None, str(e)


def page(template: str, section: str = "", **context) -> str:
    """One page of the tab, in the interface's own frame.

    `section` is the section tab to mark as in view; a page that belongs to
    another (a report, a plan, a record) names the one it was reached from.
    """
    return render_template(
        f"navidrome/{template}",
        nav=NAV,
        current="/navidrome",
        sections=SECTIONS,
        section=section,
        app_css=app_css(),
        tone=TONE,
        human=human_time,
        size=human_size,
        **context,
    )


def _facts(configured) -> dict:
    """What the settings page tells about the configuration, never a secret."""
    if configured is None:
        return {}
    return {
        "url": configured.url,
        "username": configured.username,
        "timeout": configured.timeout,
        "api_version": configured.api_version,
        "client": configured.client,
        "path": str(configured.path),
        "configured": bool(configured.url and configured.username),
        # That there is a password somewhere, and only that: the value is never
        # read here, never put in a template and never logged.
        "password_in_env": bool(configured.password),
        "cache": {
            "enabled": configured.cache.enabled,
            "artist_ttl_hours": configured.cache.artist_ttl_hours,
            "album_ttl_hours": configured.cache.album_ttl_hours,
            "track_ttl_hours": configured.cache.track_ttl_hours,
        },
        "scan": {
            "verify_library": configured.scan.verify_library,
            "artist_concurrency": configured.scan.artist_concurrency,
            "include_albums": configured.scan.include_albums,
            "include_singles": configured.scan.include_singles,
            "include_eps": configured.scan.include_eps,
            "include_live": configured.scan.include_live,
            "include_remixes": configured.scan.include_remixes,
            "include_compilations": configured.scan.include_compilations,
        },
        "reports": {
            "enabled": configured.reports.enabled,
            "retention_days": configured.reports.retention_days,
        },
        "download": {
            "allowed_roots": [str(root) for root in configured.download.allowed_roots],
            "protected_roots": [
                str(root) for root in configured.download.protected_roots
            ],
            "folder": str(get_config().session.downloads.folder),
        },
    }


def human_time(value: object) -> str:
    """An ISO timestamp as a person reads it, in UTC. Unparseable: as it is."""
    text = str(value or "").strip()
    if not text:
        return ""
    try:
        moment = datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        return text
    return f"{moment.day} {moment:%b %Y, %H:%M} UTC"


def human_size(count: object) -> str:
    """A byte count in the unit a person reads it in."""
    try:
        size = float(count or 0)
    except TypeError, ValueError:
        return ""
    for unit in ("B", "kB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} GB"


def _recent_reports(limit: int = 5) -> list[dict]:
    """The newest reports, by the artists they compared rather than by id.

    A file is read to name them: a scan's own counts cannot say who it was
    about, and a dashboard of identifiers is a dashboard nobody reads.
    """
    found: list[dict] = []
    for info in reports.list_reports(directory())[:limit]:
        document = None
        with contextlib.suppress(reports.ReportError):
            document = reports.read(directory(), info.scan_id)
        summary = reports.summary(document) if document else {}
        counts = summary.get("counts") or {}
        found.append(
            {
                "scan_id": info.scan_id,
                "when": human_time(info.started_at),
                "status": summary.get("status") or info.status,
                "source": summary.get("source") or info.source,
                "artists": [
                    artist.name for artist in discovery.artists(document or {})
                ],
                "releases": counts.get("releases", 0),
                "missing": (counts.get("states") or {}).get("missing_album", 0),
                "uncertain": (counts.get("states") or {}).get("uncertain_match", 0),
                "missing_recordings": counts.get("missing_recordings", 0),
                "failures": counts.get("failures", 0),
                "empty_because": (
                    discovery.why_empty(
                        (discovery.artists(document or {}) or [None])[0],
                        releases=counts.get("releases", 0),
                    )
                    if document
                    else ""
                ),
            }
        )
    return found


def _recent_plans(limit: int = 5) -> list[dict]:
    """The newest plans, by the artists and releases they propose."""
    found: list[dict] = []
    for info in selections.list_plans(directory())[:limit]:
        document = None
        with contextlib.suppress(selections.SelectionError):
            document = selections.read(directory(), info.selection_id)
        summary = selections.summary(document) if document else {}
        found.append(
            {
                "selection_id": info.selection_id,
                "when": human_time(summary.get("created_at") or info.created_at),
                "source": summary.get("source") or info.source,
                "artists": summary.get("artists") or [],
                "titles": summary.get("titles") or [],
                "releases": summary.get("releases", info.releases),
                "tracks": summary.get("tracks", info.tracks),
            }
        )
    return found


#: What a job of this tab says when it is over. A phase text ("Writing the
#: report") is what a *running* job says; a finished one says what finished.
FINISHED_HEADLINES = {
    "navidrome-scan": "Comparison complete",
    "navidrome-preview": "Selection checked",
    "navidrome-download": "Download complete",
}

#: And when it did not finish: still not the phase text, which is stale.
STOPPED_HEADLINES = {
    "navidrome-scan": "Comparison stopped",
    "navidrome-preview": "Check stopped",
    "navidrome-download": "Download stopped",
}


def job_view(job) -> dict:
    """A job as the tab shows it: its words, and how far its bar has got.

    A job that is over keeps the text and counters of the step it was on when it
    ended — "Writing the report" — and the counters `Job.enter` reset for that
    last step, so a card drawn from them alone says a finished comparison is
    still writing its report and slides an indeterminate bar for ever. This is
    the one place that turns a terminal job into what a person reads: a
    sentence about the outcome, every step marked done, and a full bar. Nothing
    here changes what the job did; `message` is still the run's own summary.
    """
    running = job.status == "running"
    extra = getattr(job, "extra", {}) or {}
    if running:
        headline = job.text or "Starting"
    elif job.status == "error":
        headline = STOPPED_HEADLINES.get(job.kind, "Stopped")
    else:
        headline = _finished_headline(job, extra)
    done, total = int(getattr(job, "done", 0) or 0), job.total
    if not running:
        # A finished job has no work left to show: the bar is full, whatever the
        # last step happened to count.
        done = total = max(total or 0, done or 0, 1)
    return {
        "headline": headline,
        "message": str(getattr(job, "message", "") or ""),
        "status": job.status,
        "running": running,
        "finished": not running,
        "failed": job.status == "error",
        # Every step is behind a finished job, so none of them is "current".
        "steps_done": not running,
        "progress": {"done": done, "total": total},
        "elapsed": round(((job.finished or time.monotonic()) - job.started), 1),
    }


def _finished_headline(job, extra: dict) -> str:
    """What a job that ended says it did, in its own terms."""
    if job.kind == "navidrome-download":
        counts = extra.get("counts") or {}
        if str(extra.get("execution_status") or "") == "cancelled":
            return "Download cancelled"
        if int(extra.get("failed") or 0):
            return "Download finished with failures"
        if int(counts.get(downloads.DOWNLOADED) or 0):
            return "Download complete"
        if int(extra.get("skipped") or 0) or int(extra.get("deferred") or 0):
            return "Nothing to download"
        return "Download complete"
    if job.kind == "navidrome-scan":
        state = str(extra.get("status") or "")
        if state == "cancelled":
            return "Comparison cancelled"
        if state == "failed":
            return "Comparison failed"
        if state == "partial":
            return "Comparison incomplete"
    return FINISHED_HEADLINES.get(job.kind, "Done")


def runs_index(limit: int = 25) -> dict:
    """The newest outcome of each release and recording, from the records.

    A record is a file this module wrote; reading the newest few of them is
    enough to say what happened last, and needs no server, no provider and no
    library read. Keys are `("release", id)` and `("track", id)`; the first
    record that names a key is the newest, because the listing is newest first.
    """
    found: dict = {}
    for info in downloads.list_records(directory())[:limit]:
        with contextlib.suppress(downloads.DownloadError):
            record = downloads.read(directory(), info.execution_id)
            for target in record.get("targets") or ():
                if not isinstance(target, dict):
                    continue
                key = (str(target.get("kind") or ""), str(target.get("id") or ""))
                if key in found:
                    continue
                found[key] = {
                    "state": str(target.get("state") or ""),
                    "when": record.get("finished_at"),
                    "execution_id": record.get("execution_id"),
                    "detail": str(target.get("detail") or ""),
                }
    return found


def checks_index(limit: int = 50) -> dict:
    """The newest word on each release and recording, from the stored checks.

    A check is a document about a selection's targets: the library read again,
    the service asked again. Reading the newest of them is enough to say what
    the last check found, and needs no server, no provider and no library read.
    Keys are `(source, kind, id)`; the first document that names a key is the
    newest, because the listing is in the order the checks were made.
    """

    found: dict = {}
    for document in downloads.list_checks(directory())[:limit]:
        when = document.get("checked_at")
        for target in document.get("targets") or ():
            if not isinstance(target, dict):
                continue
            # The provider is part of the identity: two services' identifiers
            # are two namespaces, and a Qobuz id must never answer for a Tidal
            # one. A transient refusal is not kept: nothing was learnt.
            key = (
                str(target.get("source") or ""),
                str(target.get("kind") or ""),
                str(target.get("id") or ""),
            )
            if not key[2] or key in found or target.get("transient") is True:
                continue
            found[key] = {
                "state": str(target.get("state") or ""),
                "detail": str(target.get("detail") or ""),
                "cause": str(target.get("cause") or ""),
                "checked_at": when,
                "selection_id": document.get("selection_id"),
                "conflicts": [
                    conflict
                    for conflict in target.get("conflicts") or ()
                    if isinstance(conflict, dict)
                ],
            }
    return found


def store_check(settings, view: dict, job: Job | None = None) -> None:
    """Keep what a check found, so the tab still shows it after the job ends.

    A check is the freshest thing anyone knows about a selection, and until it
    was kept it died with the job that produced it: Discover went on offering a
    release the check had just refused. Failing to store one is not a reason to
    fail the run that made it.
    """
    try:
        downloads.write_check(settings.directory, view)
    except downloads.DownloadError as e:
        if job is not None:
            job.say(f"check: {e}", "warning")


def _recent_executions(limit: int = 5) -> list[dict]:
    """The newest records, by what they downloaded and how it ended."""
    found: list[dict] = []
    for info in downloads.list_records(directory())[:limit]:
        document = None
        with contextlib.suppress(downloads.DownloadError):
            document = downloads.read(directory(), info.execution_id)
        facts = downloads.summary(document) if document else {}
        titles = [
            str(target.get("title") or target.get("album_title") or target.get("id"))
            for target in (document or {}).get("targets") or ()
            if isinstance(target, dict)
        ]
        found.append(
            {
                "execution_id": info.execution_id,
                "when": human_time(info.started_at),
                "status": facts.get("status") or info.status,
                "source": facts.get("source") or info.source,
                "downloaded": (facts.get("counts") or {}).get(downloads.DOWNLOADED, 0),
                "targets": int(facts.get("totals", {}).get("targets") or info.targets),
                "failed": facts.get("failed", 0),
                "deferred": facts.get("deferred", 0),
                "limited": facts.get("limited", False),
                "titles": titles,
            }
        )
    return found


def _cache_facts(configured) -> dict:
    """What the cache holds, without creating one if there is none."""
    if configured is None or not configured.cache.enabled:
        return {"enabled": False}
    path = cache_path(configured.directory)
    if not path.is_file():
        return {"enabled": True, "exists": False, "path": str(path), "counts": {}}
    # A cache another run is writing is not a cache this page can count: it says
    # so instead of failing the page, and it never moves the file aside.
    cache = None
    try:
        cache = Cache.from_config(configured.directory, configured.cache)
        return {
            "enabled": True,
            "exists": True,
            "path": str(path),
            "counts": cache.counts(),
            "size": cache.size_bytes(),
        }
    except (CacheError, sqlite3.DatabaseError) as e:
        logger.debug("cache not readable now: %s", e)
        return {
            "enabled": True,
            "exists": True,
            "readable": False,
            "path": str(path),
            "counts": {},
        }
    finally:
        if cache is not None:
            cache.close()


def _stored(read, folder: Path, identifier: str) -> dict:
    """One stored document, by id, with the module's own refusal said plainly.

    Every reader already checks the shape of an id before it opens a file; what
    it raises when the file is not there, or not readable, is for the person
    reading the page, so it becomes a 404 with the reason.
    """
    try:
        return read(folder, identifier)
    except (
        reports.ReportError,
        selections.SelectionError,
        downloads.DownloadError,
    ) as e:
        abort(404, str(e))


def _page_number(value: object) -> int:
    """Which page of a long report was asked for: text, until it is a number."""
    try:
        return int(str(value or 1))
    except ValueError:
        raise RefusalError(f"{value!r} is not a page number") from None


def _vet(identifier: str, what: str) -> str:
    """An identifier from the address, before any module opens a file with it."""
    if (
        not identifier
        or "/" in identifier
        or "\\" in identifier
        or identifier.startswith(".")
    ):
        abort(404, f"Not a {what}.")
    return identifier


# -- the Navidrome library, and the provider -----------------------------------


async def _server(settings) -> dict:
    """One connection check: the version, the extensions, and how many artists."""
    async with NavidromeClient(settings) as client:
        info = await client.server_info()
        artists = await client.artists()
    return {
        "server_type": info.server_type,
        "server_version": info.server_version,
        "api_version": info.api_version,
        "open_subsonic": info.open_subsonic,
        "extensions": list(info.extensions),
        "artists": len(artists),
        "checked_at": reports.iso(time.time()),
    }


def _run(coroutine):
    """Run one coroutine of the Navidrome modules on the downloads' loop."""
    return get_runner().call(coroutine)


async def read_library(settings, job: Job | None = None):
    """The whole library, read once, and what it can answer for."""
    if job is not None:
        job.enter("library", "Reading the whole library")
    async with NavidromeClient(settings) as navidrome:
        inventory = await all_artists(navidrome, verify_albums=True)
    if inventory.coverage is Coverage.FAILED:
        raise RefusalError(
            "the library could not be read, so nothing can be checked against it"
        )
    return inventory, LibraryIndex.from_inventory(inventory)


def cache_for(settings, *, refresh: bool, no_cache: bool) -> Cache | None:
    """The cache of this configuration, or None when it is off or unusable."""
    if no_cache or not settings.cache.enabled:
        return None
    try:
        return Cache.from_config(settings.directory, settings.cache)
    except CacheError as e:
        logger.warning("cache: %s (continuing without it)", e)
        return None


@contextlib.asynccontextmanager
async def logged_in(source: str, config):
    """A provider client, logged in, closed however the block ends."""
    client = client_for(source, config)
    try:
        await client.login()
        yield client
    finally:
        with contextlib.suppress(Exception):
            await client.close()


# -- the scan form -------------------------------------------------------------


@dataclass(slots=True)
class ScanForm:
    """A scan as the form asked for it, before anything is requested."""

    request: scans.ScanRequest
    title: str
    #: Whether the cache is left alone altogether, reads and writes alike.
    no_cache: bool = False


def _lines(value: object) -> tuple[str, ...]:
    """One per line, or separated by commas, without blanks or repeats."""
    text = str(value or "").replace(",", "\n")
    return tuple(
        dict.fromkeys(line.strip() for line in text.splitlines() if line.strip())
    )


def _many(name: str) -> list[str]:
    """Every value of a field that was asked for more than once (a list of boxes)."""
    values = [value for value in request.form.getlist(name) if value]
    if values:
        return values
    sent = payload().get(name)
    if isinstance(sent, list):
        return [str(value) for value in sent if str(value)]
    return [str(sent)] if sent else []


def _checkbox(data: dict, name: str, default: bool) -> bool:
    if name not in data:
        return default
    return str(data.get(name)).lower() not in {"", "0", "false", "off", "no"}


def _number(data: dict, name: str, *, least: int) -> int | None:
    raw = str(data.get(name) or "").strip()
    if not raw:
        return None
    try:
        value = int(raw)
    except ValueError:
        raise RefusalError(f"{name} is {raw!r}, not a number") from None
    if value < least:
        raise RefusalError(f"{name} is at least {least}")
    return value


def _form(settings) -> ScanForm:
    """Read the scan form, and refuse what cannot be run rather than guess."""
    data = payload()
    try:
        source = check_source(str(data.get("source") or ""))
    except CatalogError as e:
        raise RefusalError(str(e)) from e
    mode = str(data.get("mode") or "").strip()
    if mode not in {scans.ALL, scans.STARRED, scans.ARTISTS}:
        raise RefusalError(
            "Choose what to scan: the whole library, the starred artists, or artists you name."
        )
    names = _lines(data.get("artists"))
    ids = _lines(data.get("artist_ids"))
    remote_ids = _lines(data.get("remote_ids"))
    if mode == scans.ARTISTS and not (names or ids or remote_ids):
        raise RefusalError(
            "Name at least one artist, or give a provider artist id. To scan "
            "everything, choose the whole library."
        )
    if mode != scans.ARTISTS and (names or ids or remote_ids):
        raise RefusalError(
            "Artists were named for a scan of the whole library or of the starred "
            "artists: choose the artists mode instead."
        )
    scan = settings.scan if settings is not None else None
    policy = (
        scans.policy_from_config(scan)
        if scan is not None
        else Policy(compilations=False)
    )
    if "include_albums" in data:  # the form sends every filter when it shows them
        policy = Policy(
            albums=_checkbox(data, "include_albums", policy.albums),
            singles=_checkbox(data, "include_singles", policy.singles),
            eps=_checkbox(data, "include_eps", policy.eps),
            live=_checkbox(data, "include_live", policy.live),
            remixes=_checkbox(data, "include_remixes", policy.remixes),
            compilations=_checkbox(data, "include_compilations", policy.compilations),
        )
    request = scans.ScanRequest(
        mode=mode,
        source=source,
        names=names,
        ids=ids,
        remote_ids=remote_ids,
        refresh=_checkbox(data, "refresh", False),
        max_track_reads=_number(data, "max_track_reads", least=0),
        limit=_number(data, "limit", least=1),
        verify_library=_checkbox(
            data, "verify_library", scan.verify_library if scan is not None else True
        ),
        artist_concurrency=scan.artist_concurrency if scan is not None else 1,
        policy=policy,
    )
    return ScanForm(
        request=request,
        title=_title(request),
        no_cache=_checkbox(data, "no_cache", False),
    )


def _title(request: scans.ScanRequest) -> str:
    """What the job is called, in the words of what it does."""
    source = request.source.capitalize()
    if request.mode == scans.ALL:
        what = "the whole library"
    elif request.mode == scans.STARRED:
        what = "the starred artists"
    else:
        named = [*request.names, *request.ids, *request.remote_ids]
        what = ", ".join(named[:3]) + (" and more" if len(named) > 3 else "")
    return f"Scanning {what} against {source}"


# -- jobs ----------------------------------------------------------------------


def _told(work):
    """A job's work, with the Navidrome modules' own refusals said as they are."""

    def run(job: Job) -> str:
        try:
            return work(job)
        except TOLD as e:
            raise click.ClickException(str(e) or type(e).__name__) from None

    return run


def start_job(kind: str, title: str, work, *, cancel: threading.Event) -> Job:
    """Start one job of this tab, and remember how to cancel it.

    The cancel flag is a `threading.Event`, so this request may set it while the
    job's own thread watches it: `scan.run` and `download.execute` only ever ask
    `is_set()`.

    A job runs on a thread of its own, where `current_app` and `request` are
    those of nobody. It is given this app's context for its work, so the modules
    it calls (the download pipeline, the configuration, the job manager) resolve
    the app they belong to rather than none.
    """
    app = current_app._get_current_object()
    job = get_jobs().start(
        kind,
        title,
        _told(lambda started: _within(app, work, started, cancel)),
    )
    cancels()[job.id] = cancel
    return job


def _within(app, work, job, cancel):
    """Run one job's work in the app context of the request that started it."""
    with app.app_context():
        return work(job, cancel)


def _redirect_to_job(job: Job):
    return redirect(url_for("navidrome.job_page", job_id=job.id), code=303)


def refuse_a_second(kind: str):
    """Send the browser to the job already running, instead of starting another."""
    if (running := get_jobs().running({kind})) is not None:
        return _redirect_to_job(running)
    return None


# -- the scan, in the background -----------------------------------------------


def scan_work(settings, request: scans.ScanRequest, *, no_cache: bool = False):
    """A scan of one request: the library, the provider, a stored report.

    The one body a scan runs, whether the form or the interface started it.
    """

    def work(job: Job, cancel: threading.Event) -> str:
        runner = get_runner()

        def report(progress: scans.ScanProgress) -> None:
            job.enter("compare", "Comparing")
            job.total = progress.artists_total
            job.done = progress.artists_done
            job.current = progress.current
            job.extra.update(
                {
                    "artists_done": progress.artists_done,
                    "artists_total": progress.artists_total,
                    "releases": progress.releases,
                    "tracks": progress.tracks,
                    "cache_hits": progress.cache_hits,
                    "cache_misses": progress.cache_misses,
                    "provider_operations": progress.provider_calls,
                    "failures": progress.failures,
                    "elapsed": round(progress.elapsed, 1),
                }
            )

        async def scan():
            # The cache is opened, used and closed inside this coroutine, so all
            # three happen on the thread that runs it — the downloads' loop. Its
            # sqlite connection belongs to that thread; opening it out here and
            # closing it after the job thread's `call` returns would hand it to
            # another thread to close, which sqlite refuses.
            cache = cache_for(settings, refresh=request.refresh, no_cache=no_cache)
            try:
                job.enter("library", "Reading the library")
                async with (
                    logged_in(request.source, get_config()) as client,
                    NavidromeClient(settings) as navidrome,
                ):
                    return await scans.scan_and_store(
                        client,
                        navidrome,
                        request,
                        directory=settings.directory,
                        settings=settings,
                        cache=cache,
                        scope=scope_for(request.source, get_config()),
                        report=report,
                        cancel=cancel,
                    )
            finally:
                if cache is not None:
                    cache.close()

        stored = runner.exclusive(job, lambda: runner.call(scan()))
        job.enter("report", "Writing the report")
        counts = stored.result.counts
        job.extra.update(
            {
                "scan_id": stored.document.get("scan_id"),
                "status": stored.result.status,
                "releases_missing": counts.get("states", {}).get(
                    AlbumState.MISSING_ALBUM.value, 0
                ),
                "missing_recordings": counts.get("missing_recordings", 0),
                "job_warnings": (1 if stored.error else 0),
            }
        )
        if stored.error:
            job.say(f"report: {stored.error}", "warning")
        summary = (
            f"{plural(len(stored.result.artists), 'artist')}, "
            f"{plural(counts.get('releases', 0), 'release')}, "
            f"{plural(counts.get('missing_recordings', 0), 'missing recording')}; "
            f"{stored.result.status}"
        )
        if stored.path is not None:
            job.extra["report_path"] = str(stored.path)
        return summary

    return work


# -- a selection, checked and then downloaded ----------------------------------


def execution_sentence(facts: dict) -> str:
    """What an execution did, in one line, naming only what is not zero.

    "0 downloaded, 0 already present" was the whole sentence for a run that was
    skipped as already in streamrip's history — true, and useless: a no-op is a
    real outcome, and this says which one it was. The same sentence serves the
    job, the record's page and the terminal.
    """
    counts = facts.get("counts") or {}
    named = (
        (downloads.DOWNLOADED, "downloaded"),
        (downloads.ALREADY_PRESENT, "already in the library"),
        (downloads.SKIPPED_BY_HISTORY, "skipped (already downloaded before)"),
        (downloads.UNAVAILABLE, "unavailable"),
        (downloads.UNSUPPORTED, "unsupported"),
        (downloads.FAILED, "failed"),
        (downloads.CANCELLED, "cancelled"),
        (downloads.NOT_ATTEMPTED, "not attempted"),
    )
    parts = [f"{counts[state]} {words}" for state, words in named if counts.get(state)]
    if not parts:
        parts.append("nothing to do")
    if facts.get("deferred"):
        parts.append(f"{facts['deferred']} left for a later run")
    return ", ".join(parts)


def fingerprint(plan: dict, destination, quality: dict, targets) -> str:
    """What a confirmation is bound to: this plan, this folder, these targets.

    A preview is a promise about a particular document; if the plan on disk, the
    destination or the quality changes, the promise no longer holds.
    """
    material = json.dumps(
        {
            "plan": plan,
            "destination": str(destination),
            "quality": quality,
            "targets": sorted(str(key) for key in targets),
        },
        sort_keys=True,
        ensure_ascii=False,
    )
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


async def prepare(settings, selection_id: str, job: Job | None = None):
    """Validate a plan and check it against the library and the service.

    The one path a preview and an execution both take, so what is confirmed and
    what is fetched are the same thing, checked twice.
    """
    plan = selections.read(settings.directory, selection_id)
    try:
        report = reports.read(settings.directory, str(plan.get("scan_id") or ""))
    except reports.ReportError as e:
        raise RefusalError(
            f"the report this selection came from cannot be read: {e}"
        ) from e
    validation = downloads.validate(plan, report)
    if validation.problems:
        raise RefusalError(
            "this selection cannot be used: " + "; ".join(validation.problems)
        )
    destination = downloads.check_destination(
        get_config().session.downloads.folder,
        config_directory=settings.directory,
        protected=settings.download.protected_roots,
        allowed=settings.download.allowed_roots,
    )
    inventory, index = await read_library(settings, job)
    if job is not None:
        job.enter("check", "Checking it against the service")
    async with logged_in(validation.source, get_config()) as client:
        prepared = await downloads.revalidate(
            validation,
            index=index,
            client=client,
            provider=True,
            destination=destination.path,
            quality=downloads.quality_for(get_config(), validation.source),
            inventory=downloads.inventory_facts(inventory, index),
            # What streamrip has already downloaded: a preview may not promise
            # work the pipeline will skip as already in its history.
            history=downloads.history_for(get_config()),
        )
    return plan, validation, prepared


def preview_work(settings, selection_id: str, *, limit: int | None = None):
    """Check a plan, and keep what it found for one confirmation.

    `limit` is applied here, before the confirmation is shown: a preview that
    says three and a run that fetches one is a lie, and the execution applies
    the same cap it was confirmed with.
    """

    def work(job: Job, cancel: threading.Event) -> str:
        runner = get_runner()
        plan, _validation, prepared = runner.exclusive(
            job, lambda: runner.call(prepare(settings, selection_id, job))
        )
        view = downloads.preview(prepared, limit=limit)
        # What this check found outlives the job: the tab reads it back, so a
        # target it refused is not offered again as if nothing had been learnt.
        store_check(settings, view, job)
        token = secrets.token_urlsafe(18)
        store = previews()
        now = time.time()
        for key in [
            k for k, seen in store.items() if now - seen["created"] > PREVIEW_TTL
        ]:
            del store[key]  # a preview nobody confirmed
        store[token] = {
            "created": now,
            "selection_id": selection_id,
            # What the run was confirmed for, applied again when it executes.
            "limit": limit,
            "fingerprint": fingerprint(
                plan,
                prepared.destination,
                prepared.quality,
                [f"{target['kind']}:{target['id']}" for target in view["targets"]],
            ),
            "view": view,
        }
        job.extra["token"] = token
        job.extra["preview"] = {
            "executable": view["totals"]["executable"],
            "refused": view["totals"]["refused"],
            "run": view["totals"]["run"],
            "deferred": view["totals"]["deferred"],
            "destination": view["destination"],
        }
        return (
            f"{view['totals']['executable']} of {plural(view['totals']['targets'], 'target')} "
            "can be downloaded"
        )

    return work


def download_work(settings, selection_id: str, token: str):
    def work(job: Job, cancel: threading.Event) -> str:
        store = previews()
        entry = store.pop(token, None)
        if entry is None:
            raise RefusalError(
                "this preview has expired or was already used: preview the "
                "selection again before downloading it"
            )
        if entry["selection_id"] != selection_id:
            raise RefusalError("this preview belongs to another selection")
        if time.time() - entry["created"] > PREVIEW_TTL:
            raise RefusalError(
                f"the preview is more than {PREVIEW_TTL // 60} minutes old: preview "
                "the selection again"
            )
        runner = get_runner()

        def fetch() -> dict:
            plan, _validation, prepared = runner.call(
                prepare(settings, selection_id, job)
            )
            view = downloads.preview(prepared, limit=entry.get("limit"))
            store_check(settings, view, job)
            # What this run would do, hashed: if the plan, the folder, the
            # quality or the targets moved, the confirmation no longer holds.
            stamp = fingerprint(
                plan,
                prepared.destination,
                prepared.quality,
                [target["kind"] + ":" + target["id"] for target in view["targets"]],
            )
            if stamp != entry["fingerprint"]:
                raise RefusalError(
                    "the selection, its destination or the quality setting changed "
                    "since it was previewed: preview it again before downloading"
                )
            job.enter("check", "Checking the library and the service")
            job.extra["destination"] = view["destination"]
            job.extra["quality"] = view["quality"]

            def step(position: int, total: int, target) -> None:
                job.extra["target_index"] = position
                job.extra["target_total"] = total
                job.extra["target_title"] = target.title or target.id

            async def go() -> dict:
                if not prepared.ready:
                    return await downloads.execute(
                        prepared,
                        None,
                        cancel=cancel,
                        directory=settings.directory,
                    )
                async with downloads.UpstreamPipeline(
                    get_config(), interactive=False
                ) as pipeline:
                    return await downloads.execute(
                        prepared,
                        pipeline,
                        limit=entry.get("limit"),
                        cancel=cancel,
                        progress=step,
                        directory=settings.directory,
                    )

            job.enter("download", "Downloading")
            return runner.call(go())

        record = runner.exclusive(job, fetch)
        try:
            path = downloads.write(settings.directory, record)
            job.extra["record_path"] = str(path)
        except downloads.DownloadError as e:
            job.say(f"record: {e}", "warning")
        facts = downloads.summary(record)
        job.extra["execution_id"] = record.get("execution_id")
        job.extra["execution_status"] = record.get("status")
        job.extra["counts"] = dict(facts["counts"])
        job.extra["deferred"] = facts["deferred"]
        job.extra["failed"] = facts["failed"]
        job.extra["skipped"] = facts["skipped"]
        return execution_sentence(facts) + f" (execution {record.get('execution_id')})"

    return work


# -- pages: the tab -----------------------------------------------------------


@navidrome_pages.route("")
@navidrome_pages.route("/")
@navidrome_pages.route("/artists")
def discover():
    """The interface's own pages: Discover is the tab's front door.

    These two are Svelte pages of the interface's build, not templates of this
    module: they ask the JSON API below for everything they show, so browsing a
    discography and confirming a download happen without leaving the page.
    """
    return spa()


@navidrome_pages.get("/status")
def status_page() -> str:
    """What this configuration has, what the last scan found, and what is here.

    Nothing is read from the server and nothing from a provider: the counts are
    the last report's, with the date it was written, and a connection is only
    reported when it was asked for.
    """
    configured, problem = settings()
    found = reports.list_reports(directory())
    latest = None
    if found:
        with contextlib.suppress(reports.ReportError):
            latest = reports.read(directory(), found[0].scan_id)
    return page(
        "overview.html",
        section="",
        configured=configured is not None,
        problem=problem,
        facts=_facts(configured),
        latest=reports.summary(latest) if latest else None,
        latest_at=(latest or {}).get("started_at"),
        connection=_connections(),
        cache=_cache_facts(configured),
        reports_found=found[:5],
        recent=_recent_reports(),
        plans=_recent_plans(),
        executions=_recent_executions(),
        running=get_jobs().running(
            {"navidrome-scan", "navidrome-preview", "navidrome-download"}
        ),
        folder=str(get_config().session.downloads.folder),
    )


@navidrome_pages.post("/check")
def check():
    """Ask the server who it is. One request, made because it was asked for."""
    configured, problem = settings(credentials=True)
    if configured is None:
        raise RefusalError(problem or "the Navidrome settings cannot be read")
    try:
        found = _run(_server(configured))
    except (NavidromeError, OSError) as e:
        _connections().update({"state": "failed", "detail": str(e)})
    else:
        _connections().update({"state": "ok", **found})
    return redirect(url_for("navidrome.status_page"), code=303)


# -- pages: a scan ------------------------------------------------------------


@navidrome_pages.get("/scan")
def scan_form() -> str:
    configured, problem = settings()
    return page(
        "scan.html",
        section="/navidrome/scan",
        configured=configured is not None,
        problem=problem,
        facts=_facts(configured),
        sources=("qobuz", "tidal", "spotify"),
        form={},
        candidates=(),
    )


@navidrome_pages.post("/scan")
def scan_start():
    """Start one scan, from the form, as a job."""
    configured, problem = settings(credentials=True)
    if configured is None:
        raise RefusalError(problem or "the Navidrome settings cannot be read")
    if (running := refuse_a_second("navidrome-scan")) is not None:
        return running
    form = _form(configured)
    job = start_job(
        "navidrome-scan",
        form.title,
        scan_work(configured, form.request, no_cache=form.no_cache),
        cancel=threading.Event(),
    )
    return _redirect_to_job(job)


@navidrome_pages.post("/scan/resolve")
def scan_resolve():
    """Search a provider for an artist name, and show what came back.

    One search per submit, never per keystroke, and never a choice made here:
    the candidates keep their names and their own ids, and which one is meant is
    the reader's to say (`--remote-artist-id` on the form).
    """
    configured, problem = settings(credentials=True)
    if configured is None:
        raise RefusalError(problem or "the Navidrome settings cannot be read")
    data = payload()
    try:
        source = check_source(str(data.get("source") or ""))
    except CatalogError as e:
        raise RefusalError(str(e)) from e
    name = str(data.get("artist") or "").strip()
    if not name:
        raise RefusalError("Type an artist's name to search for.")

    async def search():
        async with logged_in(source, get_config()) as client:
            return await find_artists(client, source, name)

    try:
        found = _run(search())
    except (AuthenticationError, MissingCredentialsError) as e:
        raise RefusalError(
            f"not logged in to {source}: run `streamrip login {source}` first"
            + (f" ({e})" if str(e) else "")
        ) from e
    except (CatalogError, NavidromeError) as e:
        raise RefusalError(f"{source} could not be searched: {e}") from e
    return page(
        "scan.html",
        configured=True,
        problem="",
        facts=_facts(configured),
        sources=("qobuz", "tidal", "spotify"),
        form=data,
        searched={"source": source, "name": name},
        candidates=found,
    )


# -- pages: a job -------------------------------------------------------------


@navidrome_pages.get("/job/<job_id>")
def job_page(job_id: str) -> str:
    """One job, as a page: how far it is, and what it left behind.

    A finished preview shows the whole of what it found, with the form that
    confirms it; a finished download or scan points at the record it wrote.
    """
    job = get_jobs().get(job_id)
    if job is None:
        abort(404, "Unknown job")
    preview = None
    if (token := job.extra.get("token")) and (entry := previews().get(token)):
        preview = entry["view"]
    return page("job.html", job=job, preview=preview, view=job_view(job))


@navidrome_pages.get("/jobs/<job_id>")
def job_status(job_id: str) -> Response:
    """What the page polls: the same document as `/jobs/<id>`, plus the tab's own."""
    if (job := get_jobs().get(job_id)) is None:
        abort(404, "Unknown job")
    return jsonify(job.to_json())


@navidrome_pages.post("/jobs/<job_id>/cancel")
def job_cancel(job_id: str) -> Response:
    """Ask a running scan or download to stop. It keeps what it has done."""
    if (job := get_jobs().get(job_id)) is None:
        abort(404, "Unknown job")
    cancel = cancels().get(job_id)
    if cancel is not None:
        cancel.set()  # a threading.Event: safe to set from this thread
        job.say("Cancelling: what is done is kept", "warning")
    return redirect(url_for("navidrome.job_page", job_id=job_id), code=303)


# -- pages: reports -----------------------------------------------------------


def _filters(given) -> dict:
    """The report filters of an address, as `report.filter_report` names them."""
    return {
        "artist": (given.get("artist") or "").strip() or None,
        "album_state": (given.get("state") or "").strip() or None,
        "track_state": (given.get("track_state") or "").strip() or None,
        "release_type": (given.get("type") or "").strip() or None,
        "missing_only": given.get("missing_only") in {"1", "on", "true"},
        "uncertain_only": given.get("uncertain_only") in {"1", "on", "true"},
        "unavailable_only": given.get("unavailable_only") in {"1", "on", "true"},
        "failures_only": given.get("failures_only") in {"1", "on", "true"},
    }


@navidrome_pages.get("/reports")
def reports_list() -> str:
    return page(
        "reports.html",
        section="/navidrome/reports",
        found=reports.list_reports(directory()),
    )


@navidrome_pages.get("/reports/diff")
def reports_diff() -> str:
    """Two reports, compared: what changed, and whether the change can be read."""
    found = reports.list_reports(directory())
    before = (
        _vet(str(request.args.get("a") or ""), "report")
        if request.args.get("a")
        else ""
    )
    after = (
        _vet(str(request.args.get("b") or ""), "report")
        if request.args.get("b")
        else ""
    )
    change = None
    if before and after:
        change = reports.diff(
            _stored(reports.read, directory(), before),
            _stored(reports.read, directory(), after),
        )
    return page(
        "diff.html",
        section="/navidrome/reports",
        found=found,
        before=before,
        after=after,
        change=change,
    )


@navidrome_pages.get("/reports/<scan_id>")
def report_page(scan_id: str) -> str:
    """One stored report, filtered and paginated. Reading it asks nobody."""
    document = _stored(reports.read, directory(), _vet(scan_id, "report"))
    wanted = _filters(request.args)
    filtered = reports.filter_report(document, **wanted)
    rows = [
        (entry, album)
        for entry in filtered.get("artists") or []
        for album in entry.get("albums") or []
    ]
    total = len(rows)
    pages = max(1, -(-total // PAGE_SIZE))
    number = min(max(_page_number(request.args.get("page")), 1), pages)
    shown = rows[(number - 1) * PAGE_SIZE : number * PAGE_SIZE]
    return page(
        "report.html",
        section="/navidrome/reports",
        scan_id=scan_id,
        summary=reports.summary(document),
        filtered=reports.summary(filtered),
        stored=document,
        shown=shown,
        total=total,
        page=number,
        pages=pages,
        filters=wanted,
        states=ALBUM_STATES,
        track_states=TRACK_STATES,
        # The address without its page, so a link can carry the filter along.
        called={key: value for key, value in request.args.items() if key != "page"},
        with_recordings=[
            entry for entry, _album in shown if entry.get("missing_recordings")
        ],
        schema=reports.schema_of(document),
    )


@navidrome_pages.get("/reports/<scan_id>/json")
def report_json(scan_id: str) -> Response:
    """The report as it is stored, or as it was filtered: one document."""
    document = _stored(reports.read, directory(), _vet(scan_id, "report"))
    wanted = _filters(request.args)
    if any(
        (
            wanted["artist"],
            wanted["album_state"],
            wanted["track_state"],
            wanted["release_type"],
            wanted["missing_only"],
            wanted["uncertain_only"],
            wanted["unavailable_only"],
            wanted["failures_only"],
        )
    ):
        document = reports.filter_report(document, **wanted)
    body = json.dumps(document, ensure_ascii=False, indent=2)
    disposition = (
        f'attachment; filename="{scan_id}.json"'
        if request.args.get("download")
        else "inline"
    )
    return Response(
        body, mimetype="application/json", headers={"Content-Disposition": disposition}
    )


# -- pages: choosing ----------------------------------------------------------


@navidrome_pages.get("/reports/<scan_id>/select")
def select_form(scan_id: str) -> str:
    """What may be chosen from one report, under the same filters as the report."""
    document = _stored(reports.read, directory(), _vet(scan_id, "report"))
    wanted = _filters(request.args)
    filtered = reports.filter_report(document, **wanted)
    return page(
        "select.html",
        section="/navidrome/reports",
        scan_id=scan_id,
        offers=selections.view(filtered),
        filters=wanted,
        states=ALBUM_STATES,
        track_states=TRACK_STATES,
        called=dict(request.args),
        summary=reports.summary(filtered),
    )


@navidrome_pages.post("/reports/<scan_id>/select")
def select_create(scan_id: str):
    """Keep a choice as a plan. Nothing is downloaded, and nothing is resolved."""
    document = _stored(reports.read, directory(), _vet(scan_id, "report"))
    data = payload()
    filtered = reports.filter_report(document, **_filters(data))
    selection = selections.Selection(view=selections.view(filtered), interactive=False)
    if str(data.get("select_all") or "") in {"1", "on", "true"}:
        selection.select_all_eligible()
        selection.note("everything this filter offers, as it was when it was written")
    for album_id in _many("release"):
        if not selection.add_release(str(album_id)):
            selection.note(
                f"{album_id} was not offered: it is not established as missing"
            )
    for track_id in _many("track"):
        if not selection.add_track(str(track_id)):
            selection.note(f"{track_id} was not offered as a missing recording")
    if selection.empty:
        raise RefusalError(
            "nothing was chosen: a plan with nothing in it is not written. "
            "Uncertain, unavailable and never-inspected releases are not on offer."
        )
    plan = selection.plan()
    path = selections.write(directory(), plan)
    logger.info("wrote the selection plan %s to %s", plan["selection_id"], path)
    return redirect(
        url_for("navidrome.plan_page", selection_id=plan["selection_id"]), code=303
    )


# -- pages: selection plans ---------------------------------------------------


@navidrome_pages.get("/plans")
def plans_list() -> str:
    return page(
        "plans.html",
        section="/navidrome/reports",
        found=selections.list_plans(directory()),
    )


@navidrome_pages.get("/plans/<selection_id>")
def plan_page(selection_id: str) -> str:
    """One plan: what it proposes, whether it still adds up, and how to check it."""
    plan = _stored(selections.read, directory(), _vet(selection_id, "selection"))
    return page(
        "plan.html",
        section="/navidrome/reports",
        selection_id=selection_id,
        plan=plan,
        summary=selections.summary(plan),
        problems=selections.problems(plan),
        provenance=plan.get("provenance") or {},
        running=get_jobs().running({"navidrome-preview", "navidrome-download"}),
        folder=str(get_config().session.downloads.folder),
    )


@navidrome_pages.get("/plans/<selection_id>/json")
def plan_json(selection_id: str) -> Response:
    plan = _stored(selections.read, directory(), _vet(selection_id, "selection"))
    return Response(
        json.dumps(plan, ensure_ascii=False, indent=2), mimetype="application/json"
    )


@navidrome_pages.post("/plans/<selection_id>/preview")
def plan_preview(selection_id: str):
    """Check a plan against the library and the service, in the background."""
    _stored(
        selections.read, directory(), _vet(selection_id, "selection")
    )  # it must exist
    configured, problem = settings(credentials=True)
    if configured is None:
        raise RefusalError(problem or "the Navidrome settings cannot be read")
    if (running := refuse_a_second("navidrome-preview")) is not None:
        return running
    job = start_job(
        "navidrome-preview",
        f"Checking the selection {selection_id}",
        preview_work(configured, selection_id),
        cancel=threading.Event(),
    )
    return _redirect_to_job(job)


@navidrome_pages.post("/plans/<selection_id>/download")
def plan_download(selection_id: str):
    """Fetch what a preview showed, once, on the strength of that preview."""
    _stored(selections.read, directory(), _vet(selection_id, "selection"))
    token = str(payload().get("token") or "")
    if not token:
        raise RefusalError(
            "this download was not confirmed from a preview: check the selection "
            "first, and confirm what it shows"
        )
    configured, problem = settings(credentials=True)
    if configured is None:
        raise RefusalError(problem or "the Navidrome settings cannot be read")
    if (running := refuse_a_second("navidrome-download")) is not None:
        return running
    job = start_job(
        "navidrome-download",
        f"Downloading the selection {selection_id}",
        download_work(configured, selection_id, token),
        cancel=threading.Event(),
    )
    return _redirect_to_job(job)


# -- pages: executions --------------------------------------------------------


@navidrome_pages.get("/executions")
def executions_list() -> str:
    found = downloads.list_records(directory())
    return page(
        "executions.html",
        section="/navidrome/reports",
        found=found,
        summaries={
            info.execution_id: _record_facts(info.execution_id) for info in found
        },
    )


def _record_facts(execution_id: str) -> dict:
    """What a record says, for a listing: a limited run is not a failed one."""
    with contextlib.suppress(downloads.DownloadError):
        return downloads.summary(downloads.read(directory(), execution_id))
    return {}


@navidrome_pages.get("/executions/<execution_id>")
def execution_page(execution_id: str) -> str:
    record = _stored(downloads.read, directory(), _vet(execution_id, "execution"))
    facts = downloads.summary(record)
    retryable = [
        target
        for target in record.get("targets") or []
        if target.get("state") in downloads.RETRYABLE
    ]
    return page(
        "execution.html",
        section="/navidrome/reports",
        execution_id=execution_id,
        record=record,
        summary=facts,
        retryable=retryable,
    )


@navidrome_pages.get("/executions/<execution_id>/json")
def execution_json(execution_id: str) -> Response:
    record = _stored(downloads.read, directory(), _vet(execution_id, "execution"))
    return Response(
        json.dumps(record, ensure_ascii=False, indent=2), mimetype="application/json"
    )


@navidrome_pages.post("/executions/<execution_id>/retry")
def execution_retry(execution_id: str):
    """Propose what an execution did not get through as a new plan, to check again."""
    record = _stored(downloads.read, directory(), _vet(execution_id, "execution"))
    plan = downloads.retry_plan(record, created_at=time.time())
    if not plan.get("releases") and not plan.get("tracks"):
        raise RefusalError("there is nothing in that execution to try again")
    selections.write(directory(), plan)
    return redirect(
        url_for("navidrome.plan_page", selection_id=plan["selection_id"]), code=303
    )


# -- pages: settings and the cache --------------------------------------------


@navidrome_pages.get("/settings")
def settings_page() -> str:
    configured, problem = settings()
    return page(
        "settings.html",
        section="/navidrome/settings",
        configured=configured is not None,
        problem=problem,
        facts=_facts(configured),
        cache=_cache_facts(configured),
        directory=str(directory()),
        cleared=request.args.get("cleared"),
    )


@navidrome_pages.post("/settings/cache/clear")
def cache_clear():
    """Delete cached provider metadata, and nothing else, once asked twice."""
    configured, problem = settings()
    if configured is None:
        raise RefusalError(problem or "the Navidrome settings cannot be read")
    data = payload()
    if str(data.get("confirm") or "") not in {"1", "on", "true", "yes"}:
        raise RefusalError("clearing the cache asks for the box to be ticked")
    source = str(data.get("source") or "").strip() or None
    if source is not None:
        try:
            source = check_source(source)
        except CatalogError as e:
            raise RefusalError(str(e)) from e
    cache = Cache.from_config(configured.directory, configured.cache)
    try:
        removed = cache.clear(source=source)
    finally:
        cache.close()
    logger.info(
        "cleared %s of the cache%s",
        plural(removed, "record"),
        " of " + source if source else "",
    )
    return redirect(url_for("navidrome.settings_page", cleared=removed), code=303)


# -- errors -------------------------------------------------------------------


@navidrome_pages.errorhandler(RefusalError)
def _refused(error: RefusalError):
    """What the page says when it will not do something, in its own frame."""
    return (
        page(
            "refused.html",
            message=str(error),
            status=400,
        ),
        400,
    )


__all__ = ["navidrome_pages"]
