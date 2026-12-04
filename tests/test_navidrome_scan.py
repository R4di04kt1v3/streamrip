"""The cache, the scan, the reports: offline, with a deterministic clock.

The provider is a stub that counts its own calls; the library inventory is built
by hand. Nothing here can reach a network.
"""

import asyncio
import json
import time
lazy from pathlib import Path

import pytest
from click.testing import CliRunner

from streamrip.config import set_user_defaults
from streamrip.navidrome import catalog as cat
from streamrip.navidrome import report as reports
from streamrip.navidrome import scan as scan_module
from streamrip.navidrome.cache import Cache
from streamrip.navidrome.config import CacheConfig
from streamrip.navidrome.models import (
    AbsenceBasis,
    AlbumRecord,
    AlbumState,
    ArtistRecord,
    Coverage,
    Inventory,
    LibraryCoverage,
    Lookup,
    LookupStatus,
    Mode,
    TrackRecord,
)
from streamrip.rip import cli as cli_module
from streamrip.rip import navidrome_cli

# -- builders --------------------------------------------------------------

T0 = 1_700_000_000.0


class Clock:
    def __init__(self, now: float = T0):
        self.now = now

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def local_track(track_id: str, title: str, *, number: int = 1) -> TrackRecord:
    return TrackRecord(
        id=track_id,
        title=title,
        artists=("Artist",),
        album_artists=("Artist",),
        album_id="l1",
        disc_number=1,
        track_number=number,
        duration_ms=200_000,
    )


def local_album(
    album_id: str = "l1",
    title: str = "Album",
    *,
    tracks: tuple[TrackRecord, ...] = (),
    track_count: int | None = None,
) -> AlbumRecord:
    return AlbumRecord(
        id=album_id,
        title=title,
        albumartist="Artist",
        artist_ids=("ar-1",),
        year=2001,
        track_count=track_count,
        tracks=tracks,
    )


def local_artist(albums: tuple[AlbumRecord, ...] = ()) -> ArtistRecord:
    return ArtistRecord(
        id="ar-1", name="Artist", albums=albums, album_count=len(albums)
    )


class Provider:
    """An upstream-shaped client: recorded answers, counted calls."""

    def __init__(self, releases: int = 2, tracks_per_release: int = 2):
        self.releases = releases
        self.tracks_per_release = tracks_per_release
        self.calls: list[tuple[str, str]] = []
        self.fail_artists: set[str] = set()

    def _album_id(self, n: int) -> str:
        return f"al-{n}"

    def _track_id(self, album: str, n: int) -> str:
        return f"{album}-t{n}"

    async def search(self, media_type, query, limit):
        self.calls.append(("search", f"{media_type}:{query}"))
        return [{"artists": {"items": [{"id": "remote-artist", "name": "Artist"}]}}]

    async def get_metadata(self, item_id, media_type):
        self.calls.append((media_type, item_id))
        if media_type == "artist":
            if item_id in self.fail_artists:
                raise RuntimeError("the service refused this artist")
            items = [
                {"id": self._album_id(n), "title": f"Album {n}"}
                for n in range(1, self.releases + 1)
            ]
            return {
                "id": "remote-artist",
                "name": "Artist",
                "albums_count": len(items),
                "albums": {"items": items},
            }
        if media_type == "album":
            n = item_id.split("-")[1]
            track_ids = [
                self._track_id(item_id, t)
                for t in range(1, self.tracks_per_release + 1)
            ]
            return {
                "id": item_id,
                "title": f"Album {n}",
                "artists": [{"id": "remote-artist", "name": "Artist"}],
                "release_type": "album",
                "release_date_original": "2001-01-01",
                "track_ids": track_ids,
                "tracks_count": len(track_ids),
                "streamable": True,
            }
        if media_type == "track":
            return {
                "id": item_id,
                "title": f"Song {item_id.rsplit('-t', 1)[1]}",
                "duration": 200,
                "track_number": int(item_id.rsplit("-t", 1)[1]),
                "media_number": 1,
                "streamable": True,
            }
        raise AssertionError(media_type)

    def count(self, kind: str) -> int:
        return sum(1 for call, _ in self.calls if call == kind)


class StubNavidrome:
    def __init__(self, *_args, **_kwargs):
        self.closed = False

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_exc):
        self.closed = True


def inventory_of(artist: ArtistRecord | None) -> Inventory:
    return Inventory(
        mode=Mode.ARTISTS,
        coverage=Coverage.COMPLETE,
        artists=(artist,) if artist else (),
        lookups=(Lookup(LookupStatus.FOUND if artist else LookupStatus.ABSENT),),
        library_coverage=LibraryCoverage.ARTIST_ASSOCIATIONS,
    )


