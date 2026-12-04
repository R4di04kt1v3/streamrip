"""How a scan, a comparison, a report, a selection plan and a download read in
the terminal.

Only presentation: every function takes plain documents or models and prints
them, and nothing here decides what to do.
"""

import json

import click

from ..console import console
from .models import AlbumState, Coverage, Mode
lazy from . import download as downloads
lazy from . import report as reports


def coverage(coverage: Coverage) -> str:
    return {
        Coverage.COMPLETE: "[green]complete[/green]",
        Coverage.PARTIAL: "[yellow]partial[/yellow]",
        Coverage.FAILED: "[red]failed[/red]",
    }[coverage]


def show_comparison(comparison, limit: int):
    """One comparison as lines: who, how complete, and what is what."""
    console.print(f"Provider: {comparison.remote.source if comparison.remote else ''}")
    if comparison.remote is not None:
        console.print(
            f"Remote artist: {comparison.remote.name} ({comparison.remote.id})",
            markup=False,
        )
    if comparison.local is None:
        console.print("Local artist: not in the library")
    else:
        console.print(
            f"Local artist: {comparison.local.name} ({comparison.local.id})",
            markup=False,
        )
    console.print(f"Coverage: remote {comparison.coverage.value}")
    console.print(f"Local absence: {comparison.absence_basis.value}")
    counts = comparison.state_counts
    total = len(comparison.albums)
    console.print(f"Releases compared: {total}")
    for state in AlbumState:
        if count := counts.get(state, 0):
            console.print(f"  {state.value}: {count}")
    if comparison.filtered:
        console.print(f"Left out by policy: {len(comparison.filtered)}")
    console.print(f"Missing recordings: {len(comparison.missing_recordings)}")
    for note in comparison.notes:
        console.print(f"Note: {note}", markup=False, highlight=False)
    if not comparison.failures:
        console.print("Failures: none")
    else:
        console.print(f"Failures: {len(comparison.failures)}")
        for failure in comparison.failures[:10]:
            console.print(
                f"  {failure.kind.value} {failure.entity}: {failure.detail}",
                markup=False,
                highlight=False,
            )
    for album in comparison.albums[:limit]:
        console.print(
            f"  {album.state.value}: {album.remote.title} ({album.remote.id}) - "
            f"{len(album.confirmed_tracks)}/{len(album.tracks)} track(s) confirmed",
            markup=False,
            highlight=False,
        )
        for track in album.missing_tracks[:5]:
            console.print(
                f"      missing: {track.remote.title}", markup=False, highlight=False
            )
        if len(album.missing_tracks) > 5:
            console.print(f"      ... {len(album.missing_tracks) - 5} more missing")
    hidden = len(comparison.albums) - limit
    if hidden > 0:
        console.print(f"  ... {hidden} more (--limit)")


def show_catalog(found, limit: int):
    """One catalog as lines: who, how much, how completely."""
    console.print(f"Provider: {found.source}")
    if found.artist is None:
        console.print("Artist: not resolved")
    else:
        console.print(f"Artist: {found.artist.name} ({found.artist.id})", markup=False)
    if found.candidates:
        console.print(f"Candidates: {len(found.candidates)}")
        for candidate in found.candidates[:limit]:
            console.print(
                f"  {candidate.id}  {candidate.name}",
                markup=False,
                highlight=False,
            )
        hidden = len(found.candidates) - limit
        if hidden > 0:
            console.print(f"  ... {hidden} more")
    console.print(f"Releases: {len(found.albums)}")
    console.print(f"Tracks: {found.track_count}")
    if found.release_types:
        console.print(f"Release types: {', '.join(found.release_types)}")
    console.print(f"Coverage: {coverage(found.coverage)}")
    for note in found.notes:
        console.print(f"Note: {note}", markup=False, highlight=False)
    if not found.failures:
        console.print("Failures: none")
    else:
        console.print(f"Failures: {len(found.failures)}")
        for failure in found.failures[:10]:
            console.print(
                f"  {failure.kind.value} {failure.entity}: {failure.detail}",
                markup=False,
                highlight=False,
            )
        if len(found.failures) > 10:
            console.print(f"  ... {len(found.failures) - 10} more")
    for album in found.albums[:limit]:
        details = [
            str(album.year) if album.year else "",
            ", ".join(album.release_types),
            f"{album.tracks_read} track(s)",
        ]
        line = "  " + " - ".join(
            [f"{album.id}  {album.title}", *[d for d in details if d]]
        )
        if album.tracks_incomplete:
            line += " [fewer tracks than the service says]"
        console.print(line, markup=False, highlight=False)
    hidden = len(found.albums) - limit
    if hidden > 0:
        console.print(f"  ... {hidden} more (--limit)")


