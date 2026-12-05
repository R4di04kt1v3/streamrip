"""The Discover card in a real browser: an expanded release lists its recordings.

The defect these tests reproduce was a rendering one, and no API test could see
it. A release card draws `.conflicts.length` on its own check and on every
recording's; a target that had never been checked carried `check: {}`, so the
expression threw while the expanded block was being created. The button above it
had already been patched to "Hide", and the card below it stayed empty: a
release with five recordings looked like one with none, and the exception went
to the console where nobody reads it.

So these tests drive the compiled application: a real server, a real browser,
the built bundle, and synthetic stored documents. They assert what a person
sees — the rows, their names, their badges, the banner over a release whose
recordings nobody knows — and that the page raised nothing while being used.
"""

import asyncio
import contextlib
import json
import os
import threading
from pathlib import Path

import pytest
from werkzeug.serving import make_server

from streamrip.config import Config, set_user_defaults
from streamrip.navidrome import report as reports
from streamrip.web import create_app

SOURCE = "qobuz"
SCAN = "20260101T000000Z-abcdef"
CHECK = "20260201T000000Z-bbbbbb"
ARTIST_ID = "1234567"
PASSWORD = "correct-horse-battery-staple"


# -- the documents the page reads -------------------------------------------


def a_track(track_id: str, title: str, *, state: str = "missing", number: int = 1):
    return {
        "id": track_id,
        "title": title,
        "state": state,
        "local_id": f"local-{track_id}" if state == "confirmed" else None,
        "disc_number": 1,
        "track_number": number,
        "isrc": f"QZAAA25{number:05d}",
        "artists": ["Sample Artist"],
        "duration_ms": 180_000 + number * 1000,
        "available": True,
        "duration_delta_ms": None,
        "evidence": [],
    }


def an_album(
    album_id: str,
    title: str,
    *,
    state: str,
    tracks,
    association: str = "confirmed",
    inspected: bool = True,
) -> dict:
    return {
        "state": state,
        "id": album_id,
        "title": title,
        "release_types": ["album"],
        "year": 2024,
        "edition": None,
        "upc": None,
        "available": True,
        "image": None,
        "local_id": None,
        "tracks_inspected": inspected,
        "same_local_album_as": None,
        "confirmed": sum(1 for track in tracks if track["state"] == "confirmed"),
        "missing": [track["id"] for track in tracks if track["state"] == "missing"],
        "unresolved": [
            track["id"]
            for track in tracks
            if track["state"] in {"ambiguous", "unknown"}
        ],
        "local_only": [],
        "reasons": [],
        "association": association,
        "evidence": [],
        "tracks": list(tracks),
    }


def the_releases() -> list[dict]:
    """One release of each shape a card has to draw."""
    return [
        an_album(
            "al-complete",
            "Complete Release",
            state="complete",
            tracks=[
                a_track("c-1", "Kept One", state="confirmed", number=1),
                a_track("c-2", "Kept Two", state="confirmed", number=2),
                a_track("c-3", "Kept Three", state="confirmed", number=3),
            ],
        ),
        an_album(
            "al-shorter",
            "Shorter Release",
            state="additional_tracks",
            tracks=[
                a_track("s-1", "Local One", state="confirmed", number=1),
                a_track("s-2", "Local Two", state="confirmed", number=2),
                a_track("s-3", "Local Three", state="confirmed", number=3),
                a_track("s-4", "Absent Four", state="missing", number=4),
                a_track("s-5", "Absent Five", state="missing", number=5),
            ],
        ),
        an_album(
            "al-refused",
            "Refused Release",
            state="additional_tracks",
            tracks=[
                a_track("r-1", "Held One", state="confirmed", number=1),
                a_track("r-2", "Refused Two", state="missing", number=2),
                a_track("r-3", "Refused Three", state="missing", number=3),
            ],
        ),
        an_album(
            "al-unsettled",
            "Unsettled Release",
            state="uncertain_match",
            tracks=[
                a_track("u-1", "Unsettled One", state="ambiguous", number=1),
                a_track("u-2", "Unsettled Two", state="ambiguous", number=2),
            ],
        ),
        an_album(
            "al-elsewhere",
            "Elsewhere Release",
            state="uncertain_match",
            association="conflicting",
            tracks=[
                a_track("e-1", "Elsewhere One", state="ambiguous", number=1),
                a_track("e-2", "Elsewhere Two", state="ambiguous", number=2),
            ],
        ),
        an_album(
            "al-unread",
            "Unread Release",
            state="missing_album",
            inspected=False,
            tracks=[],
        ),
    ]


