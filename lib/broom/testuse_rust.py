"""Whether a Rust file is test code because only tests use it (decision test-code-by-use), by Rust's own two rules:

- A crate: a package of the repo that the other packages name only under `[dev-dependencies]` (target-specific tables
  too), and never under `[dependencies]` or `[build-dependencies]`, and that at least one names. Rust declares the
  dev-only use itself, so a crate that is a published library still counts. All the `.rs` files of the crate are test
  code: those under the folder of its Cargo.toml, outside the crates nested in it. A dependency is named by its key,
  or by its `package = "..."` when it is renamed, or when it is `workspace = true` by the `package` the workspace's
  `[workspace.dependencies]` gives that key. A package that names itself (to switch on a feature for its tests) is not
  a use. The packages are every Cargo.toml of the repo with a `[package]`, not the `[workspace] members` globs: a
  crate named by path from outside the workspace is a use all the same.
- A module: a file only a `mod name;` item under `#[cfg(test)]` (or `#[cfg(all(test, ...))]`, or inside a module
  that is) declares, or only test code declares. The file is where rustc looks: `name.rs` or `name/mod.rs` beside a
  declaring `lib.rs`, `main.rs`, `mod.rs` or other crate root, else under a folder named for the declaring file, below
  the folders of the inline modules around the declaration; `#[path = "..."]` is relative to the declaring file's
  folder, or below its inline modules. A file declared plainly anywhere is code, as is one nothing declares. What the
  judge doesn't read: a `[lib]` or `[[bin]]` `path` in a manifest, a `#[path]` on an inline module or a raw or escaped
  path string (those declarations name no file), and a `mod` a macro writes.

The answer when in doubt is code. Each Cargo.toml and each file with a `mod` is read once per run: the manifests with
`tomlread`, the modules from the syntax tree (`test-use-rust.yml`), git finding the files that have one.
"""

from __future__ import annotations

import posixpath
from bisect import bisect_left
from pathlib import Path
from typing import Callable, Dict, Iterator, List, Optional, Set, Tuple

from .gitutil import git
from .reading import TOOL_TIMEOUT
from .rustmeasure import BATCH
from .syntax import Match, Rules, by_file, matches
from .tomlread import Table, load

MODS = Rules(only="^test-use-rust-")  # test-use-rust.yml
MOD_FILE, MOD_INLINE = "test-use-rust-mod-file", "test-use-rust-mod-inline"
MOD_CFG_TEST, MOD_PATH = "test-use-rust-mod-cfg-test", "test-use-rust-mod-path"
ROOTS = ("lib.rs", "main.rs", "mod.rs", "build.rs")  # files whose modules sit beside them, not under a folder of their own
UNDECLARED = ("lib.rs", "main.rs", "build.rs")  # crate roots, which no `mod` item declares
TARGET_FOLDERS = ("tests", "examples", "benches")  # the folders of a crate whose files are crate roots
NORMAL = ("dependencies", "build-dependencies")
DEV = "dev-dependencies"

Declaration = Tuple[str, bool]  # the file that declares a module, and whether it is built for tests alone


def dependency_tables(manifest: Table) -> Iterator[Tuple[str, Table]]:
    """The dependency tables of a parsed manifest, those under `[target.*]` too, as (kind, table) where kind is
    `dependencies`, `build-dependencies` or `dev-dependencies`."""
    targets = manifest.get("target")
    scopes = [manifest] + ([t for t in targets.values() if isinstance(t, dict)] if isinstance(targets, dict) else [])
    for scope in scopes:
        for kind in (*NORMAL, DEV):
            table = scope.get(kind)
            if isinstance(table, dict):
                yield kind, table


def crate_named(key: str, entry: object, renames: Dict[str, str]) -> str:
    """The package a dependency entry names: its `package`, else the workspace's for `workspace = true`, else `key`."""
    if isinstance(entry, dict):
        package = entry.get("package")
        if isinstance(package, str):
            return package
        if entry.get("workspace") is True:
            return renames.get(key, key)
    return key


