"""The small TOML reader that stands in for `tomllib` before Python 3.11 reads what Cargo.toml's tables need the way
`tomllib` does, and gives `{}` for a text it can't read."""

from __future__ import annotations

import unittest
from typing import Optional

from support import BroomCase  # noqa: F401  (puts broom on the path)

from broom.tomlread import load, parse_subset

TEXT = "\n".join([
    "# a comment",
    "[package]",
    'name = "a"  # trailing',
    'description = """multi',
    "[fake]",
    'line"""',
    "version = '0.1'",
    "[dependencies]",
    'foo = "1"',
    'bar = { path = "../bar", package = "real", features = [',
    '  "a", "b",',
    "], workspace = true }",
    'baz.path = "../baz"',
    'baz.package = "bz"',
    "[target.'cfg(unix)'.dev-dependencies]",
    'qux = { version = "1" }',
    "[dev-dependencies.zed]",
    'package = "zz"',
    "[workspace.dependencies]",
    '"quoted.key" = { path = "x" }',
]) + "\n"


def keep(value: object) -> Optional[object]:
    """What the small reader keeps of a parsed value: str, bool, dict and list as they are, the rest as None."""
    if isinstance(value, dict):
        return {k: keep(v) for k, v in value.items()}
    if isinstance(value, list):
        return [keep(v) for v in value]
    return value if isinstance(value, (str, bool)) else None


class TomlReadTest(unittest.TestCase):
    def test_the_small_reader_reads_what_tomllib_reads(self) -> None:
        try:
            import tomllib
        except ImportError:
            self.skipTest("no tomllib")
        self.assertEqual(parse_subset(TEXT), keep(tomllib.loads(TEXT)))

    def test_tables_dotted_keys_and_multiline_values_come_out_nested(self) -> None:
        read = parse_subset(TEXT)
        self.assertEqual(read["dependencies"]["bar"]["package"], "real")
        self.assertEqual(read["dependencies"]["baz"], {"path": "../baz", "package": "bz"})
        self.assertEqual(read["target"]["cfg(unix)"]["dev-dependencies"], {"qux": {"version": "1"}})
        self.assertEqual(read["package"]["description"], "multi\n[fake]\nline")

    def test_a_text_it_cannot_read_gives_nothing(self) -> None:
        for bad in ("[unclosed", "a = ", "a = }", "key without value", 'a = "open'):
            self.assertEqual(parse_subset(bad), {}, bad)
            self.assertEqual(load(bad), {}, bad)


if __name__ == "__main__":
    unittest.main()