def a_report() -> dict:
    albums = the_releases()
    return {
        "schema_version": reports.SCHEMA_VERSION,
        "scan_id": SCAN,
        "started_at": "2026-01-01T00:00:00Z",
        "finished_at": "2026-01-01T00:01:00Z",
        "elapsed_seconds": 60.0,
        "mode": "artists",
        "source": SOURCE,
        "status": "complete",
        "policy": {"albums": True, "compilations": False},
        "coverage": {"library": "complete", "absence_basis": "library", "remote": {}},
        "counts": {"releases": len(albums)},
        "library": {"releases": 500, "tracks": 1000},
        "cache": {},
        "requests": {},
        "timings": {},
        "notes": [],
        "failures": [],
        "artists": [
            {
                "remote": {
                    "id": ARTIST_ID,
                    "name": "Sample Artist",
                    "album_count": len(albums),
                    "image": None,
                },
                "local": {"id": "local-artist", "name": "Sample Artist"},
                "coverage": "complete",
                "absence_basis": "library",
                "filtered": 0,
                "notes": [],
                "failures": [],
                "states": {},
                "missing_recordings": [],
                "albums": albums,
            }
        ],
    }


def a_check() -> dict:
    """A newer check that refused one recording of the shorter release."""
    return {
        "schema_version": 1,
        "selection_id": CHECK,
        "scan_id": SCAN,
        "source": SOURCE,
        "checked_at": "2026-02-01T00:00:00Z",
        "provider_checked": True,
        "destination": "/tmp/streamrip-downloads",
        "quality": {"qobuz": 27},
        "inventory": {
            "releases": 500,
            "tracks": 1000,
            "coverage": "complete",
            "library_coverage": "verified",
            "verified": True,
        },
        "totals": {
            "targets": 1,
            "executable": 0,
            "refused": 1,
            "skipped": 0,
            "run": 0,
            "deferred": 0,
        },
        "counts": {"uncertain": 1},
        "targets": [
            _a_refusal("s-4", 4, "Absent Four", "al-shorter", "Shorter Release"),
            _a_refusal("r-2", 2, "Refused Two", "al-refused", "Refused Release"),
            _a_refusal("r-3", 3, "Refused Three", "al-refused", "Refused Release"),
        ],
        "notes": [],
    }


def _a_refusal(
    track_id: str, number: int, title: str, album_id: str, album_title: str
) -> dict:
    """One recording the check refused, as a check records it."""
    return {
        "kind": "track",
        "source": SOURCE,
        "id": track_id,
        "album_id": album_id,
        "title": title,
        "album_title": album_title,
        "classification": "missing",
        "state": "uncertain",
        "detail": "a same-titled recording is in the library under a different code",
        "present": [],
        "missing": [track_id],
        "conflicts": [
            {
                "id": f"local-{track_id}",
                "title": title,
                "artists": ["Sample Artist"],
                "album_id": "local-album-9",
                "isrc": ["QZAAA2590001"],
                "duration_ms": 180_000 + number * 1000,
                "remote_id": track_id,
                "remote_title": title,
                "remote_isrc": f"QZAAA25{number:05d}",
                "remote_duration_ms": 180_000 + number * 1000,
                "remote_artists": ["Sample Artist"],
            }
        ],
        "cause": "isrc_conflict",
        "transient": False,
        "deferred": False,
        "history": {"state": "none", "downloaded": 0, "tracks": 1},
    }


# -- a server, and a browser ------------------------------------------------


@pytest.fixture(autouse=True)
def _password(monkeypatch):
    monkeypatch.setenv("STREAMRIP_NAVIDROME_PASSWORD", PASSWORD)


