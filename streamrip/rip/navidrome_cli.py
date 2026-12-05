"""`streamrip navidrome`: what the library holds, what a provider has, and the gap.

The server is only ever read (`check`, `artists`, `inventory`). The comparison
commands (`catalog`, `compare`, `scan`) read a music provider's catalog through
streamrip's own clients, and never download. `select` chooses from a stored
report and writes a plan; `download` checks that plan again and hands what is
still missing to streamrip's own download pipeline; `execution` reads what came
of it.

Each command is a plain Click command that hands its asynchronous work to
`cli.coro`, the download commands' own handling (Ctrl-C, SIGTERM, exit codes),
as `playlist download` does.
"""

import json
import logging
import time

import click

# Lazy: cli.py imports this module before it defines these, and --help is not
# to pay for aiohttp.
lazy from rich.markup import escape

from ..console import console, err_console
lazy from ..exceptions import AuthenticationError, MissingCredentialsError
lazy from ..navidrome import download as downloads
lazy from ..navidrome import render
lazy from ..navidrome import report as reports
lazy from ..navidrome import selection as selections
lazy from ..navidrome.api import NavidromeClient, NavidromeError
lazy from ..navidrome.cache import Cache, CacheError, cache_path
lazy from ..navidrome.catalog import (
    CatalogError,
    catalog_for_id,
    catalog_for_name,
    check_source,
    client_for,
    scope_for,
)
lazy from ..navidrome.compare import LibraryIndex, Policy, compare_artist
lazy from ..navidrome.config import NavidromeConfigError, config_path, load
lazy from ..navidrome.inventory import all_artists, manual_artists, starred_artists
lazy from ..navidrome.models import (
    AbsenceBasis,
    AlbumState,
    Coverage,
    LibraryCoverage,
    LookupStatus,
    TrackState,
)
lazy from ..navidrome.scan import (
    ALL,
    ARTISTS,
    STARRED,
    ScanRequest,
    policy_from_config,
    scan_and_store,
)
lazy from .cli import _require_config, coro
lazy from .interactive import Confirm, Prompt


@click.group()
def navidrome():
    """Compare a Navidrome library with a music provider (read-only).

    Reads the server's own API and changes nothing there. The settings are in
    navidrome.toml, beside the streamrip config in use; docs/navidrome.md has
    the example and the setup.
    """


@navidrome.command("check")
@click.pass_context
def check(ctx):
    """Check the connection, the login and what the server can do."""

    async def run():
        settings = _settings(ctx)
        async with NavidromeClient(settings) as client:
            try:
                info = await client.server_info()
                artists = await client.artists()
            except NavidromeError as e:
                _fail(ctx, e)
                return

        console.print(f"Server: [bold]{escape(settings.url)}[/bold]")
        kind = " ".join(
            part
            for part in (
                escape(info.server_type or "unknown"),
                escape(info.server_version or ""),
            )
            if part
        )
        console.print(f"Type: {kind} (API {escape(info.api_version or 'unknown')})")
        console.print(
            "OpenSubsonic: "
            + ("[green]yes[/green]" if info.open_subsonic else "[yellow]no[/yellow]")
        )
        console.print(
            f"Extensions: {escape(', '.join(info.extensions)) or 'none listed'}"
        )
        console.print(f"Artists: {len(artists)}")
        console.print(
            f"Log in: [green]ok[/green] as [bold]{escape(settings.username)}[/bold]"
            f" ({escape(str(settings.path))})"
        )

    coro(run)()


@navidrome.command("artists")
@click.option(
    "-n",
    "--limit",
    default=25,
    show_default=True,
    type=click.IntRange(min=1),
    help="How many artists to list.",
)
@click.option("--json", "as_json", is_flag=True, help="Print them as JSON.")
@click.pass_context
def artists(ctx, limit, as_json):
    """List the artists in the library."""

    async def run():
        settings = _settings(ctx)
        async with NavidromeClient(settings) as client:
            try:
                found = await client.artists()
            except NavidromeError as e:
                _fail(ctx, e)
                return

        # An artist the server could not name goes last, not on top.
        found.sort(key=lambda a: (not a.name, a.name.casefold(), a.id))
        if as_json:
            click.echo(
                json.dumps(
                    [
                        {
                            "id": artist.id,
                            "name": artist.name,
                            "album_count": artist.album_count,
                            "musicbrainz_id": artist.musicbrainz_id,
                        }
                        for artist in found[:limit]
                    ],
                    indent=2,
                    ensure_ascii=False,
                )
            )
            return
        for artist in found[:limit]:
            albums = "" if artist.album_count is None else f"  ({artist.album_count})"
            # markup=False: a name is the server's text, "[/x]" included.
            console.print(f"  {artist.name}{albums}", markup=False, highlight=False)
        hidden = len(found) - limit
        more = f", {hidden} more (--limit)" if hidden > 0 else ""
        console.print(f"{len(found)} artists{more}", markup=False, highlight=False)

    coro(run)()


@navidrome.command("catalog")
@click.option(
    "--source",
    required=True,
    metavar="PROVIDER",
    help="The music service to read: qobuz, tidal or spotify.",
)
@click.option("--artist", metavar="NAME", help="The artist to read, by name.")
@click.option(
    "--artist-id", metavar="ID", help="The artist to read, by provider-specific id."
)
@click.option(
    "-n",
    "--limit",
    default=20,
    show_default=True,
    type=click.IntRange(min=1),
    help="How many releases to list.",
)
@click.option(
    "--refresh",
    "refresh",
    is_flag=True,
    help="Read from the service again, ignoring the cache (and store what it reads).",
)
@click.option(
    "--no-cache",
    "no_cache",
    is_flag=True,
    help="Do not read or write the cache at all.",
)
@click.option("--json", "as_json", is_flag=True, help="Print the catalog as JSON.")
@click.pass_context
def catalog_command(ctx, source, artist, artist_id, limit, refresh, no_cache, as_json):
    """Read one artist's catalog from a music service (metadata only).

    Exactly one of --artist NAME and --artist-id ID: a name that matches more
    than one artist is answered with the candidates and their ids, never with
    one artist's catalog. Nothing is downloaded, and no provider login is
    created here: run `streamrip login <source>` first.
    """
    if (artist is None) == (artist_id is None):
        raise click.UsageError(
            "give one of --artist NAME or --artist-id ID (not both, not neither)."
        )

    async def run():
        config = _require_config(ctx)
        try:
            name = check_source(source)
        except CatalogError as e:
            raise click.UsageError(str(e)) from e

        client = client_for(name, config)
        scope = scope_for(name, config)
        quiet = logging.getLogger("streamrip")
        previous = quiet.level
        if as_json:
            # The document goes to stdout, where streamrip's log lines also go.
            quiet.setLevel(logging.ERROR)
        try:
            try:
                await client.login()
            except MissingCredentialsError as e:
                raise click.ClickException(
                    f"not logged in to {name}: run `streamrip login {name}` first"
                    + (f" ({e})" if str(e) else "")
                ) from e
            except AuthenticationError as e:
                raise click.ClickException(
                    f"{name} refused the login: {e}. Run `streamrip login {name}` "
                    "again."
                ) from e
            cache = _cache_for_config(config, refresh=refresh, no_cache=no_cache)
            try:
                found = (
                    await catalog_for_id(
                        client,
                        name,
                        artist_id,
                        cache=cache,
                        scope=scope,
                        refresh=refresh,
                    )
                    if artist_id
                    else await catalog_for_name(
                        client, name, artist, cache=cache, scope=scope, refresh=refresh
                    )
                )
            finally:
                if cache is not None:
                    cache.close()
        finally:
            quiet.setLevel(previous)
            await client.close()

        if as_json:
            click.echo(json.dumps(_catalog_json(found), ensure_ascii=False, indent=2))
            return
        render.show_catalog(found, limit)
        if found.coverage is Coverage.FAILED:
            ctx.exit(1)

    coro(run)()


