"""The OpenSubsonic client: what it asks, what it reads, and what it refuses.

Every test here speaks to a local aiohttp server with the shapes a Navidrome
server really sends, so the client's transport, its envelope checks and its
mapping are exercised as they are in use — no network beyond 127.0.0.1, and no
credential in anything it says.

`envelope`, `failed` and `artists_body` are also what the command-line tests
build their server from, so the shapes they use are the shapes defined here.
"""

import asyncio
import json
import threading
from pathlib import Path

import pytest
from aiohttp import web

from streamrip.navidrome import api
from streamrip.navidrome.api import AlbumListing, NavidromeClient
from streamrip.navidrome.config import NavidromeConfig

PASSWORD = "correct-horse-battery-staple"


# -- the payloads a server sends ----------------------------------------------


def envelope(**payload) -> dict:
    """One successful answer, as `subsonic-response` carries it."""
    return {
        "subsonic-response": {
            "status": "ok",
            "version": "1.16.1",
            "type": "navidrome",
            "serverVersion": "0.65.0",
            "openSubsonic": True,
            **payload,
        }
    }


def failed(code: int, message: str) -> dict:
    """One refused answer, with the Subsonic error code and its words."""
    return {
        "subsonic-response": {
            "status": "failed",
            "version": "1.16.1",
            "error": {"code": code, "message": message},
        }
    }


# The three artists the command-line tests expect the index to hold: one with a
# count, one without (a server that does not say), and a third.
ARTISTS = [
    {"id": "ar-1", "name": "Example Artist", "albumCount": 20, "musicBrainzId": "mb-1"},
    {"id": "ar-2", "name": "Another Band"},
    {"id": "ar-3", "name": "Second Artist", "albumCount": 9},
]

ALBUM = {
    "id": "al-1",
    "name": "Example Artist",
    "displayArtist": "Example Artist",
    "artistId": "ar-1",
    "artists": [{"id": "ar-1", "name": "Example Artist"}],
    "releaseTypes": ["Album"],
    "releaseDate": {"year": 2014, "month": 2, "day": 26},
    "songCount": 2,
    "duration": 629,
    "isCompilation": False,
}

SONGS = [
    {
        "id": "s-1",
        "title": "Example Artist DEATH",
        "track": 1,
        "discNumber": 1,
        "duration": 346,
        "isrc": ["JPTF01217602"],
        "artists": [{"id": "ar-1", "name": "Example Artist"}],
        "albumArtists": [{"id": "ar-1", "name": "Example Artist"}],
    },
    {"id": "s-2", "title": "Megitsune", "track": 2, "discNumber": 1, "duration": 283},
]


def artists_body() -> dict:
    """The whole artist index, in the two indexes a server divides it into."""
    return envelope(
        artists={
            "ignoredArticles": "The El La",
            "index": [
                {"name": "B", "artist": ARTISTS[:1]},
                {"name": "N", "artist": ARTISTS[1:]},
            ],
        }
    )


def album_body(album_id: str = "al-1") -> dict:
    return envelope(album={**ALBUM, "id": album_id, "song": SONGS})


# -- a server of the test's own ------------------------------------------------


@pytest.fixture
def server():
    """`url = server({"/rest/ping.view": handler})`, and its requests recorded."""

    class Started:
        def __init__(self):
            self.loop = asyncio.new_event_loop()
            self.ready = threading.Event()
            self.requests: list[dict] = []
            self.app = web.Application()
            self.app.router.add_route("GET", "/rest/{endpoint}", self.handle)
            self.runner = web.AppRunner(self.app, access_log=None)
            self.thread = threading.Thread(target=self.serve, daemon=True)
            self.thread.start()
            assert self.ready.wait(10), "the test server did not start"
            host, port = self.runner.addresses[0][:2]
            self.url = f"http://{host}:{port}"
            self.routes: dict = {}
            self.answer = None

        def serve(self):
            asyncio.set_event_loop(self.loop)
            self.loop.run_until_complete(self.runner.setup())
            self.loop.run_until_complete(
                web.TCPSite(self.runner, "127.0.0.1", 0).start()
            )
            self.ready.set()
            self.loop.run_forever()

        async def handle(self, request):
            self.requests.append(
                {
                    "endpoint": request.match_info["endpoint"],
                    "query": dict(request.query),
                }
            )
            if self.answer is not None:
                # A body, a response or a coroutine of either: what the test set.
                answer = self.answer
                if callable(answer):
                    answer = answer(request)
                if asyncio.iscoroutine(answer):
                    answer = await answer
                if isinstance(answer, dict):
                    return web.json_response(answer)
                return answer  # a Response, or a coroutine's own response
            return web.json_response(envelope())

        def close(self):
            asyncio.run_coroutine_threadsafe(self.runner.cleanup(), self.loop).result(
                10
            )
            self.loop.call_soon_threadsafe(self.loop.stop)
            self.thread.join(10)
            self.loop.close()

    started: list[Started] = []

    def start() -> Started:
        instance = Started()
        started.append(instance)
        return instance

    yield start
    for instance in started:
        instance.close()


