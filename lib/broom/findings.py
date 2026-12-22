"""What a linter or a type check reports, and what the parsers of their output share."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional, Tuple


@dataclass
class Issue:
    """One finding from a check: its tool, where it ran, the file, line, column, rule and message, and how it blocks."""
    tool: str
    root: Path  # where the check ran, for grouping the report
    file: Path
    line: int
    col: int
    rule: str
    msg: str
    hard: bool = False  # compile/type error: counts outside the changed lines and files
    severe: bool = False  # a code smell past its hard limit: it blocks like a type error
    grown_from: Optional[int] = None  # a severe smell that was past the hard limit and grew: its old size; no accepting
    by: str = ""  # a smell's: the tool that read it, as its notes name it


Findings = Tuple[List[Issue], List[str]]


def resolve_in(root: Path, name: str, *fallbacks: Optional[Path]) -> Path:
    """`name` as an absolute path, or the first of `root` and the fallbacks it is found under; else under `root`."""
    p = Path(name)
    if p.is_absolute():
        return p.resolve()
    for base in (root, *fallbacks):
        if base and (base / p).exists():
            return (base / p).resolve()
    return (root / p).resolve()


def targets(files: List[Path], *, whole: bool) -> List[str]:
    """What to hand a linter: the files, or its whole project (it runs from the project directory)."""
    return ["."] if whole else [str(f) for f in files]


def failure(out: str, err: str) -> str:
    """The first lines explaining why a tool failed; some tools print config errors on stdout."""
    rows = [r.strip(" |x\t") for r in (err.strip() or out.strip()).splitlines()]
    return " / ".join(r for r in rows if r)[:200] or "no output"


FINISHED = (0, 1)  # ruff's, golangci-lint's and oxlint's exits for a run that finished: none found, some found


def failed_run(rc: int, out: str, err: str, ok: Optional[Tuple[int, ...]] = None) -> Optional[str]:
    """Why a tool's run that ended (`rc`, not a timeout) failed, or None when it ran: an exit outside `ok`, the exits
    the tool documents for a finished run, or any exit but 0 with nothing on stdout, where a finished run prints its
    report, an empty one included. Read as no findings, such a run would make its smells look gone."""
    if (ok is not None and rc not in ok) or (rc != 0 and not out.strip()):
        return f"exit {rc}: {failure('', err) if err.strip() else failure(out, err)}"
    return None