def package_name(manifest: Table) -> Optional[str]:
    """The name of the package a parsed manifest declares, None for one without `[package]` (a virtual workspace)."""
    package = manifest.get("package")
    name = package.get("name") if isinstance(package, dict) else None
    return name if isinstance(name, str) else None


def workspace_renames(manifests: List[Table]) -> Dict[str, str]:
    """The `package` of each renamed entry of the `[workspace.dependencies]` tables, by key."""
    out: Dict[str, str] = {}
    for manifest in manifests:
        workspace = manifest.get("workspace")
        table = workspace.get("dependencies") if isinstance(workspace, dict) else None
        for key, entry in (table.items() if isinstance(table, dict) else []):
            if isinstance(entry, dict) and isinstance(entry.get("package"), str):
                out[key] = entry["package"]
    return out


def dev_only_crates(manifests: List[Table]) -> Set[str]:
    """The names of the packages that the manifests name under dev-dependencies only, and at least once. A package
    naming itself doesn't count."""
    renames = workspace_renames(manifests)
    dev: Set[str] = set()
    normal: Set[str] = set()
    for manifest in manifests:
        own = package_name(manifest)
        for kind, table in dependency_tables(manifest):
            named = {crate_named(k, v, renames) for k, v in table.items()} - {own}
            (dev if kind == DEV else normal).update(named)
    return dev - normal


def unquote(literal: str) -> Optional[str]:
    """The string a plain `"..."` literal holds; None for a raw string or one with an escape in it."""
    inner = literal[1:-1]
    plain = literal.startswith('"') and literal.endswith('"') and literal != '"'
    return inner if plain and "\\" not in inner else None


def is_root(rel: str, crates: Set[str]) -> bool:
    """Whether the file `rel` is a crate root or a `mod.rs`: its modules sit beside it. `crates` holds the folders
    of the packages, so that `tests/` and the like count only directly under one."""
    folder, name = posixpath.split(rel)
    if name in ROOTS:
        return True
    parent, last = posixpath.split(folder)
    return (last == "bin" and posixpath.basename(parent) == "src") or (last in TARGET_FOLDERS and parent in crates)


def module_files(rel: str, crates: Set[str], names: List[str], name: str, path: Optional[str]) -> List[str]:
    """The files that `mod name;` declared in `rel`, inside the inline modules `names` and with the `#[path]`
    `path` if it has one, may mean: where rustc looks for it."""
    folder, file = posixpath.split(rel)
    own = folder if is_root(rel, crates) else posixpath.join(folder, file[:-len(".rs")])
    if path is not None:
        return [posixpath.normpath(posixpath.join(posixpath.join(own, *names) if names else folder, path))]
    base = posixpath.join(own, *names)
    return [posixpath.join(base, f"{name}.rs"), posixpath.join(base, name, "mod.rs")]


class FileMods:
    """The `mod` items one file declares or holds, read from its matches of `test-use-rust.yml`."""

    def __init__(self, found: List[Match]) -> None:
        self.files = [m for m in found if m.rule == MOD_FILE]
        self.inline = [m for m in found if m.rule == MOD_INLINE]
        self.cfg_test = {m.start for m in found if m.rule == MOD_CFG_TEST}
        starts = sorted([m.start for m in self.files + self.inline])
        self.paths: Dict[int, Optional[str]] = {}
        for literal in (m for m in found if m.rule == MOD_PATH):  # the module the attributes before it belong to
            at = bisect_left(starts, literal.stop)
            if at < len(starts):
                self.paths[starts[at]] = unquote(literal.caught.get("PATH", ""))

    def declarations(self, rel: str, crates: Set[str]) -> Iterator[Tuple[str, bool]]:
        """For each `mod name;` item of the file `rel` whose file can be told: that file, and whether the item is
        built for tests alone, by its own attribute or an enclosing inline module's."""
        for mod in self.files:
            around = sorted((i for i in self.inline if i.start < mod.start and mod.stop <= i.stop),
                            key=lambda i: i.start)
            path = self.paths.get(mod.start)
            if (mod.start in self.paths and path is None) or any(i.start in self.paths for i in around):
                continue  # a path that isn't a plain string, or one on an inline module: no file to name
            names = [i.caught.get("NAME", "") for i in around]
            test = mod.start in self.cfg_test or any(i.start in self.cfg_test for i in around)
            for target in module_files(rel, crates, names, mod.caught.get("NAME", ""), path):
                yield target, test