# -- the cache -------------------------------------------------------------


def make_cache(tmp_path: Path, clock: Clock, **kwargs) -> Cache:
    return Cache(
        path=tmp_path / "navidrome" / "cache.sqlite3",
        artist_ttl=24 * 3600,
        album_ttl=168 * 3600,
        track_ttl=720 * 3600,
        now=clock,
        **kwargs,
    )


def test_a_record_survives_a_reopen(tmp_path):
    clock = Clock()
    cache = make_cache(tmp_path, clock)
    cache.put("album", "qobuz:abc", "qobuz", "al-1", {"album": {"id": "al-1"}})
    cache.close()

    again = make_cache(tmp_path, clock)
    assert again.get("album", "qobuz:abc", "qobuz", "al-1") == {"album": {"id": "al-1"}}
    again.close()


def test_each_entity_expires_on_its_own(tmp_path):
    clock = Clock()
    cache = make_cache(tmp_path, clock)
    for kind in ("artist", "album", "track"):
        cache.put(kind, "s", "qobuz", "id", {"kind": kind})

    clock.advance(25 * 3600)  # past the artist's day, inside the album's week
    assert cache.get("artist", "s", "qobuz", "id") is None
    assert cache.get("album", "s", "qobuz", "id") is not None
    assert cache.get("track", "s", "qobuz", "id") is not None

    clock.advance(200 * 3600)  # past the album's week, inside the track's month
    assert cache.get("album", "s", "qobuz", "id") is None
    assert cache.get("track", "s", "qobuz", "id") is not None

    clock.advance(1000 * 3600)
    assert cache.get("track", "s", "qobuz", "id") is None
    cache.close()


def test_providers_and_scopes_do_not_share_records(tmp_path):
    cache = make_cache(tmp_path, Clock())
    cache.put("album", "qobuz:a", "qobuz", "al-1", {"album": {"id": "al-1"}})

    assert cache.get("album", "tidal:a", "tidal", "al-1") is None
    assert cache.get("album", "qobuz:a", "qobuz", "al-1") is not None
    cache.close()


def test_a_file_from_another_schema_is_emptied(tmp_path):
    path = tmp_path / "navidrome" / "cache.sqlite3"
    path.parent.mkdir(parents=True)
    import sqlite3

    with sqlite3.connect(path) as connection:
        connection.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT)")
        connection.execute("INSERT INTO meta VALUES ('schema_version', '99')")
        connection.execute(
            "CREATE TABLE records (kind TEXT, scope TEXT, source TEXT, entity_id TEXT, fetched_at REAL, payload TEXT, PRIMARY KEY (kind, scope, source, entity_id))"
        )
        connection.execute(
            "INSERT INTO records VALUES ('album','s','qobuz','al-1',0,'{}')"
        )

    cache = make_cache(tmp_path, Clock())
    assert cache.get("album", "s", "qobuz", "al-1") is None
    cache.put("album", "s", "qobuz", "al-1", {"album": 1})
    assert cache.get("album", "s", "qobuz", "al-1") == {"album": 1}
    cache.close()


def test_a_corrupt_file_is_moved_aside(tmp_path):
    path = tmp_path / "navidrome" / "cache.sqlite3"
    path.parent.mkdir(parents=True)
    path.write_bytes(b"this is not a database")

    cache = make_cache(tmp_path, Clock())
    cache.put("album", "s", "qobuz", "al-1", {"album": 1})
    assert cache.get("album", "s", "qobuz", "al-1") == {"album": 1}
    assert cache.stats.errors >= 1
    assert path.with_name("cache.sqlite3.corrupt").exists()
    cache.close()


def test_a_busy_cache_is_not_moved_aside(tmp_path, monkeypatch):
    """A lock is not corruption.

    `sqlite3.OperationalError` is a `DatabaseError`, so "database is locked" —
    what another run holding the file answers — took the corruption path: the
    live cache was renamed to `.corrupt`, the file deleted, and a scan writing
    to it emptied.
    """
    import sqlite3

    from streamrip.navidrome import cache as caches

    path = tmp_path / "navidrome" / "cache.sqlite3"
    cache = make_cache(tmp_path, Clock())
    cache.put("album", "s", "qobuz", "al-1", {"album": 1})
    cache.close()
    before = path.read_bytes()

    def locked(self, connection):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(caches.Cache, "_prepare", locked)
    other = caches.Cache(path=path)
    try:
        # A miss, not a wipe: the record is still there for the next run.
        assert other.get("album", "s", "qobuz", "al-1") is None
        assert other.stats.errors >= 1
    finally:
        other.close()

    assert path.read_bytes() == before
    assert not path.with_name("cache.sqlite3.corrupt").exists()


