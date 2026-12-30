"""What a tool leaves in the temporary folder when it is cut off goes with its run, and what a broom that was killed
itself left goes with the next one."""

from __future__ import annotations

import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from support import BroomCase

from broom import langlint
from broom.gitutil import CLOCK
from broom.scratch import PREFIX, scratch
from broom.smells import find_smells

# What go does, and golangci-lint through it: a build folder it deletes when it ends by itself, and on no SIGTERM.
BUILDS = 'echo "$0" >> "$RAN"; mkdir "${GOTMPDIR:-$TMPDIR}/go-build$$"; sleep 30'


class ScratchCase(BroomCase):
    def setUp(self) -> None:
        super().setUp()
        self.temp = self.tmp / "temp"  # the system's temporary folder, for this process and for what it starts
        self.temp.mkdir()
        self.ran = self.tmp / "ran"
        env = {**self.fake_path(keep=("sleep", "mkdir"), fakes={"go": BUILDS, "golangci-lint": BUILDS}),
               "TMPDIR": str(self.temp), "RAN": str(self.ran)}
        for patch in (mock.patch.object(tempfile, "tempdir", str(self.temp)), mock.patch.dict(os.environ, env)):
            patch.start()
            self.addCleanup(patch.stop)

    def tearDown(self) -> None:
        CLOCK.end, CLOCK.env = None, {}
        super().tearDown()

    def left(self) -> list:
        """The names of what is in the temporary folder."""
        return sorted(p.name for p in self.temp.iterdir())


class CutOffGoToolTest(ScratchCase):
    def setUp(self) -> None:
        super().setUp()
        self.r = self.repo({"go.mod": "module m\n\ngo 1.22\n", "a.go": "package a\n"})
        (self.r / "a.go").write_text("package a\n\nfunc f() int { return 1 }\n")

    def assert_ran_and_left_nothing(self, times: int, notes: list) -> None:
        self.assertGreaterEqual(len(self.ran.read_text().splitlines()), times, "the tool made its build folder")
        self.assertTrue([n for n in notes if n.startswith("timeout:")], notes)
        self.assertEqual(self.left(), [], "a build folder stayed on the disk")

    def test_golangci_lint_leaves_no_build_folder(self) -> None:
        CLOCK.start(1)
        _, notes = langlint.check_go(self.r, [self.r / "a.go"], self.r)  # it takes all the time there is, so no vet
        self.assert_ran_and_left_nothing(1, notes)

    def test_go_vet_leaves_no_build_folder(self) -> None:
        (Path(os.environ["PATH"]) / "golangci-lint").write_text("#!/bin/sh\necho '{}'\n")
        CLOCK.start(1)
        _, notes = langlint.check_go(self.r, [self.r / "a.go"], self.r)
        self.assert_ran_and_left_nothing(1, notes)

    def test_measuring_smells_leaves_no_build_folder(self) -> None:
        (Path(os.environ["PATH"]) / "go").unlink()  # else it is asked first which packages it builds, till the end
        CLOCK.start(2)
        _, notes = find_smells(self.r, [self.r / "a.go"], "HEAD")
        self.assert_ran_and_left_nothing(2, notes)  # in the scratch copy and in the real tree


class AbandonedFolderTest(ScratchCase):
    def folder(self, pid: int) -> Path:
        """A run's folder of the process `pid`, with a checkout of the repo in it as jscpd makes one."""
        d = self.temp / f"{PREFIX}{pid}-abc"
        d.mkdir()
        self.sh(self.r, "git", "worktree", "add", "-q", "--detach", str(d / "cpd-base-ref-1-0"))
        return d

    def setUp(self) -> None:
        super().setUp()
        self.r = self.repo({"a.py": "x = 1\n"})
        gone = subprocess.Popen(["sleep", "0"])
        gone.wait()
        self.gone = gone.pid

    def entries(self) -> int:
        """How many linked worktrees git lists."""
        return self.sh(self.r, "git", "worktree", "list", "--porcelain").count("worktree ") - 1

    def test_the_folder_of_a_broom_that_was_killed_goes_at_the_next_run_with_its_entry_in_git(self) -> None:
        self.folder(self.gone)
        with scratch() as mine:
            self.assertEqual(self.left(), [mine.name])
            self.assertEqual(self.entries(), 0)
        self.assertEqual(self.left(), [])

    def test_the_folder_of_a_broom_that_runs_stays(self) -> None:
        running = self.folder(os.getppid())
        with scratch():
            pass
        self.assertEqual((self.left(), self.entries()), ([running.name], 1))

    def test_what_is_not_brooms_own_folder_stays(self) -> None:
        elsewhere = self.tmp / "elsewhere"
        elsewhere.mkdir()
        (elsewhere / "file").write_text("")
        (self.temp / f"{PREFIX}{self.gone}-link").symlink_to(elsewhere)
        (self.temp / f"{PREFIX}notes").mkdir()
        (self.temp / f"cpd-base-ref-{self.gone}-0").mkdir()
        before = self.left()
        with scratch():
            pass
        self.assertEqual(self.left(), before)
        self.assertTrue((elsewhere / "file").exists())

    def test_a_folder_another_user_put_there_is_not_read(self) -> None:
        """In a shared /tmp anyone can make one whose `.git` names an entry of the person's own repo."""
        theirs = self.folder(self.gone)
        with mock.patch("os.getuid", return_value=os.getuid() + 1), scratch():
            pass
        self.assertEqual((self.left(), self.entries()), ([theirs.name], 1))


if __name__ == "__main__":
    unittest.main()
