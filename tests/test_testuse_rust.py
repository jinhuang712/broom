"""Rust test code by who uses it (decision test-code-by-use): a workspace crate that its siblings name only as a
dev-dependency, and a module file that only a `#[cfg(test)] mod` item declares. Sample code is a list of lines, so
that none of it stands in this file as code of its own."""

from __future__ import annotations

import shutil
import unittest
from typing import Dict, List
from unittest import mock

from support import BroomCase

from broom import tomlread
from broom.smells import find_smells
from broom.testcode import TestCode

TOOLS = shutil.which("ast-grep")
HAS_CLIPPY = bool(shutil.which("cargo") and shutil.which("cargo-clippy"))


def lines(*rows: str) -> str:
    return "\n".join(rows) + "\n"


def manifest(name: str, *tables: str) -> str:
    """The Cargo.toml of package `name` with `tables` (each a header and its rows, as lines) after it."""
    return lines("[package]", f'name = "{name}"', 'version = "0.1.0"', 'edition = "2021"', "", *tables)


def lib(*rows: str) -> str:
    return lines("pub fn f() -> i32 {", "    1", "}", *rows)


def workspace(sibling_tables: List[str], helper: str = "kit") -> Dict[str, str]:
    """A workspace of crate `app`, which has `sibling_tables`, and crate `kit` with a module `src/fake.rs`."""
    return {
        "Cargo.toml": lines("[workspace]", 'members = ["app", "kit", "other"]'),
        "app/Cargo.toml": manifest("app", *sibling_tables),
        "app/src/lib.rs": lib(),
        "other/Cargo.toml": manifest("other"),
        "other/src/lib.rs": lib(),
        f"{helper}/Cargo.toml": manifest("kit"),
        f"{helper}/src/lib.rs": lib("mod fake;"),
        f"{helper}/src/fake.rs": lib(),
        f"{helper}/tests/it.rs": lib(),
    }


def dev(entry: str, header: str = "[dev-dependencies]") -> List[str]:
    return [header, entry]