def test_clearing_takes_one_provider_or_all(tmp_path):
    cache = make_cache(tmp_path, Clock())
    cache.put("album", "s", "qobuz", "a1", {"album": 1})
    cache.put("album", "s", "tidal", "a2", {"album": 2})

    assert cache.clear(source="qobuz") == 1
    assert cache.counts()["album"] == 1
    assert cache.clear() == 1
    assert cache.counts()["album"] == 0
    cache.close()


def test_purging_drops_only_expired_records(tmp_path):
    clock = Clock()
    cache = make_cache(tmp_path, clock)
    cache.put("artist", "s", "qobuz", "old", {"artist": 1})
    clock.advance(25 * 3600)
    cache.put("artist", "s", "qobuz", "new", {"artist": 2})

    assert cache.purge_expired() == 1
    assert cache.counts()["artist"] == 1
    cache.close()


def test_the_cache_holds_no_secrets(tmp_path):
    cache = make_cache(tmp_path, Clock())
    cache.put(
        "track",
        "qobuz:abc",
        "qobuz",
        "t1",
        {"track": {"id": "t1", "title": "Song", "isrc": "USAAA0000001"}},
    )
    cache.close()

    raw = (tmp_path / "navidrome" / "cache.sqlite3").read_bytes()
    assert b"http" not in raw
    assert b"token" not in raw
    assert b"password" not in raw
    assert b"driver-" not in raw


def test_a_cache_beside_a_configuration_uses_its_lifetimes(tmp_path):
    cache = Cache.from_config(tmp_path, CacheConfig(artist_ttl_hours=1))
    assert cache.path == tmp_path / "navidrome" / "cache.sqlite3"
    assert cache.artist_ttl == 3600
    cache.close()


# -- the catalog, cached ---------------------------------------------------


async def scan_once(provider, tmp_path, clock, cache, *, navidrome_inventory=None):
    return await cat.catalog_for_id(
        provider,
        "qobuz",
        "remote-artist",
        cache=cache,
        scope="qobuz:test",
        budget=cat.TrackBudget(),
    )


async def test_a_cold_read_fills_the_cache_and_a_warm_one_uses_it(tmp_path):
    clock = Clock()
    cache = make_cache(tmp_path, clock)
    provider = Provider(releases=2, tracks_per_release=2)

    cold = await scan_once(provider, tmp_path, clock, cache)
    assert cold.coverage is Coverage.COMPLETE
    assert len(cold.albums) == 2
    assert cold.track_count == 4
    cold_calls = len(provider.calls)

    warm = await scan_once(provider, tmp_path, clock, cache)
    assert len(provider.calls) == cold_calls  # nothing was asked of the service
    assert warm.track_count == 4
    assert cache.stats.hits > 0
    cache.close()


async def test_an_expired_index_is_refreshed_without_refetching_albums_or_tracks(
    tmp_path,
):
    clock = Clock()
    cache = make_cache(tmp_path, clock)
    provider = Provider()
    await scan_once(provider, tmp_path, clock, cache)
    before = (
        provider.count("artist"),
        provider.count("album"),
        provider.count("track"),
    )

    clock.advance(25 * 3600)  # the artist index has expired; albums and tracks have not
    again = await scan_once(provider, tmp_path, clock, cache)

    assert provider.count("artist") == before[0] + 1  # the index again
    assert provider.count("album") == before[1]  # the releases were reused
    assert provider.count("track") == before[2]  # and so were the tracks
    assert len(again.albums) == 2
    cache.close()


async def test_a_new_release_costs_only_itself(tmp_path):
    clock = Clock()
    cache = make_cache(tmp_path, clock)
    provider = Provider(releases=2)
    await scan_once(provider, tmp_path, clock, cache)

    provider.releases = 3
    clock.advance(25 * 3600)  # force the index to be read again
    fresh = await scan_once(provider, tmp_path, clock, cache)

    assert len(fresh.albums) == 3
    assert provider.count("album") == 3  # two reused, one read
    assert provider.count("track") == 6  # only the new release's tracks were read
    cache.close()


async def test_refresh_ignores_what_is_cached(tmp_path):
    clock = Clock()
    cache = make_cache(tmp_path, clock)
    provider = Provider()
    await scan_once(provider, tmp_path, clock, cache)
    before = len(provider.calls)

    await cat.catalog_for_id(
        provider,
        "qobuz",
        "remote-artist",
        cache=cache,
        scope="qobuz:test",
        refresh=True,
    )

    assert len(provider.calls) > before
    cache.close()