def show_artist(found):
    """The inventory as lines: what came back, what did not, and why."""
    console.print(f"Mode: {found.mode.value}")
    if found.requested is not None and found.requested != len(found.artists):
        console.print(f"Artists: {len(found.artists)} of {found.requested}")
    else:
        console.print(f"Artists: {len(found.artists)}")
    console.print(f"Albums: {found.album_count}")
    console.print(f"Tracks: {found.track_count}")
    if found.mode is Mode.STARRED:
        console.print(f"Starred artists: {found.starred_count}")
    console.print(f"Coverage: {coverage(found.coverage)}")
    if found.mode is Mode.ALL:
        console.print(f"Library coverage: {found.library_coverage.value}")
        if found.orphan_albums:
            console.print(f"Releases filed under no artist: {len(found.orphan_albums)}")
    missing = found.albums_with_missing_tracks
    if missing:
        console.print(
            f"Releases with fewer tracks than the server says: {len(missing)}",
        )
    for note in found.notes:
        console.print(f"Note: {note}", markup=False, highlight=False)
    for lookup in found.lookups:
        asked = (
            f'"{lookup.query}"'
            if lookup.query is not None
            else f"id {lookup.artist_id}"
        )
        candidates = ", ".join(
            f"{candidate.name} ({candidate.id})" for candidate in lookup.candidates
        )
        detail = f" - {lookup.detail}" if lookup.detail else ""
        found_here = f" [{candidates}]" if candidates else ""
        console.print(
            f"  {asked}: {lookup.status.value}{detail}{found_here}",
            markup=False,
            highlight=False,
        )
    if not found.failures:
        console.print("Failures: none")
        return
    console.print(f"Failures: {len(found.failures)}")
    for failure in found.failures[:10]:
        console.print(
            f"  {failure.kind.value} {failure.entity}: {failure.detail}",
            markup=False,
            highlight=False,
        )
    if len(found.failures) > 10:
        console.print(f"  ... {len(found.failures) - 10} more")


def show_scan(result, document, path):
    counts = document["counts"]
    console.print(f"Scan: {document['scan_id']}")
    console.print(f"Mode: {document['mode']}   Provider: {document['source']}")
    console.print(f"Status: {document['status']}")
    console.print(f"Artists: {counts['artists']}")
    console.print(f"Releases: {counts['releases']}")
    for state, count in sorted(counts["states"].items()):
        console.print(f"  {state}: {count}")
    console.print(f"Missing recordings: {counts['missing_recordings']}")
    if counts["releases_not_inspected"]:
        console.print(
            f"Releases whose tracks were not inspected: "
            f"{counts['releases_not_inspected']}"
        )
    console.print(f"Failures: {counts['failures']}")
    cache = document["cache"]
    console.print(
        f"Cache: {cache['hits']} hit(s), {cache['misses']} miss(es)"
        if cache["enabled"]
        else "Cache: disabled"
    )
    console.print(f"Provider operations: {document['requests']['provider_operations']}")
    console.print(f"Elapsed: {document['elapsed_seconds']}s")
    for note in document["notes"]:
        console.print(f"Note: {note}", markup=False, highlight=False)
    if path is not None:
        console.print(f"Report: {path}", markup=False, highlight=False)


