"""The Navidrome tab's JSON surface: what the interface's own pages ask for.

The two pages the interface renders itself — Discover and Artists — are Svelte
components of the existing build, not templates of `navidrome.py`. They need the
same facts the server-rendered pages show, as JSON: an artist to pick, a
discography to browse, a proposal to confirm, a job to follow. This module is
that surface and nothing else:

* Every answer comes from the modules the command line uses (`discover`,
  `report`, `selection`, `scan`, `download`), so the terminal, the browser and
  the interface cannot disagree about what a release is or what may be chosen.
* **It is not a way around the rules.** The identifiers a page sends are checked
  against a report this process read; nothing here accepts a target the report
  does not establish as missing, a destination, a quality, or a preview result.
* **Reading asks nobody.** Only three things reach out: a search (one provider
  request, on submit), a comparison (a job, on submit), and the local artist
  list (the Navidrome server, when the Artists page asks). Everything else reads
  files this configuration already holds.

Errors are JSON with a `message`, never an HTML page: a page that asked for data
must be able to say what went wrong.
"""

import logging
import threading

from flask import Blueprint, Response, abort, jsonify, request

from ..navidrome import discover as discovery
from ..navidrome import download as downloads
from ..navidrome import report as reports
from ..navidrome import scan as scans
from ..navidrome import selection as selections
from ..navidrome.api import NavidromeError
from ..navidrome.catalog import SUPPORTED, CatalogError, check_source
from ..navidrome.config import NavidromeConfigError
from ..navidrome.scan import policy_from_config
from . import navidrome as tab
from .common import get_config, get_jobs, get_runner, payload

# Everything this module runs is the tab's own: one request's worth of plumbing
# (`streamrip/web/navidrome.py`), called here rather than copied, so a preview
# started from the interface and one started from a page are the same preview.
RefusalError = tab.RefusalError

logger = logging.getLogger("streamrip")

navidrome_api = Blueprint("navidrome_api", __name__, url_prefix="/navidrome/api")

#: How many report files a listing reads to find an artist's newest comparison:
#: a report is a file, but a whole-library scan's is a large one.
REPORT_LOOKBACK = 40

#: The most targets one confirmed run may be limited to. A preview is held in
#: memory and a limit is a convenience, not a queue.
MAX_LIMIT = 500

#: The four values a checkbox may send, in the shapes a JSON client sends them.
TRUE = frozenset({"1", "on", "true", "yes"})


def _text(data: dict, name: str, *, required: bool = False) -> str:
    value = str(data.get(name) or "").strip()
    if required and not value:
        raise RefusalError(f"the request names no {name}")
    return value


def _flag(data: dict, name: str) -> bool:
    value = data.get(name)
    if isinstance(value, bool):
        return value
    return str(value or "").strip().lower() in TRUE


def _truthy(value: object) -> bool:
    return _flag({"value": value}, "value")


def _limit(data: dict) -> int | None:
    raw = data.get("limit")
    if raw in {None, ""}:
        return None
    try:
        value = int(raw)
    except TypeError, ValueError:
        raise RefusalError(f"{raw!r} is not a number of targets") from None
    if value < 1:
        raise RefusalError("a limit of at least one target is needed")
    return min(value, MAX_LIMIT)


def _configured(*, credentials: bool = False):
    configured, problem = tab.settings(credentials=credentials)
    if configured is None:
        raise RefusalError(problem or "the Navidrome settings cannot be read")
    return configured


def _newest() -> list[str]:
    """The report ids, newest first: the order every lookup here walks them in."""
    return [
        info.scan_id
        for info in sorted(
            reports.list_reports(tab.directory()),
            key=lambda item: item.scan_id,
            reverse=True,
        )[:REPORT_LOOKBACK]
    ]


def _document(scan_id: str) -> dict | None:
    try:
        return reports.read(tab.directory(), scan_id)
    except reports.ReportError:
        return None


# -- what the page needs to draw itself ---------------------------------------


@navidrome_api.get("/state")
def state() -> Response:
    """Configuration, defaults and what is already here. Reads files only."""
    configured, problem = tab.settings()
    found = reports.list_reports(tab.directory())
    latest = None
    if found:
        document = _document(found[0].scan_id)
        if document is not None:
            latest = {
                **reports.summary(document),
                "artists": [
                    {
                        "id": artist.artist_id,
                        "name": artist.name,
                        "local_id": artist.local_id,
                    }
                    for artist in discovery.artists(document)
                ],
            }
    policy = policy_from_config(configured.scan) if configured else None
    return jsonify(
        {
            "configured": configured is not None,
            "problem": problem,
            "url": configured.url if configured else "",
            "directory": str(tab.directory()),
            "sources": list(SUPPORTED),
            "policy": scans.policy_json(policy) if policy else {},
            "cache": {
                "enabled": bool(configured and configured.cache.enabled),
            },
            "destination": str(get_config().session.downloads.folder),
            "quality": {
                source: downloads.quality_for(get_config(), source)
                for source in SUPPORTED
            },
            "latest": latest,
            "counts": {
                "reports": len(found),
                "plans": len(selections.list_plans(tab.directory())),
                "executions": len(downloads.list_records(tab.directory())),
            },
            "running": _running(),
        }
    )