@unittest.skipUnless(TOOLS, "ast-grep missing")
class CrateTest(BroomCase):
    def judge(self, files: Dict[str, str]) -> TestCode:
        return TestCode(self.repo(files))

    def test_a_crate_siblings_name_only_as_a_dev_dependency_is_test_code_in_every_file(self) -> None:
        is_test = self.judge(workspace(dev('kit = { path = "../kit" }')))
        self.assertTrue(is_test("kit/src/lib.rs"))
        self.assertTrue(is_test("kit/src/fake.rs"))
        self.assertFalse(is_test("app/src/lib.rs"), "nothing names app")
        self.assertFalse(is_test("other/src/lib.rs"), "nothing names other")

    def test_naming_it_under_dependencies_or_build_dependencies_anywhere_makes_it_code(self) -> None:
        for header in ("[dependencies]", "[build-dependencies]", "[target.'cfg(unix)'.dependencies]"):
            is_test = self.judge({**workspace(dev('kit = { path = "../kit" }')),
                                  "other/Cargo.toml": manifest("other", *dev('kit = { path = "../kit" }', header))})
            self.assertFalse(is_test("kit/src/fake.rs"), header)

    def test_a_dependency_renamed_with_package_names_the_crate_by_its_package(self) -> None:
        files = workspace(dev('helper = { path = "../kit", package = "kit" }'))
        self.assertTrue(self.judge(files)("kit/src/fake.rs"), "named by package, not by key")
        both = {**files, "other/Cargo.toml": manifest("other", *dev('kit = { path = "../kit" }', "[dependencies]"))}
        self.assertFalse(self.judge(both)("kit/src/fake.rs"), "one name used as code, whatever the other's key")
        files = workspace(dev('kit = { path = "../elsewhere", package = "unrelated" }'))
        self.assertFalse(self.judge(files)("kit/src/fake.rs"), "the key is not the crate when package renames it")

    def test_a_target_specific_dev_dependency_and_the_table_forms_count(self) -> None:
        for sibling in (dev('kit = { path = "../kit" }', "[target.'cfg(unix)'.dev-dependencies]"),
                        ["[dev-dependencies.kit]", 'path = "../kit"'],
                        dev('kit.path = "../kit"')):
            self.assertTrue(self.judge(workspace(sibling))("kit/src/fake.rs"), str(sibling))

    def test_a_workspace_dependency_resolves_through_the_workspace_table(self) -> None:
        files = {**workspace(dev("helper = { workspace = true }")),
                 "Cargo.toml": lines("[workspace]", 'members = ["app", "kit", "other"]', "",
                                     "[workspace.dependencies]", 'helper = { path = "kit", package = "kit" }')}
        self.assertTrue(self.judge(files)("kit/src/fake.rs"))
        plain = {**files, "app/Cargo.toml": manifest("app", *dev("kit = { workspace = true }"))}
        self.assertTrue(self.judge(plain)("kit/src/fake.rs"), "a key the workspace doesn't rename names itself")

    def test_a_crate_nothing_names_or_only_itself_names_is_code(self) -> None:
        is_test = self.judge(workspace(dev('serde = "1"')))
        self.assertFalse(is_test("kit/src/fake.rs"))
        own = {**workspace(dev('serde = "1"')),
               "kit/Cargo.toml": manifest("kit", *dev('kit = { path = ".", features = ["x"] }'))}
        self.assertFalse(self.judge(own)("kit/src/fake.rs"), "a crate that names itself is not named by a sibling")

    def test_a_nested_crate_is_judged_on_its_own_and_a_workspace_root_is_not_a_crate(self) -> None:
        files = {**workspace(dev('kit = { path = "../kit" }')), "kit/inner/Cargo.toml": manifest("inner"),
                 "kit/inner/src/lib.rs": lib(), "kit/src/x.rs": lib(), "tools/build.rs": lib()}
        is_test = self.judge(files)
        self.assertFalse(is_test("kit/inner/src/lib.rs"), "a crate nested in kit is a crate of its own")
        self.assertTrue(is_test("kit/src/x.rs"))
        self.assertFalse(is_test("tools/build.rs"), "under the root manifest, which has no package")

    def test_the_reader_without_tomllib_reads_the_same_manifests(self) -> None:
        files = workspace(dev('helper = { path = "../kit", package = "kit" }',
                              "[target.'cfg(unix)'.dev-dependencies]"))
        with mock.patch.dict("sys.modules", {"tomllib": None}):
            self.assertEqual(tomlread.load('a.b = "c"\n[t]\nk = { x = [\n 1, 2,\n], y = true }\n'),
                             {"a": {"b": "c"}, "t": {"k": {"x": [None, None], "y": True}}})
            self.assertTrue(self.judge(files)("kit/src/fake.rs"))
            self.assertEqual(tomlread.load("[unclosed"), {})


