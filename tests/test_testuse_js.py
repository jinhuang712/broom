"""Test code is what only tests use (decision test-code-by-use). In TS/JS, a file that only test files import is test
code, and so is one only such a helper imports, unless its package.json names it as an entry; a public module the
repo's tests alone import is the risk, so every doubt is code. A workspace package other packages name only as a dev
dependency, and only tests import, is test code, every file of it. Sample code is a list of lines, so that none of it
stands in this file as code of its own."""

from __future__ import annotations

import json
import shutil
import unittest

from support import BroomCase

from broom.smells import find_smells
from broom.testcode import TestCode

TOOLS = shutil.which("ast-grep")
LINT = all(shutil.which(t) for t in ("ast-grep", "oxlint", "jscpd"))


def lines(*rows: str) -> str:
    return "\n".join(rows) + "\n"


def importing(*specs: str) -> str:
    """A TS file that imports each module of `specs` and exports one function."""
    return lines(*(f"import * as m{i} from '{s}';" for i, s in enumerate(specs)),
                 "export function f(): number {", "  return 1;", "}")


def manifest(**fields: object) -> str:
    return json.dumps(fields, indent=2) + "\n"


@unittest.skipUnless(TOOLS, "ast-grep missing")
class FileTest(BroomCase):
    def js_repo(self, extra: dict = None) -> TestCode:
        r = self.repo({
            "package.json": manifest(name="lib", main="./dist/lib.js", exports={".": "./dist/lib.js",
                                                                                     "./parser": "./dist/parser.js"},
                                     imports={"#runtime": {"node": "./src/runtime.node.ts"}}),
            "src/runtime.node.ts": importing(),
            "src/c.test.ts": importing("./runtime.node"),
            "src/lib.ts": importing("./shared"),
            "src/parser.ts": importing(),
            "src/shared.ts": importing(),
            "src/test-utils.ts": importing("./fixtures.js"),
            "src/fixtures.ts": importing(),
            "src/unused.ts": importing(),
            "src/helpers/index.ts": importing(),
            "src/a.test.ts": importing("./test-utils", "./shared", "./parser", "./helpers"),
            "src/b.spec.ts": importing("./test-utils"),
            "src/notes.ts": lines("// import './unused' is named in a comment only", "export const x = 1;"),
            **(extra or {}),
        })
        return TestCode(r)

    def test_a_file_only_tests_import_is_test_code_and_so_is_what_only_it_imports(self) -> None:
        is_test = self.js_repo()
        self.assertTrue(is_test("src/test-utils.ts"), "only a.test.ts and b.spec.ts import it")
        self.assertTrue(is_test("src/fixtures.ts"), "only the helper imports it, as ./fixtures.js")
        self.assertTrue(is_test("src/helpers/index.ts"), "a.test.ts imports its folder")

    def test_a_file_code_imports_an_entry_and_an_unused_one_are_not(self) -> None:
        is_test = self.js_repo()
        self.assertFalse(is_test("src/shared.ts"), "lib.ts imports it too")
        self.assertFalse(is_test("src/parser.ts"), "exports names it, as the built ./dist/parser.js")
        self.assertFalse(is_test("src/lib.ts"), "main names it")
        self.assertFalse(is_test("src/runtime.node.ts"), "imports names it, for code to import as #runtime")
        self.assertFalse(is_test("src/unused.ts"), "nothing imports it, a comment aside: unused, not test code")

    def test_an_alias_of_the_same_stem_in_code_is_taken_for_an_import(self) -> None:
        is_test = self.js_repo({"src/app.ts": importing("@/test-utils")})
        self.assertFalse(is_test("src/test-utils.ts"), "app.ts may import it through a tsconfig alias")
        self.assertFalse(is_test("src/fixtures.ts"), "only test-utils.ts imports it, and that is code now")

    def test_a_page_that_names_it_is_taken_for_an_importer(self) -> None:
        page = lines("<script setup lang=\"ts\">", "import { f } from './test-utils';", "</script>")
        self.assertFalse(self.js_repo({"src/View.vue": page})("src/test-utils.ts"))

    def test_a_script_a_workflow_or_a_package_script_runs_is_code(self) -> None:
        step = lines("steps:", "  - uses: actions/github-script@v7", "    with:",
                     "      script: require('./scripts/check-policy.js')(github)")
        scripts = {"scripts/check-policy.js": importing(), "scripts/check-policy.test.js": importing("./check-policy"),
                   "tools/release.js": importing(), "tools/release.test.js": importing("./release")}
        self.assertTrue(self.js_repo(scripts)("scripts/check-policy.js"), "only its test imports it")
        self.assertFalse(self.js_repo({**scripts, ".github/workflows/policy.yml": step})("scripts/check-policy.js"))
        package = '{"name": "x", "scripts": {"release": "node tools/release.js"}}\n'
        self.assertFalse(self.js_repo({**scripts, "tools/package.json": package})("tools/release.js"))

    def test_a_cycle_of_helpers_ends(self) -> None:
        is_test = self.js_repo({"src/a.ts": importing("./b"), "src/b.ts": importing("./a"),
                                "src/c.test.ts": importing("./a")})
        self.assertFalse(is_test("src/b.ts"), "a.ts imports it, and a.ts is met again in the cycle")