def _busy(kind: str):
    """The job of this kind that is running, as the interface is told about it."""
    job = get_jobs().running({kind})
    if job is None:
        return None
    return {"id": job.id, "job": job.to_json(), "reused": True}, 202


def _running() -> dict | None:
    info = get_jobs().running(
        {"navidrome-scan", "navidrome-preview", "navidrome-download"}
    )
    if info is None:
        return None
    return {"id": info.id, "kind": info.kind, "title": info.title}


@navidrome_api.get("/search")
def search() -> Response:
    """The service's artist search: one request, on submit, never per keystroke.

    No candidate is preferred and none is chosen — a search that matches
    loosely lists candidates, and the reader picks the right one.
    """
    source = _source(request.args.get("source"))
    query = (request.args.get("q") or "").strip()
    if len(query) < 2:
        raise RefusalError("type at least two characters to search for an artist")
    _configured(credentials=True)
    runner = get_runner()

    async def look():
        async with tab.logged_in(source, get_config()) as client:
            return await tab.find_artists(client, source, query)

    try:
        found = runner.call(look())
    except CatalogError as e:
        raise RefusalError(str(e)) from e
    return jsonify(
        {
            "source": source,
            "query": query,
            "candidates": [
                {
                    "id": artist.id,
                    "name": artist.name,
                    "album_count": artist.album_count,
                    "image": artist.image,
                }
                for artist in found
            ],
        }
    )


def _source(value: object) -> str:
    try:
        return check_source(str(value or "qobuz"))
    except CatalogError as e:
        raise RefusalError(str(e)) from e


@navidrome_api.get("/artists")
def local_artists() -> Response:
    """The library's artists (or its starred ones), with what was found before.

    One server request, on submit: opening the page asks nothing. The
    comparisons come from the reports already on disk.
    """
    configured = _configured(credentials=True)
    starred = _truthy(request.args.get("starred")) or (
        str(request.args.get("mode") or "") == "starred"
    )
    runner = get_runner()

    async def read():
        async with tab.NavidromeClient(configured) as client:
            return await (client.starred() if starred else client.artists())

    try:
        found = runner.call(read())
    except (NavidromeError, OSError) as e:
        raise RefusalError(f"the Navidrome server could not be read: {e}") from e
    compared = _comparisons()
    return jsonify(
        {
            "mode": "starred" if starred else "all",
            "artists": [
                {
                    "id": artist.id,
                    "name": artist.name,
                    "album_count": artist.album_count,
                    "starred": starred,
                    "compared": compared.get(artist.id),
                }
                for artist in found
            ],
        }
    )


#: The artist summaries of one set of reports, and the set they were read from.
#: A report file is never rewritten, so the answer changes only when which
#: reports exist changes — and drawing every artist of 40 reports took seconds
#: per request, on a page that is opened over and over.
_COMPARISONS: dict[str, object] = {}
_COMPARISONS_LOCK = threading.Lock()


def _comparisons() -> dict[str, dict]:
    """The newest comparison of each library artist, from the reports on disk."""
    newest = tuple(_newest())
    key = (str(tab.directory()), newest)
    with _COMPARISONS_LOCK:
        if _COMPARISONS.get("key") == key:
            return _COMPARISONS["found"]  # type: ignore[return-value]
    found = _comparisons_of(newest)
    with _COMPARISONS_LOCK:
        _COMPARISONS["key"], _COMPARISONS["found"] = key, found
    return found


def _comparisons_of(newest: tuple[str, ...]) -> dict[str, dict]:
    found: dict[str, dict] = {}
    for scan_id in newest:
        document = _document(scan_id)
        if document is None:
            continue
        for artist in discovery.artists(document):
            view = discovery.discography(document, artist_id=artist.artist_id)
            entry = {
                "scan_id": scan_id,
                "source": artist.source,
                "artist_id": artist.artist_id,
                "compared_at": document.get("finished_at"),
                "status": document.get("status"),
                "counts": view["counts"],
                "proposal": view["proposal"]["totals"],
                "empty_because": view["empty_because"],
            }
            # A starred or unresolved artist is filed under the library's id.
            for key in (artist.artist_id, artist.local_id):
                if key and str(key) not in found:
                    found[str(key)] = entry
    return found