@navidrome.command("compare")
@click.option(
    "--source",
    required=True,
    metavar="PROVIDER",
    help="The music service to compare with: qobuz, tidal or spotify.",
)
@click.option("--artist", metavar="NAME", help="The artist to compare, by name.")
@click.option(
    "--artist-id", metavar="ID", help="The artist to compare, by provider-specific id."
)
@click.option(
    "--library-artist",
    metavar="NAME",
    help="The library artist to compare with (default: the same name).",
)
@click.option(
    "--library-artist-id",
    metavar="ID",
    help="The library artist to compare with, by id.",
)
@click.option("--no-singles", is_flag=True, help="Leave singles out.")
@click.option("--no-eps", is_flag=True, help="Leave EPs out.")
@click.option("--no-live", is_flag=True, help="Leave live releases out.")
@click.option("--no-remixes", is_flag=True, help="Leave remixes out.")
@click.option(
    "--compilations", is_flag=True, help="Include compilations (left out by default)."
)
@click.option(
    "-n",
    "--limit",
    default=20,
    show_default=True,
    type=click.IntRange(min=1),
    help="How many releases and missing tracks to list.",
)
@click.option(
    "--refresh",
    "refresh",
    is_flag=True,
    help="Read the catalog again, ignoring the cache (and store what it reads).",
)
@click.option(
    "--no-cache",
    "no_cache",
    is_flag=True,
    help="Do not read or write the cache at all.",
)
@click.option(
    "--verify-library/--no-verify-library",
    "verify_library",
    default=None,
    help=(
        "Read the whole library first, so a release missing from this artist's "
        "own records can be checked against every artist (the default: see "
        "[scan] verify_library)."
    ),
)
@click.option("--json", "as_json", is_flag=True, help="Print the comparison as JSON.")
@click.pass_context
def compare(
    ctx,
    source,
    artist,
    artist_id,
    library_artist,
    library_artist_id,
    no_singles,
    no_eps,
    no_live,
    no_remixes,
    compilations,
    limit,
    refresh,
    no_cache,
    verify_library,
    as_json,
):
    """Compare one service artist with the library (read-only, no downloads).

    Reads the service's catalog and the library's own records and says what is
    complete, what is an edition of something owned, what is genuinely missing
    and what cannot be decided. Nothing is downloaded, nothing is written, and
    no absence is claimed from incomplete local data.
    """
    if (artist is None) == (artist_id is None):
        raise click.UsageError(
            "give one of --artist NAME or --artist-id ID (not both, not neither)."
        )
    if library_artist is not None and library_artist_id is not None:
        raise click.UsageError(
            "give one of --library-artist NAME or --library-artist-id ID."
        )

    policy = Policy(
        singles=not no_singles,
        eps=not no_eps,
        live=not no_live,
        remixes=not no_remixes,
        compilations=compilations,
    )

    async def run():
        config = _require_config(ctx)
        try:
            name = check_source(source)
        except CatalogError as e:
            raise click.UsageError(str(e)) from e
        # Both sides are needed, and the library's settings are read here, before
        # a single provider request: a missing navidrome.toml must not cost a
        # catalog read that is then thrown away.
        navidrome_settings = _settings(ctx)
        scope = scope_for(name, config)

        quiet = logging.getLogger("streamrip")
        previous = quiet.level
        if as_json:
            # The document goes to stdout, where streamrip's log lines also go.
            quiet.setLevel(logging.ERROR)
        client = client_for(name, config)
        try:
            try:
                await client.login()
            except MissingCredentialsError as e:
                raise click.ClickException(
                    f"not logged in to {name}: run `streamrip login {name}` first"
                    + (f" ({e})" if str(e) else "")
                ) from e
            except AuthenticationError as e:
                raise click.ClickException(
                    f"{name} refused the login: {e}. Run `streamrip login {name}` "
                    "again."
                ) from e
            cache = _cache_for(navidrome_settings, refresh=refresh, no_cache=no_cache)
            try:
                catalog = (
                    await catalog_for_id(
                        client,
                        name,
                        artist_id,
                        cache=cache,
                        scope=scope,
                        refresh=refresh,
                    )
                    if artist_id
                    else await catalog_for_name(
                        client,
                        name,
                        artist,
                        cache=cache,
                        scope=scope,
                        refresh=refresh,
                    )
                )
            finally:
                if cache is not None:
                    cache.close()
        finally:
            quiet.setLevel(previous)
            await client.close()

        if catalog.artist is None:
            if as_json:
                click.echo(
                    json.dumps(
                        _catalog_json(catalog) | {"comparison": None},
                        ensure_ascii=False,
                        indent=2,
                    )
                )
            else:
                render.show_catalog(catalog, limit)
                console.print("Nothing was compared: the artist is not resolved.")
            return

        comparison = await _compare_with_library(
            navidrome_settings,
            catalog,
            library_artist,
            library_artist_id,
            policy,
            verify_library=(
                navidrome_settings.scan.verify_library
                if verify_library is None
                else verify_library
            ),
        )
        if comparison is None:
            return  # the local artist is ambiguous: candidates were printed
        if as_json:
            click.echo(
                json.dumps(_comparison_json(comparison), ensure_ascii=False, indent=2)
            )
        else:
            render.show_comparison(comparison, limit)
        if comparison.coverage is Coverage.FAILED:
            ctx.exit(1)

    coro(run)()


