"""A test is judged by what it proves: in a test file only the 4 test lies stop a change, and every other smell is told at
its true level (decision test-shape-told)."""

from __future__ import annotations

import unittest
from pathlib import Path

from support import HAS_PY, BroomCase, py_function

from broom.compare import hotspot_moves
from broom.config import NIT, TEST_LIES
from broom.hotspots import counts, rank, render
from broom.smell import Smell

REPO = Path("/r")


def smell(rel: str, metric: str, level: str, *, touched: bool = False) -> Smell:
    return Smell(REPO, REPO / rel, 1, metric, "k", 1, None, "ruff", level, 0, touched=touched)


class ShapeRuleTest(unittest.TestCase):
    def test_the_four_test_lies_stop_in_a_test_file_as_they_do_in_code(self) -> None:
        self.assertEqual(sorted(TEST_LIES), ["broad_test_asserts", "skipped_test", "suppression", "swallowed_error"])
        for metric, level in (("skipped_test", "hint"), ("broad_test_asserts", "hint"), ("swallowed_error", "block"),
                              ("suppression", "block")):
            s = smell("tests/test_a.py", metric, level)
            self.assertEqual((s.level, s.stops()), (level, True), metric)
        self.assertFalse(smell("tests/test_a.py", "swallowed_error", NIT).stops(), "a guess is still a nit")

    def test_every_other_smell_in_a_test_file_keeps_its_level_and_stops_nothing(self) -> None:
        for metric, level in (("function_lines", "block"), ("params", "hint"), ("nesting", "block"),
                              ("duplicate_lines", "hint"), ("type_lines", "hint"), ("type_escape", "hint"),
                              ("globals", "hint"), ("commented_code", "block"), ("unused_params", "hint")):
            s = smell("tests/test_a.py", metric, level)
            self.assertEqual((s.level, s.stops(), s.weighs()), (level, False, False), metric)
        old = smell("a.test.ts", "function_lines", "hint", touched=True)
        self.assertEqual((old.level, old.stops()), ("hint", False), "an old smell")

    def test_a_code_file_keeps_every_level_and_stops(self) -> None:
        for metric, level in (("function_lines", "block"), ("skipped_test", "hint")):
            s = smell("lib/a.py", metric, level)
            self.assertEqual((s.level, s.stops()), (level, True))

    def test_a_tests_shape_that_grew_past_the_hard_limit_needs_no_accepting(self) -> None:
        for rel, grown in (("tests/test_a.py", None), ("lib/a.py", 120)):
            s = Smell(REPO, REPO / rel, 1, "function_lines", "k", 130, 120, "ruff", "block", 100)
            self.assertEqual(s.issue().grown_from, grown, rel)
            self.assertIn("k is 130 code lines long (hard limit 100; was 120)", s.text())


class CountedTest(unittest.TestCase):
    """The reports count how bad a test's shape is, and rank no file by it."""

    LONG = smell("tests/test_a.py", "function_lines", "block")
    CODE = smell("lib/a.py", "function_lines", "hint")
    SKIP = smell("tests/test_a.py", "skipped_test", "hint")

    def test_the_headline_counts_it_at_its_level_and_says_how_many_there_are(self) -> None:
        tally = counts([self.LONG, self.CODE, self.SKIP], [])
        self.assertEqual({k: tally[k] for k in ("severe", "hints", "nits", "test_severe", "test_hints")},
                         {"severe": 1, "hints": 2, "nits": 0, "test_severe": 1, "test_hints": 0})
        text = render({"repo": "/r", "base": None, **tally, "notes": [], "smells": [], "hotspots": [], "by": "smells"})
        self.assertEqual(text, "[broom] 3 code smell(s) in /r: 1 past the hard limit (1 a test's shape), 2 hints, 0 nits.")

    def test_it_makes_no_hotspot_and_a_test_lie_does(self) -> None:
        ordered, files = rank([self.CODE, self.LONG], {"tests/test_a.py": 9}, "churn")
        self.assertEqual([s.level for s in ordered], ["block", "hint"], "the worst list goes by level")
        self.assertEqual([f["file"] for f in files], ["lib/a.py"])
        for by in ("churn", "smells"):
            row = rank([self.LONG, self.SKIP], {"tests/test_a.py": 1}, by)[1][0]
            self.assertEqual((row["severe"], row["hints"], row["score"]), (1, 1, 2), "counted, and weighing nothing")

    def test_a_comparison_still_counts_it_in_a_file_whose_lie_is_gone(self) -> None:
        row, = hotspot_moves([self.LONG, self.SKIP], [self.LONG], {}, {}, 5)
        self.assertEqual((row["severe"], row["hints"], row["status"]),
                         ({"before": 1, "after": 1}, {"before": 1, "after": 0}, "cleared"))


class R9Case(BroomCase):
    @unittest.skipUnless(HAS_PY, "ruff missing")
    def test_r9_a_tests_shape_never_stops_a_commit_only_its_skip_does(self) -> None:
        r = self.repo({"tests/test_a.py": "x = 1\n"})
        many = "def test_many(a, b, c, d, e, f, g, h, i):\n    assert a\n"
        skipped = 'import unittest\n\n\n@unittest.skip("later")\ndef test_later():\n    pass\n'
        (r / "tests/test_a.py").write_text(skipped + "\n\n" + many + "\n\n" + py_function("test_huge", 120))
        self.sh(r, "git", "add", "tests/test_a.py")
        reason = self.denied(self.commit(r, "git commit -m x"))
        self.assertIn("skipped or disabled test", reason, "the skip stops the commit")
        self.assertIn("3 smell(s) in the shape of tests, 2 past the hard limit", reason, "the rest is told")
        self.assertNotIn("nit(s)", reason, "neither is slight")
        for bad in ("test_huge is 120 code lines long (hard limit 100; new)", "test_many takes 9 parameters (hard limit 8; new)"):
            self.assertLess(reason.index(bad), reason.index("unused parameter(s)"), "the worst first")
        (r / "tests/test_a.py").write_text(skipped.replace('@unittest.skip("later")\n', "").replace("import unittest\n\n\n", "") + "\n\n" + many
                                           + "\n\n" + py_function("test_huge", 120))
        self.sh(r, "git", "add", "tests/test_a.py")
        out = self.commit(r, "git commit -m x")
        self.assertEqual(self.denied(out), "", "without the skip nothing stops")
        self.assertIn("in the shape of tests, 2 past the hard limit", self.noted(out), "and it is still told")

    @unittest.skipUnless(HAS_PY, "ruff missing")
    def test_a_turn_ends_and_the_user_is_told_how_bad_the_shape_is(self) -> None:
        r = self.repo({"tests/test_a.py": "x = 1\n", ".broom.json": '{"smells_off": ["tests_not_run"]}'})
        (r / "tests/test_a.py").write_text(py_function("test_huge", 120).replace("    return x\n", "    assert x\n"))
        self.hook("edit", {"session_id": "s1", "cwd": str(r), "hook_event_name": "PostToolUse", "tool_name": "Write",
                           "tool_input": {"file_path": str(r / "tests/test_a.py")}})
        out = self.hook("stop", {"session_id": "s1", "cwd": str(r), "hook_event_name": "Stop"})
        self.assertEqual(out, {"systemMessage": "broom: 1 smell(s) in the shape of tests, 1 past the hard limit: "
                                                "tests/test_a.py:1 function_lines"})


if __name__ == "__main__":
    unittest.main()