@navidrome_api.get("/artist")
def artist_view() -> Response:
    """One artist's discography, as the newest stored comparison drew it.

    `source` and `id` are the service's identity; `local` is the library's.
    Either may be given, in its own namespace. Nothing is requested: with no
    comparison stored the answer says so (`compared: false`), and the page asks
    for one.
    """
    source = _source(request.args.get("source")) if request.args.get("source") else ""
    artist_id = str(request.args.get("id") or "").strip()
    local_id = str(request.args.get("local") or "").strip()
    if not artist_id and not local_id:
        raise RefusalError("say which artist: an id, or a local id")
    wanted = artist_id or local_id
    for scan_id in _newest():
        document = _document(scan_id)
        if document is None:
            continue
        if source and str(document.get("source") or "") != source:
            continue
        found = discovery.find(document, artist_id=wanted, source=source or None)
        if found is None:
            continue
        view = discovery.discography(
            document,
            artist_id=found.artist_id,
            history=downloads.history_for(get_config()),
            runs=tab.runs_index(),
            # The newest check of a selection, beside the comparison it revised:
            # what the tab last found out about these targets, without asking
            # the service or reading the library again.
            checks=tab.checks_index(),
        )
        return jsonify({"compared": True, **view})
    return jsonify(
        {
            "compared": False,
            "source": source,
            "id": wanted,
            "message": "this artist has not been compared with the library yet",
        }
    )


# -- a comparison, as a job ---------------------------------------------------


@navidrome_api.post("/compare")
def compare() -> Response:
    """Compare one artist's discography with the library, in a background job.

    The artist is given by the service's own id (what the page does after a
    search). A name is only for the case a report could not resolve, and even
    then it stays a name: an ambiguous search leaves the candidates to the
    reader, and this never picks one for them.
    """
    data = payload()
    source = _source(_text(data, "source", required=True))
    artist_id = _text(data, "id")
    name = _text(data, "name")
    if not artist_id and not name:
        raise RefusalError("say which artist to compare: its id, or its name")
    configured = _configured(credentials=True)
    if (busy := _busy("navidrome-scan")) is not None:
        return jsonify(busy[0]), busy[1]
    requested = scans.ScanRequest(
        mode=scans.ARTISTS,
        source=source,
        names=(name,) if name else (),
        remote_ids=(artist_id,) if artist_id else (),
        refresh=_flag(data, "refresh"),
        max_track_reads=_budget(data),
        # The whole library, as the interface's own default: an absence that a
        # collaboration or a compilation elsewhere in the library contradicts
        # is not an absence.
        verify_library=True,
        policy=policy_from_config(configured.scan),
    )
    job = tab.start_job(
        "navidrome-scan",
        f"Comparing {name or artist_id} with {source.capitalize()}",
        _compare_work(configured, requested, no_cache=_flag(data, "no_cache")),
        cancel=threading.Event(),
    )
    return jsonify({"id": job.id, "job": job.to_json()}), 202


def _budget(data: dict) -> int | None:
    raw = data.get("max_track_reads")
    if raw in {None, ""}:
        return None
    try:
        value = int(raw)
    except TypeError, ValueError:
        raise RefusalError(f"{raw!r} is not a number of track reads") from None
    if value < 1:
        raise RefusalError("a budget of at least one track read is needed")
    return value


def _compare_work(configured, requested: scans.ScanRequest, *, no_cache: bool):
    """The tab's scan job, with the artist it compared left in its extras."""
    inner = tab.scan_work(configured, requested, no_cache=no_cache)

    def work(job, cancel: threading.Event) -> str:
        summary = inner(job, cancel)
        job.extra["compare"] = {
            "source": requested.source,
            "artist_id": requested.remote_ids[0] if requested.remote_ids else "",
            "name": requested.names[0] if requested.names else "",
        }
        return summary

    return work


# -- a choice, and what it becomes --------------------------------------------


