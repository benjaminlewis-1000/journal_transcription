"""Saving a file that other processes read or save too.

- `write_atomically`: anyone reading the file sees the old contents or the
  new, never part of either. The new contents go to a temporary file beside
  it, which `os.replace` then swaps in (one step, on one filesystem).
  Writing in place empties the file first, and a reader in between gets
  nothing (audit #31: 2% of reads in a stress test).
- `locked`: one read-change-write at a time, across processes. The api's
  workers and the worker each have their own memory, so a lock in memory
  can't keep them apart; a lock on a file can.
"""
from __future__ import annotations

import contextlib
import fcntl
import os
import tempfile
from collections.abc import Iterator
from pathlib import Path

# What Path.write_text gives a new file under the usual umask, so a file
# saved this way for the first time reads the same as it always did.
DEFAULT_MODE = 0o644


def write_atomically(path: Path | str, data: str | bytes, mode: int | None = None) -> None:
    """Replaces `path` with `data` in one step. An existing file keeps its
    permissions unless `mode` is given."""
    path = Path(path)
    payload = data.encode("utf-8") if isinstance(data, str) else data
    if mode is None:
        try:
            mode = path.stat().st_mode & 0o777
        except FileNotFoundError:
            mode = DEFAULT_MODE
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(tmp)
        raise


@contextlib.contextmanager
def locked(path: Path | str) -> Iterator[None]:
    """Holds an exclusive lock for `path` until the block ends; anyone else
    asking for it, in this process or another, waits. The lock is on a
    hidden `.<name>.lock` beside the file, since `write_atomically` swaps
    the file itself out."""
    path = Path(path)
    with open(path.with_name(f".{path.name}.lock"), "a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)