async def test_the_track_budget_stops_reads_without_inventing_absences(tmp_path):
    clock = Clock()
    cache = make_cache(tmp_path, clock)
    provider = Provider(releases=2, tracks_per_release=2)

    catalog = await cat.catalog_for_id(
        provider,
        "qobuz",
        "remote-artist",
        cache=cache,
        scope="qobuz:test",
        budget=cat.TrackBudget(remaining=1),
    )

    assert provider.count("track") == 1
    assert catalog.track_count == 1
    assert any("budget ran out" in note for note in catalog.notes)
    assert catalog.coverage is not Coverage.COMPLETE
    cache.close()


async def test_an_incomplete_album_is_not_cached_as_complete(tmp_path):
    clock = Clock()
    cache = make_cache(tmp_path, clock)

    class Short(Provider):
        async def get_metadata(self, item_id, media_type):
            answer = await super().get_metadata(item_id, media_type)
            if media_type == "album":
                answer["tracks_count"] = 5  # the service says more than it lists
            return answer

    await scan_once(Short(), tmp_path, clock, cache)
    assert cache.counts()["album"] == 0  # not stored: the answer was short
    cache.close()


# -- the scan --------------------------------------------------------------


async def run_scan(
    provider, inventory, *, request=None, cache=None, cancel=None, report=None
):
    return await scan_module.run(
        provider,
        StubNavidrome(),
        request
        or scan_module.ScanRequest(
            mode=scan_module.ARTISTS, source="qobuz", names=("Artist",)
        ),
        cache=cache,
        scope="qobuz:test",
        report=report,
        now=Clock(),
        cancel=cancel,
    )


@pytest.fixture
def patched_inventory(monkeypatch):
    """The library inventory a scan reads, without any Navidrome request."""
    state = {
        "inventory": inventory_of(
            local_artist((local_album(tracks=(local_track("lt1", "Song 1"),)),))
        )
    }

    async def read(*_args, **_kwargs):
        return state["inventory"]

    for name in ("all_artists", "starred_artists", "manual_artists"):
        monkeypatch.setattr(scan_module, name, read)
    return state


async def test_a_manual_scan_compares_and_reports(tmp_path, patched_inventory):
    provider = Provider(releases=1, tracks_per_release=1)
    result = await run_scan(provider, patched_inventory["inventory"])

    assert result.status == "complete"
    assert len(result.artists) == 1
    assert result.artists[0].remote is not None
    assert result.counts["artists"] == 1
    assert result.counts["releases"] == 1


async def test_one_artist_failing_costs_only_that_artist(tmp_path, patched_inventory):
    provider = Provider()
    provider.fail_artists.add("remote-artist")
    result = await run_scan(provider, patched_inventory["inventory"])

    assert result.status in {"partial", "failed"}
    assert result.failures  # the failure is on the record


async def test_cancellation_keeps_what_was_done(tmp_path, patched_inventory):
    provider = Provider()
    cancel = asyncio.Event()
    cancel.set()
    result = await run_scan(provider, patched_inventory["inventory"], cancel=cancel)

    assert result.status == "cancelled"
    assert result.artists == []


async def test_a_remote_only_artist_is_scanned_not_skipped(tmp_path, monkeypatch):
    empty = inventory_of(local_artist(()))
    monkeypatch.setattr(scan_module, "manual_artists", _returns(empty))
    result = await run_scan(Provider(releases=1, tracks_per_release=1), empty)

    assert result.status == "complete"
    assert result.counts["releases"] == 1


def _returns(value):
    async def read(*_args, **_kwargs):
        return value

    return read


# -- the reports -----------------------------------------------------------


def a_document(scan_id: str = "20260101T000000Z-abcdef") -> dict:
    return reports.build(
        scan_id=scan_id,
        started_at=T0,
        finished_at=T0 + 12.5,
        mode="artists",
        source="qobuz",
        status="complete",
        policy={"compilations": False},
        library_coverage="artist_associations",
        absence_basis="artist",
        artists=(),
        failures=(),
        notes=("a note",),
        cache={"hits": 3, "misses": 1},
        requests={"provider_operations": 4},
        timings={"inventory_seconds": 0.1},
        counts={"artists": 0},
    )


def test_a_report_is_written_atomically(tmp_path):
    path = reports.write(tmp_path, a_document())

    assert path.is_file()
    assert path.parent.name == "reports"
    assert not list(path.parent.glob("*.tmp"))
    assert json.loads(path.read_text())["schema_version"] == reports.SCHEMA_VERSION


def test_reports_are_listed_newest_first(tmp_path):
    reports.write(tmp_path, a_document("20260101T000000Z-aaaaaa"))
    reports.write(tmp_path, a_document("20260201T000000Z-bbbbbb"))

    found = reports.list_reports(tmp_path)
    assert [info.scan_id for info in found] == [
        "20260201T000000Z-bbbbbb",
        "20260101T000000Z-aaaaaa",
    ]
    assert found[0].status == "complete"
    assert reports.read(tmp_path, found[0].scan_id)["scan_id"] == found[0].scan_id