def a_client(url: str, *, timeout: float = 5.0) -> NavidromeClient:
    """A client for `url`, with the login a real one uses."""
    return NavidromeClient(
        NavidromeConfig(
            path=Path("/tmp/navidrome.toml"),
            url=url,
            username="reader",
            password=PASSWORD,
            timeout=timeout,
        )
    )


def run(coroutine):
    """One coroutine to completion, on a loop of its own."""
    return asyncio.run(coroutine)


def read(url: str, method: str, *args, client: NavidromeClient | None = None, **kwargs):
    """One client call, on a client of its own, closed however it ends.

    A session that is never closed leaks a connector and warns at the end of the
    run, so every call here opens and closes its own.
    """

    async def once():
        async with client or a_client(url) as opened:
            return await getattr(opened, method)(*args, **kwargs)

    return asyncio.run(once())


# -- the server's own answers -------------------------------------------------


def test_ping_says_what_the_server_is(server):
    started = server()
    started.answer = envelope(type="navidrome", serverVersion="0.65.0")

    info = read(started.url, "server_info")

    assert info.server_type == "navidrome"
    assert info.server_version == "0.65.0"
    assert info.api_version == "1.16.1"
    assert info.open_subsonic is True


def test_the_extensions_are_read_and_an_old_server_has_none(server):
    started = server()
    started.answer = envelope(
        openSubsonicExtensions=[{"name": "apiKeyAuthentication", "versions": [1]}]
    )
    assert read(started.url, "extensions") == ("apiKeyAuthentication",)

    started.answer = failed(20, "not supported")  # Subsonic: unsupported
    assert read(started.url, "extensions") == ()


def test_the_artist_index_is_one_request_however_it_is_split(server):
    started = server()
    started.answer = artists_body()

    found = read(started.url, "artists")

    assert [artist.name for artist in found] == [
        "Example Artist",
        "Another Band",
        "Second Artist",
    ]
    assert found[0].album_count == 20
    assert found[1].album_count is None
    assert [request["endpoint"] for request in started.requests] == ["getArtists.view"]


def test_an_artist_brings_the_releases_filed_under_them(server):
    started = server()
    started.answer = envelope(
        artist={
            **ARTISTS[0],
            "album": [ALBUM, {**ALBUM, "id": "al-2", "name": "Metal Resistance"}],
        }
    )

    artist, albums = read(started.url, "artist", "ar-1")

    assert artist.name == "Example Artist"
    assert [album.id for album in albums] == ["al-1", "al-2"]
    assert albums[0].release_types == ("Album",)
    assert albums[0].year == 2014
    assert albums[0].release_date == "2014-02-26"


def test_a_release_brings_its_tracks_and_their_codes(server):
    started = server()
    started.answer = album_body()

    album, tracks = read(started.url, "album", "al-1")

    assert album.name == "Example Artist"
    assert album.track_count == 2
    assert album.duration_seconds == 629
    assert [track.id for track in tracks] == ["s-1", "s-2"]
    assert tracks[0].isrc == ("JPTF01217602",)
    assert tracks[0].artists == ("Example Artist",)
    assert tracks[1].track_number == 2


def test_the_album_index_is_paged_until_a_short_page(server):
    started = server()
    page = [
        {"id": f"al-{index}", "name": f"Album {index}", "songCount": 1}
        for index in range(4)
    ]

    def answer(request) -> dict:
        offset = int(request.query["offset"])
        return envelope(albumList2={"album": page[offset : offset + 2]})

    started.answer = answer

    listing = read(started.url, "albums", page_size=2)

    assert isinstance(listing, AlbumListing)
    assert listing.complete is True
    assert [album.id for album in listing.albums] == ["al-0", "al-1", "al-2", "al-3"]
    # Three requests: two full pages, then the short one that ends the listing.
    assert [request["query"]["offset"] for request in started.requests] == [
        "0",
        "2",
        "4",
    ]


def test_a_page_limit_reached_is_an_incomplete_listing_not_a_shorter_library(server):
    started = server()

    def answer(request) -> dict:
        offset = int(request.query["offset"])
        # Full pages of a library that goes on: the limit is what stops it.
        return envelope(
            albumList2={
                "album": [
                    {"id": f"al-{offset + index}", "name": f"Album {offset + index}"}
                    for index in range(3)
                ]
            }
        )

    started.answer = answer

    listing = read(started.url, "albums", page_size=3, max_pages=2)

    assert listing.complete is False
    assert len(listing.albums) == 6  # two full pages, and it says so


def test_a_page_the_server_repeats_stops_the_listing_as_incomplete(server):
    started = server()
    started.answer = envelope(
        albumList2={
            "album": [{"id": "al-1", "name": "One"}, {"id": "al-2", "name": "Two"}]
        }
    )

    listing = read(started.url, "albums", page_size=2, max_pages=4)

    assert listing.complete is False
    # The first page counts; the repeat is where it stopped, not counted twice.
    assert len(listing.albums) == 2


