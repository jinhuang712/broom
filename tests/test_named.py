"""A code file that other code names by path in a string, such as a script it runs, is used: it is no dead code, nor is
what it imports. An import's own path is not such a name, so a file only dead code imports stays dead, and a string in
a test names nothing, since a file only tests use is dead too. Sample code is a list of lines, so that none of it
stands in this file as code of its own."""

from __future__ import annotations

import json
import shutil
import unittest

from support import BroomCase

from broom.maintained import Maintained
from broom.named import named_in_code

JS = "console.log(1);\n"
TOOLS = shutil.which("ast-grep")


def lines(*rows: str) -> str:
    return "\n".join(rows) + "\n"


@unittest.skipUnless(TOOLS, "ast-grep missing")
class NamedTest(BroomCase):
    def test_a_path_in_a_string_names_a_file_from_its_folder_or_the_repo(self) -> None:
        py = lines("import subprocess", 'subprocess.run(["node", "j/sub.js"])', 'subprocess.run(["python3", "near.py"])',
                   'MISSING = "gone.js"', 'SELF = "tool/run.py"')
        ts = lines('import a from "./imp.js";', 'export * from "./re.js";', 'const r = require("./req.js");',
                   'const d = import("./dyn.js");', 'spawn("node", ["./worker.ts"]);')
        r = self.repo({"tool/run.py": py, "j/sub.js": JS, "tool/near.py": "X = 1\n", "web/main.ts": ts,
                       "web/imp.js": JS, "web/re.js": JS, "web/req.js": JS, "web/dyn.js": JS, "web/worker.ts": JS,
                       "tests/test_x.py": lines('FIXTURE = "web/fixture.js"'), "web/fixture.js": JS})
        notes: list = []
        self.assertEqual(named_in_code(r, Maintained(r), [], notes), ["j/sub.js", "tool/near.py", "web/worker.ts"])
        self.assertEqual(notes, [])

    @unittest.skipUnless(shutil.which("jscpd"), "jscpd missing")
    def test_a_script_code_runs_and_what_it_imports_are_used_and_the_rest_is_still_dead(self) -> None:
        r = self.repo({"main.py": lines("import subprocess", 'subprocess.run(["node", "scripts/job.js"])'),
                       "scripts/job.js": "import { h } from './helper.js';\nconsole.log(h);\n",
                       "scripts/helper.js": "export const h = 1;\n", "lost.js": JS})
        out = self.cli(r, "smells", "--only", "dead_code", "--json")
        self.assertEqual(out.returncode, 0, out.stderr)
        dead = [(s["file"], s["text"]) for s in json.loads(out.stdout)["smells"]]
        self.assertEqual(dead, [("lost.js", "this file is never used outside tests")])


if __name__ == "__main__":
    unittest.main()