def test_a_report_id_that_is_not_one_is_refused(tmp_path):
    with pytest.raises(reports.ReportError):
        reports.read(tmp_path, "../../etc/passwd")


def test_retention_deletes_only_old_reports(tmp_path):
    old = reports.write(tmp_path, a_document("20250101T000000Z-aaaaaa"))
    new = reports.write(tmp_path, a_document("20260201T000000Z-bbbbbb"))
    other = reports.reports_dir(tmp_path) / "notes.txt"
    other.write_text("mine")

    removed = reports.prune(
        tmp_path, retention_days=90, now=time.mktime((2026, 3, 1, 0, 0, 0, 0, 0, -1))
    )

    assert old in removed
    assert new.exists()
    assert other.exists()  # not a report: never touched


def test_a_report_carries_the_scan_it_describes(tmp_path, patched_inventory):
    result = asyncio.run(
        run_scan(
            Provider(releases=1, tracks_per_release=1), patched_inventory["inventory"]
        )
    )
    document = reports.build(
        scan_id=reports.new_scan_id(result.started_at, "abcdef"),
        started_at=result.started_at,
        finished_at=result.finished_at,
        mode=result.request.mode,
        source=result.request.source,
        status=result.status,
        policy={"compilations": False},
        library_coverage=result.inventory.library_coverage.value,
        absence_basis="artist",
        artists=result.artists,
        failures=result.failures,
        notes=result.notes,
        cache=result.cache,
        requests=result.requests,
        timings=result.timings,
        counts=result.counts,
    )

    assert document["status"] == "complete"
    assert document["artists"][0]["remote"]["id"] == "remote-artist"
    assert document["counts"]["releases"] == 1
    assert document["requests"]["provider_operations"] >= 1
    assert reports.NAME.match(f"{document['scan_id']}.json")


# -- the commands ----------------------------------------------------------


def config_file(tmp_path):
    path = tmp_path / "config.toml"
    set_user_defaults(path)
    path.with_name("navidrome.toml").write_text(
        '[navidrome]\nurl = "http://127.0.0.1:4533"\nusername = "reader"\n'
    )
    return path


def run(config, *args):
    return CliRunner().invoke(cli_module.rip, ["--config-path", str(config), *args])


def oneline(result, capsys) -> str:
    captured = capsys.readouterr()
    return " ".join((result.output + captured.out + captured.err).split())


def test_scan_needs_a_mode_and_a_source(tmp_path, capsys):
    config = config_file(tmp_path)

    assert run(config, "navidrome", "scan", "--artist", "X").exit_code == 2
    assert run(config, "navidrome", "scan", "--source", "qobuz").exit_code == 2
    result = run(config, "navidrome", "scan", "--source", "deezer", "--all")
    assert result.exit_code == 2
    assert "single page" in oneline(result, capsys)


def test_cache_commands(tmp_path, capsys):
    config = config_file(tmp_path)
    monkeypatch_env = {"STREAMRIP_NAVIDROME_PASSWORD": "test-password"}
    import os

    os.environ.update(monkeypatch_env)
    try:
        stats = run(config, "navidrome", "cache", "stats")
        assert stats.exit_code == 0, oneline(stats, capsys)
        assert "cache.sqlite3" in "".join(oneline(stats, capsys).split())

        cleared = run(config, "navidrome", "cache", "clear", "-y")
        assert cleared.exit_code == 0, oneline(cleared, capsys)
        assert "Cleared 0 record(s)" in oneline(cleared, capsys)
        assert "untouched" in oneline(cleared, capsys)
    finally:
        os.environ.pop("STREAMRIP_NAVIDROME_PASSWORD", None)


def test_report_commands(tmp_path, capsys):
    config = config_file(tmp_path)
    import os

    os.environ["STREAMRIP_NAVIDROME_PASSWORD"] = "test-password"
    try:
        empty = run(config, "navidrome", "report", "list")
        assert empty.exit_code == 0
        assert "No reports yet" in oneline(empty, capsys)

        reports.write(tmp_path, a_document("20260101T000000Z-abcdef"))
        listed = run(config, "navidrome", "report", "list")
        assert "20260101T000000Z-abcdef" in oneline(listed, capsys)

        shown = run(config, "navidrome", "report", "show", "20260101T000000Z-abcdef")
        assert shown.exit_code == 0
        assert "Status: complete" in oneline(shown, capsys)

        as_json = run(
            config, "navidrome", "report", "show", "20260101T000000Z-abcdef", "--json"
        )
        assert json.loads(as_json.output)["schema_version"] == reports.SCHEMA_VERSION
    finally:
        os.environ.pop("STREAMRIP_NAVIDROME_PASSWORD", None)


