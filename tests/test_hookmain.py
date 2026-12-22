"""`broom hook <event>`: the way in for Claude Code's hooks, which never lets a broken input stop the work."""

from __future__ import annotations

import json
import subprocess
import unittest

from support import BROOM, BroomCase


class HookMainTest(BroomCase):
    def raw(self, event: str, text: str) -> subprocess.CompletedProcess:
        r = self.repo({"a.py": "x = 1\n"})
        return subprocess.run([str(BROOM), "hook", event], input=text, capture_output=True, text=True, env=self.env,
                              cwd=r)

    def test_input_that_is_no_json_object_does_nothing_and_stops_nothing(self) -> None:
        for event in ("edit", "stop", "prompt", "commit"):
            for text in ("", "not json", "[1, 2]"):
                out = self.raw(event, text)
                self.assertEqual((out.returncode, out.stdout), (0, ""), f"{event}: {text!r} {out.stderr}")

    def test_a_hook_that_fails_is_on_record_in_the_repo_it_was_called_for(self) -> None:
        here, there = self.repo({"a.py": "x = 1\n"}), self.repo({"b.py": "x = 1\n"})
        broken = json.dumps({"cwd": str(there), "tool_name": "Bash", "tool_input": ["git commit"]})
        out = subprocess.run([str(BROOM), "hook", "commit"], input=broken, capture_output=True, text=True, env=self.env,
                             cwd=here)
        self.assertEqual((out.returncode, out.stdout), (0, ""))
        self.assertIn("broom hook commit:", out.stderr)
        rows = [json.loads(x) for x in (there / ".broom/ledger.jsonl").read_text().splitlines()]
        self.assertEqual([r["event"] for r in rows], ["error"])
        self.assertFalse((here / ".broom").exists(), "the directory it ran in has no part in it")

    def test_an_event_nobody_handles_is_refused(self) -> None:
        out = self.raw("nonsense", "{}")
        self.assertEqual(out.returncode, 2)
        self.assertIn("invalid choice", out.stderr)


if __name__ == "__main__":
    unittest.main()
