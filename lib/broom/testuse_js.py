"""Who uses a TS/JS file, for the test-code judge (testcode.py, decision test-code-by-use). TypeScript and
JavaScript have no folder a compiler keeps to tests, as Go's `internal/` is, so the rule reads two things a package
already says:

- A file is test code when at least one file imports it, every file that imports it is test code, and its package
  doesn't name it as an entry. A library's public module is often imported in the repo by its tests alone, and its
  package.json is what tells it from a helper: every string under `main`, `module`, `types`, `typings`, `browser`,
  `bin` and `exports` of the nearest package.json names an entry, compared by stem, as an entry most often names the
  built file (`./dist/parser.js` for `src/parser.ts`), and a wildcard names them all.
- A package of a JS workspace is test code, every file of it, when other packages of the workspace name it in
  `devDependencies` and none names it in `dependencies`, `peerDependencies` or `optionalDependencies`.

Every doubt is answered code, since calling public code test code hides its smells: an import whose module can't be
resolved (a tsconfig alias, a package's own name) but whose last segment has the file's stem counts as one more
importer, as does a Vue, Svelte, Astro, HTML or MDX file that names the stem, which has no tree here to read; a
declaration file, and a file under a folder a framework routes by its path (`pages`, `app`, `routes`), is code. A
relative module is resolved as TypeScript does: with each TS/JS extension, then as a folder's `index`, and a `.js`
one also as the TS file of the same stem.
"""

from __future__ import annotations

import posixpath
from pathlib import Path
from typing import Callable, Dict, Iterator, List, Optional, Set, Tuple

from .codelines import BATCH
from .dependencies import is_workspace_root
from .gitutil import git
from .reading import TOOL_TIMEOUT
from .state import read_jsonc
from .syntax import Rules, matches
from .toolchain import JS_EXTS, find_up

JS_IMPORTS = Rules(only="^(ts|tsx|js)-import-source$")  # ts-imports.yml, js-imports.yml
JS_GLOBS = [f"*{ext}" for ext in sorted(JS_EXTS)]
OTHER_GLOBS = ["*.vue", "*.svelte", "*.astro", "*.html", "*.htm", "*.mdx"]  # files that import TS/JS, with no tree here
ENTRY_KEYS = ("main", "module", "types", "typings", "browser", "bin", "exports")
SHIPPED = ("dependencies", "peerDependencies", "optionalDependencies")
ROUTED = {"pages", "app", "routes"}  # folders whose files a framework serves by their path, imported by none
JS_LIKE = {".js": (".ts", ".tsx"), ".jsx": (".tsx",), ".mjs": (".mts",), ".cjs": (".cts",)}
MANIFEST = "package.json"
Importers = Tuple[List[str], List[str]]  # the files that import a file, and those that may: each must be test code


def stem(name: str) -> str:
    """A file's name up to its first dot, so `index.d.ts`, `index.ts` and `index.js` share one."""
    return posixpath.basename(name).split(".", 1)[0]