async def _compare_with_library(
    settings,
    catalog,
    library_artist,
    library_artist_id,
    policy,
    *,
    verify_library=False,
):
    """Read the local artist and compare; None when the library is ambiguous."""
    library = None
    async with NavidromeClient(settings) as navidrome:
        if library_artist_id or library_artist:
            inventory = await manual_artists(
                navidrome,
                ids=(library_artist_id,) if library_artist_id else (),
                names=(library_artist,) if library_artist else (),
            )
        else:
            inventory = await manual_artists(navidrome, names=(catalog.artist.name,))
        if verify_library:
            # One read of the whole library, once: the index then answers for
            # the releases this artist's own records cannot (a collaboration
            # filed under somebody else, a song on a compilation).
            whole = await all_artists(navidrome, verify_albums=True)
            if whole.coverage is not Coverage.FAILED:
                library = LibraryIndex.from_inventory(whole)

    lookup = inventory.lookups[0] if inventory.lookups else None
    if lookup is not None and lookup.status is LookupStatus.AMBIGUOUS:
        console.print(
            f"The library has {len(lookup.candidates)} artists of this name; "
            "choose one with --library-artist-id:"
        )
        for candidate in lookup.candidates:
            console.print(
                f"  {candidate.id}  {candidate.name}", markup=False, highlight=False
            )
        return None
    if lookup is not None and lookup.status is LookupStatus.FAILED:
        raise click.ClickException(f"the library could not be read: {lookup.detail}")
    local = inventory.artists[0] if inventory.artists else None

    # What licenses an absence: the artist's own releases read in full, or a
    # verified whole library. Nothing else.
    read_in_full = inventory.coverage is Coverage.COMPLETE and not inventory.failures
    coverage = inventory.library_coverage
    if library is not None and library.trusted:
        basis = AbsenceBasis.LIBRARY
        coverage = LibraryCoverage.VERIFIED
    elif inventory.library_coverage is LibraryCoverage.VERIFIED:
        basis = AbsenceBasis.LIBRARY
    elif read_in_full:
        basis = AbsenceBasis.ARTIST
    else:
        basis = AbsenceBasis.NONE

    return compare_artist(
        catalog,
        local,
        absence_basis=basis,
        library_coverage=coverage,
        orphans=inventory.orphan_albums,
        policy=policy,
        library=library,
    )


def _comparison_json(comparison) -> dict:
    """One comparison as a document: states, evidence, and what it rests on."""
    return {
        "schema_version": 1,
        "source": comparison.remote.source if comparison.remote else "",
        "artist": (
            None
            if comparison.remote is None
            else {
                "id": comparison.remote.id,
                "name": comparison.remote.name,
            }
        ),
        "local_artist": (
            None
            if comparison.local is None
            else {
                "id": comparison.local.id,
                "name": comparison.local.name,
            }
        ),
        "coverage": comparison.coverage.value,
        "library_coverage": comparison.library_coverage.value,
        "absence_basis": comparison.absence_basis.value,
        "notes": list(comparison.notes),
        "filtered": [
            {"id": album_id, "description": description}
            for album_id, description in comparison.filtered
        ],
        "failures": [
            {
                "kind": failure.kind.value,
                "entity": failure.entity,
                "detail": failure.detail,
            }
            for failure in comparison.failures
        ],
        "totals": {
            "releases": len(comparison.albums),
            "states": {
                state.value: count
                for state, count in sorted(
                    comparison.state_counts.items(), key=lambda item: item[0].value
                )
            },
            "missing_recordings": len(comparison.missing_recordings),
        },
        "albums": [_album_comparison_json(album) for album in comparison.albums],
        "missing_recordings": [
            {
                "title": recording.title,
                "isrc": recording.isrc,
                "releases": [
                    {"source": source, "id": release_id, "title": title}
                    for source, release_id, title in recording.releases
                ],
            }
            for recording in comparison.missing_recordings
        ],
    }


def _album_comparison_json(album) -> dict:
    return {
        "state": album.state.value,
        "id": album.remote.id,
        "title": album.remote.title,
        "release_types": list(album.remote.release_types),
        "year": album.remote.year,
        "edition": album.remote.version,
        "local_id": album.local.id if album.local else None,
        "local_title": album.local.title if album.local else None,
        "same_local_album_as": album.same_local_album_as,
        "confirmed": len(album.confirmed_tracks),
        "missing": [track.remote.id for track in album.missing_tracks],
        "unresolved": [track.remote.id for track in album.unresolved_tracks],
        "local_only": [track.id for track in album.local_only],
        "reasons": list(album.reasons),
        "evidence": [
            {"kind": item.kind, "weight": item.weight, "detail": item.detail}
            for item in album.evidence
        ],
        "tracks": [
            {
                "id": track.remote.id,
                "title": track.remote.title,
                "state": track.state.value,
                "local_id": track.local.id if track.local else None,
                "duration_delta_ms": track.duration_delta_ms,
                "evidence": [
                    {"kind": item.kind, "weight": item.weight, "detail": item.detail}
                    for item in track.evidence
                ],
            }
            for track in album.tracks
        ],
    }


@navidrome.command("inventory")
@click.option(
    "--all", "every_artist", is_flag=True, help="Every artist of the library."
)
@click.option("--starred", "starred_only", is_flag=True, help="The starred artists.")
@click.option(
    "--artist",
    "names",
    multiple=True,
    metavar="NAME",
    help="An artist by name (repeatable).",
)
@click.option(
    "--artist-id",
    "ids",
    multiple=True,
    metavar="ID",
    help="An artist by Navidrome id (repeatable).",
)
@click.option("--json", "as_json", is_flag=True, help="Print the inventory as JSON.")
@click.pass_context
def inventory(ctx, every_artist, starred_only, names, ids, as_json):
    """Read an inventory and report what it covers.

    One mode per run: --all, --starred, or --artist/--artist-id. Nothing is
    downloaded and nothing in Navidrome is changed; this is the reading a later
    comparison will be built on.
    """
    modes = [
        option
        for option, chosen in (
            ("--all", every_artist),
            ("--starred", starred_only),
            ("--artist/--artist-id", bool(names or ids)),
        )
        if chosen
    ]
    if not modes:
        raise click.UsageError(
            "choose an inventory mode: --all, --starred, --artist NAME or "
            "--artist-id ID."
        )
    if len(modes) > 1:
        raise click.UsageError(
            f"{' and '.join(modes)} are different inventories: choose one."
        )

    async def run():
        settings = _settings(ctx)
        quiet = logging.getLogger("streamrip")
        previous = quiet.level
        if as_json:
            # The document goes to stdout, where streamrip's own log lines also
            # go: none of them may sit in front of it.
            quiet.setLevel(logging.ERROR)
        try:
            async with NavidromeClient(settings) as client:
                if every_artist:
                    found = await all_artists(client)
                elif starred_only:
                    found = await starred_artists(client)
                else:
                    found = await manual_artists(client, ids=ids, names=names)
        except NavidromeError as e:
            _fail(ctx, e)
            return
        finally:
            quiet.setLevel(previous)

        if as_json:
            # One document on stdout: no summary lines, no progress.
            click.echo(json.dumps(_as_json(found), ensure_ascii=False, indent=2))
            return

        render.show_artist(found)
        if found.coverage is Coverage.FAILED:
            ctx.exit(1)

    coro(run)()


def _catalog_json(found) -> dict:
    """One catalog as a document, namespaced by provider throughout."""
    return {
        "schema_version": 1,
        "source": found.source,
        "artist": (
            None
            if found.artist is None
            else {
                "id": found.artist.id,
                "name": found.artist.name,
                "album_count": found.artist.album_count,
            }
        ),
        "candidates": [
            {
                "id": candidate.id,
                "name": candidate.name,
                "album_count": candidate.album_count,
            }
            for candidate in found.candidates
        ],
        "coverage": found.coverage.value,
        "listed": found.listed,
        "release_types": list(found.release_types),
        "notes": list(found.notes),
        "totals": {
            "releases": len(found.albums),
            "tracks": found.track_count,
            "releases_with_missing_tracks": sum(
                1 for album in found.albums if album.tracks_incomplete
            ),
        },
        "failures": [
            {
                "kind": failure.kind.value,
                "entity": failure.entity,
                "detail": failure.detail,
            }
            for failure in found.failures
        ],
        "albums": [_remote_album_json(album) for album in found.albums],
    }