@pytest.fixture
def config(tmp_path) -> Config:
    folder = tmp_path / "config"
    folder.mkdir()
    path = folder / "config.toml"
    set_user_defaults(path)
    config = Config(path)
    (tmp_path / "music").mkdir(exist_ok=True)
    config.session.downloads.folder = str(tmp_path / "music")
    config.save_file()
    (folder / "navidrome.toml").write_text(
        '[navidrome]\nurl = "http://127.0.0.1:4533"\nusername = "reader"\n'
        'password_env = "STREAMRIP_NAVIDROME_PASSWORD"\n'
        f'[download]\nallowed_roots = ["{tmp_path / "music"}"]\n',
        encoding="utf-8",
    )
    (folder / "navidrome" / "reports").mkdir(parents=True)
    (folder / "navidrome" / "checks").mkdir(parents=True)
    (folder / "navidrome" / "reports" / f"{SCAN}.json").write_text(
        json.dumps(a_report()), encoding="utf-8"
    )
    (folder / "navidrome" / "checks" / f"{CHECK}.json").write_text(
        json.dumps(a_check()), encoding="utf-8"
    )
    return config


class Runner:
    """The background jobs of a page that starts none."""

    def call(self, coroutine):
        return asyncio.run(coroutine)

    def exclusive(self, job, work):
        return work()


