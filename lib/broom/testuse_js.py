"""Who uses a TS/JS file, for the test-code judge (testcode.py, decision test-code-by-use). TypeScript and
JavaScript have no folder a compiler keeps to tests, as Go's `internal/` is, so the rule reads two things a package
already says:

- A file is test code when at least one file imports it, every file that imports it is test code, and its package
  doesn't name it as an entry. A library's public module is often imported in the repo by its tests alone, and its
  package.json is what tells it from a helper: every string under `main`, `module`, `types`, `typings`, `browser`,
  `bin`, `exports` and `imports` (Node's `#name` subpath imports) of the nearest package.json names an entry,
  compared by stem, as an entry most often names the built file (`./dist/parser.js` for `src/parser.ts`), and a
  wildcard names them all.
- A package of a JS workspace is test code, every file of it, when other packages of the workspace name it in
  `devDependencies`, none names it in `dependencies`, `peerDependencies` or `optionalDependencies`, and the files
  that import it by its name are all test code. A dev dependency alone says too little: an app bundled into another
  (a desktop shell's web app) and a build tool are dev dependencies too, and code imports them.

Every doubt is answered code, since calling public code test code hides its smells: an import whose module can't be
resolved (a tsconfig alias, a package's own name) but whose last segment has the file's stem counts as one more
importer, as does a file with no tree here to read that names the stem after a slash or a quote: a Vue, Svelte,
Astro, HTML or MDX page, or what runs a script (a CI workflow, a shell script, a Makefile, a Dockerfile, a package.json
script); a declaration file, and a file under a folder a framework routes by its path (`pages`, `app`,
`routes`), is code. A relative module is resolved as TypeScript does: with each TS/JS extension, then as a folder's
`index`, and a `.js` one also as the TS file of the same stem.

`broom stats` asks about every file, so the imports of the whole repo are read in one pass, on the first question
that needs them: one batched ast-grep run, each module resolved once, and a lookup per question after that.
"""

from __future__ import annotations

import posixpath
from concurrent.futures import ThreadPoolExecutor
from itertools import chain
from pathlib import Path
from typing import Dict, Iterable, Iterator, List, Optional, Set, Tuple

from .codelines import BATCH
from .dependencies import is_workspace_root
from .gitutil import git
from .reading import TOOL_TIMEOUT
from .state import read_jsonc
from .syntax import Rules, matches
from .toolchain import JS_EXTS, find_up

JS_IMPORTS = Rules(only="^(ts|tsx|js)-import-source$")  # ts-imports.yml, js-imports.yml
JS_GLOBS = [f"*{ext}" for ext in sorted(JS_EXTS)]
# Files that load or run TS/JS with no syntax tree here: pages, and what runs a script (CI, shells, make, docker, npm)
OTHER_GLOBS = ["*.vue", "*.svelte", "*.astro", "*.html", "*.htm", "*.mdx", ".github/workflows/*.yml",
               ".github/workflows/*.yaml", "*.sh", "*Makefile", "*Dockerfile", "*package.json"]
ENTRY_KEYS = ("main", "module", "types", "typings", "browser", "bin", "exports", "imports")
SHIPPED = ("dependencies", "peerDependencies", "optionalDependencies")
ROUTED = {"pages", "app", "routes"}  # folders whose files a framework serves by their path, imported by none
JS_LIKE = {".js": (".ts", ".tsx"), ".jsx": (".tsx",), ".mjs": (".mts",), ".cjs": (".cts",)}
MANIFEST = "package.json"
Importers = Tuple[List[str], Iterable[str]]  # the files that import a file, and those that may: each must be test code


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


class ImportIndex:
    """Who imports each TS/JS file of a repo, read in one pass: one batched ast-grep run over every TS/JS file, each
    relative module resolved once. `found` maps a file to the files that import it; `guesses` maps a stem to the
    files that import a module of that stem that resolves to no TS/JS file (an alias, a package's own name);
    `by_package` maps a package's name to the files that import it or a module of it by that name."""

    def __init__(self, repo: Path) -> None:
        self.repo = repo
        self.found: Dict[str, Set[str]] = {}
        self.guesses: Dict[str, Set[str]] = {}
        self.by_package: Dict[str, Set[str]] = {}
        self.pages: Optional[List[Tuple[str, str]]] = None
        files = listed(repo, JS_GLOBS)
        self.files = set(files)
        batches = [files[start:start + BATCH] for start in range(0, len(files), BATCH)]
        with ThreadPoolExecutor(max(1, len(batches))) as pool:
            read = list(pool.map(lambda batch: matches(repo, batch, [], TOOL_TIMEOUT, JS_IMPORTS), batches))
        for m in chain.from_iterable(read):
            literal = m.caught.get("TEXT", "")[1:-1]  # without its quotes or backticks
            if "${" not in literal:
                self.add(m.file, literal)

    def add(self, importer: str, spec: str) -> None:
        """Record that `importer` names the module `spec`."""
        hits = candidates(spec, importer) & self.files if spec.startswith(".") else set()
        for target in hits:
            self.found.setdefault(target, set()).add(importer)
        if not hits:
            self.guesses.setdefault(stem(spec.rstrip("/")), set()).add(importer)
        if not spec.startswith((".", "/")):
            self.by_package.setdefault(package_of(spec), set()).add(importer)

    def naming_pages(self, terms: List[str]) -> Iterator[str]:
        """The files of OTHER_GLOBS whose text names one of `terms` as a file: after a slash or a quote. Each such
        file is read once a run, and only when a file's judgement comes to them."""
        if self.pages is None:
            self.pages = [(rel, read_text(self.repo / rel)) for rel in listed(self.repo, OTHER_GLOBS)]
        marks = [lead + t for t in terms for lead in "/\"'"]
        return (rel for rel, text in self.pages if any(mark in text for mark in marks))


