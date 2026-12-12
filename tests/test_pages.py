"""A script an HTML page loads is used: what `<script src>` names in a page anywhere in the repo is no dead code, nor is
what it imports. jscpd follows the root `index.html` alone. Sample pages and code are lists of lines, so that none of
it stands in this file as code of its own."""

from __future__ import annotations

import json
import shutil
import unittest

from support import BroomCase

from broom.maintained import Maintained
from broom.pages import page_scripts

JS = "console.log(1);\n"
TOOLS = shutil.which("jscpd")


def lines(*rows: str) -> str:
    return "\n".join(rows) + "\n"


class PageScriptsTest(BroomCase):
    def test_a_page_names_its_scripts_from_its_folder_and_a_leading_slash_from_a_folder_above(self) -> None:
        page = lines("<!doctype html>", "<SCRIPT SRC='app.js'></SCRIPT>", '<script src="./lib/x.mjs?v=2#top"></script>',
                     '<script type="module" src="/src/main.ts"></script>', '<script src="/shared/s.js"></script>',
                     '<script src="https://cdn.example.com/y.js"></script>', '<script src="//cdn.example.com/z.js"></script>',
                     '<script src="missing.js"></script>', "<script>inline()</script>", '<img src="pic.js">')
        r = self.repo({"web/page.html": page, "web/app.js": JS, "web/lib/x.mjs": JS, "web/src/main.ts": JS,
                       "shared/s.js": JS, "web/pic.js": JS, "node_modules/p/a.html": '<script src="b.js"></script>\n',
                       "node_modules/p/b.js": JS})
        self.assertEqual(page_scripts(r, Maintained(r), ["node_modules"]),
                         ["shared/s.js", "web/app.js", "web/lib/x.mjs", "web/src/main.ts"])

    def test_a_page_that_does_not_parse_cleanly_still_names_what_it_can(self) -> None:
        r = self.repo({"a.htm": "<p><script src=a.js></script><div <b>\n", "a.js": JS})
        self.assertEqual(page_scripts(r, Maintained(r), []), ["a.js"])


class DeadCodeTest(BroomCase):
    @unittest.skipUnless(TOOLS, "jscpd missing")
    def test_a_script_a_page_loads_and_what_it_imports_are_used_and_the_rest_is_still_dead(self) -> None:
        r = self.repo({"web/page.html": lines('<script type="module" src="page.js"></script>'),
                       "web/page.js": "import { h } from './helper.js';\nconsole.log(h);\n",
                       "web/helper.js": "export const h = 1;\n", "lost.js": JS})
        out = self.cli(r, "smells", "--only", "dead_code", "--json")
        self.assertEqual(out.returncode, 0, out.stderr)
        dead = [(s["file"], s["text"]) for s in json.loads(out.stdout)["smells"]]
        self.assertEqual(dead, [("lost.js", "this file is never used outside tests")])


if __name__ == "__main__":
    unittest.main()