def _remote_album_json(album) -> dict:
    return {
        "source": album.source,
        "id": album.id,
        "title": album.title,
        "albumartist": album.albumartist,
        "artist_ids": list(album.artist_ids),
        "year": album.year,
        "release_date": album.release_date,
        "release_types": list(album.release_types),
        "version": album.version,
        "track_count": album.track_count,
        "tracks_read": album.tracks_read,
        "tracks_incomplete": album.tracks_incomplete,
        "disc_count": album.disc_count,
        "upc": album.upc,
        "musicbrainz_id": album.musicbrainz_id,
        "compilation": album.compilation,
        "available": album.available,
        "tracks": [
            {
                "source": track.source,
                "id": track.id,
                "album_id": track.album_id,
                "title": track.title,
                "artists": list(track.artists),
                "disc_number": track.disc_number,
                "track_number": track.track_number,
                "duration_ms": track.duration_ms,
                "isrc": track.isrc,
                "explicit": track.explicit,
                "available": track.available,
            }
            for track in album.tracks
        ],
    }


def _as_json(found) -> dict:
    """The inventory as one document, for a script or a later phase."""
    return {
        "schema_version": 1,
        "mode": found.mode.value,
        "coverage": found.coverage.value,
        "library_coverage": found.library_coverage.value,
        "totals": {
            "artists": len(found.artists),
            "requested": found.requested,
            "albums": found.album_count,
            "tracks": found.track_count,
            "starred_artists": found.starred_count,
            "orphan_albums": len(found.orphan_albums),
            "albums_with_missing_tracks": len(found.albums_with_missing_tracks),
        },
        "notes": list(found.notes),
        "lookups": [
            {
                "status": lookup.status.value,
                "query": lookup.query,
                "artist_id": lookup.artist_id,
                "detail": lookup.detail,
                "candidates": [
                    {
                        "id": candidate.id,
                        "name": candidate.name,
                        "album_count": candidate.album_count,
                    }
                    for candidate in lookup.candidates
                ],
            }
            for lookup in found.lookups
        ],
        "failures": [
            {
                "kind": failure.kind.value,
                "entity": failure.entity,
                "detail": failure.detail,
            }
            for failure in found.failures
        ],
        "artists": [_artist_json(artist) for artist in found.artists],
        "orphan_albums": [_album_json(album) for album in found.orphan_albums],
    }


def _artist_json(artist) -> dict:
    return {
        "id": artist.id,
        "name": artist.name,
        "sort_name": artist.sort_name,
        "musicbrainz_id": artist.musicbrainz_id,
        "album_count": artist.album_count,
        "starred": artist.starred,
        "albums": [_album_json(album) for album in artist.albums],
    }


def _album_json(album) -> dict:
    return {
        "id": album.id,
        "title": album.title,
        "albumartist": album.albumartist,
        "artist_ids": list(album.artist_ids),
        "year": album.year,
        "release_date": album.release_date,
        "release_types": list(album.release_types),
        "version": album.version,
        "compilation": album.compilation,
        "musicbrainz_id": album.musicbrainz_id,
        "upc": album.upc,
        "musicbrainz_release_group_id": album.musicbrainz_release_group_id,
        "track_count": album.track_count,
        "tracks_read": album.tracks_read,
        "tracks_incomplete": album.tracks_incomplete,
        "disc_count": album.disc_count,
        "tracks": [
            {
                "id": track.id,
                "title": track.title,
                "artists": list(track.artists),
                "album_artists": list(track.album_artists),
                "album_id": track.album_id,
                "disc_number": track.disc_number,
                "track_number": track.track_number,
                "duration_ms": track.duration_ms,
                "isrc": list(track.isrc),
                "musicbrainz_id": track.musicbrainz_id,
            }
            for track in album.tracks
        ],
    }


def _cache_for_config(config, *, refresh: bool = False, no_cache: bool = False):
    """The cache that belongs to this streamrip config, if one is configured.

    `catalog` does not otherwise need navidrome.toml; a missing one means no
    cache settings, so no cache — not an error.
    """
    if no_cache:
        return None
    try:
        settings = load(config.path)
    except NavidromeConfigError:
        return None
    return _cache_for(settings, refresh=refresh)


def _cache_for(settings, *, refresh: bool = False, no_cache: bool = False):
    """The cache of this configuration, or None when it is off or unusable.

    `refresh` is not a reason to have no cache: it says which records to *read*,
    and the run still stores what it read. `no_cache` is the one that turns the
    cache off, both ways.
    """
    if no_cache or not settings.cache.enabled:
        return None
    try:
        return Cache.from_config(settings.directory, settings.cache)
    except CacheError as e:
        err_console.print(f"Cache: {e} (continuing without it)", style="yellow")
        return None