@navidrome_api.post("/select")
def select() -> Response:
    """Turn chosen provider ids into a persisted selection plan.

    The ids must be ones a report this module read establishes as missing: they
    are looked up in the stored document, never resolved by title, and a release
    that is not established as missing is refused rather than widened.
    """
    data = payload()
    scan_id = _text(data, "report", required=True)
    artist_id = _text(data, "artist")
    releases = [str(value) for value in data.get("releases") or () if str(value)]
    tracks = [str(value) for value in data.get("tracks") or () if str(value)]
    everything = _flag(data, "everything")
    if not (releases or tracks or everything):
        raise RefusalError("nothing was chosen: pick a release or a recording first")
    document = _document(scan_id)
    if document is None:
        raise RefusalError("that report cannot be read")
    source = str(document.get("source") or "")
    try:
        choice = discovery.choose(
            document,
            release_ids=releases,
            track_ids=tracks,
            everything=everything,
            artist_id=artist_id or None,
            source=source or None,
        )
        if choice.empty:
            raise RefusalError(
                "nothing in this report is established as missing for that artist"
            )
        plan = choice.plan()
        selections.write(tab.directory(), plan)
    except selections.SelectionError as e:
        raise RefusalError(str(e)) from e
    if everything:
        # The plan says where it came from; the interface names its own action.
        logger.info(
            "a selection of %s release(s) and %s track(s) was written from the "
            "interface: %s",
            plan["totals"]["releases"],
            plan["totals"]["tracks"],
            plan["selection_id"],
        )
    return jsonify(
        {
            "selection_id": plan["selection_id"],
            "scan_id": plan["scan_id"],
            "source": plan["source"],
            "totals": plan["totals"],
            "releases": [entry["title"] for entry in plan["releases"]],
            "tracks": [entry["title"] for entry in plan["tracks"]],
            "notes": plan["notes"],
        }
    ), 201


@navidrome_api.post("/preview")
def preview() -> Response:
    """Check a plan against the library and the service, as a job."""
    data = payload()
    selection_id = _text(data, "selection", required=True)
    limit = _limit(data)
    configured = _configured(credentials=True)
    if (busy := _busy("navidrome-preview")) is not None:
        return jsonify(busy[0]), busy[1]
    job = tab.start_job(
        "navidrome-preview",
        f"Checking selection {selection_id}",
        _preview_work(configured, selection_id, limit),
        cancel=threading.Event(),
    )
    return jsonify({"id": job.id, "job": job.to_json()}), 202


def _preview_work(configured, selection_id: str, limit: int | None):
    """The tab's preview, with the preview itself in the job's own extras.

    The server-rendered page reads the token out of the job; the interface gets
    the whole document, because it draws its confirmation from it.
    """
    inner = tab.preview_work(configured, selection_id, limit=limit)

    def work(job, cancel: threading.Event) -> str:
        message = inner(job, cancel)
        entry = tab.previews().get(job.extra.get("token") or "")
        if entry is not None:
            job.extra["preview_view"] = entry["view"]
        return message

    return work


@navidrome_api.post("/download")
def download() -> Response:
    """Download a previewed selection, once, with the token the preview issued."""
    data = payload()
    selection_id = _text(data, "selection", required=True)
    token = _text(data, "token", required=True)
    configured = _configured(credentials=True)
    if (busy := _busy("navidrome-download")) is not None:
        return jsonify(busy[0]), busy[1]
    job = tab.start_job(
        "navidrome-download",
        f"Downloading selection {selection_id}",
        tab.download_work(configured, selection_id, token),
        cancel=threading.Event(),
    )
    return jsonify({"id": job.id, "job": job.to_json()}), 202


# -- following a job ----------------------------------------------------------


@navidrome_api.get("/job/<job_id>")
def job(job_id: str) -> Response:
    """A job, as the interface polls it: its state, and the tab's own extras."""
    info = get_jobs().get(job_id)
    if info is None:
        abort(404, "Unknown job")
    document = info.to_json()
    document["id"] = info.id
    document["extra"] = dict(info.extra)
    # How the card draws it: a finished job says what it finished, not which
    # step it was on, and its bar is full rather than sliding.
    document["view"] = tab.job_view(info)
    return jsonify(document)


@navidrome_api.post("/job/<job_id>/cancel")
def cancel(job_id: str) -> Response:
    """Ask a running job to stop. It keeps what it has already done."""
    info = get_jobs().get(job_id)
    if info is None:
        abort(404, "Unknown job")
    flag = tab.cancels().get(job_id)
    if flag is None:
        return jsonify({"cancelled": False, "message": "this job cannot be cancelled"})
    flag.set()
    return jsonify({"cancelled": True, "id": job_id})


# -- errors -------------------------------------------------------------------


@navidrome_api.errorhandler(RefusalError)
def _refused(error: RefusalError):
    return jsonify({"message": str(error)}), 400


@navidrome_api.errorhandler(NavidromeConfigError)
def _unconfigured(error: NavidromeConfigError):
    return jsonify({"message": str(error)}), 400


@navidrome_api.errorhandler(CatalogError)
def _catalog_failed(error: CatalogError):
    return jsonify({"message": str(error)}), 400


__all__ = ["navidrome_api"]
