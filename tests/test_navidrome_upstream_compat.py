"""What the 2.8.6 synchronization had to settle, held down as tests.

Also the four defects the pre-release review of this build found and fixed: a
clean stop now gives a job the moment it needs to write its execution record,
the direct backend's tool is kept per release, the About page is fork-aware and
obeys the update-check switch, and two writers of one document no longer share a
temporary file.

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
import concurrent.futures
import contextlib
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


def test_a_job_waiting_for_the_turn_does_not_outlive_the_stop(config):
    """A second scan queued behind a running one is let go, not left waiting."""
    runner = Runner(config)
    holding = threading.Event()
    unwound = []

    async def work():
        holding.set()
        try:
            await asyncio.sleep(3600)
        finally:
            unwound.append(True)

    def job():
        stopped = (asyncio.CancelledError, concurrent.futures.CancelledError)
        with contextlib.suppress(*stopped):  # what `stop` gives it, either side
            runner.exclusive(Quiet(), lambda: runner.call(work()))

    first = threading.Thread(target=job)
    first.start()
    assert holding.wait(5)
    second = threading.Thread(target=job)  # blocks on the turn
    second.start()
    time.sleep(0.05)

    assert runner.stop() is True
    first.join(5)
    second.join(5)

    assert not first.is_alive()
    assert not second.is_alive()
    assert unwound == [True]  # the running one was cancelled, not abandoned
    assert runner._turn.acquire(blocking=False) is True
    runner._turn.release()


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


# -- the review of 2.8.6+navidrome.1 ----------------------------------------


def test_two_writers_of_one_document_never_share_a_temporary(tmp_path):
    """A CLI and a browser rechecking one selection write the same document.

    With one fixed temporary name the second opens and truncates the first's:
    one of them lands the other's half-written file, and a reader can see a
    document that is not either of them.
    """
    import pathlib

    from streamrip.navidrome import report as reports_module

    seen = []
    original = pathlib.Path.replace

    def spy(self, target):
        seen.append(self.name)
        return original(self, target)

    pathlib.Path.replace = spy
    try:
        document = {"scan_id": "20260101T000000Z-abcdef", "schema_version": 2}
        first = reports_module.write(tmp_path, document)
        reports_module.write(tmp_path, document)
    finally:
        pathlib.Path.replace = original

    assert len(seen) == 2
    assert seen[0] != seen[1]  # each writer had a temporary of its own
    assert list(first.parent.glob(".*.tmp")) == []  # and cleaned up after itself


def test_concurrent_writes_of_one_document_leave_valid_json(tmp_path):
    """Two writers, many rounds: the file is always one whole document."""
    import json
    import threading

    from streamrip.navidrome import selection as selection_module

    plan = {
        "schema_version": 1,
        "selection_id": "20260101T000000Z-abcdef",
        "scan_id": "20260101T000000Z-abcdef",
        "padding": "x" * 4000,
    }
    stop = threading.Event()
    failures = []

    def writer():
        while not stop.is_set():
            try:
                selection_module.write(tmp_path, plan)
            except selection_module.SelectionError as e:  # what a reader would see
                failures.append(str(e))

    threads = [threading.Thread(target=writer) for _ in range(4)]
    for thread in threads:
        thread.start()
    try:
        deadline = time.monotonic() + 0.4
        while time.monotonic() < deadline:
            path = selection_module.selections_dir(tmp_path) / (
                plan["selection_id"] + ".json"
            )
            if path.exists():
                json.loads(path.read_text(encoding="utf-8"))  # a whole document
    finally:
        stop.set()
        for thread in threads:
            thread.join(5)
    assert failures == []


def test_jobs_wait_gives_a_finishing_job_time_to_write(tmp_path):
    """The record of a cancelled run is written after its work returns."""
    jobs = JobManager(EXPLAINED)
    written = tmp_path / "record.json"

    def work(_job):
        time.sleep(0.2)  # the cancellation, then the record it worked out
        written.write_text("{}", encoding="utf-8")
        return "Stopped: streamrip web is closing."

    jobs.start("download", "Downloading", work)

    assert jobs.wait(5) is True
    assert written.exists()  # `wait` returned only once it had been written


def test_jobs_wait_is_bounded(tmp_path):
    """A job that will not end does not hold up the exit."""
    jobs = JobManager(EXPLAINED)
    release = threading.Event()

    def work(_job):
        release.wait(10)
        return "late"

    jobs.start("download", "Downloading", work)
    began = time.monotonic()
    try:
        assert jobs.wait(0.1) is False
        assert time.monotonic() - began < 2
    finally:
        release.set()


def test_the_server_waits_for_its_jobs_before_it_returns(tmp_path, monkeypatch):
    from flask import Flask

    from streamrip.web import serve as serve_module

    monkeypatch.setattr(serve_module, "STATE", tmp_path / "web.json")
    monkeypatch.setattr(serve_module, "LOG", tmp_path / "web.log")

    class Once:
        server_port = 1

        def serve_forever(self):
            raise KeyboardInterrupt  # Ctrl+C

        def shutdown(self):
            pass

        def server_close(self):
            pass

    monkeypatch.setattr(serve_module, "make_server", lambda *a, **k: Once())

    jobs = JobManager(EXPLAINED)
    written = tmp_path / "record.json"

    def work(_job):
        time.sleep(0.2)
        written.write_text("{}", encoding="utf-8")
        return "Stopped: streamrip web is closing."

    app = Flask(__name__)
    app.extensions["jobs"] = jobs
    jobs.start("download", "Downloading", work)

    serve_module.serve(app, "127.0.0.1", 0)

    assert written.exists()


def test_a_tool_fetched_by_another_version_is_not_reused(tmp_path, monkeypatch):
    """The tool speaks one release's protocol: it is kept per release."""
    for name in (riptool.OVERRIDE, *riptool.ALSO_READ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(riptool, "_home", lambda: tmp_path)
    monkeypatch.setattr(riptool, "SYSTEM", tmp_path / "system" / "streamrip")
    monkeypatch.setattr(riptool, "UPSTREAM_VERSION", "2.8.6")

    # One an older release fetched, and one an upstream build put in the flat
    # place both versions used to share.
    older = tmp_path / "streamrip-2.8.5" / "streamrip"
    older.parent.mkdir()
    older.write_text("")
    flat = tmp_path / "streamrip"
    flat.write_text("")

    assert riptool.path() is None  # neither is this release's tool


def test_the_tool_is_fetched_into_this_releases_own_directory(tmp_path, monkeypatch):
    """The same machine, two versions: two directories, no clobbering."""
    first = tmp_path / "streamrip-2.8.6" / "streamrip"
    second = tmp_path / "streamrip-2.8.7" / "streamrip"
    assert first != second
    assert riptool._tool_dir().name == f"streamrip-{riptool.UPSTREAM_VERSION}"


def test_the_about_page_names_the_fork_and_offers_no_upstream_wheel(monkeypatch):
    from streamrip.web import about as about_module

    monkeypatch.delenv("STREAMRIP_NO_UPDATE_CHECK", raising=False)

    class Cache:
        def read(self, *, fresh=False):
            return (
                "2.8.7",
                None,
                True,
                "github.com",
                "https://example.invalid/w.whl",
            ), ""

    monkeypatch.setattr(about_module, "_cache", Cache())

    payload = about_module.about()

    assert payload["is_fork"] is True
    assert payload["fork"] == "navidrome"
    assert payload["upstream_base"] == UPSTREAM_VERSION
    assert payload["version"] == __version__
    assert payload["status"] == "behind"  # upstream is, this build is not
    assert payload["wheel"] == ""  # never a link to upstream's wheel


def test_the_about_page_obeys_the_update_check_switch(monkeypatch):
    from streamrip.web import about as about_module

    class NeverAsked:
        def read(self, *, fresh=False):  # pragma: no cover - must not happen
            raise AssertionError("the update check asked while it was switched off")

    monkeypatch.setattr(about_module, "_cache", NeverAsked())
    monkeypatch.setenv("STREAMRIP_NO_UPDATE_CHECK", "1")

    payload = about_module.about()

    assert payload["status"] == "off"
    assert payload["wheel"] == ""
    assert payload["latest"] == ""