def show_report(document, limit: int):
    """One (possibly filtered) report as lines."""
    facts = reports.summary(document)
    schema = facts["schema_version"]
    if facts.get("upgraded_from"):
        schema = f"{facts['upgraded_from']}, read as {schema}"
    console.print(f"Scan: {facts['scan_id']}  (schema {schema})")
    console.print(f"Status: {facts['status']}   Mode: {facts['mode']}")
    console.print(f"Provider: {facts['source']}")
    console.print(
        f"Started: {facts['started_at']}  Elapsed: {facts['elapsed_seconds']}s"
    )
    if narrowed := document.get("filter"):
        asked = ", ".join(
            f"{name}={value}"
            for name, value in narrowed.items()
            if value not in {None, False}
        )
        console.print(f"Filtered: {asked or 'nothing'}", markup=False, highlight=False)
    counts = facts["counts"]
    console.print(f"Artists: {counts.get('artists', 0)}")
    console.print(f"Releases: {counts.get('releases', 0)}")
    for state, count in sorted((counts.get("states") or {}).items()):
        console.print(f"  {state}: {count}")
    console.print(f"Missing recordings: {counts.get('missing_recordings', 0)}")
    if counts.get("releases_not_inspected"):
        console.print(
            f"Releases whose tracks were not inspected: "
            f"{counts['releases_not_inspected']}"
        )
    for note in facts["notes"]:
        console.print(f"Note: {note}", markup=False, highlight=False)
    failures = facts["failures"]
    console.print(f"Failures: {len(failures)}")
    for failure in failures[:10]:
        console.print(
            f"  {failure.get('kind')} {failure.get('entity')}: {failure.get('detail')}",
            markup=False,
            highlight=False,
        )
    shown = 0
    for entry in document.get("artists") or []:
        remote = (entry.get("remote") or {}).get("name") or "(not on the service)"
        local = (entry.get("local") or {}).get("name") or "(not in the library)"
        console.print(f"{remote}  /  {local}", markup=False, highlight=False)
        for note in entry.get("notes") or []:
            console.print(f"  note: {note}", markup=False, highlight=False)
        for album in entry.get("albums") or []:
            if shown >= limit:
                break
            shown += 1
            console.print(
                f"  {album.get('state')}: {album.get('title')} "
                f"({album.get('id')}) - {album.get('confirmed', 0)}/"
                f"{len(album.get('tracks') or [])} track(s) confirmed",
                markup=False,
                highlight=False,
            )
            for reason in album.get("reasons") or []:
                console.print(f"      {reason}", markup=False, highlight=False)
            missing = [
                track
                for track in album.get("tracks") or []
                if str(track.get("state")) == "missing"
            ]
            for track in missing[:10]:
                console.print(
                    f"      missing: {track.get('id')}  {track.get('title') or ''}",
                    markup=False,
                    highlight=False,
                )
            if len(missing) > 10:
                console.print(f"      ... {len(missing) - 10} more missing")
    total = counts.get("releases", 0)
    if total > shown:
        console.print(f"  ... {total - shown} more (--limit)")


def show_diff(change):
    """One report comparison as lines."""
    console.print(f"Diff: {change['before']} -> {change['after']}")
    console.print(
        "Comparable: " + ("yes" if change["comparable"] else "[yellow]no[/yellow]")
    )
    for reason in change["reasons"]:
        console.print(f"  why not: {reason}", markup=False, highlight=False)
    for note in change["notes"]:
        console.print(f"Note: {note}", markup=False, highlight=False)

    def section(label: str, entries: list, key: str = "id"):
        console.print(f"{label}: {len(entries)}")
        for entry in entries[:10]:
            name = entry.get("title") or ""
            ident = entry.get(key) or entry.get("isrc") or ""
            console.print(f"  {ident}  {name}", markup=False, highlight=False)
        if len(entries) > 10:
            console.print(f"  ... {len(entries) - 10} more")

    if change["changes_are_unverified"]:
        console.print(
            "The changes below are unverified: the two scans are not comparable, "
            "so a difference may be a difference in what was read, not in the "
            "library.",
            markup=False,
            highlight=False,
        )
    section("Newly listed releases", change["new_releases"])
    section("Releases no longer listed", change["releases_no_longer_listed"])
    section("Newly missing recordings", change["newly_missing_recordings"])
    section("Recordings now present", change["recordings_now_present"], key="isrc")
    section("Still missing", change["unresolved"], key="isrc")
    console.print(f"Releases that changed state: {len(change['state_changes'])}")
    for entry in change["state_changes"][:10]:
        console.print(
            f"  {entry.get('id')}  {entry.get('before')} -> {entry.get('after')}",
            markup=False,
            highlight=False,
        )
    if change["availability_changes"]:
        console.print(f"Availability changed: {len(change['availability_changes'])}")
        for entry in change["availability_changes"][:10]:
            console.print(
                f"  {entry.get('id')}  {entry.get('before')} -> {entry.get('after')}",
                markup=False,
                highlight=False,
            )


def show_offers(found) -> None:
    """The releases of a report, and what may be chosen from each."""
    console.print(f"Report: {found.scan_id} ({found.status})  Provider: {found.source}")
    for at, offer in enumerate(found.offers, start=1):
        mark = "release" if offer.eligible else "      "
        console.print(
            f"  {at:3}  {mark}  {offer.state}  {offer.title}  [{offer.album_id}]",
            markup=False,
            highlight=False,
        )
        if offer.eligible:
            continue
        console.print(
            f"        {offer.reason or 'review it first'}",
            markup=False,
            highlight=False,
        )
        for track in offer.tracks[:5]:
            console.print(
                f"        missing track {track.track_id}  {track.title or ''}",
                markup=False,
                highlight=False,
            )
        if len(offer.tracks) > 5:
            console.print(f"        ... {len(offer.tracks) - 5} more missing track(s)")


