"""The limits card: the slimmed bar told once per session or subagent on its first code edit."""

from __future__ import annotations

import json
import unittest
from pathlib import Path

from support import CARD, HAS_PY, BroomCase

BAR = (
    "broom's bar in this repo: functions up to 50 lines (hard limit 100), files up to 400 (1000), test files up to "
    "800 (2000), parameters up to 5 (8), nesting up to 4 (6), complexity up to 10 (20). "
    "Lengths count code lines (comments and blanks are free). "
    "Also blocked if added: a lint suppression without a reason, a swallowed error or commented-out code. "
    "In tests, only a skipped test, a broad or missing assertion, a swallowed error and a suppression stop a change. "
    "Run the project's tests after your last code change, in the foreground and unpiped or after `set -o pipefail`."
)


class LimitsCardTest(BroomCase):
    def py_repo(self, config: dict = None) -> Path:
        extra = {".broom.json": json.dumps(config)} if config is not None else {}
        return self.repo({"pyproject.toml": "[project]\nname = 'x'\n", "a.py": "x = 1\n", "b.py": "y = 2\n",
                          "README.md": "hi\n", **extra})

    def edit(self, r: Path, name: str = "a.py", session: str = "s1", agent_id: str = "", **options: str) -> dict:
        payload = {"session_id": session, "cwd": str(r), "tool_name": "Edit",
                   "tool_input": {"file_path": str(r / name)}}
        if agent_id:
            payload["agent_id"] = agent_id
        return self.hook("edit", payload, cwd=r, **options)

    def card(self, r: Path, name: str = "a.py", session: str = "s1", agent_id: str = "", **options: str) -> str:
        text = self.edit(r, name, session, agent_id=agent_id, **options).get("hookSpecificOutput", {}).get(
            "additionalContext", "")
        return next((x for x in text.split("\n\n") if x.startswith(CARD)), "")

    def test_session_start_stays_silent_and_first_code_edit_tells_card(self) -> None:
        r = self.py_repo()
        env = self.fake_path()
        self.assertEqual(self.cli(r, "setup", "--dismiss", env=env).returncode, 0)
        self.assertEqual(self.session(r, "s1", env), {}, "SessionStart does not emit the limits card")
        self.assertEqual(self.edit(r, "README.md", "s1"), {}, "non-code edit gets no card")
        self.assertEqual(self.card(r, "a.py", "s1"), BAR)
        self.assertEqual(self.edit(r, "b.py", "s1"), {}, "once per session per repo")
        self.assertEqual(self.card(r, "a.py", "s2"), BAR, "a new session hears it again")
        self.assertEqual(self.card(r, "a.py", "s1", agent_id="sub-1"), BAR, "each subagent hears it once")
        self.assertEqual(self.edit(r, "b.py", "s1", agent_id="sub-1"), {})

    def test_excluded_outside_repo_smells_off_and_check_on_off_emit_no_card(self) -> None:
        r = self.py_repo({"exclude": ["gen/**"], "gen/g.py": "x = 1\n"})
        self.assertEqual(self.edit(r, "gen/g.py"), {}, "excluded by .broom.json")
        draft = self.tmp / "draft.py"
        draft.write_text("x = 1\n")
        self.assertEqual(self.hook("edit", {"session_id": "s1", "cwd": str(r), "tool_name": "Write",
                                            "tool_input": {"file_path": str(draft)}}, cwd=r), {}, "outside any repo")
        self.assertEqual(self.card(self.py_repo({"smells": "off"})), "", "smells are off")
        self.assertEqual(self.edit(self.py_repo(), check_on="off"), {}, "check_on is off")

    def test_the_cards_numbers_are_the_repos_own(self) -> None:
        r = self.py_repo({"limits": {"function_lines": [30, 60], "file_lines": [200, 500], "params": [3, 6]}})
        card = self.card(r)
        self.assertIn("functions up to 30 lines (hard limit 60), files up to 200 (500), test files up to 400 (1000), "
                      "parameters up to 3 (6), nesting up to 4 (6), complexity up to 10 (20).", card)

    def test_the_card_names_a_limit_that_differs_for_test_files(self) -> None:
        r = self.py_repo({"test_limits": {"function_lines": [300, 600]}})
        self.assertIn("functions up to 50 lines (hard limit 100), test functions up to 300 lines (600), files up to "
                      "400 (1000), test files up to 800 (2000), parameters", self.card(r),
                      "tests' limits aren't the bar for code, and each is said beside it")
        r = self.py_repo({"test_limits": {"file_lines": [400, 1000]}})
        self.assertIn("files up to 400 (1000), parameters", self.card(r), "a repo that holds its tests to the code's")
        r = self.py_repo({"smells_off": ["file_lines"]})
        self.assertNotIn("files up to", self.card(r), "a smell turned off is left out for tests too")

    def test_a_smell_the_repo_turned_off_is_left_out(self) -> None:
        r = self.py_repo({"smells_off": ["function_lines", "complexity", "commented_code"]})
        card = self.card(r)
        self.assertIn("files up to 400 (hard limit 1000), test files up to 800 (2000), parameters up to 5 (8), nesting up to 4 "
                      "(6).", card)
        self.assertNotIn("functions up to", card)
        self.assertNotIn("complexity", card)
        self.assertIn("Also blocked if added: a lint suppression without a reason or a swallowed error.", card)
        self.assertNotIn("commented-out", card)
        self.assertIn("Lengths count code lines", card, "a file's length is still named")
        r = self.py_repo({"smells_off": ["suppression", "swallowed_error", "commented_code"]})
        self.assertNotIn("blocked if added", self.card(r).lower())
        r = self.py_repo({"smells_off": ["function_lines", "file_lines"]})
        self.assertNotIn("Lengths count", self.card(r), "no length is named, so what one counts isn't said")
        self.assertNotIn("Run the project's tests", self.card(self.py_repo({"smells_off": ["tests_not_run"]})))
        self.assertNotIn("Run the project's tests", self.card(self.py_repo({"check_on": "commit"})))

    @unittest.skipUnless(HAS_PY, "ruff missing")
    def test_first_code_edit_with_lint_finding_combines_card_and_lint_once(self) -> None:
        r = self.py_repo()
        (r / "a.py").write_text("import os\nx = 1\n")
        out = self.edit(r)
        self.assertEqual(list(out), ["hookSpecificOutput"])
        text = out["hookSpecificOutput"]["additionalContext"]
        self.assertTrue(text.startswith(BAR + "\n\n"), text)
        self.assertIn("F401", text)
