"""A temporary folder for one run of a tool that puts something big there and deletes it only when it ends by itself:
jscpd its checkout of the base, go and golangci-lint their build folder. None of them acts on a SIGTERM, so when broom
cuts one off, what it left goes with the folder.

A broom that is killed itself deletes nothing. Its process ID is in the folder's name, so the next broom that needs a
folder removes those whose process is gone. A tool that outlived its broom may still write there: nobody reads what
it finds."""

from __future__ import annotations

import os
import shutil
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Dict, Iterator, List, Optional, Set, Tuple

from .gitutil import linked_git_dir, run

PREFIX = "broom-run-"  # then the process ID, a dash and what mkdtemp adds
REMOVE_TRIES = 10  # at a folder a process that was just killed may still write a last file into

_looked_in: Set[str] = set()  # the temporary folders this process has cleared of what a killed broom left


@contextmanager
def scratch() -> Iterator[Path]:
    """A folder of this run's own in the system's temporary folder, deleted when the block ends, however it ends."""
    temp = tempfile.gettempdir()
    if temp not in _looked_in:
        _looked_in.add(temp)
        for folder in abandoned(temp):
            remove(folder)
    out = Path(tempfile.mkdtemp(prefix=f"{PREFIX}{os.getpid()}-", dir=temp))
    try:
        yield out
    finally:
        remove(out)


def temp_env(folder: Path) -> Dict[str, str]:
    """What makes a tool put its temporary files in `folder`. go reads its own variable before the common one."""
    return {"TMPDIR": str(folder), "GOTMPDIR": str(folder)}


def run_apart(cmd: List[str], cwd: Path, timeout: float,
              env: Optional[Dict[str, str]] = None) -> Tuple[Optional[int], str, str]:
    """`gitutil.run` with a temporary folder of the command's own, which is gone when it returns."""
    with scratch() as out:
        return run(cmd, cwd, timeout=timeout, env={**temp_env(out), **(env or {})})


def abandoned(temp: str) -> List[Path]:
    """The folders in `temp` of a broom that is gone. Only the user's own count: in a /tmp that users share, another
    one's could name an entry of this user's repo as its checkout's."""
    try:
        with os.scandir(temp) as entries:
            return [Path(e.path) for e in entries if e.name.startswith(PREFIX) and e.is_dir(follow_symlinks=False)
                    and e.stat(follow_symlinks=False).st_uid == os.getuid() and is_gone(owner(e.name))]
    except OSError:
        return []


def owner(name: str) -> Optional[int]:
    """The process ID in the name of a run's folder, or None when it holds none."""
    pid = name[len(PREFIX):].split("-", 1)[0]
    return int(pid) if pid.isdecimal() else None


def is_gone(pid: Optional[int]) -> bool:
    """Whether no process has the ID `pid`; False when that can't be told."""
    if pid is None:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    except (OSError, OverflowError):
        return False  # another user's process, or no ID at all
    return False


def remove(folder: Path) -> None:
    """Delete a run's folder with all it holds, and the entry in git of a worktree checked out in it.

    The entry is removed by hand, as jscpd does it. git refuses a worktree whose checkout was cut off, which is still
    locked, `git worktree prune` would drop the person's own worktrees whose folder is away, and a hook that ran out
    of time starts no command."""
    try:
        entries = [own for own in map(linked_git_dir, folder.iterdir()) if own and own.parent.name == "worktrees"]
    except OSError:  # another broom removed it first
        entries = []
    for d in (*entries, folder):
        delete(d)


def delete(folder: Path) -> None:
    """Delete `folder` with all it holds, and leave without an error what can't be deleted."""
    for _ in range(REMOVE_TRIES):
        shutil.rmtree(folder, ignore_errors=True)
        if not folder.exists():
            return
        time.sleep(0.05)