def show_plan(plan, path, dry_run: bool) -> None:
    """One plan as lines."""
    console.print(f"Selection: {plan['selection_id']}")
    console.print(f"Scan: {plan['scan_id']}   Provider: {plan['source']}")
    console.print(f"Releases: {plan['totals']['releases']}")
    for release in plan["releases"][:20]:
        console.print(
            f"  {release['album_id']}  {release['title']}",
            markup=False,
            highlight=False,
        )
    console.print(f"Tracks: {plan['totals']['tracks']}")
    for track in plan["tracks"][:20]:
        console.print(
            f"  {track['track_id']}  {track['title'] or ''} "
            f"({track['album_title'] or track['album_id']})",
            markup=False,
            highlight=False,
        )
    console.print(
        "Nothing was downloaded: a plan is a proposal, and the phase that fetches "
        "re-checks the library and the provider first."
    )
    if dry_run:
        console.print("Dry run: no plan was written.")
    elif path is not None:
        console.print(f"Plan: {path}", markup=False, highlight=False)


def say_nothing_chosen(as_json: bool) -> None:
    if as_json:
        click.echo(json.dumps({"written": False, "selected": 0}, ensure_ascii=False))
        return
    console.print("Nothing chosen: no plan was written, and the report is unchanged.")


def show_preview(view: dict) -> None:
    console.print(f"Selection: {view['selection_id']}")
    console.print(f"Scan: {view['scan_id']}   Provider: {view['source']}")
    console.print(f"Destination: {view['destination']}", markup=False, highlight=False)
    if quality := view["quality"]:
        console.print(
            f"Quality: {quality.get('source')} {quality.get('level')}"
            + (f" ({quality['label']})" if quality.get("label") else ""),
            markup=False,
            highlight=False,
        )
    inventory = view["inventory"]
    console.print(
        f"Library: {inventory.get('releases', 0)} release(s), "
        f"{inventory.get('tracks', 0)} track(s), "
        f"{'verified' if inventory.get('verified') else 'not verified'}"
    )
    console.print(
        "Provider: "
        + (
            "checked"
            if view["provider_checked"]
            else "not checked (see --check-provider)"
        )
    )
    totals = view["totals"]
    console.print(
        f"Targets: {totals['targets']} - {totals['executable']} to download, "
        f"{totals['refused']} refused"
    )
    if totals.get("deferred"):
        console.print(
            f"This run: {totals['run']} target(s); {totals['deferred']} left for a "
            "later run by --limit"
        )
    for target in view["targets"]:
        console.print(
            f"  {target['state']}: {target['kind']} {target['id']}  {target['title']}"
            + ("  (deferred)" if target.get("deferred") else ""),
            markup=False,
            highlight=False,
        )
        if target["detail"]:
            console.print(f"      {target['detail']}", markup=False, highlight=False)
    for note in view["notes"]:
        console.print(f"Note: {note}", markup=False, highlight=False)


def show_execution(record: dict, path) -> None:
    facts = downloads.summary(record)
    console.print(f"Execution: {facts['execution_id']}")
    console.print(f"Status: {facts['status']}")
    if facts["limited"]:
        console.print(
            f"This run fetched {facts['totals'].get('run', 0)} of "
            f"{facts['totals'].get('executable', 0)} target(s): "
            f"{facts['deferred']} were left by --limit, and cannot be retried "
            "from this record's outcome",
            markup=False,
            highlight=False,
        )
    console.print(f"Selection: {facts['selection_id']}   Scan: {facts['scan_id']}")
    console.print(
        f"Downloaded: {facts['counts'].get('downloaded', 0)}   "
        f"already present: {facts['counts'].get('already_present', 0)}   "
        f"in history: {facts['counts'].get('skipped_by_history', 0)}   "
        f"failed: {facts['counts'].get('failed', 0)}"
    )
    if facts["destination"]:
        console.print(
            f"Destination: {facts['destination']}", markup=False, highlight=False
        )
    for target in record.get("targets") or []:
        console.print(
            f"  {target.get('state')}: {target.get('kind')} {target.get('id')}  "
            f"{target.get('title')}",
            markup=False,
            highlight=False,
        )
        if target.get("detail"):
            console.print(
                f"      {target.get('detail')}", markup=False, highlight=False
            )
        for track in target.get("tracks") or []:
            console.print(
                f"      {track.get('state')}: {track.get('id')}  {track.get('title')}",
                markup=False,
                highlight=False,
            )
    if path is not None:
        console.print(f"Record: {path}", markup=False, highlight=False)
