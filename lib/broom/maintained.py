"""Which of a repo's paths hold code someone here maintains, decided by directory name before any file is read.

Dependencies and environments are left out wherever they are, and so is generated code. A few names (`build`,
`out`, `release`, `target`) are build output in some projects and source in others: files under them are left out
only where git doesn't track them. Tracked files left out by name are reported, so a skipped directory is never a
silent one. Code the repo marks as legacy is maintained, but on its way out: new code repeating it isn't a copy.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Dict, List, Optional, Set

from .config import glob_matcher, repo_config
from .gitutil import git

# Dependencies, environments and build output nobody here maintains: never read, not even for what uses what.
DEPENDENCY_DIRS = {
    "node_modules", "vendor", "Pods", "Carthage", ".venv", "venv", "site-packages", "__pycache__", ".build",
    "DerivedData", "dist", ".bundle", ".next", "coverage", "test-results",
}
# Generated code and fixtures: their smells don't count, but what they use isn't dead code.
BROOM_DIRS = {".broom"}  # broom's own records in a repo (repodata), which git ignores and nothing scans
GENERATED_DIRS = {"testdata", "Generated", "generated"}
# Build output in some projects, source in others: left out only where git doesn't track the files.
OUTPUT_DIRS = {"build", "out", "release", "target"}
MINIFIED = (".min.js", ".d.ts")
NOTE_DIRS = 5
GENERATED = re.compile(r"DO NOT EDIT|@generated")  # tested on the text of a comment a tree isolated
MARKS = ("DO NOT EDIT", "@generated")
HEAD = 5  # a generated header's comment starts within a file's first lines


def head_marked(text: str) -> bool:
    """Whether the first lines of `text` hold a mark at all: what a generated file needs before its tree is read."""
    head = "\n".join(text.split("\n", HEAD)[:HEAD])
    return any(mark in head for mark in MARKS)


def generated_among(root: Path, texts: Dict[str, str]) -> Set[str]:
    """Those of `texts` (a path under `root` to its text) that are generated: a comment on one of their first lines
    says "DO NOT EDIT" or "@generated". Comments are read from the file's tree (treefacts.comment_trees), so a mark
    in a string is never one; a file in a language broom has no tree for is never taken for generated."""
    from .treefacts import comment_trees  # the tree readers load only for a file whose head holds a mark

    maybe = {rel: text for rel, text in texts.items() if head_marked(text)}
    found = comment_trees(root, maybe, []) if maybe else {}
    return {rel for rel, comments in found.items()
            if any(n <= HEAD and GENERATED.search(text) for n, text in comments.items())}


def generated(path: Path) -> bool:
    """Whether the file at `path` is generated, as `generated_among` has it; False if unreadable."""
    try:
        text = path.read_text(errors="replace")
    except OSError:
        return False
    return bool(generated_among(path.parent, {path.name: text}))


def tracked_output(repo: Path) -> Set[str]:
    """Tracked files under a directory named like build output, relative to `repo`."""
    out = git(["ls-files", "-z", "--cached", "--", *(f":(glob)**/{d}/**" for d in sorted(OUTPUT_DIRS))], repo)
    return {f for f in (out or "").split("\0") if f}


class Maintained:
    """Call it with a path relative to the repo: whether someone here maintains the code there."""

    def __init__(self, repo: Path) -> None:
        self.repo = repo
        self.tracked = tracked_output(repo)
        self.skipped: Set[str] = set()  # the directories left out by name, as `record` saw them
        # .broom.json `legacy`: code on its way out, which new code may repeat while it replaces it.
        self.legacy = glob_matcher(repo_config(repo).get("legacy"))

    def skipped_dir(self, rel: str) -> Optional[str]:
        """The directory `rel` is left out for, by its name, or None."""
        parts = rel.split("/")[:-1]
        for i, part in enumerate(parts):
            if part in DEPENDENCY_DIRS or part in GENERATED_DIRS or (part in OUTPUT_DIRS and rel not in self.tracked):
                return "/".join(parts[: i + 1])
        return None

    def __call__(self, rel: str) -> bool:
        """Whether file `rel` is measured: it lies in no skipped folder and is not a minified file."""
        return self.skipped_dir(rel) is None and not rel.endswith(MINIFIED)

    def record(self, rel: str) -> bool:
        """Like a call, and remembers the directory a path was left out for, for `note`."""
        where = self.skipped_dir(rel)
        if where:
            self.skipped.add(where)
        return self(rel)

    def listed(self, patterns: List[str], skip_dirs: List[str]) -> List[str]:
        """The maintained files of the repo that one of the git `patterns` matches, relative to it, outside a folder
        named in `skip_dirs`. git lists them, so what .gitignore leaves out is left out, as jscpd does."""
        out = git(["ls-files", "-z", "--cached", "--others", "--exclude-standard", "--", *patterns], self.repo)
        skip = set(skip_dirs)
        return [rel for rel in (out or "").split("\0") if rel and self(rel) and not skip & set(rel.split("/")[:-1])]

    def dead_code_skips(self) -> List[str]:
        """Directory names jscpd leaves out when it looks for dead code; it skips what .gitignore does on its own.
        An output-like name stays in where git tracks files under it, and generated code stays in: what it uses is
        used."""
        in_use = {part for rel in self.tracked for part in rel.split("/")[:-1]} & OUTPUT_DIRS
        return sorted(DEPENDENCY_DIRS | BROOM_DIRS | (OUTPUT_DIRS - in_use))

    def clone_skips(self) -> List[str]:
        """Directory names jscpd leaves out when it looks for duplicates: generated code too, as nobody edits it."""
        return sorted(set(self.dead_code_skips()) | GENERATED_DIRS)

    def note(self) -> Optional[str]:
        """The directories left out by name that git tracks files in: maybe someone's code after all."""
        if not self.skipped:
            return None
        out = git(["--literal-pathspecs", "ls-files", "-z", "--cached", "--", *sorted(self.skipped)], self.repo)
        dirs = sorted({self.skipped_dir(f) for f in (out or "").split("\0") if f} & self.skipped)
        if not dirs:
            return None
        more = f" and {len(dirs) - NOTE_DIRS} more" if len(dirs) > NOTE_DIRS else ""
        return ("tracked directories taken for dependencies or generated code, so not measured: "
                + ", ".join(f"{d}/" for d in dirs[:NOTE_DIRS]) + more)
