"""A repeated block is counted in code lines (decision 039), as every length is, and an import declaration is none of
them (decision 056)."""

from __future__ import annotations

import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from support import BroomCase

from broom import clones
from broom.clones import find_clones
from broom.smells import find_smells

# What jscpd 5.4.3 does for `--baseline-from-ref`: a linked worktree of the base in the temporary folder, which it
# removes when it ends by itself and leaves when a signal ends it. git locks a worktree until it is checked out.
CHECKS_OUT = 'tree="$TMPDIR/cpd-base-ref-$$-0"; git worktree add -q --detach "$tree" HEAD; '


class CloneLinesTest(BroomCase):
    @unittest.skipUnless(shutil.which("jscpd"), "jscpd missing")
    def test_a_copy_counts_the_code_lines_of_its_span_not_its_comments_and_blanks(self) -> None:
        notes = "".join(f"    # note {i} on the thing\n\n" for i in range(25))  # 50 lines, no code
        body = "".join(f"    x += {i}\n" for i in range(4))
        r = self.repo({"a.py": f"def one(x):\n{notes}{body}    return x\n"})
        (r / "b.py").write_text(f"def two(x):\n{notes}{body}    return x\n")
        found, _ = find_smells(r, [r / "b.py"], "HEAD")
        self.assertEqual([s for s in found if s.metric == "duplicate_lines"], [], "6 code lines in 56 lines")
        longer = "".join(f"    x += {i}\n" for i in range(12))
        (r / "c.py").write_text(f"def three(x):\n{notes}{longer}    return x\n")
        (r / "d.py").write_text(f"def four(x):\n{notes}{longer}    return x\n")
        found, _ = find_smells(r, [r / "d.py"], "HEAD")
        self.assertEqual([(s.level, s.value) for s in found if s.metric == "duplicate_lines"], [("hint", 14)],
                         "14 code lines in 64 lines")

    @unittest.skipUnless(shutil.which("jscpd") and shutil.which("ast-grep"), "jscpd or ast-grep missing")
    def test_modules_that_import_the_same_helpers_repeat_no_line(self) -> None:
        names = "".join(f"  helper{i},\n" for i in range(30))
        head = f'import {{ a, b }} from "./c.ts";\nimport {{\n{names}}} from "./turns.ts";\n'  # 33 lines
        r = self.repo({"one.ts": f"{head}export function one(): number {{\n  return 1;\n}}\n"})
        (r / "two.ts").write_text(f"{head}const two = 2;\nexport default two;\n")
        clones = find_clones(r, None, 10, [], [])
        self.assertEqual([(c.lines, c.other_lines) for c in clones], [(0, 0)], "jscpd sees 33 lines; none counts")
        body = "".join(f"  y += {i};\n" for i in range(10))
        same = f"{head}export function f(x: number): number {{\n  let y = x;\n{body}  return y;\n}}\n"
        (r / "three.ts").write_text(same)
        (r / "four.ts").write_text(same)
        found, _ = find_smells(r, [r / "four.ts"], "HEAD")
        self.assertEqual([(s.level, s.value) for s in found if s.metric == "duplicate_lines"], [("hint", 14)],
                         "the 14 lines of the function, not the 47 with its imports")

    @unittest.skipUnless(shutil.which("jscpd"), "jscpd missing")
    def test_a_worktree_inside_the_repo_is_no_copy_of_it(self) -> None:
        body = "".join(f"    x += {i}\n" for i in range(40))
        r = self.repo({"a.py": f"def one(x):\n{body}    return x\n"})
        self.sh(r, "git", "worktree", "add", "-q", "wt-inside", "-b", "wt-inside")
        (r / "b.py").write_text(f"def two(x):\n{body}    return x\n")
        pairs = {tuple(sorted((c.rel, c.other))) for c in find_clones(r, None, 10, [], [])}
        self.assertEqual(pairs, {("a.py", "b.py")}, "the worktree's a.py is a.py, not a copy of it")


class BaseCheckoutTest(BroomCase):
    """jscpd's checkout of the base goes with the run that made it, however jscpd ended."""

    def setUp(self) -> None:
        super().setUp()
        self.temp = self.tmp / "temp"  # the system's temporary folder, for this process and for what it starts
        self.temp.mkdir()
        for patch in (mock.patch.object(tempfile, "tempdir", str(self.temp)), mock.patch.object(clones, "TIMEOUT", 2)):
            patch.start()
            self.addCleanup(patch.stop)
        self.r = self.repo({"a.py": "x = 1\n"})

    def scan(self, script: str) -> list:
        """The notes of a scan against HEAD with `script` in place of jscpd."""
        env = {**self.fake_path(keep=("sleep",), fakes={"jscpd": script}), "TMPDIR": str(self.temp)}
        notes: list = []
        with mock.patch.dict(os.environ, env):
            find_clones(self.r, "HEAD", 10, [], notes)
        return notes

    def worktrees(self) -> list:
        """The names of the folders git lists as the repo's worktrees, the main one first."""
        rows = self.sh(self.r, "git", "worktree", "list", "--porcelain").splitlines()
        return [Path(row.split(" ", 1)[1]).name for row in rows if row.startswith("worktree ")]

    def assert_nothing_left(self) -> None:
        self.assertEqual(list(self.temp.iterdir()), [], "a checkout of the whole repo stayed on the disk")
        self.assertEqual(self.worktrees(), [self.r.name], "git still lists it")

    def test_a_scan_cut_off_at_the_timeout_leaves_no_checkout(self) -> None:
        self.assertEqual(self.scan(CHECKS_OUT + "sleep 30"), ["timeout:jscpd"])
        self.assert_nothing_left()

    def test_a_checkout_cut_off_half_way_is_locked_and_goes_too(self) -> None:
        self.assertEqual(self.scan(CHECKS_OUT + 'git worktree lock "$tree"; sleep 30'), ["timeout:jscpd"])
        self.assert_nothing_left()

    def test_a_jscpd_that_crashed_leaves_no_checkout(self) -> None:
        self.assertEqual(self.scan(CHECKS_OUT + "kill -KILL $$"), ["failed:jscpd failed: no report"])
        self.assert_nothing_left()

    def test_the_persons_own_worktrees_stay_even_one_whose_folder_is_away(self) -> None:
        for name in ("mine", "unmounted"):
            self.sh(self.r, "git", "worktree", "add", "-q", "--detach", str(self.tmp / name))
        (self.tmp / "unmounted").rename(self.tmp / "elsewhere")
        self.scan(CHECKS_OUT + "sleep 30")
        self.assertEqual(self.worktrees(), [self.r.name, "mine", "unmounted"])
        self.assertTrue((self.tmp / "mine" / "a.py").is_file())


if __name__ == "__main__":
    unittest.main()
