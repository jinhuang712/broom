"""Settings and the repo's .broom.json: what the user and the repo chose, the smell limits, and the globs that keep
paths out of everything or mark them as legacy."""

from __future__ import annotations

import fnmatch
import json
import os
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

from .gitutil import git_root, main_worktree
from .state import read_jsonc

SETTINGS = {
    "format_on": ("edit", ("commit", "edit", "off")),
    "check_on": ("stop", ("commit", "stop", "off")),
    "format_scope": ("changed", ("changed", "function", "file")),
    "smells": ("on", ("on", "off")),
}
# The levels of a finding: "block" and "hint" both stop a commit and a turn's end until the finding is fixed or
# accepted with a reason (a block is past a hard limit, and one that grew there can't be accepted); a NIT is told to
# Claude and never stops anything: a smell that is slight, or that its detector guesses. An old smell the change only
# touched and a test's shape keep their level and stop nothing either (Smell.stops).
NIT = "nit"
# Code smell limits, (soft, hard): past soft is a hint, past hard a block. SwiftLint's own warning and error
# defaults, except nesting; .broom.json `limits` moves them per repo.
LIMIT_PAIR = 2  # a limit in .broom.json is [soft, hard]
SMELL_LIMITS = {
    "function_lines": (50, 100),
    "file_lines": (400, 1000),
    "params": (5, 8),
    "nesting": (4, 6),
    "complexity": (10, 20),
    "nested_ternary": (0, 0),
    "type_lines": (250, 1_000_000),  # a hint only: whether to split a type is a design call
    "duplicate_lines": (10, 30),  # a block of code repeated elsewhere
}
# A test file may be this many times as long as a code file (decision 040): it lists the cases of the code it tests,
# and a code file within its limit has more cases than fit in the same length. `test_limits` moves it per repo.
TEST_FILE_FACTOR = 2
# Code nothing uses, found across the repo (JS/TS/Python): a note only, as dynamic loading looks unused too.
DEAD_CODE = "dead_code"
# The check-up (see checkup) is no smell, but `smells_off` turns it off by this name.
CHECKUP = "checkup"
# The turn's end finds when a turn changed code and no test ran after it (see testrun). It is no smell either:
# `smells_off` holding TESTS_NOT_RUN turns both findings off, and an accept of either holds for its turn only.
TESTS_TOOL = "tests"
TESTS_NOT_RUN = "tests_not_run"
TESTS_FAILED = "tests_failed"
# Smells that count by occurrence, not by size: a change that adds one gets this level. A smell is a nit where it
# is slight or its detector guesses.
SMELL_PRESENCE = {
    "suppression": "block",  # a lint suppression without a reason or a rule
    "swallowed_error": "block",  # an empty block or catch, or a catch that only rethrows
    "commented_code": "block",
    "unused_params": "hint",
    "magic_numbers": NIT,
    "debug_output": "hint",
    "todo": NIT,
    "type_escape": "hint",  # any, force casts and unwraps, non-null assertions
    "globals": "hint",
    "bool_params": "hint",
    "broad_test_asserts": "hint",
    "broad_catch": "hint",  # an error handler that catches every error
    "missing_docs": "hint",  # public code with no doc comment
    "import_cycle": "hint",  # modules that import one another in a ring
    "folder_cycle": "hint",  # folders that do: the layers of the code going the wrong way
    "skipped_test": "hint",  # a test marked skipped or disabled, with no condition behind it
    "untested_file": NIT,  # a code file of 30 lines or more a change adds, with no test file beside it by name
    "deprecated_api": "hint",  # a call to something its author marked deprecated
}
# In a test file only these smells stop anything (decision test-shape-told): each lets a test pass while the code is
# wrong. Every other smell there is the test's shape: told at its level, and it stops nothing.
TEST_LIES = ("skipped_test", "broad_test_asserts", "swallowed_error", "suppression")
# Presence smells whose text carries what the tool said of the first finding: a deprecation note names what replaced it.
NOTED = ("deprecated_api",)
# What starts a note about a tool nobody asked the user to install: a hook never shows it, a diagnosis does.
OPTIONAL_NOTE = "optional:"
PLUGIN_ID = "broom@broom"
LEGACY_PLUGIN_IDS = ("broom@claude-code-broom",)


REPO_FILE = ".broom.json"


def repo_config(start: Optional[Path]) -> dict:
    """The repo's .broom.json, or {}. It holds only choices and path patterns, never commands, so honoring it in a
    repo you don't trust is safe."""
    if start is None:
        return {}
    root = git_root(start if start.is_dir() else start.parent)
    if root is None:
        return {}
    if root not in _repo_configs:
        path = repo_file(root)
        _repo_configs[root] = read_jsonc(path) if path else {}
    return _repo_configs[root]