@unittest.skipUnless(TOOLS, "ast-grep missing")
class ModuleTest(BroomCase):
    def judge(self, files: Dict[str, str]) -> TestCode:
        return TestCode(self.repo({"Cargo.toml": manifest("c"), **files}))

    def test_a_module_only_a_cfg_test_mod_declares_is_test_code_and_so_are_its_submodules(self) -> None:
        is_test = self.judge({
            "src/lib.rs": lib("#[cfg(test)]", "mod helpers;", "mod util;"),
            "src/helpers.rs": lib("mod deeper;"),
            "src/helpers/deeper.rs": lib(),
            "src/util.rs": lib("mod inner;"),
            "src/util/inner.rs": lib(),
            "src/orphan.rs": lib(),
        })
        self.assertTrue(is_test("src/helpers.rs"))
        self.assertTrue(is_test("src/helpers/deeper.rs"), "declared by a test module")
        self.assertFalse(is_test("src/util.rs"), "declared plainly")
        self.assertFalse(is_test("src/util/inner.rs"))
        self.assertFalse(is_test("src/orphan.rs"), "nothing declares it: unused, not test code")
        self.assertFalse(is_test("src/lib.rs"))

    def test_a_module_declared_both_under_cfg_test_and_plainly_is_code(self) -> None:
        is_test = self.judge({
            "src/lib.rs": lib("mod a;", "mod b;", "#[cfg(test)]", "mod shared;"),
            "src/a.rs": lib("mod shared;"),
            "src/a/shared.rs": lib(),
            "src/b.rs": lib("#[cfg(test)]", "mod shared;"),
            "src/b/shared.rs": lib(),
            "src/shared.rs": lib(),
        })
        self.assertFalse(is_test("src/a/shared.rs"), "a.rs declares it plainly")
        self.assertTrue(is_test("src/b/shared.rs"), "its only declaration is the cfg(test) one in b.rs")
        self.assertTrue(is_test("src/shared.rs"))

    def test_the_file_is_found_as_rustc_finds_it(self) -> None:
        is_test = self.judge({
            "src/lib.rs": lib("#[cfg(test)]", "mod a;", "#[cfg(test)]", "mod b;", "#[cfg(test)]", "mod outer;"),
            "src/a/mod.rs": lib("mod c;"),
            "src/a/c.rs": lib(),
            "src/b.rs": lib("mod d;", "mod nest { mod e; }"),
            "src/b/d.rs": lib(),
            "src/b/nest/e.rs": lib(),
            "src/outer.rs": lib("mod d;"),
            "src/d.rs": lib(),
        })
        self.assertTrue(is_test("src/a/mod.rs"), "name/mod.rs")
        self.assertTrue(is_test("src/a/c.rs"), "beside a mod.rs")
        self.assertTrue(is_test("src/b/d.rs"), "under a folder named for the declaring file")
        self.assertTrue(is_test("src/b/nest/e.rs"), "and below the inline module's folder")
        self.assertFalse(is_test("src/d.rs"), "not where `mod d;` in outer.rs looks, and nothing declares it")
        self.assertTrue(is_test("src/outer/d.rs"), "where `mod d;` in outer.rs, a test module, looks")

    def test_a_path_attribute_names_the_file(self) -> None:
        is_test = self.judge({
            "src/lib.rs": lib("#[cfg(test)]", '#[path = "support/shim.rs"]', "mod shim;", "mod real;",
                              "#[cfg(test)]", '#[path = r"raw.rs"]', "mod raw;"),
            "src/support/shim.rs": lib(),
            "src/shim.rs": lib(),
            "src/real.rs": lib(),
            "src/raw.rs": lib(),
        })
        self.assertTrue(is_test("src/support/shim.rs"))
        self.assertFalse(is_test("src/shim.rs"), "the path names another file")
        self.assertFalse(is_test("src/raw.rs"), "a path that is no plain string names no file")

    def test_cfg_test_inline_modules_and_other_cfgs(self) -> None:
        is_test = self.judge({
            "src/lib.rs": lib("#[cfg(test)]", "mod tests { mod fixtures; }", "#[cfg(not(test))]", "mod prod;",
                              "#[cfg(any(test, unix))]", "mod either;", "#[cfg(all(test, unix))]", "mod both;",
                              "// mod fake;", 'const S: &str = "mod text;";'),
            "src/tests/fixtures.rs": lib(),
            "src/prod.rs": lib(),
            "src/either.rs": lib(),
            "src/both.rs": lib(),
            "src/fake.rs": lib(),
            "src/text.rs": lib(),
        })
        self.assertTrue(is_test("src/tests/fixtures.rs"), "declared inside a cfg(test) module")
        self.assertTrue(is_test("src/both.rs"))
        for rel in ("prod", "either", "fake", "text"):
            self.assertFalse(is_test(f"src/{rel}.rs"), rel)

    def test_a_crate_root_is_code_whatever_declares_it(self) -> None:
        is_test = self.judge({"src/lib.rs": lib("#[cfg(test)]", '#[path = "main.rs"]', "mod m;"),
                              "src/main.rs": lib()})
        self.assertFalse(is_test("src/main.rs"))


@unittest.skipUnless(TOOLS and HAS_CLIPPY, "ast-grep, cargo or clippy missing")
class EndToEndTest(BroomCase):
    def owed(self, tables: List[str]) -> List[str]:
        r = self.repo(workspace(tables))
        helper = lines("pub fn seven() -> i32 {", "    7 * 7 * 7", "}", "", *[f"pub fn g{i}() -> i32 {{ {i} }}\n"
                                                                            for i in range(30)])
        (r / "kit/src/fake.rs").write_text(helper)
        found, _ = find_smells(r, [r / "kit/src/fake.rs"], "HEAD")
        return sorted(s.metric for s in found if s.metric in ("missing_docs", "magic_numbers", "untested_file"))

    def test_a_helper_crate_owes_no_docs_no_test_and_no_named_numbers(self) -> None:
        self.assertEqual(self.owed(dev('kit = { path = "../kit" }')), [])
        self.assertIn("magic_numbers", self.owed(dev('kit = { path = "../kit" }', "[dependencies]")),
                      "the same file is code once a sibling depends on it")


if __name__ == "__main__":
    unittest.main()