@navidrome.command("scan")
@click.option(
    "--source",
    required=True,
    metavar="PROVIDER",
    help="The music service to scan against: qobuz, tidal or spotify.",
)
@click.option("--all", "every_artist", is_flag=True, help="Every library artist.")
@click.option("--starred", "starred_only", is_flag=True, help="The starred artists.")
@click.option(
    "--artist", "names", multiple=True, metavar="NAME", help="An artist by name."
)
@click.option(
    "--artist-id", "ids", multiple=True, metavar="ID", help="An artist by library id."
)
@click.option(
    "--remote-artist-id",
    "remote_ids",
    multiple=True,
    metavar="ID",
    help=(
        "An artist by provider id (repeatable). Pair it with the matching "
        "--artist NAME to scan an artist the library does not have."
    ),
)
@click.option(
    "--refresh",
    "refresh",
    is_flag=True,
    help="Read from the service again, ignoring the cache (and store what it reads).",
)
@click.option(
    "--no-cache",
    "no_cache",
    is_flag=True,
    help="Do not read or write the cache at all.",
)
@click.option(
    "--verify-library/--no-verify-library",
    "verify_library",
    default=None,
    help=(
        "Read the whole library first, so a release missing from this artist's "
        "own records can be checked against every artist (the default: see "
        "[scan] verify_library). --no-verify-library is the faster, artist-scoped "
        "way."
    ),
)
@click.option(
    "--max-track-reads",
    type=click.IntRange(min=0),
    default=None,
    help="Stop reading individual tracks after this many provider reads.",
)
@click.option(
    "-n",
    "--limit",
    type=click.IntRange(min=1),
    default=None,
    help="Read most this many artists.",
)
@click.option("--json", "as_json", is_flag=True, help="Print the scan report as JSON.")
@click.pass_context
def scan(
    ctx,
    source,
    every_artist,
    starred_only,
    names,
    ids,
    remote_ids,
    refresh,
    no_cache,
    verify_library,
    max_track_reads,
    limit,
    as_json,
):
    """Scan artists against a music service and write a report.

    One artist at a time, a bounded number of reads inside each, and nothing is
    downloaded. The metadata read on the way is cached; comparisons are always
    recomputed, so a change in the library shows up on the next scan.
    """
    modes = [
        option
        for option, chosen in (
            ("--all", every_artist),
            ("--starred", starred_only),
            ("--artist/--artist-id", bool(names or ids or remote_ids)),
        )
        if chosen
    ]
    if not modes:
        raise click.UsageError(
            "choose a scan mode: --all, --starred, --artist NAME, --artist-id ID "
            "or --remote-artist-id ID."
        )
    if len(modes) > 1:
        raise click.UsageError(
            f"{' and '.join(modes)} are different scans: choose one."
        )

    async def run():
        config = _require_config(ctx)
        try:
            name = check_source(source)
        except CatalogError as e:
            raise click.UsageError(str(e)) from e
        settings = _settings(ctx)

        mode = ALL if every_artist else STARRED if starred_only else ARTISTS
        request = ScanRequest(
            mode=mode,
            source=name,
            names=tuple(names),
            ids=tuple(ids),
            remote_ids=tuple(remote_ids),
            refresh=refresh,
            max_track_reads=max_track_reads,
            limit=limit,
            verify_library=(
                settings.scan.verify_library
                if verify_library is None
                else verify_library
            ),
            artist_concurrency=settings.scan.artist_concurrency,
            policy=policy_from_config(settings.scan),
        )
        cache = _cache_for(settings, refresh=refresh, no_cache=no_cache)
        scope = scope_for(name, config)
        progress_out = err_console if (as_json or settings.cache.enabled) else console

        def show(progress):
            if as_json:
                return  # stdout belongs to the document
            total = progress.artists_total or 0
            progress_out.print(
                f"  {progress.artists_done}/{total} {progress.current}: "
                f"{progress.releases} release(s), {progress.tracks} track(s), "
                f"cache {progress.cache_hits}/{progress.cache_hits + progress.cache_misses}"
                f", {progress.provider_calls} provider operation(s), "
                f"{progress.failures} failure(s), {progress.elapsed:.0f}s",
                markup=False,
                highlight=False,
            )

        client = client_for(name, config)
        quiet = logging.getLogger("streamrip")
        previous = quiet.level
        if as_json:
            # The document goes to stdout, where streamrip's log lines also go.
            quiet.setLevel(logging.ERROR)
        stored = None
        try:
            try:
                await client.login()
            except MissingCredentialsError as e:
                raise click.ClickException(
                    f"not logged in to {name}: run `streamrip login {name}` first"
                    + (f" ({e})" if str(e) else "")
                ) from e
            except AuthenticationError as e:
                raise click.ClickException(
                    f"{name} refused the login: {e}. Run `streamrip login {name}` again."
                ) from e
            async with NavidromeClient(settings) as navidrome:
                stored = await scan_and_store(
                    client,
                    navidrome,
                    request,
                    directory=settings.directory,
                    settings=settings,
                    cache=cache,
                    scope=scope,
                    report=show,
                )
        except KeyboardInterrupt:  # pragma: no cover - the coro wrapper handles it
            return
        finally:
            quiet.setLevel(previous)
            await client.close()
            if cache is not None:
                cache.close()

        if stored.error:
            err_console.print(f"Report: {stored.error}", style="yellow")
        if as_json:
            click.echo(json.dumps(stored.document, ensure_ascii=False, indent=2))
        else:
            render.show_scan(stored.result, stored.document, stored.path)
        if stored.result.status == "failed":
            ctx.exit(1)

    coro(run)()


@navidrome.group("cache")
def cache_group():
    """What this configuration's provider cache holds, and clearing it."""


@cache_group.command("stats")
@click.pass_context
def cache_stats(ctx):
    """How many records the cache holds, and when they expire."""
    settings = _local_settings(ctx)
    cache_file = cache_path(settings.directory)
    try:
        cache = Cache.from_config(settings.directory, settings.cache)
    except CacheError as e:
        raise click.ClickException(str(e)) from e
    try:
        counts = cache.counts()
        size = cache.size_bytes()
    finally:
        cache.close()
    console.print(f"Cache: {cache_file}")
    console.print(
        "Enabled: yes" if settings.cache.enabled else "Enabled: no (cache.enabled)"
    )
    for kind, count in counts.items():
        console.print(f"  {kind}: {count}")
    console.print(f"Size: {size} bytes")
    console.print(
        f"Lifetimes: artist {settings.cache.artist_ttl_hours}h, "
        f"album {settings.cache.album_ttl_hours}h, "
        f"track {settings.cache.track_ttl_hours}h"
    )


@cache_group.command("clear")
@click.option("--source", metavar="PROVIDER", help="Clear one provider's records only.")
@click.option("-y", "--yes", is_flag=True, help="Do not ask for confirmation.")
@click.pass_context
def cache_clear(ctx, source, yes):
    """Delete cached provider metadata. Nothing else is touched."""
    settings = _local_settings(ctx)
    if source is not None:
        try:
            source = check_source(source)
        except CatalogError as e:
            raise click.UsageError(str(e)) from e
    if not yes and not Confirm.ask(
        f"Delete the cached metadata at {cache_path(settings.directory)}?"
    ):
        console.print("Not cleared.")
        return
    try:
        cache = Cache.from_config(settings.directory, settings.cache)
    except CacheError as e:
        raise click.ClickException(str(e)) from e
    try:
        removed = cache.clear(source=source)
    finally:
        cache.close()
    console.print(
        f"Cleared {removed} record(s)"
        + (f" of {source}" if source else "")
        + ". Download databases and logins are untouched."
    )


@navidrome.group("report")
def report_group():
    """The reports earlier scans wrote: reading, filtering, comparing."""


@report_group.command("list")
@click.pass_context
def report_list(ctx):
    """The reports under this configuration, newest first."""
    directory = _directory(ctx)
    found = reports.list_reports(directory)
    if not found:
        console.print("No reports yet.")
        return
    for info in found:
        older = (
            ""
            if info.schema in {0, reports.SCHEMA_VERSION}
            else f"  schema {info.schema}"
        )
        console.print(
            f"  {info.scan_id}  {info.started_at}  {info.mode}  {info.status}  "
            f"{info.artists} artist(s)  {info.missing_recordings} missing{older}",
            markup=False,
            highlight=False,
        )
    console.print(f"{len(found)} report(s) in {reports.reports_dir(directory)}")