def repo_file(root: Path) -> Optional[Path]:
    """The .broom.json a repo reads: at its git root, else, in a linked worktree that has none, the main worktree's.
    A .broom.json that git ignores (a global `**/.broom.json`, say) never reaches a new worktree, which then ran
    with broom's defaults instead of the repo's limits and excludes."""
    if (root / REPO_FILE).is_file():
        return root / REPO_FILE
    main = main_worktree(root)
    return main / REPO_FILE if main != root and (main / REPO_FILE).is_file() else None


_repo_configs: Dict[Path, dict] = {}


def setting(name: str, start: Optional[Path] = None) -> str:
    """The value of setting `name` for the repo at `start` (default: the working directory), from config or defaults."""
    return setting_source(name, start)[0]


def _user_setting(name: str) -> str:
    """Read a user-level setting from env vars, Claude Code settings, or ~/.config/broom/config.json."""
    for key in (f"CLAUDE_PLUGIN_OPTION_{name.upper()}", f"BROOM_{name.upper()}"):
        if os.environ.get(key) is not None:
            return os.environ[key]
    config = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude") / "settings.json"
    try:
        plugins = json.loads(config.read_text()).get("pluginConfigs", {})
        for pid in (PLUGIN_ID, *LEGACY_PLUGIN_IDS):
            val = (plugins.get(pid) or {}).get("options", {}).get(name)
            if val is not None:
                return str(val)
    except (OSError, ValueError, AttributeError):
        pass
    cfg_base = os.environ.get("BROOM_CONFIG_HOME") or os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config"
    broom_cfg = Path(cfg_base) / "broom" / "config.json"
    try:
        val = json.loads(broom_cfg.read_text()).get(name)
        return str(val) if val is not None else ""
    except (OSError, ValueError, AttributeError):
        return ""


def setting_source(name: str, start: Optional[Path] = None) -> Tuple[str, str]:
    """A setting and where it came from (`repo`, `user` or `default`): the repo's .broom.json first (like IDE
    project settings over IDE defaults), then user config (env, Claude Code settings, or ~/.config/broom/config.json)."""
    default, allowed = SETTINGS[name]
    repo_value = str(repo_config(start).get(name, "")).strip().lower()
    if repo_value in allowed:
        return repo_value, "repo"
    value = _user_setting(name).strip().lower()
    return (value, "user") if value in allowed else (default, "default")

def excluded(path: Path) -> bool:
    """Whether the repo's .broom.json `exclude` globs (relative to the git root) cover this file."""
    root = git_root(path.parent)
    return root is not None and not drop_excluded(root, [path.resolve()])


def glob_matcher(patterns: object) -> Callable[[str], bool]:
    """Whether a path relative to the git root matches one of .broom.json's globs (`exclude`, `legacy`); `**/x`
    matches `x` at the root too."""
    globs = [str(p) for p in patterns] if isinstance(patterns, list) else []
    globs += [g[3:] for g in globs if g.startswith("**/")]
    return lambda rel: any(fnmatch.fnmatch(rel, g) for g in globs)


def drop_excluded(root: Path, files: List[Path]) -> List[Path]:
    """`files` (resolved paths) minus those the .broom.json `exclude` globs of the repo at `root` cover; one read
    of the config for the lot, where `excluded` finds each file's repo."""
    patterns = repo_config(root).get("exclude")
    if not patterns:
        return files
    matches = glob_matcher(patterns)
    out = []
    for f in files:
        try:
            rel = f.relative_to(root).as_posix()
        except ValueError:
            out.append(f)
            continue
        if not matches(rel):
            out.append(f)
    return out


LimitMap = Dict[str, Tuple[int, int]]


def moved(base: LimitMap, pairs: object) -> LimitMap:
    """`base` with the pairs a .broom.json entry sets: {"function_lines": [50, 100], ...}."""
    out = dict(base)
    for name, pair in (pairs if isinstance(pairs, dict) else {}).items():
        if name in out and isinstance(pair, list) and len(pair) == LIMIT_PAIR and all(isinstance(n, int) for n in pair):
            out[name] = (pair[0], pair[1])
    return out


def for_tests(code: LimitMap) -> LimitMap:
    """The limits a test file starts from: the code's `code`, with a file `TEST_FILE_FACTOR` times as long."""
    soft, hard = code["file_lines"]
    return {**code, "file_lines": (soft * TEST_FILE_FACTOR, hard * TEST_FILE_FACTOR)}


def repo_limits(repo: Path) -> Tuple[LimitMap, LimitMap]:
    """The repo's code and test smell limits from `.broom.json` (`limits`, then `for_tests` + `test_limits`)."""
    config = repo_config(repo)
    code = moved(SMELL_LIMITS, config.get("limits"))
    return code, moved(for_tests(code), config.get("test_limits"))
