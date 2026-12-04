"""The execution lock: one run at a time, and never one left behind.

The lock is the kernel's (`flock` on a file in the configuration directory), so
these tests check the three things that matter and nothing about how it is
spelled: two holders cannot both have it, it is given back when the block ends
however it ends, and a holder that is killed does not keep it.

Nothing here downloads, asks a provider or reaches a server.
"""

import asyncio
import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from streamrip.navidrome import lock as locks
from streamrip.navidrome.lock import ExecutionLock, LockError

LOCK = "navidrome/executions/execution.lock"


def a_lock(root: Path) -> ExecutionLock:
    return ExecutionLock(root / LOCK)


def test_one_holder_at_a_time(tmp_path):
    first = a_lock(tmp_path)
    with first:
        assert first
        with pytest.raises(LockError, match="another streamrip is executing"):
            a_lock(tmp_path).__enter__()


def test_the_refusal_names_the_holder(tmp_path):
    with a_lock(tmp_path), pytest.raises(LockError) as refused:
        a_lock(tmp_path).__enter__()

    assert f"pid {os.getpid()}" in str(refused.value)


def test_the_lock_is_given_back_when_the_block_ends(tmp_path):
    with a_lock(tmp_path):
        pass

    with a_lock(tmp_path):  # would wait forever, or raise, if it were still held
        pass


def test_the_lock_is_given_back_when_the_block_raises(tmp_path):
    with pytest.raises(RuntimeError, match="boom"), a_lock(tmp_path):
        raise RuntimeError("boom")

    with a_lock(tmp_path):
        assert True


def test_the_lock_is_given_back_after_a_cancellation(tmp_path):
    with pytest.raises(TimeoutError), a_lock(tmp_path):
        raise TimeoutError("cancelled")

    with a_lock(tmp_path):
        assert True


def test_a_killed_holder_does_not_keep_the_lock(tmp_path):
    """The kernel drops an `flock` with the process: no stale lock to clear."""
    script = textwrap.dedent(
        f"""
        import sys, time
        sys.path.insert(0, {str(Path(locks.__file__).parents[2])!r})
        from pathlib import Path
        from streamrip.navidrome.lock import ExecutionLock

        with ExecutionLock(Path({str(tmp_path / LOCK)!r})):
            print("locked", flush=True)
            time.sleep(60)
        """
    )
    child = subprocess.Popen(
        [sys.executable, "-c", script],
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        assert child.stdout is not None
        assert child.stdout.readline().strip() == "locked"
        with pytest.raises(LockError):
            a_lock(tmp_path).__enter__()
    finally:
        child.kill()
        child.wait(timeout=10)

    with a_lock(tmp_path):
        assert True


def test_each_configuration_directory_has_its_own_lock(tmp_path):
    one, two = tmp_path / "one", tmp_path / "two"
    with a_lock(one), a_lock(two):
        assert True


def test_the_lock_file_is_made_inside_the_configuration(tmp_path):
    with ExecutionLock(tmp_path / LOCK):
        pass

    assert (tmp_path / LOCK).is_file()
    assert (tmp_path / LOCK).read_text(encoding="utf-8").startswith("pid ")


def test_an_execute_with_a_directory_takes_the_lock(tmp_path):
    """`execute(..., directory=...)` is the lock the CLI and the browser take."""
    from streamrip.navidrome import download as dl

    with ExecutionLock(tmp_path / LOCK), pytest.raises(LockError):
        # No targets and no pipeline: it is still the lock that stops this,
        # before any download is considered at all.
        asyncio.run(
            dl.execute(
                dl.Prepared(validation=dl.Validation()),
                None,
                directory=tmp_path,
            )
        )
