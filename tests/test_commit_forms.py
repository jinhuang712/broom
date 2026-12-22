"""The files a commit takes, for the ways `git add` and `git commit` are written: the check sees each file the commit
takes and none that it leaves, and says so where only the shell can tell."""

from __future__ import annotations

import os
import unittest
from unittest import mock

from support import BroomCase, py_function

from broom.commitgate import commit_plans
from broom.gitcmd import command_dirs, parse

NEW = ("bad.py", "sub/bad.py", "sub/deep/bad.py", "ign/bad.py", "\u574f.py", "b$x.py")
ALL = {"bad.py", "sub/bad.py", "sub/deep/bad.py", "\u574f.py", "b$x.py"}  # what git doesn't ignore
MESSAGE = "\"$(cat <<'EOF'\nit's (a) $HOME and `*.py`\nEOF\n)\""


class CommitFormsTest(BroomCase):
    def setUp(self) -> None:
        super().setUp()
        self.r = self.repo({"ok.py": "x = 1\n", ".gitignore": "ign/\n", "sub/ok.py": "y = 1\n"})
        for name in NEW:
            (self.r / name).parent.mkdir(parents=True, exist_ok=True)
            (self.r / name).write_text("x = 1\n")

    def takes(self, command: str) -> tuple:
        """The new files the plans of `command` hold, and whether one of them is open."""
        plans = commit_plans(parse(command, self.r))
        files = {str(f.relative_to(self.r.resolve())) for p in plans for f in p.files}
        return files, any(p.unread for p in plans)

    def test_a_path_is_matched_as_the_shell_and_git_match_it(self) -> None:
        for command, files in (
                ("git add *.py && git commit -m x", {"bad.py", "\u574f.py", "b$x.py"}),
                ("git add sub/*.py && git commit -m x", {"sub/bad.py"}),
                ("git add b?d.py && git commit -m x", {"bad.py"}),
                ("git add \"*.py\" && git commit -m x", ALL),
                ("git add '*.py' && git commit -m x", ALL),
                ("git add \\*.py && git commit -m x", ALL),
                ("git add sub/**/*.py && git commit -m x", {"sub/bad.py", "sub/deep/bad.py"}),
                ("git add . ':!sub' && git commit -m x", ALL - {"sub/bad.py", "sub/deep/bad.py"}),
                ("cd sub && git add . && git commit -m x", {"sub/bad.py", "sub/deep/bad.py"}),
                ("cd sub && git add :/ && git commit -m x", ALL),
                ("cd sub && git add -A && git commit -m x", ALL),
                ("git add 'b$x.py' && git commit -m x", {"b$x.py"}),
                ("git add -u && git commit -m x", set()),
                ("git add nothing*.py && git commit -m x", set()),
                ("git add -A; git commit -m x '*bad.py'", {"bad.py", "sub/bad.py", "sub/deep/bad.py"}),
                ("git add -A; git commit -m x sub", {"sub/bad.py", "sub/deep/bad.py"})):
            self.assertEqual(self.takes(command), (files, False), command)

    def test_a_forced_add_takes_the_ignored_files_it_names(self) -> None:
        for command in ("git add -f ign/bad.py", "git add --force ign", "git add -Af ign"):
            self.assertEqual(self.takes(f"{command} && git commit -m x"), ({"ign/bad.py"}, False), command)
        self.assertEqual(self.takes("git add ign/bad.py; git commit -m x"), (set(), False), "git refuses it")

    def test_the_home_folder_is_the_shells_to_fill_in(self) -> None:
        with mock.patch.dict(os.environ, {"HOME": str(self.r.parent)}):
            self.assertEqual(self.takes(f"git add ~/{self.r.name}/bad.py && git commit -m x"), ({"bad.py"}, False))
            self.assertEqual(self.takes("git add '~/bad.py' && git commit -m x"), (set(), False), "in quotes it is a name")

    def test_a_command_in_another_is_found(self) -> None:
        for command in ("bash -c 'git add bad.py && git commit -m x'", "zsh -lc \"git add bad.py; git commit -m x\"",
                        "if true; then git add bad.py; git commit -m x; fi", "! git add bad.py || git commit -m x",
                        "git add bad.py; out=$(git commit -m x 2>&1); echo $out",
                        "git add bad.py && echo \"done: $(git commit -m x)\"",
                        f"git add bad.py && git commit -m {MESSAGE}"):
            self.assertEqual(self.takes(command), ({"bad.py"}, False), command)
        self.assertEqual(self.takes("echo 'git add . && git commit -m x'"), (set(), False), "a quoted text is no command")

    def test_the_top_of_the_repo_is_known(self) -> None:
        for command in ("cd \"$(git rev-parse --show-toplevel)\" && git add bad.py && git commit -m x",
                        "cd $(git rev-parse --show-toplevel 2>/dev/null); git add bad.py; git commit -m x",
                        "TOP=$(git rev-parse --show-toplevel); git -C $TOP add bad.py; git -C \"$TOP\" commit -m x"):
            here = commit_plans(parse(command, self.r / "sub"))
            self.assertEqual([{f.name for f in p.files} for p in here], [{"bad.py"}], command)
        other = commit_plans(parse(f"cd {self.r} && cd $(git rev-parse --show-toplevel) && git add bad.py && git commit -m x",
                                   self.tmp))
        self.assertEqual([p.repo for p in other], [self.r.resolve()], "of the repo the line has come to")
        self.assertEqual(command_dirs("cd \"$(git rev-parse --show-toplevel)\" && pytest", self.r / "sub"),
                         [(["pytest"], self.r.resolve())], "for a test run too")

    def test_what_only_the_shell_can_tell_leaves_the_commit_open(self) -> None:
        for command, files in (
                ("git add $(git ls-files -o) && git commit -m x", set()),
                ("git add `git ls-files -o` && git commit -m x", set()),
                ("git add ok.py $MORE_FILES_UNKNOWN sub && git commit -m x", {"sub/bad.py", "sub/deep/bad.py"}),
                ("for f in *.py; do git add $f; done; git commit -m x", set()),
                ("git ls-files -o | xargs git add && git commit -m x", set()),
                ("git add {bad,ok}.py && git commit -m x", set()),
                ("git add --pathspec-from-file=list; git commit -m x", set()),
                ("git add -A; git commit -m x $(cat list)", set()),
                ("cd \"$WHERE_UNKNOWN\" && git add -A; cd " + "{r}" + " && git commit -m x", set()),
                ("git add -A && git commit -F - <<EOF\nit's never closed", set())):
            self.assertEqual(self.takes(command.replace("{r}", str(self.r))), (files, True), command)

    def test_the_hook_says_what_it_did_not_check(self) -> None:
        (self.r / "bad.py").write_text(py_function("huge", 120))
        open_commit = self.commit(self.r, "git add $(git ls-files -o) && git commit -m x")
        self.assertEqual(self.denied(open_commit), "")
        self.assertIn("can't tell every file this commit takes", self.noted(open_commit))
        self.assertIn("It checked none of them", self.noted(open_commit))
        for command in ("cd \"$WHERE_UNKNOWN\" && git commit -am x", "cd - && git commit -am x",
                        "git -C $WHERE_UNKNOWN commit -am x"):
            self.assertIn("can't tell which repo this commit runs in", self.noted(self.commit(self.r, command)), command)
        self.assertEqual(self.commit(self.r, "git add $(git ls-files -o) && git commit -m x", check_on="off"), {})
        self.assertIn("huge is 120", self.denied(self.commit(self.r, "git add *.py && git commit -m x")))
        partly = self.denied(self.commit(self.r, "git add bad.py $(git ls-files -o sub) && git commit -m x"))
        self.assertIn("huge is 120", partly)
        self.assertIn("It checked 1 of them", partly)


if __name__ == "__main__":
    unittest.main()
