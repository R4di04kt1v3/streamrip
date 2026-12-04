"""One execution at a time, across processes and across interfaces.

A selection can be executed from the terminal while the browser is executing
one, or by two shells at once. Both would fetch the same recordings, write into
the same folders and race on streamrip's own download databases.

The lock is an `flock` on a file inside the configuration directory:

* **Advisory and cheap.** Nothing else on the machine has to cooperate, and the
  kernel decides.
* **Released by the kernel, not by us.** The descriptor closes when the process
  exits — normally, on an exception, on a cancellation or on `kill -9` — so a
  crashed run cannot leave the next one locked out.
* **One per configuration directory**, because two configurations with separate
  download folders and databases share nothing worth protecting.

It is deliberately not a queue: a second run is refused, naming the holder,
rather than waiting. An execution is long, and a silent wait behind one is worse
than a plain refusal that says so.
"""

import contextlib
import errno
import os
from pathlib import Path
from typing import IO

try:  # pragma: no cover - Windows has no flock
    import fcntl
except ImportError:  # pragma: no cover
    fcntl = None  # type: ignore[assignment]

#: The file an execution holds, under `navidrome/executions/`.
LOCK_NAME = "execution.lock"


class LockError(Exception):
    """Another execution holds the lock: this one must not start."""


class ExecutionLock:
    """One lock file, held for as long as the block runs."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self._handle: IO[str] | None = None

    def __enter__(self) -> ExecutionLock:
        if fcntl is None:  # pragma: no cover - Windows
            return self
        self.path.parent.mkdir(parents=True, exist_ok=True)
        handle = self.path.open("a+", encoding="utf-8")
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as e:
            handle.seek(0)
            holder = handle.read().strip()
            handle.close()
            if e.errno in {errno.EACCES, errno.EAGAIN, errno.EWOULDBLOCK}:
                raise LockError(
                    "another streamrip is executing a selection"
                    + (f" ({holder})" if holder else "")
                    + f": {self.path}"
                ) from e
            raise
        # The holder, for whoever is refused; truncated, because this file is a
        # lock with a note, not a record.
        handle.seek(0)
        handle.truncate()
        handle.write(f"pid {os.getpid()}\n")
        handle.flush()
        self._handle = handle
        return self

    def __exit__(self, *_exc) -> None:
        """Let go, whatever happened inside the block."""
        if self._handle is None:
            return
        handle, self._handle = self._handle, None
        with contextlib.suppress(OSError):
            if fcntl is not None:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        handle.close()

    def __bool__(self) -> bool:
        return self._handle is not None
