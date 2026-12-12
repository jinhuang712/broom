"""Test code by use in Swift (decision test-code-by-use): a SwiftPM target that a test target depends on, that no
product lists and that no target depends on but test code, is test code, and so are all of its files. The rule is
proven on dump-package dicts, which need no swift, and on real packages, which do. Sample code is a list of lines, so
that none of it stands in this file as code of its own."""

from __future__ import annotations

import json
import unittest
from pathlib import Path
from typing import List

from support import HAS_SWIFT, HAS_SWIFTLINT, BroomCase

from broom.smells import find_smells
from broom.testcode import TestCode
from broom.testuse_swift import Targets, owner


def lines(*rows: str) -> str:
    return "\n".join(rows) + "\n"


def target(name: str, *deps: str, kind: str = "regular", path: str = "") -> dict:
    """A target as dump-package gives it."""
    return {"name": name, "type": kind, "dependencies": [{"byName": [d, None]} for d in deps],
            **({"path": path} if path else {})}


def product(name: str, *targets: str) -> dict:
    return {"name": name, "type": {"library": ["automatic"]}, "targets": list(targets)}


def manifest(targets: List[dict], products: List[dict] = ()) -> Targets:
    return Targets({"name": "P", "targets": targets, "products": list(products)})


SUPPORT = target("ASupport", "A")
TESTS = target("ATests", "A", "ASupport", kind="test")


class TargetsTest(unittest.TestCase):
    """The rule, on the manifest as `swift package dump-package` gives it."""

    def test_a_target_only_a_test_target_depends_on_is_test_code(self) -> None:
        found = manifest([target("A"), SUPPORT, TESTS], [product("A", "A")])
        self.assertTrue(found.is_test_code("ASupport"))
        self.assertFalse(found.is_test_code("A"), "a product lists it")
        self.assertTrue(manifest([target("A"), SUPPORT, TESTS]).is_test_code("A"), "no product lists it, and only "
                        "the tests and test code use it")

    def test_a_target_that_a_regular_one_depends_on_too_is_code(self) -> None:
        found = manifest([target("A", "ASupport"), SUPPORT, TESTS])
        self.assertFalse(found.is_test_code("ASupport"))

    def test_a_target_a_product_lists_is_code(self) -> None:
        found = manifest([target("A"), SUPPORT, TESTS], [product("A", "A"), product("ASupport", "ASupport")])
        self.assertFalse(found.is_test_code("ASupport"), "a product is public API")

    def test_a_target_nothing_depends_on_is_code(self) -> None:
        found = manifest([target("A"), target("Lonely"), TESTS])
        self.assertFalse(found.is_test_code("Lonely"))

    def test_a_target_only_another_test_support_target_depends_on_is_test_code(self) -> None:
        found = manifest([target("A"), target("Inner"), target("ASupport", "Inner"),
                          target("ATests", "ASupport", kind="test")])
        self.assertTrue(found.is_test_code("ASupport"))
        self.assertTrue(found.is_test_code("Inner"), "only the support target uses it, and the tests use that")

    def test_a_target_a_code_target_reaches_through_a_support_one_is_code(self) -> None:
        found = manifest([target("Core"), target("Mid", "Core"), target("App", "Mid"),
                          target("CoreTests", "Core", kind="test")])
        self.assertFalse(found.is_test_code("Mid"), "no test target depends on it")
        self.assertFalse(found.is_test_code("Core"), "Mid, which is code, depends on it")

    def test_a_cycle_of_targets_is_code(self) -> None:
        found = manifest([target("X", "Y"), target("Y", "X"), target("XTests", "X", kind="test")])
        self.assertFalse(found.is_test_code("X"))
        self.assertFalse(found.is_test_code("Y"))

    def test_only_a_regular_target_is_test_code(self) -> None:
        found = manifest([target("Tool", kind="executable"), target("Plug", kind="macro"),
                          target("ToolTests", "Tool", "Plug", kind="test")])
        self.assertFalse(found.is_test_code("Tool"))
        self.assertFalse(found.is_test_code("Plug"))
        self.assertFalse(found.is_test_code("Missing"))

    def test_a_dependency_on_a_product_of_another_package_names_no_target_here(self) -> None:
        found = manifest([target("ASupport"), {"name": "ATests", "type": "test",
                                               "dependencies": [{"product": ["ASupport", "dep", None, None]}]}])
        self.assertFalse(found.is_test_code("ASupport"))

    def test_the_deepest_target_directory_holding_a_file_decides(self) -> None:
        package = Path(__file__).parent
        found = manifest([target("Outer", path="Lib"), target("Support", path="Lib/Support"),
                          target("OuterTests", "Support", kind="test")])
        where = found.directories(package)
        self.assertEqual(where, {(package / "Lib").resolve(): False, (package / "Lib/Support").resolve(): True})
        self.assertTrue(owner(where, package / "Lib/Support/S.swift"))
        self.assertFalse(owner(where, package / "Lib/O.swift"))
        self.assertIsNone(owner(where, package / "Elsewhere/E.swift"))


def package_swift(targets: List[str], products: List[str] = ()) -> str:
    """A Package.swift with `targets` (each `.target(...)` text) and `products`."""
    return lines("// swift-tools-version: 5.9", "import PackageDescription", "",
                 'let package = Package(name: "P",', "    products: [" + ", ".join(products) + "],",
                 "    targets: [", *[f"        {t}," for t in targets], "    ])")