def test_search_lists_every_kind_without_choosing_a_winner(server):
    started = server()
    started.answer = envelope(
        searchResult3={
            "artist": ARTISTS[1:],
            "album": [ALBUM],
            "song": SONGS[:1],
        }
    )

    found = read(started.url, "search", "another band", artists=5, songs=2)

    assert [artist["name"] for artist in found["artist"]] == [
        "Another Band",
        "Second Artist",
    ]
    assert found["album"][0]["id"] == "al-1"
    assert len(found["song"]) == 1
    assert started.requests[0]["query"]["query"] == "another band"
    assert started.requests[0]["query"]["artistCount"] == "5"
    assert started.requests[0]["query"]["songCount"] == "2"


def test_the_starred_items_are_read_by_kind(server):
    started = server()
    started.answer = envelope(
        starred2={"artist": ARTISTS[:1], "album": [ALBUM], "song": []}
    )

    found = read(started.url, "starred")

    assert [artist["name"] for artist in found["artist"]] == ["Example Artist"]
    assert len(found["album"]) == 1
    assert found["song"] == []


# -- what is sent, and what is never sent -------------------------------------


def test_every_request_carries_a_fresh_salt_and_its_token(server):
    started = server()

    async def twice():
        client = a_client(started.url)
        try:
            await client.artists()
            await client.artists()
        finally:
            await client.close()

    run(twice())

    first, second = (request["query"] for request in started.requests)
    assert first["u"] == "reader"
    assert first["c"]
    assert first["v"]
    assert first["f"] == "json"
    assert first["s"] != second["s"]  # one salt per request, never reused
    assert len(first["t"]) == 32
    # The password itself is never sent: the protocol's token stands for it.
    assert PASSWORD not in json.dumps(first)


def test_a_refused_login_names_the_server_and_not_the_secret(server):
    started = server()
    started.answer = failed(40, "Wrong username or password")

    with pytest.raises(api.NavidromeAuthError) as raised:
        read(started.url, "artists")

    message = str(raised.value)
    assert "Wrong username or password" in message
    assert PASSWORD not in message
    assert "s=" not in message  # nor the salt or the token


@pytest.mark.parametrize(
    ("status", "kind"),
    [
        (401, api.NavidromeAuthError),
        (403, api.NavidromeAuthError),
        (404, api.NavidromeNotFoundError),
        (502, api.NavidromeResponseError),
    ],
)
def test_a_refused_status_is_the_exception_it_means(server, status, kind):
    started = server()
    started.answer = web.Response(status=status, text="no")

    with pytest.raises(kind):
        read(started.url, "artists")


def test_an_envelope_that_is_not_json_is_a_response_error(server):
    started = server()
    started.answer = web.Response(text="<html>a proxy</html>", content_type="text/html")

    with pytest.raises(api.NavidromeResponseError) as raised:
        read(started.url, "artists")

    assert "not JSON" in str(raised.value)


def test_a_payload_without_an_envelope_is_a_response_error(server):
    started = server()
    started.answer = {"something": "else"}

    with pytest.raises(api.NavidromeResponseError) as raised:
        read(started.url, "artists")

    assert "no subsonic-response" in str(raised.value)


def test_a_failed_envelope_is_the_error_code_it_carries(server):
    started = server()
    started.answer = failed(70, "Album not found")

    with pytest.raises(api.NavidromeNotFoundError):
        read(started.url, "album", "al-nope")


def test_a_server_that_cannot_be_reached_is_a_response_error(server):
    """No server at the address: a hint, never a traceback."""
    client = a_client("http://127.0.0.1:9")  # discard port, nothing listens

    async def ask():
        async with client:
            return await client.artists()

    with pytest.raises(api.NavidromeResponseError) as raised:
        run(ask())

    assert "could not be reached" in str(raised.value)


def test_a_timeout_is_reported_as_one(server):
    started = server()

    async def slow(_request):
        await asyncio.sleep(5)
        return web.json_response(envelope())

    started.answer = slow

    with pytest.raises(api.NavidromeResponseError) as raised:
        read(started.url, "artists", client=a_client(started.url, timeout=0.15))

    assert "did not answer" in str(raised.value)


# -- the session --------------------------------------------------------------


def test_a_session_of_the_callers_is_not_closed_by_the_client(server):
    started = server()

    async def stay_open():
        import aiohttp

        async with aiohttp.ClientSession() as session:
            client = NavidromeClient(
                NavidromeConfig(
                    path=Path("/tmp/navidrome.toml"),
                    url=started.url,
                    username="reader",
                    password=PASSWORD,
                    timeout=5.0,
                ),
                session=session,
            )
            await client.artists()
            await client.close()
            return session.closed

    assert run(stay_open()) is False


def test_the_client_can_be_used_as_a_context_manager(server):
    started = server()
    started.answer = artists_body()

    async def once():
        async with a_client(started.url) as client:
            return await client.artists()

    assert len(run(once())) == 3
