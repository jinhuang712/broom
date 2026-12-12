"""Test code is what only tests use (decision test-code-by-use), besides what its path says (testrot.TEST_FILE). In Go,
an `internal/` package that only `_test.go` files import is test code, and so is one that only such a helper imports;
a package outside `internal/` may be a library's public API, and one nothing imports is unused, not test code. Sample
code is a list of lines, so that none of it stands in this file as code of its own."""

from __future__ import annotations

import json
import shutil
import unittest

from support import HAS_GO, BroomCase

from broom.smells import find_smells
from broom.testcode import TestCode

GO_MOD = "module example.com/m\n\ngo 1.22\n"
TOOLS = shutil.which("ast-grep")


def lines(*rows: str) -> str:
    return "\n".join(rows) + "\n"


def go_file(package: str, *imports: str, body: str = "func F() int { return 1 }") -> str:
    """A Go file of `package` that imports `imports` and uses each, so that it builds."""
    uses = "".join(f"\nvar _ = {path.rsplit('/', 1)[-1]}.F" for path in imports)
    block = "import (\n" + "".join(f'\t"{path}"\n' for path in imports) + ")\n" if imports else ""
    return lines(f"package {package}", "", block, body) + uses + "\n"


@unittest.skipUnless(TOOLS, "ast-grep missing")
class GoTest(BroomCase):
    def go_repo(self) -> TestCode:
        r = self.repo({
            "go.mod": GO_MOD,
            "internal/testutil/fake.go": go_file("testutil", "example.com/m/internal/deeper"),
            "internal/deeper/d.go": go_file("deeper"),
            "internal/shared/s.go": go_file("shared"),
            "internal/unused/u.go": go_file("unused"),
            "pkg/lib/lib.go": go_file("lib"),
            "a/a.go": go_file("a", "example.com/m/internal/shared",
                              body='// "example.com/m/internal/testutil" is named in a comment only.\n'
                                   "func F() int { return 1 }"),
            "a/a_test.go": go_file("a", "example.com/m/internal/testutil", "example.com/m/internal/shared",
                                   "example.com/m/pkg/lib"),
        })
        return TestCode(r)

    def test_an_internal_package_only_tests_import_is_test_code_and_so_is_what_only_it_imports(self) -> None:
        is_test = self.go_repo()
        self.assertTrue(is_test("internal/testutil/fake.go"), "only a_test.go imports it; a comment names it too")
        self.assertTrue(is_test("internal/deeper/d.go"), "only the helper imports it")
        self.assertTrue(is_test("a/a_test.go"), "its path says so")

    def test_a_package_code_imports_a_public_one_and_an_unused_one_are_not(self) -> None:
        is_test = self.go_repo()
        self.assertFalse(is_test("internal/shared/s.go"), "a.go imports it too")
        self.assertFalse(is_test("pkg/lib/lib.go"), "outside internal/ it may be a library's public API")
        self.assertFalse(is_test("internal/unused/u.go"), "nothing imports it: unused, not test code")
        self.assertFalse(is_test("a/a.go"))

    def test_stats_counts_a_helper_as_test_lines(self) -> None:
        r = self.go_repo().repo
        done = self.cli(r, "stats", "--json")
        self.assertEqual(done.returncode, 0, done.stderr)
        tests = json.loads(done.stdout)["tests"]
        self.assertEqual((tests["files"], tests["untested"]["of"]), (3, 4),
                         "a_test.go and the two helper files are tests; a.go, shared, unused and lib are code")

    @unittest.skipUnless(HAS_GO, "go or golangci-lint missing")
    def test_a_helper_owes_no_doc_comment_and_no_test_of_its_own(self) -> None:
        r = self.repo({"go.mod": GO_MOD, "a/a.go": go_file("a"),
                       "a/a_test.go": go_file("a", "example.com/m/internal/testutil")})
        helper = go_file("testutil", body="func F() int { return 1 }\n\nfunc Seven() int { return 7 * 7 * 7 }\n"
                         + "".join(f"\nfunc G{i}() int {{ return {i} }}\n" for i in range(30)))
        (r / "internal/testutil").mkdir(parents=True)
        (r / "internal/testutil/fake.go").write_text(helper)
        found, _ = find_smells(r, [r / "internal/testutil/fake.go"], "HEAD")
        self.assertEqual([(s.metric, s.level) for s in found if s.metric in ("missing_docs", "magic_numbers",
                                                                              "untested_file")], [])


if __name__ == "__main__":
    unittest.main()
