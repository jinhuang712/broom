"""The scripts an HTML page loads: what `<script src>` names in a page anywhere in the repo. jscpd follows imports, and
of the pages only the root `index.html`, so it calls a script that another page loads dead, and every file that only
such a script imports; broom gives it to jscpd as an entry point instead.

The pages are read with the standard library's HTML parser, so a `src` in a comment or in another tag is never taken
for one. A `src` is read from the folder of its page; one that starts with `/` is read from the root the site is
served from, which is the page's folder or one above it, the nearest that holds the file. A URL with a scheme or a
host names no file here, and a file that isn't there is left out.
"""

from __future__ import annotations

import os
from html.parser import HTMLParser
from pathlib import Path
from typing import List, Optional, Set
from urllib.parse import urlsplit

from .embeds import CODE, relative
from .gitutil import git
from .maintained import Maintained

PAGES = ("*.html", "*.htm")


class ScriptSources(HTMLParser):
    """Collects the `src` of each `<script>` tag of a page, in the order they come."""

    def __init__(self) -> None:
        super().__init__()
        self.sources: List[str] = []

    def handle_starttag(self, tag: str, attrs: list) -> None:
        """Keep the `src` of a script tag; the parser gives tag and attribute names in lower case."""
        if tag == "script":
            self.sources += [value for name, value in attrs if name == "src" and value]


def sources_of(text: str) -> List[str]:
    """The `src` of each script tag in the page `text`; a page that doesn't parse cleanly gives what came before."""
    parser = ScriptSources()
    try:
        parser.feed(text)
        parser.close()
    except (AssertionError, ValueError):  # the parser's own errors on broken markup
        pass
    return parser.sources


def script_file(repo: Path, page: Path, src: str) -> Optional[Path]:
    """The file the `src` of a script on `page` names in the repo, or None: a URL with a scheme or a host, or no file."""
    parts = urlsplit(src)
    if parts.scheme or parts.netloc or not parts.path:
        return None
    if not parts.path.startswith("/"):
        candidates = [page.parent / parts.path]
    else:  # from the root the site is served from: the page's folder or one above it, up to the repo
        folders = [page.parent, *page.parent.parents]
        candidates = [f / parts.path.lstrip("/") for f in folders[:folders.index(repo) + 1]] if repo in folders else []
    return next((Path(os.path.normpath(c)) for c in candidates if c.is_file()), None)


def page_scripts(repo: Path, keep: Maintained, skip_dirs: List[str]) -> List[str]:
    """The files of the repo, relative to it, that an HTML page outside `skip_dirs` loads and jscpd reads: JavaScript
    and TypeScript. git lists the pages, so what .gitignore leaves out is left out, as jscpd does."""
    listing = git(["ls-files", "-z", "--cached", "--others", "--exclude-standard", "--", *PAGES], repo)
    skip = set(skip_dirs)
    root = repo.resolve()
    found: Set[str] = set()
    for rel in (listing or "").split("\0"):
        if not rel or not keep(rel) or skip & set(rel.split("/")[:-1]):
            continue
        try:
            text = (root / rel).read_text(errors="replace")
        except OSError:
            continue
        for src in sources_of(text):
            f = script_file(root, root / rel, src)
            name = relative(f, root) if f and f.name.endswith(CODE) else None
            if name:
                found.add(name)
    return sorted(found)