def test_cache_clear_asks_before_deleting(tmp_path, monkeypatch):
    config = config_file(tmp_path)
    import os

    os.environ["STREAMRIP_NAVIDROME_PASSWORD"] = "test-password"
    asked = {}

    def refuse(message):
        asked["message"] = message
        return False

    try:
        monkeypatch.setattr(navidrome_cli.Confirm, "ask", staticmethod(refuse))
        result = run(config, "navidrome", "cache", "clear")

        assert result.exit_code == 0
        assert "Not cleared" in result.output
        assert "cache.sqlite3" in asked["message"]
    finally:
        os.environ.pop("STREAMRIP_NAVIDROME_PASSWORD", None)


# -- refresh, no-cache and the identity cache ------------------------------


async def scan_with_cache(provider, inventory, cache=None, *, request=None, now=None):
    return await scan_module.run(
        provider,
        StubNavidrome(),
        request
        or scan_module.ScanRequest(
            mode=scan_module.ARTISTS, source="qobuz", names=("Artist",)
        ),
        cache=cache,
        scope="qobuz:test",
        now=now or Clock(),
    )


async def test_a_cold_scan_reports_the_misses_it_had(tmp_path, patched_inventory):
    """A miss is a recorded fact: a cold run must not claim it had none."""
    cache = make_cache(tmp_path, Clock())
    result = await scan_with_cache(
        Provider(releases=2, tracks_per_release=2),
        patched_inventory["inventory"],
        cache,
    )
    cache.close()

    assert result.cache["enabled"] is True
    assert result.cache["misses"] > 0
    assert result.cache["hits"] == 0


async def test_a_warm_scan_asks_the_service_nothing(tmp_path, patched_inventory):
    cache = make_cache(tmp_path, Clock())
    provider = Provider(releases=2, tracks_per_release=2)
    await scan_with_cache(provider, patched_inventory["inventory"], cache)
    calls = list(provider.calls)

    result = await scan_with_cache(provider, patched_inventory["inventory"], cache)
    cache.close()

    assert provider.calls == calls  # not one search, not one metadata read
    assert result.requests["provider_operations"] == 0
    assert result.cache["misses"] == 0
    assert result.counts["releases"] == 2


async def test_refresh_ignores_the_cache_and_stores_what_it_read(
    tmp_path, patched_inventory
):
    cache = make_cache(tmp_path, Clock())
    provider = Provider(releases=2, tracks_per_release=2)
    await scan_with_cache(provider, patched_inventory["inventory"], cache)

    provider.releases = 3
    refreshed = await scan_with_cache(
        provider,
        patched_inventory["inventory"],
        cache,
        request=scan_module.ScanRequest(
            mode=scan_module.ARTISTS, source="qobuz", names=("Artist",), refresh=True
        ),
    )
    assert refreshed.counts["releases"] == 3

    # What the refresh read was stored: the run after it pays nothing again.
    provider.calls.clear()
    warm = await scan_with_cache(provider, patched_inventory["inventory"], cache)
    cache.close()

    assert warm.counts["releases"] == 3
    assert provider.calls == []


async def test_a_failed_refresh_keeps_the_records_it_already_had(
    tmp_path, patched_inventory
):
    clock = Clock()
    cache = make_cache(tmp_path, clock)
    provider = Provider(releases=2, tracks_per_release=2)
    await scan_with_cache(provider, patched_inventory["inventory"], cache)
    kept = cache.get("artist", "qobuz:test", "qobuz", "remote-artist")
    assert kept is not None

    provider.fail_artists.add("remote-artist")
    broken = await scan_with_cache(
        provider,
        patched_inventory["inventory"],
        cache,
        request=scan_module.ScanRequest(
            mode=scan_module.ARTISTS, source="qobuz", names=("Artist",), refresh=True
        ),
    )
    assert broken.status == "partial"
    # The valid record is still there, and still says what it said.
    assert cache.get("artist", "qobuz:test", "qobuz", "remote-artist") == kept

    provider.fail_artists.clear()
    provider.calls.clear()
    recovered = await scan_with_cache(provider, patched_inventory["inventory"], cache)
    cache.close()

    assert recovered.counts["releases"] == 2
    assert provider.calls == []


def test_no_cache_turns_the_cache_off_both_ways(tmp_path):
    from types import SimpleNamespace

    settings = SimpleNamespace(
        directory=tmp_path,
        cache=SimpleNamespace(
            enabled=True, artist_ttl_hours=24, album_ttl_hours=168, track_ttl_hours=720
        ),
    )

    assert navidrome_cli._cache_for(settings, no_cache=True) is None
    # A refresh is not a reason to have no cache: it only says what to read.
    cache = navidrome_cli._cache_for(settings, refresh=True)
    assert cache is not None
    cache.close()


