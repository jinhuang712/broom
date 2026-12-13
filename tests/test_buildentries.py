"""A code file a build config names as an entry point is used: a bundler config names it by a path its own code
completes, and a tsconfig names it one by one. What it imports is used too, and a file nothing names stays dead. Sample
code is a list of lines, so that none of it stands in this file as code of its own."""

from __future__ import annotations

import json
import shutil
import unittest

from support import BroomCase

from broom.buildentries import Scripts, build_entries
from broom.maintained import Maintained

JS = "console.log(1);\n"
TOOLS = shutil.which("ast-grep")
WEBPACK = ("const bridge = process.env.ALT ? './bridge.alt' : './bridge.main';",
           "function page(name, entry) {",
           "  return { name, target: 'web', entry: { [name]: `./src/${entry}` }, resolve: { alias: { bridge } } };",
           "}", "// page('old', 'gone.tsx')", "module.exports = [page('panel', 'panel.tsx'), page('dup', 'dup.ts')];")


def lines(*rows: str) -> str:
    return "\n".join(rows) + "\n"


class ScriptsTest(unittest.TestCase):
    def test_a_path_names_the_script_at_it_or_the_one_below_the_folder_that_ends_so(self) -> None:
        s = Scripts(["web/src/panel.tsx", "web/src/bridge.main.ts", "web/a/dup.ts", "web/b/dup.ts", "web/index.ts",
                     "web/x/index.ts", "src/up.ts", "web/web.ts"])
        named = {p: s.completed(p, "web") for p in ("panel.tsx", "./bridge.main", "dup.ts", "./index", "../src/up.ts",
                                                    "up.ts", "web", "src/panel")}
        self.assertEqual(named, {"panel.tsx": "web/src/panel.tsx", "./bridge.main": "web/src/bridge.main.ts",
                                 "dup.ts": None, "./index": "web/index.ts", "../src/up.ts": None, "up.ts": None,
                                 "web": None, "src/panel": "web/src/panel.tsx"})


@unittest.skipUnless(TOOLS, "ast-grep missing")
class BuildEntriesTest(BroomCase):
    def test_a_bundler_config_and_a_tsconfig_name_their_entries(self) -> None:
        tsconfig = lines("{", "  // the plugin is built from one file", '  "files": ["types/one.ts"],',
                         '  "include": ["main.ts", "src", "lib/**/*.ts",],', "}")
        r = self.repo({"web/webpack.config.js": lines(*WEBPACK), "web/src/panel.tsx": JS, "web/src/gone.tsx": JS,
                       "web/src/bridge.main.ts": JS, "web/src/bridge.alt.ts": JS, "web/src/a/dup.ts": JS,
                       "web/src/b/dup.ts": JS, "web/tool.js": lines("const p = 'panel.tsx';"),
                       "plug/tsconfig.json": tsconfig, "plug/main.ts": JS, "plug/types/one.ts": JS, "plug/src/x.ts": JS,
                       "plug/lib/y.ts": JS})
        notes: list = []
        self.assertEqual(build_entries(r, Maintained(r), [], notes),
                         ["plug/main.ts", "plug/types/one.ts", "web/src/bridge.alt.ts", "web/src/bridge.main.ts",
                          "web/src/panel.tsx"])
        self.assertEqual(notes, [])

    @unittest.skipUnless(shutil.which("jscpd"), "jscpd missing")
    def test_an_entry_a_config_names_and_what_it_imports_are_used_and_the_rest_is_still_dead(self) -> None:
        r = self.repo({"web/webpack.config.js": lines(*WEBPACK), "web/package.json": '{"name": "web"}\n',
                       "web/src/panel.tsx": "import { h } from './helper';\nconsole.log(h);\n",
                       "web/src/helper.ts": "export const h = 1;\n", "web/src/bridge.main.ts": JS,
                       "web/src/bridge.alt.ts": JS, "web/src/lost.ts": JS})
        out = self.cli(r, "smells", "--only", "dead_code", "--json")
        self.assertEqual(out.returncode, 0, out.stderr)
        dead = [(s["file"], s["text"]) for s in json.loads(out.stdout)["smells"]]
        self.assertEqual(dead, [("web/src/lost.ts", "this file is never used outside tests")])


if __name__ == "__main__":
    unittest.main()
