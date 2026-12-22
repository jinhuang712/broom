"""Code smells end to end: what a change made worse hints or blocks, legacy code stays quiet."""

from __future__ import annotations

import json
import os
import shutil
import unittest
from pathlib import Path
from unittest import mock

from support import HAS_PY, BroomCase, no_depcruise, py_function

from broom.hotspots import render, summary
from broom.jsmeasure import drop_test_callbacks
from broom.measure import Raw
from broom.reading import Reader
from broom.smells import RepoLimits, compare_occurrences, find_smells, made_worse, noise
from broom.testrot import TEST_FILE


def todo(line: int, text: str = "# TODO: x") -> Raw:
    return Raw("a.py", line, "todo", text, 1, "ruff")



def by_path(rel: str) -> bool:
    """Whether a file is test code by its path alone, as these tests of the path rule ask."""
    return bool(TEST_FILE.search(rel))

class SmellTest(BroomCase):
    def test_an_occurrence_counts_only_when_the_file_gains_one(self) -> None:
        before = [todo(3), todo(9, "# TODO: y")]
        self.assertEqual(compare_occurrences([todo(30), todo(90, "# TODO: y")], before, self.tmp), [], "moved")
        self.assertEqual(compare_occurrences([todo(3), todo(9, "# TODO: z")], before, self.tmp), [], "edited")
        grown = compare_occurrences([todo(3), todo(9, "# TODO: y"), todo(12, "# TODO: new")], before, self.tmp)
        self.assertEqual([(s.added, s.value, s.was) for s in grown], [([12], 3, 2)])
        self.assertEqual(len(compare_occurrences([todo(5), todo(5)], [], self.tmp)[0].added), 1, "once per line")

    @unittest.skipUnless(HAS_PY, "ruff missing")
    def test_a_swallowed_error_and_a_print_both_stop_a_commit(self) -> None:
        r = self.repo({"a.py": "def f(x):\n    return x\n"})
        (r / "a.py").write_text("def f(x):\n    try:\n        return int(x)\n    except Exception:\n        pass\n")
        self.sh(r, "git", "add", "a.py")
        reason = self.denied(self.commit(r, "git commit -m x"))
        self.assertIn("1 more empty block(s) or swallowed error(s)", reason)
        self.assertIn("broom known --accept", reason)
        (r / "a.py").write_text('def f(x):\n    print("x is", x)\n    return x\n')
        self.sh(r, "git", "add", "a.py")
        self.assertIn("1 more debug print(s)", self.denied(self.commit(r, "git commit -m x")))
        (r / ".broom.json").write_text('{"smells_off": ["debug_output"]}')
        self.assertNotIn("debug print", str(self.commit(r, "git commit -m x")))
        (r / ".broom.json").write_text('{"smells_off": ["debug"]}')
        item = next(i for i in self.doctor(r, self.fake_path())["items"] if i["tool"] == ".broom.json")
        self.assertIn("smells_off must list smell names", item["detail"])

    def test_occurrence_smells_in_ts_go_and_swift(self) -> None:
        samples = {
            "a.ts": ("oxlint", "export function f(): void {\n  try {\n    g();\n  } catch (e) {}\n}\n",
                     "swallowed_error"),
            "go/a.go": ("golangci-lint", "package a\n\nfunc F() int {\n\treturn 1 //nolint\n}\n", "suppression"),
            "a.swift": ("swiftlint", "func f() {\n    do {\n        try g()\n    } catch {}\n}\n", "swallowed_error"),
        }
        r = self.repo({"README.md": "x\n"})
        for rel, (tool, text, metric) in samples.items():
            with self.subTest(rel):
                if not shutil.which(tool):
                    self.skipTest(f"{tool} missing")
                (r / rel).parent.mkdir(parents=True, exist_ok=True)
                (r / rel).write_text(text)
                found, _ = find_smells(r, [r / rel], "HEAD")
                self.assertIn(("block", metric), [(s.level, s.metric) for s in found])

    def test_the_report_says_how_many_smells_the_list_cut_off(self) -> None:
        one = {"file": "a.py", "line": 1, "smell": "todo", "text": "1 TODO/FIXME comment(s)"}
        data = {"repo": "/r", "base": None, "total": 5, "severe": 0, "hints": 5, "nits": 0, "notes": [], "smells": [one],
                "by": "smells", "hotspots": [{"file": "a.py", "severe": 0, "hints": 5, "nits": 0, "changes": 0, "score": 5,
                                              "worst": "x"}]}
        self.assertIn("and 4 more; `--top 5` lists them all", render(data))
        self.assertNotIn("more;", render({**data, "total": 1}))

    def test_test_complexity_is_noise(self) -> None:
        self.assertTrue(noise(Raw("pkg/a_test.go", 1, "complexity", "TestX", 30, "go"), by_path))
        self.assertFalse(noise(Raw("pkg/a.go", 1, "complexity", "Run", 30, "go"), by_path))
        self.assertFalse(noise(Raw("pkg/a_test.go", 1, "function_lines", "TestX", 120, "go"), by_path), "long tests count")

    def test_a_go_test_helper_package_and_conftest_are_test_code(self) -> None:
        for rel in ("cache/cachetest/fixtures.go", "net/http/httptest/server.go", "conftest.py", "pkg/conftest.py"):
            with self.subTest(rel=rel):
                self.assertTrue(noise(Raw(rel, 1, "magic_numbers", "magic_numbers", 1, "go"), by_path))
                self.assertEqual(RepoLimits(self.repo({"a.py": "x = 1\n"})).of(rel)["file_lines"], (800, 2000))
        for rel in ("cache/cache.go", "cache/cachetest/internal/x.go", "cachetest.go", "pkg/cachetest/a.py"):
            with self.subTest(rel=rel):
                self.assertFalse(noise(Raw(rel, 1, "magic_numbers", "magic_numbers", 1, "go"), by_path), "code")

    @unittest.skipUnless(shutil.which("golangci-lint"), "golangci-lint missing")
    def test_a_fixture_number_in_a_go_test_helper_package_is_no_smell(self) -> None:
        body = "package {0}\n\nfunc Fixture(x int) int {{\n\treturn x * 86400\n}}\n"
        r = self.repo({"go.mod": "module example.com/m\n\ngo 1.22\n", "cache/cache.go": "package cache\n",
                       "cache/cachetest/a.go": "package cachetest\n", ".broom.json": '{"smells_off": ["dead_code"]}'})
        (r / "cache/cache.go").write_text(body.format("cache"))
        (r / "cache/cachetest/a.go").write_text(body.format("cachetest"))
        found, _ = find_smells(r, [r / "cache/cache.go", r / "cache/cachetest/a.go"], "HEAD")
        self.assertEqual([(s.file.name, s.metric) for s in found if s.metric == "magic_numbers"],
                         [("cache.go", "magic_numbers")])

    @unittest.skipUnless(shutil.which("jscpd"), "jscpd missing")
    def test_a_new_copy_is_flagged_and_old_or_test_copies_are_not(self) -> None:
        body = py_function("one", 40).split("\n", 1)[1]
        setup = body.replace("+=", "-=")
        r = self.repo({"a.py": "def one(x):\n" + body, "tests/test_a.py": "def test_a(x):\n" + setup})
        (r / "b.py").write_text("def two(x):\n" + body)
        (r / "tests/test_b.py").write_text("def test_b(x):\n" + setup)
        found, notes = find_smells(r, [r / "b.py", r / "tests/test_b.py"], "HEAD")
        self.assertEqual(notes, [])
        copies = [s for s in found if s.metric == "duplicate_lines"]
        self.assertEqual([(s.level, s.file.name) for s in copies], [("block", "b.py")], "test-to-test copies are fine")
        self.assertIn("lines repeat a.py:", copies[0].text())
        self.sh(r, "git", "add", "-A")
        self.sh(r, "git", "commit", "-qm", "copies")
        (r / "c.py").write_text("c = 1\n")
        found, _ = find_smells(r, [r / "c.py", r / "b.py"], "HEAD")
        self.assertEqual([s for s in found if s.metric == "duplicate_lines"], [], "a copy already there is old")

    @unittest.skipUnless(shutil.which("jscpd"), "jscpd missing")
    def test_code_a_change_adds_and_nothing_uses_is_a_note(self) -> None:
        util = "def helper():\n    return 1\n\n\n_OLD = 3\n"
        r = self.repo({"main.py": "from pkg.util import helper\n\nprint(helper())\n", "pkg/__init__.py": "",
                       "pkg/util.py": util})
        (r / "pkg/util.py").write_text(util + "\n\ndef orphan():\n    return 2\n")
        found, notes = find_smells(r, [r / "pkg/util.py"], "HEAD")
        self.assertEqual(notes, [])
        self.assertEqual([(s.level, s.text()) for s in found if s.metric == "dead_code"],
                         [("nit", "export `orphan` is never used outside tests")], "_OLD was unused before the change")
        everything, _ = find_smells(r, [r / "pkg/util.py"], None)
        self.assertEqual(len([s for s in everything if s.metric == "dead_code"]), 2, "a whole-repo sweep lists all")

    def test_smells_ranks_the_repo_worst_first(self) -> None:
        medium = py_function("medium", 60).replace("+=", "-=")  # not a copy of the other
        r = self.repo({"b.py": medium, "a.py": py_function("huge", 120)})
        out = self.cli(r, "smells", "--top", "5")
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn("1 past the hard limit", out.stdout)
        data = json.loads(self.cli(r, "smells", "--json").stdout)
        self.assertEqual(data["hotspots"][0]["file"], "a.py")
        self.assertEqual(data["smells"][0]["text"], "huge is 120 code lines long (hard limit 100)", "a scan has no 'new'")
        self.assertEqual(json.loads(self.cli(r, "smells", "--json", str(r / "b.py")).stdout)["severe"], 0)
        first = self.cli(r, "smells", env=self.fake_path()).stdout.splitlines()[0]
        self.assertIn("Not all measured, missing: ", first, "missing tools go in the first line")
        self.assertIn("ruff (brew install ruff)", first)

    def test_only_keeps_one_kind_of_smell_so_its_worst_come_first(self) -> None:
        medium = py_function("medium", 60).replace("+=", "-=")  # not a copy of the other
        r = self.repo({"b.py": medium, "a.py": py_function("huge", 120), "c.py": "import os\n" * 450})
        lengths = json.loads(self.cli(r, "smells", "--only", "function_lines", "--json").stdout)
        self.assertEqual(lengths["only"], ["function_lines"])
        self.assertEqual([(s["file"], s["smell"]) for s in lengths["smells"]],
                         [("a.py", "function_lines"), ("b.py", "function_lines")], "the longest function first")
        self.assertEqual((lengths["total"], lengths["severe"]), (2, 1))
        both = json.loads(self.cli(r, "smells", "--only", "function_lines", "--only", "file_lines", "--json").stdout)
        self.assertEqual({s["smell"] for s in both["smells"]}, {"function_lines", "file_lines"})
        text = self.cli(r, "smells", "--only", "function_lines").stdout
        self.assertIn("[broom] 2 code smell(s) of function_lines in ", text.splitlines()[0])
        dead = self.cli(r, "smells", "--only", "dead_code", "--json")
        self.assertEqual(dead.returncode, 0, "every kind broom reports can be asked for: " + dead.stderr)
        self.assertEqual({s["smell"] for s in json.loads(dead.stdout)["smells"]} - {"dead_code"}, set())
        wrong = self.cli(r, "smells", "--only", "long_things")
        self.assertEqual(wrong.returncode, 2)
        self.assertIn("invalid choice", wrong.stderr)

    def test_session_note_offers_a_cleanup_until_dismissed(self) -> None:
        r = self.repo({"a.py": py_function("huge", 120)})
        self.assertNotIn("clean skill", str(self.session(r, "s5", self.env)), "the first turn doesn't wait for a scan")
        note = self.session(r, "s5", self.env, "session-scan")["hookSpecificOutput"]["additionalContext"]
        self.assertIn("1 code smell(s) past the hard limit", note)
        self.assertIn("clean skill", note)
        self.assertEqual(self.session(r, "s5", self.env, "session-scan"), {}, "once per session")
        self.assertIn("clean skill", str(self.session(r, "s6", self.env)), "a cached scan is said at once")
        self.assertEqual(self.session(r, "s6", self.env, "session-scan"), {}, "and not again")
        self.assertIn("stays quiet", self.cli(r, "smells", "--dismiss").stdout)
        quiet = self.noted(self.session(r, "s7", self.env))
        self.assertNotIn("clean skill", quiet)
        self.assertNotIn("code smell(s)", quiet, "dismissed, the smell note stays quiet")
        (r / "b.py").write_text(py_function("bigger", 130).replace("+=", "-="))  # not a copy of a.py
        self.sh(r, "git", "add", "b.py")
        self.sh(r, "git", "commit", "-qm", "more")
        self.assertIn("2 code smell(s) past the hard limit", str(self.session(r, "s8", self.env, "session-scan")))

    def test_the_scan_behind_the_session_note_counts_a_tests_shape_apart(self) -> None:
        r = self.repo({"a.py": py_function("huge", 120), "tests/test_b.py": py_function("test_b", 130).replace("+=", "-=")})
        data = summary(r)
        self.assertEqual((data["severe"], data["test_severe"], data["open_severe"], data["hotspots"]), (1, 1, 1, ["a.py"]))

    def test_doctor_offers_jscpd_where_smells_measure_code(self) -> None:
        r = self.repo({"pyproject.toml": "[project]\nname = 'a'\n", "a.py": "x = 1\n"})
        item = next(i for i in self.doctor(r, self.fake_path(keep=("ruff",)))["items"] if i["tool"] == "jscpd")
        self.assertEqual(item["status"], "missing")
        self.assertIn("npm i -g jscpd", item["fix"])
        (r / ".broom.json").write_text('{"smells": "off"}')
        self.assertNotIn("jscpd", [i["tool"] for i in self.doctor(r, self.fake_path(keep=("ruff",)))["items"]])

    def test_only_crossing_a_limit_or_growing_past_the_hard_one_counts(self) -> None:
        limit = (50, 100)
        self.assertTrue(made_worse(60, None, limit), "new past the soft limit")
        self.assertFalse(made_worse(70, 60, limit), "grew, but stayed between the limits: noise")
        self.assertTrue(made_worse(101, 90, limit), "crossed the hard limit")
        self.assertTrue(made_worse(155, 150, limit), "grew while past the hard limit")
        self.assertFalse(made_worse(150, 150, limit), "as it was")

    def stop_turn(self, repo: Path, path: Path, session: str) -> dict:
        self.hook("edit", {"session_id": session, "cwd": str(repo), "tool_name": "Edit",
                           "tool_input": {"file_path": str(path)}})
        return self.hook("stop", {"session_id": session, "cwd": str(repo), "permission_mode": "default"})

    @unittest.skipUnless(HAS_PY, "ruff missing")
    def test_a_new_long_function_stops_a_commit_past_either_limit(self) -> None:
        r = self.repo({"a.py": "x = 1\n"})
        (r / "a.py").write_text(py_function("long_one", 120))
        self.sh(r, "git", "add", "a.py")
        reason = self.denied(self.commit(r, "git commit -m x"))
        self.assertIn("long_one is 120 code lines long (hard limit 100; new)", reason)
        self.assertIn("broom known --accept", reason, "a severe smell doesn't pass on a retry")
        (r / "a.py").write_text(py_function("long_one", 60))
        self.sh(r, "git", "add", "a.py")
        reason = self.denied(self.commit(r, "git commit -m x"))
        self.assertIn("long_one is 60 code lines long (over 50; new)", reason)
        self.assertIn("broom known --accept", reason, "a hint doesn't pass on a retry either")

    @unittest.skipUnless(HAS_PY, "ruff missing")
    def test_smells_count_only_what_the_change_made_worse(self) -> None:
        r = self.repo({"a.py": py_function("legacy", 150)})
        (r / "a.py").write_text(py_function("legacy", 150).replace("x += 3\n", "x += 333\n"))
        self.sh(r, "git", "add", "a.py")
        out = self.commit(r, "git commit -m same-size")
        self.assertEqual(self.denied(out), "", "a legacy function of the same size stops nothing")
        self.assertIn("legacy is 150 code lines long (hard limit 100; was 150: old", self.noted(out), "but it is told")
        (r / "a.py").write_text(py_function("legacy", 155))
        self.sh(r, "git", "add", "a.py")
        reason = self.denied(self.commit(r, "git commit -m x"))
        self.assertIn("legacy is 155 code lines long (hard limit 100; was 150)", reason)

    @unittest.skipUnless(HAS_PY, "ruff missing")
    def test_repo_limits_move_the_bar_and_off_turns_smells_off(self) -> None:
        r = self.repo({"a.py": "x = 1\n", ".broom.json": '{"limits": {"file_lines": [10, 20]}}'})
        (r / "a.py").write_text("".join(f"x{i} = {i}\n" for i in range(25)))
        self.sh(r, "git", "add", "a.py")
        self.assertIn("the file is 25 code lines long (hard limit 20; new)", self.denied(self.commit(r, "git commit -m x")))
        (r / ".broom.json").write_text('{"smells": "off", "limits": {"file_lines": [10, 20]}}')
        self.assertEqual(self.denied(self.commit(r, "git commit -m x")), "")
        item = next(i for i in self.doctor(r, self.fake_path())["items"] if i["tool"] == ".broom.json")
        self.assertEqual(item["status"], "ok", "smells and limits are known keys")

    @unittest.skipUnless(HAS_PY, "ruff missing")
    def test_turn_end_blocks_a_hint_again_and_stopping_twice_doesnt_excuse_a_smell_at_the_commit(self) -> None:
        r = self.repo({"a.py": "x = 1\n"})
        (r / "a.py").write_text(py_function("medium", 60))
        out = self.stop_turn(r, r / "a.py", "s3")
        self.assertEqual(out.get("decision"), "block")
        self.assertIn("medium is 60 code lines long (over 50; new)", out["reason"])
        again = self.hook("stop", {"session_id": "s3", "cwd": str(r)})
        self.assertEqual(again.get("decision"), "block", "stopping again passes nothing")
        (r / "a.py").write_text(py_function("huge", 120))
        self.assertIn("huge is 120 code lines long", self.stop_turn(r, r / "a.py", "s4")["reason"])
        self.hook("stop", {"session_id": "s4", "cwd": str(r)})
        self.sh(r, "git", "add", "a.py")
        self.assertIn("huge is 120", self.denied(self.commit(r, "git commit -m x")), "stopping twice doesn't excuse it")

    @unittest.skipUnless(HAS_PY, "ruff missing")
    def test_sweep_reports_smells(self) -> None:
        r = self.repo({"a.py": py_function("old_and_long", 120)})
        out = self.cli(r, "sweep", "--all", "--check")
        self.assertEqual(out.returncode, 1)
        self.assertIn("code smell(s) in the repo", out.stdout)
        self.assertIn("old_and_long is 120 code lines long", out.stdout)  # and, nothing calling it, dead code
        self.assertEqual(self.cli(r, "sweep", "--check").returncode, 0, "nothing changed, nothing made worse")

    def test_smells_in_ts_go_and_swift(self) -> None:
        names = "abcdefghi"
        samples = {
            "a.ts": ("oxlint", "export function many(" + ", ".join(f"{n}: number" for n in names) + ") {\n"
                     "  return a;\n}\n"),
            "go/a.go": ("golangci-lint", "package a\n\nfunc Many(" + ", ".join(names) + " int) int {\n\treturn a\n}\n"),
            "a.swift": ("swiftlint", "func many(" + ", ".join(f"_ {n}: Int" for n in names) + ") -> Int {\n"
                        "    return a\n}\n"),
        }
        r = self.repo({"README.md": "x\n"})
        for rel, (tool, text) in samples.items():
            with self.subTest(rel):
                if not shutil.which(tool):
                    self.skipTest(f"{tool} missing")
                (r / rel).parent.mkdir(parents=True, exist_ok=True)
                (r / rel).write_text(text)
                with no_depcruise():
                    found, notes = find_smells(r, [r / rel], "HEAD")
                self.assertEqual(notes, [])
                self.assertIn("takes 9 parameters (hard limit 8; new)", " ".join(s.text() for s in found))