# -- an artist the library does not have ----------------------------------


class NamedProvider(Provider):
    """A provider whose one artist is called whatever the test says."""

    def __init__(self, name: str, **kwargs):
        super().__init__(**kwargs)
        self.name = name

    async def search(self, media_type, query, limit):
        self.calls.append(("search", f"{media_type}:{query}"))
        return [
            {
                "artists": {
                    "items": [{"id": f"{self.name.lower()}-id", "name": self.name}]
                }
            }
        ]

    async def get_metadata(self, item_id, media_type):
        resp = await super().get_metadata(item_id, media_type)
        if media_type == "artist":
            resp = {**resp, "id": f"{self.name.lower()}-id", "name": self.name}
        if media_type == "album":
            resp = {
                **resp,
                "artists": [{"id": f"{self.name.lower()}-id", "name": self.name}],
            }
        return resp


def absent_inventory(name: str = "Ghost") -> Inventory:
    return Inventory(
        mode=Mode.ARTISTS,
        coverage=Coverage.COMPLETE,
        artists=(),
        lookups=(
            Lookup(LookupStatus.ABSENT, query=name, detail="no artist of this name"),
        ),
        library_coverage=LibraryCoverage.ARTIST_ASSOCIATIONS,
    )


async def test_a_named_artist_the_library_lacks_is_compared_remote_only(
    tmp_path, monkeypatch
):
    inventory = absent_inventory("Ghost")
    monkeypatch.setattr(scan_module, "manual_artists", _returns(inventory))
    result = await scan_with_cache(
        NamedProvider("Ghost", releases=1, tracks_per_release=2), inventory
    )

    assert result.counts["artists"] == 1
    comparison = result.artists[0]
    assert comparison.local is None
    assert comparison.remote.name == "Ghost"
    assert any("not in the library" in note for note in comparison.notes)
    # A release of that artist alone is absent from a library that has no such
    # artist; a collaboration would still need the whole library (see compare).
    assert comparison.albums[0].state is AlbumState.MISSING_ALBUM


async def test_a_provider_id_is_scanned_without_a_search(tmp_path, monkeypatch):
    inventory = absent_inventory("Ghost")
    monkeypatch.setattr(scan_module, "manual_artists", _returns(inventory))
    provider = NamedProvider("Ghost", releases=1, tracks_per_release=1)
    clock = Clock()
    cache = make_cache(tmp_path, clock)

    result = await scan_with_cache(
        provider,
        inventory,
        cache,
        request=scan_module.ScanRequest(
            mode=scan_module.ARTISTS,
            source="qobuz",
            names=("Ghost",),
            remote_ids=("ghost-id",),
        ),
    )

    assert provider.count("search") == 0
    assert result.artists[0].remote.id == "ghost-id"
    # The mapping a person gave is remembered as theirs.
    stored = cache.get("identity", "qobuz:test", "qobuz", "name:ghost")
    assert stored is not None
    assert stored["origin"] == "user"
    cache.close()


async def test_a_user_chosen_mapping_is_reused_and_says_so(tmp_path, monkeypatch):
    inventory = absent_inventory("Ghost")
    monkeypatch.setattr(scan_module, "manual_artists", _returns(inventory))
    provider = NamedProvider("Ghost", releases=1, tracks_per_release=1)
    cache = make_cache(tmp_path, Clock())
    await scan_with_cache(
        provider,
        inventory,
        cache,
        request=scan_module.ScanRequest(
            mode=scan_module.ARTISTS,
            source="qobuz",
            names=("Ghost",),
            remote_ids=("ghost-id",),
        ),
    )

    provider.calls.clear()
    again = await scan_with_cache(provider, inventory, cache)
    cache.close()

    assert provider.count("search") == 0
    assert any("chosen by the user" in note for note in again.artists[0].notes)


async def test_an_ambiguous_name_is_not_scanned(tmp_path, monkeypatch):
    inventory = absent_inventory("Ghost")
    monkeypatch.setattr(scan_module, "manual_artists", _returns(inventory))

    class TwoArtists(NamedProvider):
        async def search(self, media_type, query, limit):
            self.calls.append(("search", f"{media_type}:{query}"))
            return [
                {
                    "artists": {
                        "items": [
                            {"id": "a1", "name": "Ghost"},
                            {"id": "a2", "name": "Ghost"},
                        ]
                    }
                }
            ]

    provider = TwoArtists("Ghost", releases=1, tracks_per_release=1)
    result = await scan_with_cache(provider, inventory)

    assert result.counts["releases"] == 0
    assert result.artists[0].remote is None
    assert any("none was chosen" in note for note in result.artists[0].notes)


