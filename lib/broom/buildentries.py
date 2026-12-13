"""The code files a build config names as its entry points, which jscpd follows no further than the config itself:

- A bundler config, a file whose name jscpd takes for one (`webpack.config.js`, `vite.config.ts`, `rollup.prod.mjs`),
  names an entry by a path its own code completes: a folder a helper joins in front (`page('panel', 'panel.tsx')` for
  `./src/panel.tsx`), or an extension the bundler's resolver adds (`'./bridge.main'` for `bridge.main.ts`, which a
  module-replacement plugin picks at build time). A string in one names the code file at that path from the config's
  folder, with or without a code extension added, or else the one code file below that folder whose path ends so.
- A tsconfig.json or jsconfig.json names the files a project is built from one by one in `files`, and in `include`
  without a wildcard. A folder or a glob there is a set the compiler checks, which says nothing of whether a file in it
  is used.

jscpd calls such a file dead, and every file only such a file imports; broom gives it to jscpd as an entry point
instead. The strings are read from the syntax tree (`config-paths.yml`), so one in a comment is never taken for a path,
and an import's own path is left out, since jscpd follows imports itself. A word with neither a `.` nor a `/`, such as
`'web'` or `'production'`, is no path, and a string several files end with names none of them.
"""

from __future__ import annotations

import os
import posixpath
from pathlib import Path
from typing import Dict, List, Optional, Set

from .codelines import BATCH
from .embeds import CODE, relative
from .maintained import Maintained
from .reading import TOOL_TIMEOUT
from .state import read_jsonc
from .syntax import Rules, matches

RULES = Rules(only="^config-path-")  # config-paths.yml
SCRIPTS = tuple(ext for ext in CODE if ext != ".py")  # what a bundler bundles and a tsconfig builds
BUNDLERS = {"webpack", "rollup", "vite", "esbuild", "rspack"}  # jscpd's names for a config without `.config.`
PROJECTS = ("tsconfig", "jsconfig")
CONFIG_PARTS = 3  # the dotted parts a config's name has at least: `<name>.config.<ext>`
WILDCARDS = "*?[{"


def build_entries(repo: Path, keep: Maintained, skip_dirs: List[str], notes: List[str]) -> List[str]:
    """The code files of the repo, relative to it, that a bundler config or a tsconfig outside `skip_dirs` names as an
    entry point. A missing ast-grep reads no bundler config, with its note."""
    root = repo.resolve()
    files = keep.listed([f"*{ext}" for ext in SCRIPTS] + [f"*{name}*.json" for name in PROJECTS], skip_dirs)
    scripts = Scripts([rel for rel in files if rel.endswith(SCRIPTS)])
    found = set(project_files(root, [rel for rel in files if project_config(rel)]))
    configs = [rel for rel in scripts.rels if bundler_config(rel)]
    for start in range(0, len(configs), BATCH):
        for m in matches(root, configs[start:start + BATCH], notes, TOOL_TIMEOUT, RULES):
            name = scripts.completed(m.caught.get("PATH", ""), posixpath.dirname(m.file))
            if name and name != m.file:
                found.add(name)
    return sorted(found)


def bundler_config(rel: str) -> bool:
    """Whether the script `rel` is a file jscpd takes for a bundler's or a tool's config: `<name>.config.<ext>`, or
    `<bundler>.<anything>.<ext>`."""
    parts = posixpath.basename(rel).split(".")
    return len(parts) >= CONFIG_PARTS and (parts[-2] == "config" or parts[0] in BUNDLERS)


def project_config(rel: str) -> bool:
    """Whether `rel` is a tsconfig.json or jsconfig.json, under its plain name or a variant such as
    `tsconfig.build.json`."""
    name = posixpath.basename(rel)
    return name.endswith(".json") and name.startswith(PROJECTS)


def project_files(root: Path, configs: List[str]) -> List[str]:
    """The code files that the tsconfig and jsconfig files `configs` name one by one, in `files` or in `include`
    without a wildcard, each read from its config's folder."""
    out: Set[str] = set()
    for rel in configs:
        cfg = read_jsonc(root / rel)
        named = [p for key in ("files", "include") if isinstance(cfg.get(key), list) for p in cfg[key]]
        for path in named:
            if not isinstance(path, str) or not path.endswith(SCRIPTS) or any(c in path for c in WILDCARDS):
                continue
            f = Path(os.path.normpath(root / posixpath.dirname(rel) / path))
            name = relative(f, root) if f.is_file() else None
            if name:
                out.add(name)
    return sorted(out)


class Scripts:
    """The repo's scripts, relative to it, looked up by the name of the file."""

    def __init__(self, rels: List[str]) -> None:
        self.rels = rels
        self.by_name: Dict[str, List[str]] = {}
        for rel in rels:
            self.by_name.setdefault(posixpath.basename(rel), []).append(rel)

    def completed(self, path: str, folder: str) -> Optional[str]:
        """The script a string in a bundler config in `folder` names: the one at `path` from that folder, as it is or
        with a code extension added, or else the one script below the folder whose path ends so. None when the string
        is no path, or names no script or several."""
        if "." not in path and "/" not in path:
            return None
        name = posixpath.normpath(path)
        if name.startswith(("/", "..")):
            return None
        under = f"{folder}/" if folder else ""
        tails = [name, *(name + ext for ext in SCRIPTS)]
        for tail in tails:
            if under + tail in self.by_name.get(posixpath.basename(tail), []):
                return under + tail
        ends = {rel for tail in tails for rel in self.by_name.get(posixpath.basename(tail), [])
                if rel.startswith(under) and f"/{rel[len(under):]}".endswith(f"/{tail}")}
        return ends.pop() if len(ends) == 1 else None