SUPPORT_TEXT = lines("public func fake() -> Int {", "    7", "}")
CORE = '.target(name: "A")'
SUPPORT_TARGET = '.target(name: "ASupport", dependencies: ["A"])'
TESTS_TARGET = '.testTarget(name: "ATests", dependencies: ["A", "ASupport"])'
CORE_PRODUCT = '.library(name: "A", targets: ["A"])'  # without it the tests and the support target alone use A


def swift_repo(case: BroomCase, targets: List[str], products: List[str] = (), extra: dict = None) -> TestCode:
    files = {"Package.swift": package_swift(targets, [CORE_PRODUCT, *products]), "Sources/A/A.swift": SUPPORT_TEXT,
             "Sources/ASupport/S.swift": SUPPORT_TEXT, "Tests/ATests/ATests.swift": SUPPORT_TEXT, **(extra or {})}
    return TestCode(case.repo(files))


@unittest.skipUnless(HAS_SWIFT, "swift missing")
class SwiftPackageTest(BroomCase):
    def test_a_support_target_only_a_test_target_depends_on_is_test_code(self) -> None:
        is_test = swift_repo(self, [CORE, SUPPORT_TARGET, TESTS_TARGET])
        self.assertTrue(is_test("Sources/ASupport/S.swift"))
        self.assertTrue(is_test("Tests/ATests/ATests.swift"))
        self.assertFalse(is_test("Sources/A/A.swift"))

    def test_a_regular_target_that_depends_on_it_too_makes_it_code(self) -> None:
        is_test = swift_repo(self, [CORE, SUPPORT_TARGET, '.target(name: "B", dependencies: ["ASupport"])',
                                    TESTS_TARGET], extra={"Sources/B/B.swift": SUPPORT_TEXT})
        self.assertFalse(is_test("Sources/ASupport/S.swift"))

    def test_a_target_a_library_product_lists_is_code(self) -> None:
        is_test = swift_repo(self, [CORE, SUPPORT_TARGET, TESTS_TARGET],
                             ['.library(name: "ASupport", targets: ["ASupport"])'])
        self.assertFalse(is_test("Sources/ASupport/S.swift"))

    def test_a_target_nothing_depends_on_is_code(self) -> None:
        is_test = swift_repo(self, [CORE, SUPPORT_TARGET, '.testTarget(name: "ATests", dependencies: ["A"])'])
        self.assertFalse(is_test("Sources/ASupport/S.swift"))

    def test_a_target_only_another_support_target_depends_on_is_test_code(self) -> None:
        is_test = swift_repo(self, [CORE, '.target(name: "Inner")', '.target(name: "ASupport", dependencies: ["Inner"])',
                                    '.testTarget(name: "ATests", dependencies: ["ASupport"])'],
                             extra={"Sources/Inner/I.swift": SUPPORT_TEXT})
        self.assertTrue(is_test("Sources/Inner/I.swift"))
        self.assertTrue(is_test("Sources/ASupport/S.swift"))

    def test_a_target_with_its_own_path_is_found_there(self) -> None:
        is_test = swift_repo(self, [CORE, '.target(name: "ASupport", dependencies: ["A"], path: "Support/Fakes")',
                                    TESTS_TARGET], extra={"Support/Fakes/Deep/F.swift": SUPPORT_TEXT})
        self.assertTrue(is_test("Support/Fakes/Deep/F.swift"))
        self.assertFalse(is_test("Sources/ASupport/S.swift"), "the target lives at its path, not at SwiftPM's default")

    def test_a_file_outside_a_package_is_code(self) -> None:
        is_test = swift_repo(self, [CORE, SUPPORT_TARGET, TESTS_TARGET], extra={"Scripts/tool.swift": SUPPORT_TEXT})
        self.assertFalse(is_test("Scripts/tool.swift"))
        self.assertFalse(is_test("Sources/Nowhere/N.swift"))

    def test_the_manifest_is_read_once_and_leaves_the_package_as_it_was(self) -> None:
        is_test = swift_repo(self, [CORE, SUPPORT_TARGET, TESTS_TARGET])
        is_test("Sources/ASupport/S.swift")
        is_test("Sources/A/A.swift")
        self.assertEqual(len(is_test.swift.packages), 1)
        self.assertEqual(sorted(p.name for p in is_test.repo.iterdir()), [".git", "Package.swift", "Sources", "Tests"])

    def test_stats_counts_a_support_target_as_test_lines(self) -> None:
        r = swift_repo(self, [CORE, SUPPORT_TARGET, TESTS_TARGET]).repo
        done = self.cli(r, "stats", "--json")
        self.assertEqual(done.returncode, 0, done.stderr)
        tests = json.loads(done.stdout)["tests"]
        self.assertEqual(tests["files"], 2, "ATests.swift and the support target's file are tests")

    @unittest.skipUnless(HAS_SWIFTLINT, "swiftlint missing")
    def test_a_support_file_owes_no_doc_comment_and_no_test_of_its_own(self) -> None:
        r = swift_repo(self, [CORE, SUPPORT_TARGET, TESTS_TARGET]).repo
        (r / "Sources/ASupport/New.swift").write_text(lines("public func fresh() -> Int {", "    42", "}"))
        (r / "Sources/A/New.swift").write_text(lines("public func fresh() -> Int {", "    42", "}"))
        asked = ("missing_docs", "magic_numbers", "untested_file")
        for rel, owes in (("Sources/ASupport/New.swift", []), ("Sources/A/New.swift", ["missing_docs", "magic_numbers"])):
            found, _ = find_smells(r, [r / rel], "HEAD")
            self.assertEqual([s.metric for s in found if s.metric in asked], owes, rel)


if __name__ == "__main__":
    unittest.main()