class RustUse:
    """Call it with a Rust file relative to the repo: whether only tests use it. `is_test` judges the files that
    declare a module (a module its test code declares is test code), so it is the caller's own judge."""

    def __init__(self, repo: Path, is_test: Callable[[str], bool]) -> None:
        self.repo = repo
        self.is_test = is_test
        self.known: Dict[str, bool] = {}
        self.asking: Set[str] = set()  # the files being judged, so a cycle of declarations ends
        self.manifests: Optional[Dict[str, Table]] = None  # folder of a Cargo.toml -> what it parses to
        self.test_crates: Set[str] = set()  # folders of the packages only tests use
        self.decls: Optional[Dict[str, List[Declaration]]] = None  # file -> where it is declared

    def __call__(self, rel: str) -> bool:
        """Whether the Rust file `rel` is test code: in a crate only tests use, or a module only test code declares."""
        if rel not in self.known:
            if rel in self.asking:
                return False
            self.asking.add(rel)
            self.known[rel] = self.in_test_crate(rel) or self.in_test_module(rel)
            self.asking.discard(rel)
        return self.known[rel]

    def read_manifests(self) -> Dict[str, Table]:
        """Every Cargo.toml of the repo, parsed, by its folder: read once, with the packages only tests use found."""
        if self.manifests is None:
            listed = git(["ls-files", "--cached", "--others", "--exclude-standard", "--", "Cargo.toml",
                          "*/Cargo.toml"], self.repo) or ""
            self.manifests = {}
            for rel in sorted(listed.splitlines()):
                try:
                    self.manifests[posixpath.dirname(rel)] = load((self.repo / rel).read_text(errors="replace"))
                except OSError:
                    continue
            only = dev_only_crates(list(self.manifests.values()))
            self.test_crates = {folder for folder, m in self.manifests.items() if package_name(m) in only}
        return self.manifests

    def crates(self) -> Set[str]:
        """The folders of the repo's packages."""
        return {folder for folder, m in self.read_manifests().items() if package_name(m) is not None}

    def in_test_crate(self, rel: str) -> bool:
        """Whether the file `rel` is in a package only tests use: the nearest Cargo.toml above it is that package's."""
        manifests = self.read_manifests()
        folder = posixpath.dirname(rel)
        while folder not in manifests:
            if not folder:
                return False
            folder = posixpath.dirname(folder)
        return folder in self.test_crates

    def in_test_module(self, rel: str) -> bool:
        """Whether the module file `rel` is declared, and every declaration is under `#[cfg(test)]` or in test code."""
        if posixpath.basename(rel) in UNDECLARED:
            return False
        declared = self.declarations().get(rel, [])
        return bool(declared) and all(test or self.is_test(by) for by, test in declared)

    def declarations(self) -> Dict[str, List[Declaration]]:
        """Where each module file of the repo is declared, from the `mod name;` items of every Rust file that has
        one: read once."""
        if self.decls is None:
            self.decls = {}
            crates = self.crates()
            listed = git(["grep", "-l", "-F", "--untracked", "-e", "mod ", "--", "*.rs"], self.repo) or ""
            rels = sorted(r for r in listed.splitlines() if r)
            for start in range(0, len(rels), BATCH):
                batch = rels[start:start + BATCH]
                found = by_file(matches(self.repo, batch, [], TOOL_TIMEOUT, MODS), batch)
                for rel, ms in found.items():
                    for target, test in FileMods(ms).declarations(rel, crates):
                        self.decls.setdefault(target, []).append((rel, test))
        return self.decls