@unittest.skipUnless(TOOLS, "ast-grep missing")
class WorkspaceTest(BroomCase):
    def workspace(self, app_deps: dict) -> TestCode:
        r = self.repo({
            "package.json": manifest(name="root", private=True, workspaces=["packages/*"],
                                     devDependencies={"tools": "*"}),
            "packages/testkit/package.json": manifest(name="testkit", main="./dist/index.js"),
            "packages/testkit/src/index.ts": importing("./render"),
            "packages/testkit/src/render.ts": importing(),
            "packages/tools/package.json": manifest(name="tools"),
            "packages/tools/src/build.ts": importing(),
            "packages/app/package.json": manifest(name="app", **app_deps),
            "packages/app/src/main.ts": importing(),
            "packages/web/package.json": manifest(name="web", devDependencies={"testkit": "workspace:*",
                                                                                 "ui": "workspace:*"}),
            "packages/web/src/web.ts": importing("ui/button"),
            "packages/web/src/web.test.ts": importing("testkit"),
            "packages/ui/package.json": manifest(name="ui"),
            "packages/ui/src/button.ts": importing(),
        })
        return TestCode(r)

    def test_a_package_others_name_only_in_dev_dependencies_is_test_code(self) -> None:
        is_test = self.workspace({"devDependencies": {"testkit": "workspace:*"}})
        self.assertTrue(is_test("packages/testkit/src/index.ts"), "main names it, but the package is test code")
        self.assertTrue(is_test("packages/testkit/src/render.ts"))
        self.assertFalse(is_test("packages/tools/src/build.ts"), "only the root names it, as its own dev tool")
        self.assertFalse(is_test("packages/app/src/main.ts"), "no package names it")
        self.assertFalse(is_test("packages/ui/src/button.ts"), "a dev dependency web.ts imports: bundled, not a test's")

    def test_a_package_one_ships_with_is_not(self) -> None:
        is_test = self.workspace({"dependencies": {"testkit": "workspace:*"}})
        self.assertFalse(is_test("packages/testkit/src/render.ts"), "app depends on it")


@unittest.skipUnless(LINT, "ast-grep, oxlint or jscpd missing")
class SmellsTest(BroomCase):
    def test_a_helper_owes_no_doc_no_test_and_is_not_dead(self) -> None:
        r = self.repo({"package.json": manifest(name="m", main="./dist/index.js"),
                       "src/index.ts": lines("/** One. */", "export function one(): number {", "  return 1;", "}"),
                       "src/index.test.ts": lines("import { one } from './index';", "import { seven } from './fake';",
                                                  "test('one', () => { expect(one() + seven()).toBe(8); });")})
        helper = lines("export function seven(): number {", "  return 7 * 7 * 7 - 336;", "}",
                       *(f"export function g{i}(): number {{ return {i} * 3; }}" for i in range(30)))
        (r / "src/fake.ts").write_text(helper)
        found, _ = find_smells(r, [r / "src/fake.ts"], "HEAD")
        self.assertEqual([(s.metric, s.level) for s in found if s.metric in ("missing_docs", "magic_numbers",
                                                                              "untested_file", "dead_code")], [])


if __name__ == "__main__":
    unittest.main()
