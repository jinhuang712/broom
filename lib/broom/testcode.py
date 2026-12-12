"""Whether a file is test code (decisions test-helper-packages and test-code-by-use): by its path, as test runners
collect files and as Go and pytest name their helpers (`testrot.TEST_FILE`), or because only tests use it, by its
language's own rule:

- Go: a package under an `internal/` folder that only test code imports. Outside `internal/` a package may be a
  library's public API, which the repo's own tests alone import; one nothing imports is unused, not test code.
- TS/JS: a file that only test code imports and its package.json names as no entry, or a workspace package other
  packages name only as a dev dependency and only test code imports (testuse_js.py).
- Rust: a crate that the repo's other crates name only as a dev-dependency, and a module that only a `#[cfg(test)]`
  `mod` item, or test code, declares (`testuse_rust.py`).
- Swift: the files of a SwiftPM target that a test target depends on, that no product lists and that no target depends
  on but test code (`testuse_swift`).

A judge reads only what the file it is asked about needs, and keeps each answer for the run: a check of a change asks
about the files it measures, not the whole repo. The imports are read from the syntax tree (`test-use.yml`), so a
path in a comment or a string is never taken for one; git finds the files worth reading first.
"""

from __future__ import annotations

from itertools import chain
from pathlib import Path
from typing import Callable, Dict, List, Optional, Set

from .gitutil import git
from .reading import TOOL_TIMEOUT
from .syntax import Rules, matches
from .testrot import TEST_FILE
from .testuse_js import Importers, JsUse
from .testuse_rust import RustUse
from .testuse_swift import SwiftUse
from .toolchain import JS_EXTS, find_up

GO_IMPORTS = Rules(only="^test-use-go-import$")  # test-use.yml
DEEPEST = 200  # the longest chain of importers judged; past it a file counts as code, within Python's stack
INTERNAL = "internal"  # Go lets only the tree above such a folder import what is under it


class TestCode:
    """Call it with a path relative to the repo: whether the file there is test code."""

    def __init__(self, repo: Path) -> None:
        self.repo = repo.resolve()
        self.known: Dict[str, bool] = {}
        self.asking: Set[str] = set()  # the packages and files being judged, so a cycle of imports ends
        self.js = JsUse(self.repo)
        self.rust = RustUse(self.repo, self)
        self.swift = SwiftUse(self.repo)

    def __call__(self, rel: str) -> bool:
        """Whether the file `rel` is test code: by its path, else by who uses it, where its language has a rule."""
        if TEST_FILE.search(rel):
            return True
        if rel.endswith(".go"):
            folder = rel.rsplit("/", 1)[0] if "/" in rel else ""
            return self.judged(f"go:{folder}", lambda: (self.go_importers(folder), []))
        if Path(rel).suffix in JS_EXTS:
            pkg = self.js.dev_package(rel)
            if pkg and self.judged(f"js-package:{pkg}", lambda: self.js.package_importers(pkg)):
                return True
            return self.judged(f"js:{rel}", lambda: self.js.importers(rel))
        if rel.endswith(".swift"):
            return self.swift(rel)
        if rel.endswith(".rs"):
            return self.rust(rel)
        return False

    def judged(self, key: str, importers: Callable[[], Importers]) -> bool:
        """Whether the package or file `key` names is test code: `importers` gives the files that import it and
        those that may, and at least one must import it and all must be test code. One met again in a cycle of
        imports being judged, or past `DEEPEST`, counts as code there."""
        if key not in self.known:
            if key in self.asking or len(self.asking) > DEEPEST:
                return False
            self.asking.add(key)
            found, guessed = importers()
            judged = bool(found) and all(self(rel) for rel in chain(found, guessed))
            self.asking.discard(key)
            self.known[key] = judged
        return self.known[key]

    def go_importers(self, folder: str) -> List[str]:
        """The Go files of the repo, relative to it, that import the package in `folder`, outside the package; none
        for a package outside `internal/`."""
        path = go_import_path(self.repo, folder) if INTERNAL in folder.split("/") else None
        if path is None:
            return []
        quoted = f'"{path}"'
        listed = git(["grep", "-l", "-F", "--untracked", "-e", quoted, "--", "*.go"], self.repo) or ""
        named = [rel for rel in listed.splitlines() if rel and rel.rsplit("/", 1)[0] != folder]
        return sorted({m.file for m in matches(self.repo, named, [], TOOL_TIMEOUT, GO_IMPORTS)
                       if m.caught.get("PATH") == quoted})


def go_import_path(repo: Path, folder: str) -> Optional[str]:
    """The import path of the Go package in `folder` (relative to the repo): its module's path, from the nearest
    go.mod at or above it in the repo, and the folders below the module's. None without a go.mod."""
    here = repo / folder
    mod = find_up(here, ["go.mod"], repo)
    if mod is None:
        return None
    try:
        text = mod.read_text(errors="replace")
    except OSError:
        return None
    module = next((row.split()[1].strip('"') for row in text.splitlines()
                   if row.startswith("module ") and len(row.split()) > 1), None)
    if module is None:
        return None
    below = here.relative_to(mod.parent).as_posix()
    return module if below == "." else f"{module}/{below}"