class BaseFailureTest(BroomCase):
    @unittest.skipUnless(shutil.which("ruff") and shutil.which("ast-grep"), "ruff or ast-grep missing")
    def test_a_tool_that_fails_on_the_base_alone_calls_none_of_its_smells_new(self) -> None:
        """A ruff that exits 2 and prints nothing, only on the base's text: each smell it finds in the change would
        read as new, so its rows are left out of the comparison and a note says why."""
        body = "def f(a, b, c, d, e, f, g, h, i):\n    return a\n"
        r = self.repo({"a.py": "# fail-ruff\n" + body,
                       ".broom.json": '{"smells_off": ["dead_code", "duplicate_lines"]}'})
        (r / "a.py").write_text(body + "\n\nX = 1\n")
        fakes = {"ruff": 'if /usr/bin/grep -q -e fail-ruff -- "$@" 2>/dev/null; then echo "error: cannot read" >&2; '
                         f'exit 2; fi\nexec {shutil.which("ruff")} "$@"'}
        with mock.patch.dict(os.environ, {"PATH": self.fake_path(keep=("ast-grep",), fakes=fakes)["PATH"]}):
            found, notes = find_smells(r, [r / "a.py"], "HEAD")
        self.assertEqual([s.metric for s in found if s.metric == "params"], [], notes)
        self.assertIn("failed:ruff smells not compared, as it failed measuring the base: ruff failed measuring smells (exit 2): "
                      "error: cannot read", notes)