@report_group.command("show")
@click.argument("scan_id")
@click.option("--artist", metavar="NAME", help="Only this artist's results.")
@click.option(
    "--state",
    "album_state",
    metavar="STATE",
    help="Only releases in this state (see --help-states).",
)
@click.option(
    "--track-state",
    metavar="STATE",
    help="Only tracks in this state (see --help-states).",
)
@click.option(
    "--release-type",
    metavar="TYPE",
    help="Only releases of this type: album, single, ep, live, remix, compilation.",
)
@click.option("--missing-only", is_flag=True, help="Only what the library is short of.")
@click.option(
    "--uncertain-only", is_flag=True, help="Only what could not be decided either way."
)
@click.option(
    "--unavailable-only", is_flag=True, help="Only what the provider cannot supply."
)
@click.option(
    "--failures", "failures_only", is_flag=True, help="Only what could not be read."
)
@click.option(
    "-n",
    "--limit",
    default=50,
    show_default=True,
    type=click.IntRange(min=1),
    help="How many releases to list.",
)
@click.option(
    "--json", "as_json", is_flag=True, help="Print the report, filtered, as JSON."
)
@click.pass_context
def report_show(
    ctx,
    scan_id,
    artist,
    album_state,
    track_state,
    release_type,
    missing_only,
    uncertain_only,
    unavailable_only,
    failures_only,
    limit,
    as_json,
):
    """One report, or the part of it asked for.

    Reads what is on disk: no provider login, no Navidrome server, and the stored
    report is never changed — filtering returns a view of it.
    """
    _check_state(album_state, AlbumState, "--state")
    _check_state(track_state, TrackState, "--track-state")
    directory = _directory(ctx)
    try:
        document = reports.read(directory, scan_id)
        filtered = reports.filter_report(
            document,
            artist=artist,
            album_state=album_state,
            track_state=track_state,
            release_type=release_type,
            missing_only=missing_only,
            uncertain_only=uncertain_only,
            unavailable_only=unavailable_only,
            failures_only=failures_only,
        )
    except reports.ReportError as e:
        raise click.ClickException(str(e)) from e
    if as_json:
        click.echo(json.dumps(filtered, ensure_ascii=False, indent=2))
        return
    render.show_report(filtered, limit)


@report_group.command("diff")
@click.argument("before")
@click.argument("after")
@click.option("--json", "as_json", is_flag=True, help="Print the difference as JSON.")
@click.pass_context
def report_diff(ctx, before, after, as_json):
    """What changed between two reports, and how far that can be believed."""
    directory = _directory(ctx)
    try:
        change = reports.diff(
            reports.read(directory, before), reports.read(directory, after)
        )
    except reports.ReportError as e:
        raise click.ClickException(str(e)) from e
    if as_json:
        click.echo(json.dumps(change, ensure_ascii=False, indent=2))
        return
    render.show_diff(change)


@navidrome.command("select")
@click.argument("scan_id")
@click.option("--artist", metavar="NAME", help="Only this artist's results.")
@click.option("--missing-only", is_flag=True, help="Only what the library is short of.")
@click.option(
    "--select-release",
    "release_ids",
    multiple=True,
    metavar="ALBUM_ID",
    help="Choose this release (repeatable).",
)
@click.option(
    "--select-track",
    "track_ids",
    multiple=True,
    metavar="TRACK_ID",
    help="Choose this recording (repeatable).",
)
@click.option(
    "--all-eligible", is_flag=True, help="Choose everything established as missing."
)
@click.option("--yes", "yes", is_flag=True, help="Do not ask before writing the plan.")
@click.option("--dry-run", is_flag=True, help="Show the plan; write nothing.")
@click.option("--json", "as_json", is_flag=True, help="Print the plan as JSON.")
@click.pass_context
def select(
    ctx,
    scan_id,
    artist,
    missing_only,
    release_ids,
    track_ids,
    all_eligible,
    yes,
    dry_run,
    as_json,
):
    """Choose what to take from a scan report, and write a plan.

    Reads the stored report only: no provider login, no Navidrome server, no
    download. What is chosen is recorded as a plan — a proposal for a later
    phase, which re-checks the library and the provider before fetching
    anything. Releases and tracks the report could not establish are shown and
    refused, never chosen on a guess.
    """
    directory = _directory(ctx)
    try:
        document = reports.read(directory, scan_id)
    except reports.ReportError as e:
        raise click.ClickException(str(e)) from e
    narrowed = reports.filter_report(document, artist=artist, missing_only=missing_only)
    found = selections.view(narrowed)
    if not found.offers:
        raise click.ClickException(
            "this report has nothing to choose from"
            + (f" for {artist}" if artist else "")
            + "."
        )

    batch = bool(release_ids or track_ids or all_eligible)
    chosen = selections.Selection(view=found, interactive=not batch)
    for album_id in release_ids:
        if not chosen.add_release(album_id):
            raise click.ClickException(
                f"{album_id} is not a release this report establishes as missing. "
                "`navidrome report show` lists the ids and their states."
            )
    for track_id in track_ids:
        if not chosen.add_track(track_id):
            raise click.ClickException(
                f"{track_id} is not a missing recording of this report."
            )
    if all_eligible:
        chosen.select_all_eligible()

    if not batch and not _ask_offers(found, chosen):
        render.say_nothing_chosen(as_json)
        return
    if chosen.empty:
        render.say_nothing_chosen(as_json)
        return

    if not batch and not yes:
        count = f"{len(chosen.releases)} release(s) and {len(chosen.tracks)} track(s)"
        if not Confirm.ask(f"Write a plan for {count}?"):
            render.say_nothing_chosen(as_json)
            return

    plan = chosen.plan()
    path = None
    if not dry_run:
        try:
            path = selections.write(directory, plan)
        except selections.SelectionError as e:
            raise click.ClickException(str(e)) from e
    if as_json:
        click.echo(json.dumps(plan, ensure_ascii=False, indent=2))
        return
    render.show_plan(plan, path, dry_run)


def _ask_offers(found, chosen) -> bool:
    """Show what may be chosen, and take the releases the user picks."""
    render.show_offers(found)
    answer = Prompt.ask(
        "Releases to choose (numbers, 'all'; empty to cancel)", default=""
    )
    text = (answer or "").strip()
    if not text:
        return False
    if text.casefold() in {"all", "*"}:
        chosen.select_all_eligible()
        return not chosen.empty
    for token in text.replace(" ", "").split(","):
        if not token:
            continue
        if "-" in token:
            first, _, last = token.partition("-")
            if not (first.isdigit() and last.isdigit()):
                continue
            numbers = range(int(first), int(last) + 1)
        elif token.isdigit():
            numbers = [int(token)]
        else:
            continue
        for number in numbers:
            if not 1 <= number <= len(found.offers):
                continue
            offer = found.offers[number - 1]
            if chosen.add_release(offer.album_id):
                continue
            console.print(
                f"  {offer.title}: {offer.reason or 'only some of its tracks are missing'}",
                markup=False,
                highlight=False,
            )
    return not chosen.empty


@navidrome.group("plan")
def plan_group():
    """The selection plans `navidrome select` wrote."""


@plan_group.command("list")
@click.pass_context
def plan_list(ctx):
    """The plans under this configuration, newest first."""
    directory = _directory(ctx)
    found = selections.list_plans(directory)
    if not found:
        console.print("No selection plans yet: `navidrome select` writes one.")
        return
    for info in found:
        console.print(
            f"  {info.selection_id}  {info.created_at}  scan {info.scan_id}  "
            f"{info.source}  {info.releases} release(s)  {info.tracks} track(s)",
            markup=False,
            highlight=False,
        )
    console.print(f"{len(found)} plan(s) in {selections.selections_dir(directory)}")