def package_of(spec: str) -> str:
    """The package a bare module names: its first segment, or its first two for a scoped one (`@scope/name/x`)."""
    parts = spec.split("/")
    return "/".join(parts[:2] if spec.startswith("@") else parts[:1])


def listed(repo: Path, globs: List[str]) -> List[str]:
    """The files of the repo matching `globs`, relative to it, as git lists them: what .gitignore leaves out is out."""
    listing = git(["ls-files", "--cached", "--others", "--exclude-standard", "--", *globs], repo)
    return [rel for rel in (listing or "").splitlines() if rel]


def read_text(path: Path) -> str:
    """The text of the file at `path`; empty when it can't be read."""
    try:
        return path.read_text(errors="replace")
    except OSError:
        return ""


class JsUse:
    """What a TS/JS file's users say about it, read once a run: the import index, and each package.json."""

    def __init__(self, repo: Path) -> None:
        self.repo = repo
        self.index: Optional[ImportIndex] = None
        self.manifests: Dict[Path, dict] = {}
        self.members: Optional[List[Path]] = None
        self.packages: Dict[Path, bool] = {}
        self.folders: Dict[str, Optional[Path]] = {}  # each folder's nearest package.json

    def manifest(self, path: Path) -> dict:
        """The package.json at `path`, read once."""
        if path not in self.manifests:
            self.manifests[path] = read_jsonc(path)
        return self.manifests[path]

    def nearest(self, rel: str) -> Optional[Path]:
        """The package.json nearest the file `rel`, at or above its folder within the repo, found once a folder."""
        folder = posixpath.dirname(rel)
        if folder not in self.folders:
            self.folders[folder] = find_up(self.repo / folder, [MANIFEST], self.repo)
        return self.folders[folder]

    def importers(self, rel: str) -> Importers:
        """The files that import `rel`, and those that may (see the module's doc), the pages last and read only when
        asked for; nothing for a file its package names as an entry, or that is code by its place."""
        parts = rel.split("/")
        name = stem(rel)
        if not name or ".d." in parts[-1] or ROUTED & set(parts[:-1]) or self.entry(rel, name):
            return [], []
        index = self.indexed()
        terms = [name, parts[-2]] if name == "index" and len(parts) > 1 else [name]
        found = sorted(index.found.get(rel, set()) - {rel})
        guessed = set().union(*(index.guesses.get(t, set()) for t in terms)) - set(found) - {rel}
        return found, chain(sorted(guessed), index.naming_pages(terms))

    def indexed(self) -> ImportIndex:
        """The repo's import index, read on the first question that needs it."""
        if self.index is None:
            self.index = ImportIndex(self.repo)
        return self.index

    def entry(self, rel: str, name: str) -> bool:
        """Whether the nearest package.json names `rel` as an entry, by its stem, or by a wildcard."""
        pkg = self.nearest(rel)
        data = self.manifest(pkg) if pkg else {}
        named = {stem(s) for key in ENTRY_KEYS for s in strings(data.get(key))}
        return name in named or any("*" in s for s in named)

    def dev_package(self, rel: str) -> Optional[Path]:
        """The package.json of the workspace package `rel` belongs to, when other packages name that package only as a
        dev dependency; None otherwise."""
        pkg = self.nearest(rel)
        if pkg is None:
            return None
        if pkg not in self.packages:
            self.packages[pkg] = self.dev_only(pkg)
        return pkg if self.packages[pkg] else None

    def package_importers(self, pkg: Path) -> Importers:
        """The files outside the package of the package.json `pkg` that import it by its name."""
        name = self.manifest(pkg).get("name")
        inside = pkg.parent.relative_to(self.repo).as_posix() + "/"
        users = self.indexed().by_package.get(name, set()) if isinstance(name, str) else set()
        return sorted(rel for rel in users if not rel.startswith(inside)), []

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
            self.members = [self.repo / rel for rel in listed(self.repo, [f"*{MANIFEST}"])
                            if rel.rsplit("/", 1)[-1] == MANIFEST and "node_modules" not in rel.split("/")]
        return [m for m in self.members if m.parent == root or root in m.parents]


def deps(data: dict, key: str) -> dict:
    """The table `key` of a package.json, or {} when it isn't one."""
    table = data.get(key)
    return table if isinstance(table, dict) else {}
