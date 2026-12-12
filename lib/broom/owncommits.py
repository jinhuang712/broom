"""Which session made a commit, so a turn's end leaves out the commits another session made in the same checkout.

The turn's end counts the commits made since its prompt, and two sessions can work in one checkout: a commit the
other one made in that time is none of the turn's. Each session notes HEAD before a Bash command of its own that
runs `git commit`, and after it the commits that came on top of that HEAD. The turn's end leaves out the commits
another session noted. A commit no session noted, made by a script that commits or by a person, still counts, so
nothing the turn may have written goes unchecked.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import List, Set

from .gitcmd import parse
from .gitutil import git, git_root
from .state import DATA_ROOT, load_json, read_lines, session_dir, update_json

BEFORE = "commit-heads.json"  # in a session's directory: {tool_use_id: {repo: HEAD before the command}}
MADE = "commits-made.txt"  # in a session's directory: the commits its commands made, one per line, the newest last
MAX_MADE = 500  # the commits a session keeps noted
MAX_PENDING = 50  # commands noted before that have not ended yet: one that never ends is dropped


def head(root: Path) -> str:
    """The commit HEAD names in the repo at `root`, or "" before its first commit."""
    return (git(["rev-parse", "--verify", "-q", "HEAD"], root) or "").strip()


def note_before(data: dict) -> None:
    """PreToolUse on a Bash command that the commit check let run: note HEAD in each repo it commits in."""
    call = data.get("tool_use_id")
    cwd = Path(data.get("cwd") or os.getcwd()).resolve()
    repos = {git_root(op.cwd) for op in parse((data.get("tool_input") or {}).get("command") or "", cwd)
             if op.kind == "commit"}
    heads = {str(root): head(root) for root in repos if root}
    if call and heads:
        update_json(session_dir(data.get("session_id") or "cli") / BEFORE, {},
                    lambda pending: dict(list({**pending, str(call): heads}.items())[-MAX_PENDING:]))


def note_made(data: dict) -> None:
    """PostToolUse, or PostToolUseFailure, on a Bash command noted before it ran: note the commits it made, those on
    top of the HEAD it started from."""
    call, sd = str(data.get("tool_use_id") or ""), session_dir(data.get("session_id") or "cli")
    if not call or call not in load_json(sd / BEFORE, {}):
        return
    heads: dict = {}
    update_json(sd / BEFORE, {}, lambda pending: heads.update(pending.pop(call, {})))
    made = [sha for root, before in heads.items() for sha in made_on(Path(root), before)]
    if made:
        (sd / MADE).write_text("".join(f"{sha}\n" for sha in (read_lines(sd / MADE) + made)[-MAX_MADE:]))


def made_on(root: Path, before: str) -> List[str]:
    """The commits now on HEAD in the repo at `root` that descend from `before` (every one when `before` is "", the
    repo's first commit). A command that left HEAD on another line of history made none that can be told."""
    out = git(["rev-list", "--ancestry-path", f"{before}..HEAD"] if before else ["rev-list", "HEAD"], root)
    return [sha for sha in (out or "").split() if sha]


def made_by_others(own: Path) -> Set[str]:
    """The commits that sessions other than the one whose directory is `own` noted making."""
    sessions = DATA_ROOT / "sessions"
    others = [d for d in sessions.iterdir() if d.is_dir() and d != own] if sessions.is_dir() else []
    return {sha for d in others for sha in read_lines(d / MADE)}


def session_of(d: Path) -> Path:
    """The session directory a turn's directory `d` belongs to: `d`, or for a subagent's turn, its session's."""
    return d.parents[1] if d.parent.name == "agents" else d
