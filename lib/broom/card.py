"""The limits card: the bar broom holds code to in a repo, told once per session or subagent on its first code edit.
The numbers are the repo's own (`.broom.json` moves them) and smells the repo turned off are left out. Built from
config alone: no tool or git subprocess runs for it."""

from __future__ import annotations

from pathlib import Path
from typing import List, Optional

from .config import TESTS_NOT_RUN, LimitMap, repo_config, repo_limits, setting

# The sized smells the card names: the smell, what it limits, and the unit when it isn't obvious.
SIZED = (("function_lines", "functions", " lines"), ("file_lines", "files", ""), ("params", "parameters", ""),
         ("nesting", "nesting", ""), ("complexity", "complexity", ""))
# The smells that block a change for being added, whatever the size, as the card says them.
ADDED = (("suppression", "a lint suppression without a reason"), ("swallowed_error", "a swallowed error"),
         ("commented_code", "commented-out code"))
LEAD = "broom's bar in this repo: {}."
# What a length counts (decision 039), said where a length is named, so nobody saves lines by leaving comments out.
LENGTHS = ("function_lines", "file_lines")
CODE_LINES = "Lengths count code lines (comments and blanks are free)."
# Decision 051: a test file's shape stops nothing.
IN_TESTS = ("In tests, only a skipped test, a broad or missing assertion, a swallowed error and a suppression stop "
            "a change.")
TESTS = "Run the project's tests after your last code change, in the foreground and unpiped or after `set -o pipefail`."


def smells_off(repo: Path) -> List[str]:
    """The smells the repo's .broom.json turns off."""
    off = repo_config(repo).get("smells_off")
    return [str(x) for x in off] if isinstance(off, list) else []


def size_clauses(code: LimitMap, test: LimitMap, off: List[str]) -> List[str]:
    """`functions up to 50 lines (hard limit 100)`, `files up to 400 (1000)` and so on for the sized smells not turned
    off: the first says what the number in brackets is. A limit that differs for test files follows the code's, as
    `test files up to 800 (2000)`."""
    out: List[str] = []
    for name, noun, unit in SIZED:
        for kind, pair in (("", code[name]), ("test ", test[name])):
            if name not in off and (not kind or pair != code[name]):
                out.append(f"{kind}{noun} up to {pair[0]}{unit} ({'' if out else 'hard limit '}{pair[1]})")
    return out


def listed(items: List[str]) -> str:
    """`a`, `a or b`, `a, b or c`."""
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " or " + items[-1]


def limits_card(repo: Path) -> Optional[str]:
    """The slimmed card for `repo`, or None when `smells` is off."""
    if setting("smells", repo) == "off":
        return None
    off = smells_off(repo)
    code, test = repo_limits(repo)
    sizes = size_clauses(code, test, off)
    added = [what for name, what in ADDED if name not in off]
    blocked = f"{'Also b' if sizes else 'B'}locked if added: {listed(added)}." if added else ""
    free = "" if set(LENGTHS) <= set(off) else CODE_LINES
    lead = LEAD.format(", ".join(sizes)) if sizes else ""
    tests = TESTS if setting("check_on", repo) == "stop" and TESTS_NOT_RUN not in off else ""
    return " ".join(x for x in (lead, free, blocked, IN_TESTS, tests) if x)
