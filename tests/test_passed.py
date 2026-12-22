"""Content that passed a check isn't checked again, file by file."""

from __future__ import annotations

import json
import unittest
from pathlib import Path
from unittest import mock

from support import HAS_PY, BroomCase

from broom import commitgate, passed
from broom.state import load_json
from broom.findings import Issue
from broom.smells import Smell


def hint(repo: Path, file: Path) -> Smell:
    return Smell(repo, file, 1, "todo", "", 1, None, "ruff", "hint", 1)


class PassedTests(BroomCase):
    def setUp(self) -> None:
        super().setUp()
        self.repo_dir = self.repo({"a.py": "x = 1\n", "b.py": "y = 2\n", "c.py": "z = 3\n"})
        self.files = [(self.repo_dir / n).resolve() for n in ("a.py", "b.py", "c.py")]
        patch = mock.patch.object(commitgate, "baseline_keys", return_value=set())
        patch.start()
        self.addCleanup(patch.stop)

    def check(self, hints=(), blocking=(), notes=()) -> list:
        """Run `checked` with fake tools; the files the checks were asked about."""
        asked = []

        def run_checks(files, **_kw):
            asked.append(sorted(f.name for f in files))
            return list(blocking), []

        with mock.patch.object(commitgate, "run_checks", run_checks), \
                mock.patch.object(commitgate, "select", lambda issues, *_a: list(issues)), \
                mock.patch.object(commitgate, "gate_smells", lambda _repo, _group, *_a: ([], list(hints), list(notes), 0)):
            commitgate.checked(list(self.files))
        return asked

    def test_a_file_with_a_hint_doesnt_keep_the_clean_ones_from_being_recorded(self) -> None:
        a = self.files[0]
        self.assertEqual(self.check(hints=[hint(self.repo_dir, a)]), [["a.py", "b.py", "c.py"]])
        self.assertEqual(self.check(hints=[hint(self.repo_dir, a)]), [["a.py"]], "b and c passed: only a again")

    def test_a_blocked_file_is_checked_again_and_the_clean_ones_are_not(self) -> None:
        b = self.files[1]
        issue = Issue("ruff", self.repo_dir, b, 1, 1, "E1", "bad")
        self.assertEqual(self.check(blocking=[issue]), [["a.py", "b.py", "c.py"]])
        self.assertEqual(self.check(blocking=[issue]), [["b.py"]])

    def test_a_finding_outside_the_files_records_nothing(self) -> None:
        elsewhere = Issue("tsc", self.repo_dir, (self.repo_dir / "other.py").resolve(), 1, 1, "TS1", "type error")
        self.check(blocking=[elsewhere])
        self.assertEqual(self.check(blocking=[elsewhere]), [["a.py", "b.py", "c.py"]])

    def test_a_tool_that_gave_no_verdict_records_nothing(self) -> None:
        for note in ("timeout:ruff in /x", "failed:ruff failed in /x: no", "missing:ruff (brew install ruff)"):
            self.check(notes=[note])
            self.assertEqual(self.check(notes=[note]), [["a.py", "b.py", "c.py"]], note)

    def test_a_note_on_an_optional_tool_keeps_nothing_from_being_recorded(self) -> None:
        self.check(notes=["optional:oxlint-tsgolint is missing"])
        self.assertEqual(self.check(), [])

    @unittest.skipUnless(HAS_PY, "ruff missing")
    def test_a_tool_installed_later_checks_the_content_that_went_through_without_it(self) -> None:
        r = self.repo({"a.py": "x = 1\n", ".broom.json": '{"smells": "off", "format_on": "off"}'})
        (r / "a.py").write_text("import os\nx = 1\n")
        self.sh(r, "git", "add", "a.py")
        self.env = self.fake_path()
        without = self.commit(r, "git commit -m x")
        self.assertEqual(self.denied(without), "", "a missing tool never blocks")
        self.assertIn("broom skipped: ruff", self.noted(without))
        self.env = self.fake_path(keep=("ruff",))
        self.assertIn("F401", self.denied(self.commit(r, "git commit -m x")))

    def test_clean_content_is_not_checked_again(self) -> None:
        self.check()
        self.assertEqual(self.check(), [], "every file passed: nothing runs")

    def test_content_that_passed_stays_passed_however_old_the_record_is(self) -> None:
        self.check()
        data = load_json(self.repo_dir / ".broom" / "passed.json", {})
        for record in data["."].values():
            record[1] = 0  # written at the dawn of time
        (self.repo_dir / ".broom" / "passed.json").write_text(json.dumps(data))
        self.assertEqual(self.check(), [], "the record's stamp only orders records: it expires nothing")

    def test_only_the_file_whose_content_changed_is_checked_again(self) -> None:
        self.check()
        self.files[1].write_text("y = 3\n")
        self.assertEqual(self.check(), [["b.py"]])

    def test_a_new_broom_version_checks_what_passed_again(self) -> None:
        self.check()
        with mock.patch.object(passed, "__version__", "99.0.0"):
            self.assertEqual(self.check(), [["a.py", "b.py", "c.py"]])
            self.assertEqual(self.check(), [], "and it passes under the new version too")

    def test_a_changed_broom_json_checks_what_passed_again(self) -> None:
        self.check()
        (self.repo_dir / ".broom.json").write_text('{"smells_off": ["magic_numbers"]}')
        self.assertEqual(self.check(), [["a.py", "b.py", "c.py"]])
        self.assertEqual(self.check(), [])
        (self.repo_dir / ".broom.json").unlink()
        self.assertEqual(self.check(), [["a.py", "b.py", "c.py"]], "no config is another bar")

    def test_the_file_keeps_the_newest_records_and_drops_the_oldest_first(self) -> None:
        with mock.patch.object(passed, "MAX_ENTRIES", 2):
            for name in ("a.py", "b.py", "c.py"):
                passed.record(self.repo_dir, [(self.repo_dir / name).resolve()])
        kept = load_json(self.repo_dir / ".broom" / "passed.json", {})["."]
        self.assertEqual(sorted(kept), ["b.py", "c.py"], "a.py was recorded first")


if __name__ == "__main__":
    unittest.main()