@pytest.fixture
def url(config):
    app = create_app(
        config,
        services=_Services(),
        runner=Runner(),
        secret_key="test-secret",
    )
    app.config["PROPAGATE_EXCEPTIONS"] = False
    server = make_server("127.0.0.1", 0, app, threaded=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        thread.join(timeout=10)
        server.server_close()


class _Services:
    """Nothing this page touches: every answer comes from the stored documents."""


def _own_browsers() -> list[str]:
    """Playwright's own Chromium builds, ready to name as an executable.

    A test session redirects HOME to a temporary directory (see conftest), so
    Playwright's default search looks in an empty cache. `playwright install`
    puts its browser under the real home, which is asked for here instead.
    """
    homes = [Path.home()]
    try:
        import pwd

        homes.append(Path(pwd.getpwuid(os.getuid()).pw_dir))
    except ImportError, KeyError:  # pragma: no cover - Windows
        pass
    found: list[str] = []
    for home in homes:
        for path in sorted(
            (home / ".cache" / "ms-playwright").glob("chromium-*/*/chrome")
        ):
            if str(path) not in found:
                found.append(str(path))
    return found


async def _launch(playwright):
    """A browser already on this machine, or nothing."""
    from streamrip.rip.browser_login import launch_installed_chromium

    for path in _own_browsers():
        try:
            return await playwright.chromium.launch(headless=True, executable_path=path)
        except Exception:
            continue
    browser, _ = await launch_installed_chromium(playwright, headless=True)
    return browser


@contextlib.asynccontextmanager
async def opened(url):
    """The compiled Discover page, loaded and ready, in a real browser."""
    playwright_api = pytest.importorskip("playwright.async_api")
    async with playwright_api.async_playwright() as playwright:
        browser = await _launch(playwright)
        if browser is None:
            pytest.skip("needs a Chrome-family browser (or Playwright's own)")
        page = await browser.new_page(viewport={"width": 1100, "height": 1500})
        errors: list[str] = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        try:
            await page.goto(
                f"{url}/navidrome?source={SOURCE}&id={ARTIST_ID}&name=Sample+Artist",
                wait_until="networkidle",
            )
            await page.wait_for_selector("li.card", timeout=15_000)
            yield page, errors
        finally:
            await browser.close()


def card_of(page, album_id: str):
    return page.locator(f'li.card[data-release="{album_id}"]')


async def expand(page, album_id: str) -> list[str]:
    """Open one card's recordings and give the names it drew."""
    card = card_of(page, album_id)
    await card.get_by_role("button", name="Tracks", exact=True).first.click()
    await card.locator("[data-recordings]").wait_for(state="visible", timeout=10_000)
    rows = card.locator("[data-recordings] li")
    return [
        (await rows.nth(index).locator("span").nth(1).inner_text()).strip()
        for index in range(await rows.count())
    ]


# -- the expanded list -----------------------------------------------------


async def test_a_complete_release_expands_and_collapses_to_its_recordings(url):
    async with opened(url) as (page, errors):
        card = card_of(page, "al-complete")

        names = await expand(page, "al-complete")
        assert names == ["Kept One", "Kept Two", "Kept Three"]
        rows = card.locator("[data-recordings] li")
        assert [
            await rows.nth(index).locator("span").nth(2).inner_text()
            for index in range(3)
        ] == [
            "3:01",
            "3:02",
            "3:03",
        ]
        assert "in your library" in await rows.first.inner_text()

        await card.get_by_role("button", name="Hide", exact=True).first.click()
        await card.locator("[data-recordings]").wait_for(
            state="detached", timeout=10_000
        )
        assert await card.get_by_role("button", name="Tracks", exact=True).count() == 1
        assert not errors


async def test_a_partly_present_release_lists_present_and_missing_recordings(url):
    """Presence is not the filter: the four shapes are four rows."""
    async with opened(url) as (page, errors):
        names = await expand(page, "al-shorter")

        assert names == [
            "Local One",
            "Local Two",
            "Local Three",
            "Absent Four",
            "Absent Five",
        ]
        card = card_of(page, "al-shorter")
        rows = card.locator("[data-recordings] li")
        assert "in your library" in await rows.nth(0).inner_text()
        assert "missing" in await rows.nth(4).inner_text()
        assert not errors


async def test_a_refused_recording_is_listed_beside_the_check_that_refused_it(url):
    """The refusal is a second badge on the row, never a missing row."""
    async with opened(url) as (page, errors):
        await expand(page, "al-shorter")

        card = card_of(page, "al-shorter")
        refused = card.locator('[data-recordings] li:has-text("Absent Four")')
        assert await refused.count() == 1
        text = await refused.inner_text()
        assert "missing" in text
        assert "Needs review" in text
        assert (
            await refused.get_by_role("button", name="Check again", exact=True).count()
            == 1
        )
        offerable = card.locator('[data-recordings] li:has-text("Absent Five")')
        assert (
            await offerable.get_by_role("button", name="Download", exact=True).count()
            == 1
        )
        # And the card offers only what is still offerable, not the refusal.
        buttons = await card.get_by_role("button").all_inner_texts()
        assert "Download 1 missing track" in buttons
        assert not errors


async def test_a_release_whose_recordings_were_all_refused_offers_a_recheck(url):
    """Nothing is offered that the last check refused; the way back is a check.

    The card said *Download 2 missing tracks* over two recordings every one of
    which the newest check had refused, so the only thing the button could do
    was invite the same refusal again.
    """
    async with opened(url) as (page, errors):
        names = await expand(page, "al-refused")

        assert names == ["Held One", "Refused Two", "Refused Three"]
        card = card_of(page, "al-refused")
        buttons = await card.get_by_role("button").all_inner_texts()
        assert "Recheck 2 tracks" in buttons
        assert [name for name in buttons if name.startswith("Download ")] == []
        refused = card.locator('[data-recordings] li:has-text("Refused Two")')
        assert "Needs review" in await refused.inner_text()
        assert (
            await refused.get_by_role("button", name="Check again", exact=True).count()
            == 1
        )
        assert not errors


async def test_a_release_with_no_eligible_recording_still_lists_them(url):
    """Nothing may be downloaded; everything is still there to be read."""
    async with opened(url) as (page, errors):
        names = await expand(page, "al-unsettled")

        assert names == ["Unsettled One", "Unsettled Two"]
        card = card_of(page, "al-unsettled")
        assert (
            "needs review"
            in await card.locator("[data-recordings] li").first.inner_text()
        )
        buttons = await card.get_by_role("button").all_inner_texts()
        assert "Download" not in buttons
        assert "Recheck 2 tracks" not in buttons  # not eligible, so not offered again
        assert not errors


async def test_a_release_whose_association_conflicts_lists_its_recordings(url):
    """Under review is a verdict about the release, not a reason to hide it."""
    async with opened(url) as (page, errors):
        names = await expand(page, "al-elsewhere")

        assert names == ["Elsewhere One", "Elsewhere Two"]
        card = card_of(page, "al-elsewhere")
        buttons = await card.get_by_role("button").all_inner_texts()
        assert [name for name in buttons if name.startswith("Download")] == []
        assert not errors


async def test_a_release_with_no_known_recordings_says_so(url):
    """An expanded card with nothing in it must say why, not just be empty."""
    async with opened(url) as (page, errors):
        card = card_of(page, "al-unread")

        await card.get_by_role("button", name="Tracks", exact=True).first.click()
        await card.get_by_role("button", name="Hide", exact=True).first.wait_for(
            timeout=10_000
        )

        assert await card.locator("[data-recordings]").count() == 0
        text = await card.inner_text()
        assert "never read track by track" in text
        assert not errors


async def test_expanding_every_card_raises_nothing(url):
    """The regression: one undefined list stopped a whole card from drawing."""
    async with opened(url) as (page, errors):
        for album_id in (
            "al-complete",
            "al-shorter",
            "al-refused",
            "al-unsettled",
            "al-elsewhere",
            "al-unread",
        ):
            card = card_of(page, album_id)
            await card.get_by_role("button", name="Tracks", exact=True).first.click()
            await card.get_by_role("button", name="Hide", exact=True).first.wait_for(
                timeout=10_000
            )

        assert errors == []


# -- the confirmation, driven by mocked API answers ------------------------
#
# A preview needs a provider and a library; what the dialog *does* with one does
# not. These tests answer the three requests the page makes — the selection, the
# preview job, the job's own state — with synthetic documents, and read the
# dialog the compiled bundle draws from them.


def a_selection() -> dict:
    return {
        "selection_id": CHECK,
        "scan_id": SCAN,
        "source": SOURCE,
        "totals": {"releases": 0, "tracks": 2},
        "releases": [],
        "tracks": ["s-4", "s-5"],
        "notes": [],
    }


def a_target(
    track_id: str,
    title: str,
    *,
    album_title: str = "Shorter Release",
    state: str = "ready",
    detail: str = "",
    cause: str = "",
) -> dict:
    return {
        "kind": "track",
        "source": SOURCE,
        "id": track_id,
        "album_id": "al-shorter",
        "title": title,
        "album_title": album_title,
        "classification": "missing",
        "state": state,
        "detail": detail,
        "present": [],
        "missing": [track_id],
        "conflicts": [],
        "cause": cause,
        "transient": False,
        "deferred": False,
        "history": {"state": "none", "downloaded": 0, "tracks": 1},
    }


def a_preview(targets: list[dict], *, deferred: int = 0) -> dict:
    counts: dict[str, int] = {}
    for target in targets:
        counts[target["state"]] = counts.get(target["state"], 0) + 1
    ready = sum(1 for target in targets if target["state"] == "ready")
    return {
        "selection_id": CHECK,
        "scan_id": SCAN,
        "source": SOURCE,
        "provider_checked": True,
        "destination": "/tmp/streamrip-downloads",
        "quality": {"qobuz": 27, "label": None},
        "inventory": {
            "releases": 500,
            "tracks": 1000,
            "coverage": "complete",
            "library_coverage": "verified",
            "verified": True,
        },
        "totals": {
            "targets": len(targets),
            "executable": ready,
            "refused": len(targets) - ready,
            "skipped": 0,
            "run": ready,
            "deferred": deferred,
        },
        "counts": counts,
        "targets": targets,
        "notes": [],
    }


async def mock_check(page, view: dict) -> None:
    """Answer the selection, the preview job and the job poll with `view`."""

    async def answer(route, body: dict) -> None:
        await route.fulfill(
            status=200, content_type="application/json", body=json.dumps(body)
        )

    await page.route(
        "**/navidrome/api/select", lambda route, request: answer(route, a_selection())
    )
    await page.route(
        "**/navidrome/api/preview",
        lambda route, request: answer(route, {"id": "job-1"}),
    )
    job = {
        "kind": "navidrome-preview",
        "title": f"Checking selection {CHECK}",
        "status": "done",
        "phases": [],
        "phase": "",
        "text": "",
        "done": 1,
        "total": 1,
        "current": "",
        "found": 0,
        "not_found": 0,
        "elapsed": 0.1,
        "eta": None,
        "message": f"checked selection {CHECK}",
        "unmatched": [],
        "download": False,
        "report": False,
        "rows": [],
        "log": [],
        "link": "",
        "script": "",
        "pasteable": False,
        "extra": {"preview_view": view, "token": "test-token"},
    }
    await page.route("**/jobs/job-1", lambda route, request: answer(route, job))


async def confirm_with(page, album_id: str, view: dict) -> None:
    """Ask for one card's missing recordings and wait for its dialog."""
    await mock_check(page, view)
    card = card_of(page, album_id)
    await card.get_by_role("button", name="Tracks", exact=True).first.click()
    await card.get_by_role("button", name="Download", exact=True).first.click()
    await page.get_by_role("dialog").wait_for(state="visible", timeout=15_000)


async def test_the_confirmation_names_each_recording_and_its_release(url):
    """Two recordings of one release: two names, one release beside them."""
    async with opened(url) as (page, errors):
        await confirm_with(
            page,
            "al-shorter",
            a_preview(
                [
                    a_target("s-4", "Absent Four", state="ready"),
                    a_target("s-5", "Absent Five", state="ready"),
                ]
            ),
        )

        dialog = page.get_by_role("dialog")
        assert "Download 2 tracks" in await dialog.inner_text()
        rows = dialog.locator("[data-confirm-ready] li")
        assert await rows.count() == 2
        first = [part.strip() for part in (await rows.nth(0).inner_text()).splitlines()]
        second = [
            part.strip() for part in (await rows.nth(1).inner_text()).splitlines()
        ]
        # The recording first, its release second, then what the target is.
        assert first == ["Absent Four", "Shorter Release", "recording"]
        assert second == ["Absent Five", "Shorter Release", "recording"]
        assert not errors


async def test_the_confirmation_distinguishes_ready_from_refused(url):
    async with opened(url) as (page, errors):
        await confirm_with(
            page,
            "al-shorter",
            a_preview(
                [
                    a_target("s-4", "Absent Four", state="ready"),
                    a_target(
                        "s-5",
                        "Absent Five",
                        state="uncertain",
                        detail="a same-titled recording is in the library under a "
                        "different code",
                        cause="isrc_conflict",
                    ),
                ]
            ),
        )

        dialog = page.get_by_role("dialog")
        assert "Download 1 track" in await dialog.inner_text()
        assert "1 ready" in await dialog.inner_text()
        assert "1 refused" in await dialog.inner_text()
        # The one that will be fetched is named by its own title.
        ready = dialog.locator("[data-confirm-ready] li")
        assert (await ready.first.inner_text()).splitlines()[0].strip() == "Absent Four"
        # And the refusal names its own recording too, with the reason.
        await dialog.get_by_text("will not be downloaded", exact=False).click()
        refused = dialog.locator("[data-confirm-refused] li").first
        text = await refused.inner_text()
        assert "Absent Five" in text
        assert "Shorter Release" in text
        assert "the codes disagree" in text
        assert not errors


async def test_a_confirmation_with_nothing_eligible_offers_no_download(url):
    """Zero ready: the refusals are the answer, and closing is all that is left."""
    async with opened(url) as (page, errors):
        await confirm_with(
            page,
            "al-shorter",
            a_preview(
                [
                    a_target(
                        "s-4",
                        "Absent Four",
                        state="uncertain",
                        detail="a same-titled recording is in the library under a "
                        "different code",
                        cause="isrc_conflict",
                    ),
                    a_target(
                        "s-5",
                        "Absent Five",
                        state="uncertain",
                        detail="the service could not supply it",
                        cause="provider_failed",
                    ),
                ]
            ),
        )

        dialog = page.get_by_role("dialog")
        text = await dialog.inner_text()
        assert "No tracks eligible for download" in text
        assert "0 ready" in text
        assert "2 refused" in text
        buttons = await dialog.get_by_role("button").all_inner_texts()
        assert buttons == ["Close"]
        # Every refusal is kept, each under its own recording.
        await dialog.get_by_text("will not be downloaded", exact=False).click()
        names = [
            (await dialog.locator("[data-confirm-refused] li").nth(index).inner_text())
            for index in range(
                await dialog.locator("[data-confirm-refused] li").count()
            )
        ]
        assert names[0].startswith("Absent Four · Shorter Release")
        assert names[1].startswith("Absent Five · Shorter Release")
        await dialog.get_by_role("button", name="Close", exact=True).click()
        assert await page.get_by_role("dialog").count() == 0
        assert not errors


# -- a newer check, and the list that must go on working -------------------


def a_later_check(state: str = "ready") -> dict:
    """The same selection, checked again after the library settled it."""
    document = a_check()
    document["checked_at"] = "2026-03-01T00:00:00Z"
    document["totals"] = {
        "targets": 3,
        "executable": 3,
        "refused": 0,
        "skipped": 0,
        "run": 3,
        "deferred": 0,
    }
    document["counts"] = {state: 3}
    for target in document["targets"]:
        target["state"] = state
        target["detail"] = ""
        target["cause"] = ""
        target["conflicts"] = []
    return document


async def test_a_newer_check_supersedes_a_stored_refusal(url, config):
    """A refusal is an observation, and the newer observation is the one shown.

    The stored report is history: a check that settles what it refused must not
    rewrite it, and the card must stop showing a refusal nothing still supports.
    """
    folder = config.path.parent / "navidrome"
    report_path = folder / "reports" / f"{SCAN}.json"
    before = report_path.read_bytes()

    async with opened(url) as (page, errors):
        await expand(page, "al-shorter")
        card = card_of(page, "al-shorter")
        refused = card.locator('[data-recordings] li:has-text("Absent Four")')
        assert "Needs review" in await refused.inner_text()
        assert (
            "Download 1 missing track"
            in await card.get_by_role("button").all_inner_texts()
        )

        # The check runs again and settles it: a new observation, newer than the
        # report, written where checks are written.
        (folder / "checks" / f"{CHECK}.json").write_text(
            json.dumps(a_later_check()), encoding="utf-8"
        )
        await page.reload(wait_until="networkidle")
        await page.wait_for_selector("li.card")
        await expand(page, "al-shorter")

        card = card_of(page, "al-shorter")
        settled = card.locator('[data-recordings] li:has-text("Absent Four")')
        text = await settled.inner_text()
        assert "Needs review" not in text
        assert "missing" in text
        assert (
            await settled.get_by_role("button", name="Download", exact=True).count()
            == 1
        )
        assert (
            "Download 2 missing tracks"
            in await card.get_by_role("button").all_inner_texts()
        )
        assert not errors

    assert report_path.read_bytes() == before


async def test_the_list_still_expands_after_a_refusal_and_a_dialog(url):
    """The refusal is shown, the dialog is closed, and the card still opens."""
    async with opened(url) as (page, errors):
        await confirm_with(
            page,
            "al-shorter",
            a_preview(
                [
                    a_target(
                        "s-4",
                        "Absent Four",
                        state="uncertain",
                        detail="a same-titled recording is in the library under a "
                        "different code",
                        cause="isrc_conflict",
                    )
                ]
            ),
        )
        await (
            page.get_by_role("dialog")
            .get_by_role("button", name="Close", exact=True)
            .click()
        )
        assert await page.get_by_role("dialog").count() == 0

        card = card_of(page, "al-shorter")
        await card.get_by_role("button", name="Hide", exact=True).first.click()
        await card.locator("[data-recordings]").wait_for(
            state="detached", timeout=10_000
        )
        names = await expand(page, "al-shorter")

        assert names == [
            "Local One",
            "Local Two",
            "Local Three",
            "Absent Four",
            "Absent Five",
        ]
        refused = card.locator('[data-recordings] li:has-text("Absent Four")')
        assert "Needs review" in await refused.inner_text()
        assert not errors