@plan_group.command("show")
@click.argument("selection_id")
@click.option("--json", "as_json", is_flag=True, help="Print the plan as JSON.")
@click.pass_context
def plan_show(ctx, selection_id, as_json):
    """One selection plan: what it proposes, and where it came from."""
    directory = _directory(ctx)
    try:
        plan = selections.read(directory, selection_id)
    except selections.SelectionError as e:
        raise click.ClickException(str(e)) from e
    if as_json:
        click.echo(json.dumps(plan, ensure_ascii=False, indent=2))
        return
    facts = selections.summary(plan)
    console.print(f"Selection: {facts['selection_id']}")
    console.print(f"Scan: {facts['scan_id']}   Provider: {facts['source']}")
    console.print(f"Created: {facts['created_at']}")
    provenance = plan.get("provenance") or {}
    console.print(
        f"From: {provenance.get('origin') or 'nowhere recorded'}"
        f"   Interactive: {'yes' if provenance.get('interactive') else 'no'}",
        markup=False,
        highlight=False,
    )
    console.print(f"Releases: {facts['releases']}")
    for release in plan.get("releases") or []:
        console.print(
            f"  {release.get('album_id')}  {release.get('title')}",
            markup=False,
            highlight=False,
        )
    console.print(f"Tracks: {facts['tracks']}")
    for track in plan.get("tracks") or []:
        console.print(
            f"  {track.get('track_id')}  {track.get('title') or ''} "
            f"({track.get('album_title') or track.get('album_id')})",
            markup=False,
            highlight=False,
        )
    for problem in facts["problems"]:
        console.print(f"Problem: {problem}", markup=False, highlight=False)
    for note in plan.get("notes") or []:
        console.print(f"Note: {note}", markup=False, highlight=False)


@navidrome.command("download")
@click.argument("selection_id")
@click.option(
    "--dry-run",
    "dry_run",
    is_flag=True,
    help="Check and show what would be downloaded; fetch nothing.",
)
@click.option(
    "--check-provider",
    "check_provider",
    is_flag=True,
    help="Also ask the service, as a real download would (one read per target).",
)
@click.option("--yes", "yes", is_flag=True, help="Do not ask before downloading.")
@click.option(
    "-n",
    "--limit",
    type=click.IntRange(min=1),
    default=None,
    help="Download at most this many targets.",
)
@click.option(
    "--json", "as_json", is_flag=True, help="Print the preview or record as JSON."
)
@click.pass_context
def download(ctx, selection_id, dry_run, check_provider, yes, limit, as_json):
    """Download what a selection plan proposes, after checking it again.

    A plan is a proposal, not proof: every target is checked against the library
    as it is now, and — before anything is fetched — against the service. Only
    what is still missing is downloaded, through streamrip's own pipeline, with
    its own history, quality settings and folder layout.
    """
    config = _require_config(ctx)
    directory = _directory(ctx)
    try:
        plan = selections.read(directory, selection_id)
    except selections.SelectionError as e:
        raise click.ClickException(
            _not_a_selection(str(e), directory, selection_id)
        ) from None
    _download_flow(
        ctx,
        plan,
        config=config,
        directory=directory,
        dry_run=dry_run,
        check_provider=check_provider,
        yes=yes,
        limit=limit,
        as_json=as_json,
    )


def _not_a_selection(message: str, directory, selection_id: str) -> str:
    """Say what to do when a scan id was given where a selection is needed."""
    try:
        reports.read(directory, selection_id)
    except reports.ReportError:
        return message
    return (
        f"{selection_id} is a scan report, not a selection: a scan is not "
        "permission to download. Choose from it first (`navidrome select "
        f"{selection_id}`), then download the plan it writes."
    )


def _download_flow(
    ctx,
    plan,
    *,
    config,
    directory,
    dry_run: bool,
    check_provider: bool,
    yes: bool,
    limit: int | None,
    as_json: bool,
):
    """Validate, revalidate, show, confirm, execute: the same for a plan and a retry."""

    async def run():
        settings = _settings(ctx)
        quiet = logging.getLogger("streamrip")
        previous = quiet.level
        if as_json:
            # The document goes to stdout, where streamrip's log lines also go.
            quiet.setLevel(logging.ERROR)
        try:
            try:
                report = reports.read(directory, str(plan.get("scan_id") or ""))
            except reports.ReportError as e:
                raise click.ClickException(str(e)) from e
            validation = downloads.validate(plan, report)
            if validation.problems:
                raise click.ClickException(
                    "this selection cannot be used: " + "; ".join(validation.problems)
                )
            try:
                destination = downloads.check_destination(
                    config.session.downloads.folder,
                    config_directory=directory,
                    protected=settings.download.protected_roots,
                    allowed=settings.download.allowed_roots,
                )
            except downloads.DownloadError as e:
                raise click.ClickException(str(e)) from e

            async with NavidromeClient(settings) as navidrome:
                inventory = await all_artists(navidrome, verify_albums=True)
            if inventory.coverage is Coverage.FAILED:
                raise click.ClickException(
                    "the library could not be read, so nothing can be checked "
                    "against it"
                )
            index = LibraryIndex.from_inventory(inventory)
            provider = check_provider or not dry_run
            client = None
            try:
                if provider:
                    client = client_for(validation.source, config)
                    try:
                        await client.login()
                    except MissingCredentialsError as e:
                        raise click.ClickException(
                            f"not logged in to {validation.source}: run "
                            f"`streamrip login {validation.source}` first"
                            + (f" ({e})" if str(e) else "")
                        ) from e
                    except AuthenticationError as e:
                        raise click.ClickException(
                            f"{validation.source} refused the login: {e}"
                        ) from e
                prepared = await downloads.revalidate(
                    validation,
                    index=index,
                    client=client,
                    provider=provider,
                    destination=destination.path,
                    quality=downloads.quality_for(config, validation.source),
                    inventory=downloads.inventory_facts(inventory, index),
                    # Its own history: the same fact the browser's preview shows,
                    # and what the pipeline is about to skip.
                    history=downloads.history_for(config),
                )
            finally:
                if client is not None:
                    await client.close()

            # The limit the run will use, applied before anything is asked:
            # a confirmation that says three and fetches one is a lie.
            view = downloads.preview(prepared, limit=limit)
            # The check outlives the command, as it does in the browser: what
            # was found here is what the tab shows next time it is opened.
            try:
                downloads.write_check(directory, view)
            except downloads.DownloadError as e:
                logging.getLogger("streamrip").debug("check not stored: %s", e)
            if dry_run:
                if as_json:
                    click.echo(json.dumps(view, ensure_ascii=False, indent=2))
                else:
                    render.show_preview(view)
                return

            if not as_json:
                render.show_preview(view)
            executable = view["totals"]["run"]
            if (
                executable
                and not yes
                and not Confirm.ask(
                    f"Download {executable} target(s) to {destination.path}?"
                    + (
                        f" ({view['totals']['deferred']} more are left for a later run.)"
                        if view["totals"]["deferred"]
                        else ""
                    )
                )
            ):
                if as_json:
                    click.echo(
                        json.dumps(
                            {"status": "cancelled", "downloaded": 0},
                            ensure_ascii=False,
                        )
                    )
                else:
                    console.print("Nothing was downloaded.")
                return

            record = None
            try:
                if not executable:
                    # Nothing to fetch, and still a record: what was refused, and
                    # why, is the outcome of a run.
                    record = await downloads.execute(
                        prepared, None, limit=limit, directory=directory
                    )
                else:
                    async with downloads.UpstreamPipeline(config) as pipeline:
                        record = await downloads.execute(
                            prepared, pipeline, limit=limit, directory=directory
                        )
            except downloads.LockError as e:
                raise click.ClickException(str(e)) from e
            except Exception as e:  # ffmpeg missing, a database that will not open
                raise click.ClickException(
                    f"the download pipeline could not run: {type(e).__name__}: {e}"
                ) from e
            path = None
            try:
                path = downloads.write(directory, record)
            except downloads.DownloadError as e:
                err_console.print(f"Execution record: {e}", style="yellow")
            if as_json:
                click.echo(json.dumps(record, ensure_ascii=False, indent=2))
            else:
                render.show_execution(record, path)
            # A run that stopped at its own limit, or found the library had
            # everything, went as asked. A failure or a cancellation did not,
            # and neither did a run whose every target was refused.
            facts = downloads.summary(record)
            settled = sum(
                record["counts"].get(state, 0)
                for state in (
                    downloads.DOWNLOADED,
                    downloads.ALREADY_PRESENT,
                    downloads.SKIPPED_BY_HISTORY,
                )
            )
            if facts["failed"] or record["status"] == "cancelled" or not settled:
                ctx.exit(1)
        finally:
            quiet.setLevel(previous)

    coro(run)()


