"""Which session made a commit: a turn's end leaves out the commits another session made in the same checkout, and
keeps its own and those no session noted (goal G2)."""

from __future__ import annotations

import subprocess
import unittest
import uuid
from pathlib import Path

from support import BroomCase
from test_testrun import TEST_FILE_TEXT

THEIRS = '"""Theirs."""\n\ny = 1\n'
OURS = '"""Ours."""\n\nz = 1\n'


class OwnCommitsTest(BroomCase):
    def stop(self, r: Path, session: str) -> str:
        return self.hook("stop", {"session_id": session, "cwd": str(r), "permission_mode": "default"}).get("reason", "")

    def run_as(self, r: Path, session: str, command: str) -> None:
        """Session `session` runs the Bash `command` with its hooks before and after it, as Claude Code does: the one
        after a failure when the command fails."""
        call = {"session_id": session, "cwd": str(r), "tool_name": "Bash", "tool_input": {"command": command},
                "tool_use_id": uuid.uuid4().hex}
        answer = self.hook("commit", {**call, "hook_event_name": "PreToolUse"}).get("hookSpecificOutput", {})
        self.assertNotEqual(answer.get("permissionDecision"), "deny", answer)
        done = subprocess.run(command, shell=True, cwd=r, env=self.env, capture_output=True, text=True)
        if done.returncode:
            self.hook("test-failed", {**call, "hook_event_name": "PostToolUseFailure",
                                      "error": f"Exit code {done.returncode}"})
        else:
            self.hook("test-ran", {**call, "hook_event_name": "PostToolUse", "tool_response": {"stdout": ""}})

    def two_sessions(self) -> Path:
        """A repo with a tracked test, whose turn of session "mine" has begun."""
        r = self.repo({"a.py": "x = 1\n", "tests/test_a.py": TEST_FILE_TEXT})
        self.hook("prompt", {"session_id": "mine", "cwd": str(r)})
        return r

    def test_another_sessions_commit_in_the_same_checkout_is_not_the_turns(self) -> None:
        r = self.two_sessions()
        (r / "theirs.py").write_text(THEIRS)
        self.run_as(r, "other", "git add theirs.py && git commit -qm theirs")
        (r / "ours.py").write_text(OURS)
        self.run_as(r, "mine", "git add ours.py && git commit -qm ours")
        reason = self.stop(r, "mine")
        self.assertIn("tests_not_run  no test ran after the last change to code: ours.py", reason, "its own commit")
        self.assertNotIn("theirs.py", reason, "the other session made that commit")

    def test_a_commit_of_a_command_that_then_failed_is_noted(self) -> None:
        r = self.two_sessions()
        (r / "theirs.py").write_text(THEIRS)
        self.run_as(r, "other", "git add theirs.py && git commit -qm theirs && false")
        self.assertNotIn("theirs.py", self.stop(r, "mine"))

    def test_a_commit_no_session_noted_still_counts(self) -> None:
        r = self.two_sessions()
        (r / "theirs.py").write_text(THEIRS)
        self.sh(r, "git", "add", "theirs.py")
        self.sh(r, "git", "commit", "-qm", "by a script")
        self.assertIn("no test ran after the last change to code: theirs.py", self.stop(r, "mine"))

    def test_a_command_that_leaves_head_on_another_line_notes_none_of_that_line(self) -> None:
        r = self.two_sessions()
        branch = self.sh(r, "git", "branch", "--show-current").strip()
        self.sh(r, "git", "checkout", "-qb", "side")
        (r / "ours.py").write_text(OURS)
        self.sh(r, "git", "add", "ours.py")
        self.sh(r, "git", "commit", "-qm", "mine on the side line")
        self.sh(r, "git", "checkout", "-q", branch)
        (r / "theirs.py").write_text(THEIRS)
        self.run_as(r, "other", "git add theirs.py && git commit -qm theirs && git checkout -q side")
        self.assertIn("ours.py", self.stop(r, "mine"), "the other session's command made no commit of the side line")


if __name__ == "__main__":
    unittest.main()