class GoNumberTest(BroomCase):
    @unittest.skipUnless(shutil.which("golangci-lint"), "golangci-lint missing")
    def test_a_go_number_counts_unless_it_is_minus_one_zero_one_or_two(self) -> None:
        r = self.repo({"go.mod": "module example.com/m\n\ngo 1.22\n", "a.go": "package a\n",
                       ".broom.json": '{"smells_off": ["dead_code"]}'})
        body = ("package a\n\nfunc F(x int) int {\n\ta := x / 2\n\tb := x - -1\n\tc := x * 0\n\td := x * 100\n"
                "\treturn a + b + c + d\n}\n")
        (r / "a.go").write_text(body)
        found, _ = find_smells(r, [r / "a.go"], "HEAD")
        self.assertEqual([(s.value, s.added) for s in found if s.metric == "magic_numbers"], [(1, [7])])

    @unittest.skipUnless(shutil.which("golangci-lint"), "golangci-lint missing")
    def test_a_test_that_embeds_data_leaves_the_smells_of_the_code_measured(self) -> None:
        r = self.repo({"go.mod": "module example.com/m\n\ngo 1.22\n", "a.go": "package a\n",
                       "testdata/cases.txt": "x\n", ".broom.json": '{"smells_off": ["dead_code"]}'})
        (r / "a.go").write_text("package a\n\nfunc F(x int) int {\n\treturn x * 100\n}\n")
        (r / "a_test.go").write_text(
            'package a\n\nimport _ "embed"\n\n//go:embed testdata/cases.txt\nvar cases string\n')
        found, notes = find_smells(r, [r / "a.go", r / "a_test.go"], "HEAD")
        self.assertEqual([(s.file.name, s.metric) for s in found if s.metric == "magic_numbers"],
                         [("a.go", "magic_numbers")], notes)


class TestCallbackTest(BroomCase):
    @unittest.skipUnless(shutil.which("ast-grep"), "ast-grep missing")
    def test_a_describe_or_it_callback_is_told_by_the_call_it_is_given_to(self) -> None:
        (self.tmp / "a.test.ts").write_text(
            'describe("x", () => {\n  it.each([1])("y", function (n) {\n  });\n});\n'
            'const s = \'describe("x", () => {\';\nconst f = () => {\n  run();\n};\n'
            'describe(\n  "z",\n  async () => {},\n);\n')
        r = Reader(self.tmp, "js", [])
        for line in (1, 2, 5, 6, 11):
            r.add("a.test.ts", line, "function_lines", 120, f"f{line}")
        drop_test_callbacks(r, ["a.test.ts"])
        self.assertEqual([row.line for row in r.rows], [5, 6], "a `describe(` in a string, or a plain function, counts")