# -- the whole library ----------------------------------------------------


def whole_library(track_title: str = "Song 1") -> Inventory:
    """A library of its own, read through the album index: verified."""
    return Inventory(
        mode=Mode.ALL,
        coverage=Coverage.COMPLETE,
        artists=(
            local_artist((local_album(tracks=(local_track("lt1", track_title),)),)),
        ),
        library_coverage=LibraryCoverage.VERIFIED,
    )


async def test_verify_library_reads_the_whole_library_once(tmp_path, monkeypatch):
    artist_inventory = inventory_of(
        local_artist((local_album(tracks=(local_track("lt9", "Elsewhere"),)),))
    )
    whole = whole_library("Song 1")
    reads = {"all": 0}

    async def read_all(*_args, **_kwargs):
        reads["all"] += 1
        return whole

    monkeypatch.setattr(scan_module, "manual_artists", _returns(artist_inventory))
    monkeypatch.setattr(scan_module, "all_artists", read_all)

    result = await scan_with_cache(
        NamedProvider("Artist", releases=1, tracks_per_release=1),
        artist_inventory,
        request=scan_module.ScanRequest(
            mode=scan_module.ARTISTS,
            source="qobuz",
            names=("Artist",),
            verify_library=True,
        ),
    )

    assert reads["all"] == 1
    assert result.library_coverage is LibraryCoverage.VERIFIED
    assert result.absence_basis is AbsenceBasis.LIBRARY
    # The remote release's one track is "Song 1", which the whole library has
    # under another release: the library is short of nothing.
    assert result.artists[0].albums[0].state is AlbumState.EQUIVALENT_EDITION


async def test_without_the_whole_library_a_collaboration_stays_uncertain(
    tmp_path, patched_inventory
):
    class Collaboration(Provider):
        async def get_metadata(self, item_id, media_type):
            resp = await super().get_metadata(item_id, media_type)
            if media_type == "album":
                resp = {
                    **resp,
                    "artists": [
                        {"id": "remote-artist", "name": "Artist"},
                        {"id": "x", "name": "Other"},
                    ],
                    "artist": {"id": "remote-artist", "name": "Artist"},
                }
            return resp

    result = await scan_with_cache(
        Collaboration(releases=1, tracks_per_release=1), patched_inventory["inventory"]
    )

    assert result.absence_basis is AbsenceBasis.ARTIST
    assert result.artists[0].albums[0].state is AlbumState.UNCERTAIN_MATCH


# -- pacing ---------------------------------------------------------------


async def test_artists_are_compared_one_at_a_time_by_default(tmp_path, monkeypatch):
    two = Inventory(
        mode=Mode.ALL,
        coverage=Coverage.COMPLETE,
        artists=(
            local_artist(
                (local_album("l1", "One", tracks=(local_track("lt1", "A"),)),)
            ),
            ArtistRecord(
                id="ar-2",
                name="Artist",
                albums=(local_album("l2", "Two", tracks=(local_track("lt2", "B"),)),),
            ),
        ),
        library_coverage=LibraryCoverage.ARTIST_ASSOCIATIONS,
    )
    monkeypatch.setattr(scan_module, "all_artists", _returns(two))
    request = scan_module.ScanRequest(mode=scan_module.ALL, source="qobuz")

    assert request.artist_concurrency == 1
    result = await scan_with_cache(
        Provider(releases=1, tracks_per_release=1), two, request=request
    )

    assert result.counts["artists"] == 2
    assert [c.local.id for c in result.artists] == ["ar-1", "ar-2"]


async def test_bounded_concurrency_keeps_the_order_and_shares_the_budget(
    tmp_path, monkeypatch
):
    two = Inventory(
        mode=Mode.ALL,
        coverage=Coverage.COMPLETE,
        artists=(
            local_artist(
                (local_album("l1", "One", tracks=(local_track("lt1", "A"),)),)
            ),
            ArtistRecord(
                id="ar-2",
                name="Artist",
                albums=(local_album("l2", "Two", tracks=(local_track("lt2", "B"),)),),
            ),
        ),
        library_coverage=LibraryCoverage.ARTIST_ASSOCIATIONS,
    )
    monkeypatch.setattr(scan_module, "all_artists", _returns(two))
    request = scan_module.ScanRequest(
        mode=scan_module.ALL,
        source="qobuz",
        artist_concurrency=2,
        max_track_reads=1,
    )

    result = await scan_with_cache(
        Provider(releases=2, tracks_per_release=2), two, request=request
    )

    assert result.counts["artists"] == 2
    assert [c.local.id for c in result.artists] == ["ar-1", "ar-2"]
    # One budget, shared: no more track reads than it allowed.
    assert result.requests["budget_spent"] <= 1
