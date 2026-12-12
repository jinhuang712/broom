"""Which session made a commit, so a turn's end leaves out the commits another session made in the same checkout.

The turn's end counts the commits made since its prompt, and two sessions can work in one checkout: a commit the
other one made in that time is none of the turn's. Each session notes where HEAD's reflog ends before a Bash command
of its own that runs `git commit`, and after it the commits that the reflog's new `commit` entries name. The turn's
end leaves out the commits another session noted. A commit no session noted, made by a script that commits or by a
person, still counts, so nothing the turn may have written goes unchecked. A commit another session makes in the
same checkout while the command runs is noted too: the reflog doesn't say who wrote an entry.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Dict, List, Set

from .gitcmd import parse
from .gitutil import git, git_root
from .state import DATA_ROOT, load_json, read_lines, session_dir, update_json

BEFORE = "commit-heads.json"  # in a session's directory: {tool_use_id: {HEAD's reflog: its size before the command}}
MADE = "commits-made.txt"  # in a session's directory: the commits its commands made, one per line, the newest last
MAX_MADE = 500  # the commits a session keeps noted
MAX_PENDING = 50  # commands noted before that have not ended yet: one that never ends is dropped


COMMITTED = "commit"  # how a reflog entry that `git commit` wrote starts: `commit:`, `commit (amend):` and the like


def reflog(root: Path) -> Path:
    """The file of HEAD's reflog in the work tree at `root`: a linked worktree has its own."""
    return root / (git(["rev-parse", "--git-path", "logs/HEAD"], root) or "").strip()


def size(path: Path) -> int:
    """The size of the file at `path`, 0 while it isn't there."""
    try:
        return path.stat().st_size
    except OSError:
        return 0


def note_before(data: dict) -> None:
    """PreToolUse on a Bash command that the commit check let run: note where HEAD's reflog ends in each repo it
    commits in."""
    call = data.get("tool_use_id")
    cwd = Path(data.get("cwd") or os.getcwd()).resolve()
    repos = {git_root(op.cwd) for op in parse((data.get("tool_input") or {}).get("command") or "", cwd)
             if op.kind == "commit"}
    heads = {str(path): size(path) for path in (reflog(root) for root in repos if root)}
    if call and heads:
        update_json(session_dir(data.get("session_id") or "cli") / BEFORE, {},
                    lambda pending: dict(list({**pending, str(call): heads}.items())[-MAX_PENDING:]))


def note_made(data: dict) -> None:
    """PostToolUse, or PostToolUseFailure, on a Bash command noted before it ran: note the commits it made, those the
    entries it added to HEAD's reflog name."""
    call, sd = str(data.get("tool_use_id") or ""), session_dir(data.get("session_id") or "cli")
    if not call or call not in load_json(sd / BEFORE, {}):
        return
    heads: Dict[str, int] = {}
    update_json(sd / BEFORE, {}, lambda pending: heads.update(pending.pop(call, {})))
    made = [sha for path, before in heads.items() for sha in committed_after(Path(path), before)]
    if made:
        (sd / MADE).write_text("".join(f"{sha}\n" for sha in (read_lines(sd / MADE) + made)[-MAX_MADE:]))


def committed_after(path: Path, before: int) -> List[str]:
    """The commits that the entries of the reflog at `path` past its first `before` bytes say `git commit` made. A
    reflog cut shorter meanwhile, by an expiry, tells none."""
    try:
        with open(path, "rb") as f:
            f.seek(before)
            added = f.read().decode("utf-8", "replace") if size(path) >= before else ""
    except OSError:
        return []
    out = []
    for entry in added.splitlines():
        moves, _, message = entry.partition("\t")
        shas = moves.split()
        if message.startswith(COMMITTED) and len(shas) > 1:
            out.append(shas[1])  # an entry is `<old> <new> <who> <when>\t<message>`
    return out


def made_by_others(own: Path) -> Set[str]:
    """The commits that sessions other than the one whose directory is `own` noted making."""
    sessions = DATA_ROOT / "sessions"
    others = [d for d in sessions.iterdir() if d.is_dir() and d != own] if sessions.is_dir() else []
    return {sha for d in others for sha in read_lines(d / MADE)}


def session_of(d: Path) -> Path:
    """The session directory a turn's directory `d` belongs to: `d`, or for a subagent's turn, its session's."""
    return d.parents[1] if d.parent.name == "agents" else d