@navidrome.group("execution")
def execution_group():
    """The records of the downloads this module ran."""


@execution_group.command("list")
@click.pass_context
def execution_list(ctx):
    """The execution records under this configuration, newest first."""
    directory = _directory(ctx)
    found = downloads.list_records(directory)
    if not found:
        console.print("No executions yet: `navidrome download` writes one.")
        return
    for info in found:
        console.print(
            f"  {info.execution_id}  {info.started_at}  {info.status}  "
            f"{info.downloaded}/{info.targets} downloaded  {info.source}",
            markup=False,
            highlight=False,
        )
    console.print(f"{len(found)} execution(s) in {downloads.executions_dir(directory)}")


@execution_group.command("show")
@click.argument("execution_id")
@click.option("--json", "as_json", is_flag=True, help="Print the record as JSON.")
@click.pass_context
def execution_show(ctx, execution_id, as_json):
    """One execution record: what was attempted, and what came of it."""
    directory = _directory(ctx)
    try:
        record = downloads.read(directory, execution_id)
    except downloads.DownloadError as e:
        raise click.ClickException(str(e)) from e
    if as_json:
        click.echo(json.dumps(record, ensure_ascii=False, indent=2))
        return
    render.show_execution(record, None)
    for note in record.get("notes") or []:
        console.print(f"Note: {note}", markup=False, highlight=False)


@execution_group.command("retry")
@click.argument("execution_id")
@click.option(
    "--dry-run", "dry_run", is_flag=True, help="Check and show; fetch nothing."
)
@click.option(
    "--check-provider", "check_provider", is_flag=True, help="Also ask the service."
)
@click.option("--yes", "yes", is_flag=True, help="Do not ask before downloading.")
@click.option(
    "-n",
    "--limit",
    type=click.IntRange(min=1),
    default=None,
    help="Download at most this many targets.",
)
@click.option(
    "--json", "as_json", is_flag=True, help="Print the preview or record as JSON."
)
@click.pass_context
def execution_retry(ctx, execution_id, dry_run, check_provider, yes, limit, as_json):
    """Try again what one execution did not get through.

    A new selection, of the failed and never-attempted targets only: it is
    validated and revalidated like any other, so a target that has appeared in
    the library since, or changed at the service, is refused rather than
    downloaded again.
    """
    directory = _directory(ctx)
    config = _require_config(ctx)
    try:
        record = downloads.read(directory, execution_id)
    except downloads.DownloadError as e:
        raise click.ClickException(str(e)) from e
    plan = downloads.retry_plan(record, created_at=time.time())
    if not (plan["releases"] or plan["tracks"]):
        raise click.ClickException(
            f"execution {execution_id} left nothing to retry: every target "
            f"finished as {', '.join(sorted(set(record.get('counts') or {})))}"
        )
    if not dry_run:
        # Only a plan that can be used is kept: a retry derived from a record
        # whose report has since been pruned used to be written first and
        # refused afterwards, leaving a plan no command could ever run.
        problems = selections.problems(plan)
        try:
            report = reports.read(directory, str(plan.get("scan_id") or ""))
        except reports.ReportError as e:
            problems.append(f"its report cannot be read: {e}")
            report = None
        if report is not None:
            problems.extend(downloads.validate(plan, report).problems)
        if problems:
            raise click.ClickException(
                "this retry cannot be written: " + "; ".join(problems)
            )
        try:
            selections.write(directory, plan)
        except selections.SelectionError as e:
            raise click.ClickException(str(e)) from e
    _download_flow(
        ctx,
        plan,
        config=config,
        directory=directory,
        dry_run=dry_run,
        check_provider=check_provider,
        yes=yes,
        limit=limit,
        as_json=as_json,
    )


def _check_state(value, kind, option: str) -> None:
    """Refuse a state name that is not one, listing the ones that are."""
    if value is None:
        return
    allowed = [item.value for item in kind]
    if value not in allowed:
        raise click.UsageError(
            f"{option} is {value!r}: it is one of {', '.join(allowed)}."
        )


def _directory(ctx):
    """Where reports, plans and the cache live: the config's own directory.

    Reading them needs no password, no login and no reachable server, so the
    server settings are not loaded at all.
    """
    return config_path(_require_config(ctx).path).parent


def _settings(ctx):
    """The Navidrome settings beside the streamrip config in use, or exit 1."""
    config = _require_config(ctx)
    try:
        return load(config.path)
    except NavidromeConfigError as e:
        err_console.print(f"Navidrome is not configured: {escape(str(e))}", style="red")
        ctx.exit(1)


def _local_settings(ctx):
    """The cache and report settings: everything that does not need the server.

    A password, a login and a reachable Navidrome are not needed to count the
    cache or to read a stored report, so they are not required here.
    """
    config = _require_config(ctx)
    try:
        return load(config.path, credentials=False)
    except NavidromeConfigError as e:
        err_console.print(f"Navidrome is not configured: {escape(str(e))}", style="red")
        ctx.exit(1)


def _fail(ctx, error: Exception):
    """Say what went wrong and end the command with a failure."""
    err_console.print(f"Navidrome: {escape(str(error))}", style="red")
    ctx.exit(1)