def strings(value: object) -> Iterator[str]:
    """Every string in a JSON value, at any depth."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for v in value.values():
            yield from strings(v)
    elif isinstance(value, list):
        for v in value:
            yield from strings(v)


def candidates(spec: str, importer: str) -> Set[str]:
    """The files (relative to the repo) the relative module `spec` of the file `importer` may name."""
    base = posixpath.normpath(posixpath.join(posixpath.dirname(importer), spec))
    if base.startswith("../") or base == "..":
        return set()
    out = {base, *(base + ext for ext in JS_EXTS), *(f"{base}/index{ext}" for ext in JS_EXTS)}
    root, ext = posixpath.splitext(base)
    out.update(root + ts for ts in JS_LIKE.get(ext, ()))
    return out


class JsUse:
    """What a TS/JS file's users say about it, read once a run: the modules each importer names, and each
    package.json. `is_test` judges the importers in turn."""

    def __init__(self, repo: Path, is_test: Callable[[str], bool]) -> None:
        self.repo = repo
        self.is_test = is_test
        self.sources: Dict[str, List[str]] = {}
        self.manifests: Dict[Path, dict] = {}
        self.members: Optional[List[Path]] = None
        self.packages: Dict[Path, bool] = {}

    def manifest(self, path: Path) -> dict:
        """The package.json at `path`, read once."""
        if path not in self.manifests:
            self.manifests[path] = read_jsonc(path)
        return self.manifests[path]

    def nearest(self, rel: str) -> Optional[Path]:
        """The package.json nearest the file `rel`, at or above its folder within the repo."""
        return find_up((self.repo / rel).parent, [MANIFEST], self.repo)

    def importers(self, rel: str) -> Importers:
        """The files that import `rel`, and those that may (see the module's doc); nothing for a file its package
        names as an entry, or that is code by its place."""
        parts = rel.split("/")
        name = stem(rel)
        if not name or ".d." in parts[-1] or ROUTED & set(parts[:-1]) or self.entry(rel, name):
            return [], []
        terms = [name, parts[-2]] if name == "index" and len(parts) > 1 else [name]
        found, guessed = self.read_importers(rel, terms)
        return found, guessed + [o for o in self.grep(terms, OTHER_GLOBS) if o != rel]

    def entry(self, rel: str, name: str) -> bool:
        """Whether the nearest package.json names `rel` as an entry, by its stem, or by a wildcard."""
        pkg = self.nearest(rel)
        data = self.manifest(pkg) if pkg else {}
        named = {stem(s) for key in ENTRY_KEYS for s in strings(data.get(key))}
        return name in named or any("*" in s for s in named)

    def read_importers(self, rel: str, terms: List[str]) -> Importers:
        """The TS/JS files whose trees import `rel`, and those that import an unresolved module of its stem."""
        found, guessed = [], []
        importers = [f for f in self.grep(terms, JS_GLOBS) if f != rel]
        self.read_sources(importers)
        for importer in importers:
            specs = self.sources[importer]
            if any(rel in candidates(s, importer) for s in specs if s.startswith(".")):
                found.append(importer)
            elif any(self.guessed(s, importer, terms) for s in specs):
                guessed.append(importer)
        return found, guessed

    def guessed(self, spec: str, importer: str, terms: List[str]) -> bool:
        """Whether the module `spec` resolves to no file but its last segment has one of the `terms` as stem."""
        if stem(spec.rstrip("/")) not in terms:
            return False
        if not spec.startswith("."):
            return True
        return not any((self.repo / c).is_file() for c in candidates(spec, importer))

    def grep(self, terms: List[str], globs: List[str]) -> List[str]:
        """The files of the repo matching `globs` whose text holds one of `terms`, as git finds them."""
        args = ["grep", "-l", "-F", "--untracked", *(a for t in terms for a in ("-e", t)), "--", *globs]
        return [rel for rel in (git(args, self.repo) or "").splitlines() if rel]

    def read_sources(self, importers: List[str]) -> None:
        """Read the modules each TS/JS file of `importers` names in its imports from its tree, once a run, by one run
        of ast-grep."""
        unread = [rel for rel in importers if rel not in self.sources]
        self.sources.update((rel, []) for rel in unread)
        found = [m for start in range(0, len(unread), BATCH)
                 for m in matches(self.repo, unread[start:start + BATCH], [], TOOL_TIMEOUT, JS_IMPORTS)]
        for m in found:
            literal = m.caught.get("TEXT", "")[1:-1]  # without its quotes or backticks
            if "${" not in literal and m.file in self.sources:
                self.sources[m.file].append(literal)

    def in_test_package(self, rel: str) -> bool:
        """Whether `rel` belongs to a workspace package other packages name only as a dev dependency."""
        pkg = self.nearest(rel)
        if pkg is None:
            return False
        if pkg not in self.packages:
            self.packages[pkg] = self.dev_only(pkg)
        return self.packages[pkg]

    def dev_only(self, pkg: Path) -> bool:
        """Whether the package of the package.json `pkg` is a workspace member that another member names in
        `devDependencies`, and none in a dependency it ships with. The root's dev tools aren't a member's."""
        root = self.workspace_root(pkg.parent)
        name = self.manifest(pkg).get("name")
        if root is None or not isinstance(name, str):
            return False
        others = [m for m in self.workspace_members(root) if m != pkg]
        if any(name in deps(self.manifest(m), key) for m in others for key in SHIPPED):
            return False
        return any(name in deps(self.manifest(m), "devDependencies") for m in others if m.parent != root)

    def workspace_root(self, folder: Path) -> Optional[Path]:
        """The folder above `folder`, within the repo, that holds a JS workspace."""
        d = folder
        while d != self.repo and self.repo in d.parents:
            d = d.parent
            if is_workspace_root(d):
                return d
        return None

    def workspace_members(self, root: Path) -> List[Path]:
        """Every package.json under the workspace `root`, its own included, outside node_modules."""
        if self.members is None:
            listing = git(["ls-files", "--cached", "--others", "--exclude-standard", "--", f"*{MANIFEST}"], self.repo)
            self.members = [self.repo / rel for rel in (listing or "").splitlines()
                            if rel.rsplit("/", 1)[-1] == MANIFEST and "node_modules" not in rel.split("/")]
        return [m for m in self.members if m.parent == root or root in m.parents]


def deps(data: dict, key: str) -> dict:
    """The table `key` of a package.json, or {} when it isn't one."""
    table = data.get(key)
    return table if isinstance(table, dict) else {}
