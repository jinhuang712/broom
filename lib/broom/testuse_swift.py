"""Swift test code by use (decision test-code-by-use): the files of a SwiftPM target that only tests use.

A target of a package is test code when all of these hold, judged from the package's manifest
(`swift package dump-package`, read once per package and kept for the run):

- It is a regular target that some target depends on, and every target that does is a test target or test code by
  this same rule, so that tests use it, directly or through test code. A cycle of targets counts as code, as does
  anything this rule can't settle.
- No product lists it. A product is public API, which the repo's own tests alone may use.

Every Swift file of such a target is test code. A file belongs to the target whose directory is the deepest one that
holds it, so a target whose `path` lies inside another's is read apart from it. A target's directory is where its
manifest puts it, else where SwiftPM does (`swiftcheck.target_dir`). Without `swift` on the PATH, or when the
manifest can't be read in time, no file is test code: broom's Swift checks run on macOS.
"""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Dict, Optional, Set

from .reading import TOOL_TIMEOUT
from .swiftcheck import manifest, target_dir
from .toolchain import find_up

DEPENDENCY_KEYS = ("byName", "target")  # a product dependency names another package's product, not a target here


def dependency_names(target: dict) -> Set[str]:
    """The names of the targets that `target` (a dump-package target) depends on, in its own package."""
    names: Set[str] = set()
    for dep in target.get("dependencies") or []:
        for key in DEPENDENCY_KEYS:
            named = dep.get(key) if isinstance(dep, dict) else None
            if isinstance(named, list) and named and isinstance(named[0], str):
                names.add(named[0])
    return names


class Targets:
    """The targets of one package, from its manifest (a dump-package dict): which of them only tests use."""

    def __init__(self, package: dict) -> None:
        self.by_name: Dict[str, dict] = {t["name"]: t for t in package.get("targets") or []
                                         if isinstance(t, dict) and isinstance(t.get("name"), str)}
        self.listed: Set[str] = {n for p in package.get("products") or [] if isinstance(p, dict)
                                 for n in p.get("targets") or []}
        self.users: Dict[str, Set[str]] = {name: set() for name in self.by_name}
        for name, target in self.by_name.items():
            for dep in dependency_names(target) & set(self.by_name):
                self.users[dep].add(name)
        self.known: Dict[str, bool] = {}
        self.asking: Set[str] = set()  # the targets being judged, so a cycle of dependencies ends

    def is_test_code(self, name: str) -> bool:
        """Whether the target `name` is test code: regular, used, used by test targets and test code alone, and in
        no product."""
        if name in self.known:
            return self.known[name]
        target = self.by_name.get(name)
        if target is None or target.get("type") != "regular" or name in self.listed or name in self.asking:
            return False
        self.asking.add(name)
        only_tests = all(self.by_name[u].get("type") == "test" or self.is_test_code(u) for u in self.users[name])
        self.asking.discard(name)
        self.known[name] = bool(self.users[name]) and only_tests
        return self.known[name]

    def directories(self, package: Path) -> Dict[Path, bool]:
        """Each target's directory in `package` (the folder with Package.swift) with whether it is test code."""
        found: Dict[Path, bool] = {}
        for name, target in self.by_name.items():
            where = target_dir(package, target)
            if where is not None:
                found[where.resolve()] = self.is_test_code(name)
        return found


def owner(directories: Dict[Path, bool], file: Path) -> Optional[bool]:
    """Whether `file` is test code, by the deepest target directory that holds it; None when no target does."""
    holders = [d for d in directories if d in file.parents]
    return directories[max(holders, key=lambda d: len(d.parts))] if holders else None


class SwiftUse:
    """Call it with a Swift file's path relative to the repo: whether only tests use the target it is in."""

    def __init__(self, repo: Path) -> None:
        self.repo = repo.resolve()
        self.packages: Dict[Path, Dict[Path, bool]] = {}  # per Package.swift folder, read once for the run

    def __call__(self, rel: str) -> bool:
        """Whether the file `rel` is in a SwiftPM target that only tests use; False wherever that can't be read."""
        swift = shutil.which("swift")
        file = (self.repo / rel).resolve()
        found = find_up(file.parent, ["Package.swift"], self.repo) if swift and self.repo in file.parents else None
        if swift is None or found is None:
            return False
        package = found.parent.resolve()
        if package not in self.packages:
            read = manifest(package, swift, TOOL_TIMEOUT)
            self.packages[package] = Targets(read).directories(package) if isinstance(read, dict) else {}
        return bool(owner(self.packages[package], file))
