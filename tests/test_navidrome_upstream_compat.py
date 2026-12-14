"""What the 2.8.6 synchronization had to settle, held down as tests.

Two things this fork depends on changed shape upstream in 2.8.6:

* `Runner` grew `stop()` (a clean Ctrl+C), and this fork's Navidrome scans and
  downloads run through `Runner.exclusive`, which holds the downloads' turn. The
  two have to meet without a deadlock and without leaving the turn taken.
* `client.riptool` fetches the direct Spotify backend's Go program from *this
  project's* release, and built that URL from `__version__`. This fork's version
  is a PEP 440 local version (`2.8.6+navidrome.1`), which names no tag on either
  host, so the fetch would 404 and the backend would silently have no tool.

The rest of the fork's coverage (scanning, comparison, download, locking) lives
in its own modules and is unchanged by the merge.
"""

import asyncio
import threading
import time

import pytest

from streamrip import UPSTREAM_VERSION, __version__
from streamrip.client import riptool
from streamrip.config import Config, set_user_defaults
from streamrip.web import EXPLAINED, Runner
from streamrip.web.jobs import JobManager


class Quiet:
    """A job stand-in: the turn, the text and the log are all it is asked for."""

    extra: dict = {}
    text = ""
    message = ""

    def say(self, *_a, **_k):
        pass

    def enter(self, *_a, **_k):
        pass


@pytest.fixture
def config(tmp_path) -> Config:
    folder = tmp_path / "config"
    folder.mkdir()
    (tmp_path / "music").mkdir()
    path = folder / "config.toml"
    set_user_defaults(path)
    config = Config(path)
    config.session.downloads.folder = str(tmp_path / "music")
    config.save_file()
    return config


# -- the direct backend's tool, where it is fetched from ----------------------


def test_the_tool_is_fetched_from_the_upstream_release_not_the_fork_version():
    """`2.8.6+navidrome.1` names no tag: the tool is upstream's own artifact."""
    assert "+" in __version__  # this fork's local version, the reason for the test
    assert all(f"/v{UPSTREAM_VERSION}" in url for url in riptool.RELEASES)
    assert all("+navidrome" not in url for url in riptool.RELEASES)


def test_every_release_url_names_the_version_the_assets_are_built_for():
    """Both hosts are asked for the same tag, and it is the upstream one."""
    assert {url.rsplit("/v", 1)[1] for url in riptool.RELEASES} == {UPSTREAM_VERSION}


# -- stop() meeting exclusive ------------------------------------------------


def test_stop_cancels_an_exclusive_job_and_leaves_the_turn_free(config):
    """A Navidrome scan holds the downloads' turn; Ctrl+C must end it anyway.

    `Runner.stop` cancels what the loop runs; `exclusive` gives the turn back in
    its own `finally`. Neither waits on the other, so the turn comes back and
    the process can end.
    """
    runner = Runner(config)
    started = threading.Event()
    unwound = []

    async def scan():  # what a scan's `runner.call(...)` runs
        started.set()
        try:
            await asyncio.sleep(3600)
        finally:
            unwound.append("it unwound")

    crashes = []
    original, threading.excepthook = threading.excepthook, crashes.append
    try:
        job = JobManager(EXPLAINED).start(
            "navidrome-scan",
            "Scanning",
            lambda job: runner.exclusive(job, lambda: runner.call(scan())),
        )
        assert started.wait(5)
        assert runner.stop() is True
        deadline = time.monotonic() + 5
        while job.status == "running" and time.monotonic() < deadline:
            time.sleep(0.02)
        # The turn the cancelled job held is back: nothing is still inside it.
        assert runner._turn.acquire(blocking=False) is True
        runner._turn.release()
    finally:
        threading.excepthook = original

    assert unwound == ["it unwound"]  # cancelled, not abandoned
    assert job.message.startswith("Stopped")
    assert crashes == []


def test_an_exclusive_job_does_not_hang_after_stop(config):
    """`stop` is final: a job that follows comes back at once, not much later."""
    runner = Runner(config)
    runner.stop()

    def work():  # a job that would have downloaded
        return runner.call(asyncio.sleep(0, result="done"))

    began = time.monotonic()
    with pytest.raises(asyncio.CancelledError):
        runner.exclusive(Quiet(), work)
    assert time.monotonic() - began < 2  # no wait for a turn nobody holds
    assert runner._turn.acquire(blocking=False) is True
    runner._turn.release()


def test_stop_with_nothing_running_is_harmless(config):
    runner = Runner(config)
    assert runner.stop() is False
    assert runner.stop() is False


# -- the record a stopped download does not write ----------------------------


def test_a_cancelled_download_writes_no_execution_record(monkeypatch):
    """The record is written after `exclusive` returns, so a run `stop` cancels
    writes none: nothing claims an execution that never finished."""
    import secrets

    from streamrip.navidrome import download as download_module
    from streamrip.web import navidrome as navidrome_web

    written = []
    monkeypatch.setattr(
        download_module, "write", lambda *a, **k: written.append(a) or a[0]
    )
    token = secrets.token_urlsafe(18)
    selection_id = "20260101T000000Z-abcdef"
    monkeypatch.setattr(
        navidrome_web,
        "previews",
        lambda: {
            token: {
                "created": time.time(),
                "selection_id": selection_id,
                "limit": None,
                "fingerprint": "whatever-was-confirmed",
                "view": {},
            }
        },
    )

    class Stopping:
        def exclusive(self, _job, _work):
            raise asyncio.CancelledError  # what `stop` does to the download

    monkeypatch.setattr(navidrome_web, "get_runner", Stopping)

    work = navidrome_web.download_work(None, selection_id, token)
    with pytest.raises(asyncio.CancelledError):
        work(Quiet(), threading.Event())

    assert written == []  # no execution record for an execution that stopped
