"""The code files other code names by path in a string: a script it runs, such as `subprocess.run(["node",
"scripts/job.js"])`, or a file it opens. jscpd follows imports and the commands of manifests, workflows and shell
scripts, but not a path in code, so it calls such a file dead, and every file that only such a file imports; broom
gives it to jscpd as an entry point instead.

The strings are read from the syntax tree (`named-paths.yml`), so a path in a comment is never taken for one, and an
import's own path is left out: jscpd follows those, and a file only dead code imports must stay dead. A string in a
test names nothing, since a file only tests use is dead too. A path is read from the folder of its file, then from the
repo's root; one that names no file there, or the file it is in, names nothing.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import List, Set

from .codelines import BATCH
from .embeds import CODE, relative
from .gitutil import git
from .maintained import Maintained
from .reading import TOOL_TIMEOUT
from .syntax import Rules, matches
from .testrot import TEST_FILE

RULES = Rules(only="^named-path-")  # named-paths.yml
QUOTES = "\"'`"
# The ends a quoted name of a code file has in a file's text: a file without one names none, so its tree isn't read.
MARKS = tuple(ext + q for ext in CODE for q in QUOTES)


def naming_files(repo: Path, keep: Maintained, skip_dirs: List[str]) -> List[str]:
    """The code files of the repo outside tests and `skip_dirs`, relative to it, whose text holds a quoted name of a
    code file. git lists them, so what .gitignore leaves out is left out, as jscpd does."""
    listing = git(["ls-files", "-z", "--cached", "--others", "--exclude-standard", "--", *(f"*{e}" for e in CODE)],
                  repo)
    skip = set(skip_dirs)
    out = []
    for rel in (listing or "").split("\0"):
        if not rel or not keep(rel) or TEST_FILE.search(rel) or skip & set(rel.split("/")[:-1]):
            continue
        try:
            text = (repo / rel).read_text(errors="replace")
        except OSError:
            continue
        if any(mark in text for mark in MARKS):
            out.append(rel)
    return out


def named_in_code(repo: Path, keep: Maintained, skip_dirs: List[str], notes: List[str]) -> List[str]:
    """The code files of the repo, relative to it, that a string in other code outside tests names by path. A missing
    ast-grep names none, with its note."""
    root = repo.resolve()
    rels = naming_files(root, keep, skip_dirs)
    found: Set[str] = set()
    for start in range(0, len(rels), BATCH):
        for m in matches(root, rels[start:start + BATCH], notes, TOOL_TIMEOUT, RULES):
            here = root / m.file
            path = m.caught.get("PATH", "")
            for candidate in (here.parent / path, root / path) if path else ():
                f = Path(os.path.normpath(candidate))
                name = relative(f, root) if f.is_file() and f != here and f.name.endswith(CODE) else None
                if name:
                    found.add(name)
                    break
    return sorted(found)
