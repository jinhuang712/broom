"""A check whose tool fails gives no verdict: broom says so, calls nothing fixed or passed, and finds it all again once the
tool works."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import unittest
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import NamedTuple
from unittest import mock

from support import BROOM, HAS_GO, BroomCase

from broom.gate import note_text
from broom.langlint import check_go, check_rust
from broom.ledger import OUTCOME_EVENTS, SKIP_PREFIXES
from broom.realtree import rust_messages
from broom.rustcycles import rust_import_cycles
from broom.syntax import MISSING
from broom.touched import function_spans

HAS_CARGO = shutil.which("cargo-clippy") is not None
CRATE = '[package]\nname = "a"\nversion = "0.1.0"\nedition = "2021"\n'
MODULE = "module a\n\ngo 1.22\n"
WHY = "could not fetch the thing"


class Tool(NamedTuple):
    """A linter as a script: what it says is named in the notes, its program, a repo it checks, what it prints of a
    finding on line 1 of `file` ({r} is the repo), and its exit then."""

    says: str
    program: str
    files: dict
    file: str
    prints: str
    code: int


def row(**fields: object) -> str:
    return json.dumps(fields)


JS = {"package.json": "{}", "a.ts": "export const a = 1;\n"}
TOOLS = (
    Tool("cargo clippy", "cargo", {"Cargo.toml": CRATE, "src/lib.rs": "pub fn a() {}\n"}, "src/lib.rs", row(message={
        "level": "warning", "message": "bad", "code": {"code": "clippy::bad"},
        "spans": [{"is_primary": True, "file_name": "src/lib.rs", "line_start": 1, "column_start": 1}]}), 0),
    Tool("ruff", "ruff", {"a.py": "x = 1\n"}, "a.py", json.dumps([
        {"filename": "{r}/a.py", "location": {"row": 1, "column": 1}, "code": "F401", "message": "bad"}]), 1),
    Tool("golangci-lint", "golangci-lint", {"go.mod": MODULE, "a.go": "package a\n"}, "a.go", row(Issues=[
        {"FromLinter": "bad", "Text": "bad", "Pos": {"Filename": "{r}/a.go", "Line": 1, "Column": 1}}]), 1),
    Tool("go vet", "go", {"go.mod": MODULE, "a.go": "package a\n", "b/b.go": "package b\n"}, "a.go",
         "vet: b/b.go:1:1: bad", 1),
    Tool("tsc", "tsc", {**JS, "tsconfig.json": "{}"}, "a.ts", "a.ts(1,1): error TS1000: bad", 2),
    Tool("biome", "biome", {**JS, "biome.json": "{}"}, "a.ts", row(diagnostics=[
        {"category": "lint/bad", "message": "bad", "location": {"path": "a.ts", "start": {"line": 1, "column": 1}}}]), 1),
    Tool("oxlint", "oxlint", JS, "a.ts", row(diagnostics=[
        {"filename": "a.ts", "code": "bad", "message": "bad", "labels": [{"span": {"line": 1, "column": 1}}]}]), 1),
    Tool("eslint", "node_modules/.bin/eslint", {**JS, "eslint.config.js": ""}, "a.ts", json.dumps([
        {"filePath": "{r}/a.ts", "messages": [{"line": 1, "column": 1, "ruleId": "bad", "message": "bad"}]}]), 1),
    Tool("stylelint", "node_modules/.bin/stylelint", {"package.json": "{}", ".stylelintrc.json": "{}", "a.css": "a {}\n"},
         "a.css", json.dumps([{"source": "{r}/a.css", "warnings": [{"line": 1, "column": 1, "rule": "bad", "text": "bad"}]}]),
         2),
    Tool("swiftlint", "swiftlint", {"a.swift": "let a = 1\n"}, "a.swift", json.dumps([
        {"file": "{r}/a.swift", "line": 1, "character": 1, "rule_id": "bad", "reason": "bad"}]), 2),
    Tool("swift build", "swift", {"Package.swift": "let p = 1\n", "Sources/a/a.swift": "let a = 1\n"},
         "Sources/a/a.swift", "{r}/Sources/a/a.swift:1:1: error: bad", 1),
)


def try_commit(case: BroomCase, r: Path, env: dict) -> tuple:
    """One try of a commit in the repo `r`, a session of its own, with the tools of `env`: whether it was denied, what
    was said, and what the hook wrote to stderr. The environment is the caller's, so tries can run side by side."""
    data = {"session_id": r.name, "cwd": str(r), "hook_event_name": "PreToolUse", "tool_name": "Bash",
            "tool_use_id": uuid.uuid4().hex, "tool_input": {"command": "git commit -m x"}}
    done = subprocess.run([str(BROOM), "hook", "commit"], input=json.dumps(data), capture_output=True, text=True, env=env)
    said = json.loads(done.stdout or "{}")
    denied = case.denied(said)
    return bool(denied), denied or said.get("hookSpecificOutput", {}).get("additionalContext", ""), done.stderr


class ToolFailureTest(BroomCase):
    def commits(self, tool: Tool) -> list:
        """Three tries of one commit: the tool finds something, then it fails, then it works again. Each as whether the
        commit was denied, and what was said."""
        r = self.repo({**tool.files, ".gitignore": "node_modules\n",
                       ".broom.json": '{"smells": "off", "format_on": "off"}'}).resolve()
        broken = self.tmp / f"{r.name}-broken"
        script = (f"if [ -f '{broken}' ]; then echo 'error: {WHY}' >&2; exit 101; fi\n"
                  f"printf '%s\\n' '{tool.prints.replace('{r}', str(r))}'\nexit {tool.code}")
        local = "/" in tool.program
        env = self.fake_path(fakes={} if local else {tool.program: script})
        if local:
            (r / tool.program).parent.mkdir(parents=True)
            (r / tool.program).write_text(f"#!/bin/sh\n{script}\n")
            (r / tool.program).chmod(0o755)
        (r / tool.file).write_text(tool.files[tool.file].rstrip("\n") + " \n")
        self.sh(r, "git", "add", "-A")
        out = []
        for breaks in (False, True, False):
            if breaks:
                broken.touch()
            else:
                broken.unlink(missing_ok=True)
            out.append(try_commit(self, r, env))
        rows = [json.loads(x) for x in (r / ".broom/ledger.jsonl").read_text().splitlines()]
        return [*out, [x["event"] for x in rows if x["event"] in ("fix", "pass") or x.get("note", "").startswith("failed:")]]

    def test_a_failed_tool_is_told_and_what_it_found_before_is_neither_fixed_nor_passed(self) -> None:
        with ThreadPoolExecutor(4) as pool:
            for tool, (found, failed, again, events) in zip(TOOLS, pool.map(self.commits, TOOLS)):
                with self.subTest(tool.says):
                    self.assertTrue(found[0], f"it stops on the finding: {found}")
                    self.assertFalse(failed[0], "a broken check stops nothing")
                    self.assertIn(f"{tool.says} failed in", failed[1])
                    self.assertIn(WHY, failed[1])
                    self.assertTrue(again[0], "the same content is checked again, as nothing passed it")
                    self.assertEqual(events, ["skip"], "the failure is on record, and no fix")

    def test_a_failure_note_reads_without_its_mark(self) -> None:
        self.assertIn("failed:", SKIP_PREFIXES)
        self.assertEqual(note_text("failed:ruff failed in /r: no"), "ruff failed in /r: no")

    @unittest.skipUnless(HAS_CARGO, "cargo clippy missing")
    def test_a_crate_that_cant_be_built_is_told_and_a_compile_error_is_a_finding(self) -> None:
        r = self.repo({"Cargo.toml": CRATE + '\n[dependencies]\nnone = { path = "../none" }\n', "src/lib.rs": "pub fn a() {}\n"})
        issues, notes = check_rust(r, r)
        self.assertEqual(issues, [])
        self.assertRegex(notes[0], r"^failed:cargo clippy failed in .*none")
        for source, count in (("pub fn a() {}\n", 0), ('pub fn a() -> i32 { "" }\n', 1),
                              ("#![deny(clippy::all)]\npub fn a() -> i32 { return 1; }\n", 1)):
            (r / "Cargo.toml").write_text(CRATE)
            (r / "src/lib.rs").write_text(source)
            issues, notes = check_rust(r, r)
            self.assertEqual((len(issues), notes), (count, []), source)

    @unittest.skipUnless(HAS_GO, "go or golangci-lint missing")
    def test_a_module_go_cant_load_is_told_and_a_finding_of_vets_own_is_no_failure(self) -> None:
        r = self.repo({"go.mod": MODULE, "a.go": "package a\n", "b/b.go": "package b\n"})
        for source, failed in (('import "example.com/none"\n\nvar _ = none.X\n', True),
                               ('import "fmt"\n\nfunc F() { fmt.Printf("%d", "a") }\n', False)):
            (r / "b/b.go").write_text(f"package b\n\n{source}")
            notes = [n for n in check_go(r, [r / "a.go"], r)[1] if "go vet" in n]
            self.assertEqual([n.startswith("failed:go vet failed in") for n in notes], [True] if failed else [], source)


class Smelly(NamedTuple):
    """A smell only ast-grep reads: the repo's files, the file that gets it, and its text then."""

    files: dict
    file: str
    text: str


SMELLY = {
    "bool_params": Smelly(JS, "a.ts", "/** Does. */\nexport function f(on: boolean, n: number): number {\n  return on ? n : 0;\n}\n"),
    "skipped_test": Smelly(JS, "a.test.ts", 'it.skip("a", () => {\n  expect(1).toBe(1);\n});\n'),
    "globals": Smelly({"src/lib.rs": "//! A.\n"}, "src/lib.rs", "//! A.\nstatic mut STATE: i32 = 0;\n"),
    "import_cycle": Smelly({"src/lib.rs": "mod b;\nmod c;\n", "src/b.rs": "use crate::c::C;\n"}, "src/c.rs",
                           "use crate::b::B;\n"),
}
NO_OXLINT_FINDINGS = "echo '{\"diagnostics\": []}'"


@unittest.skipUnless(shutil.which("ast-grep"), "ast-grep missing")
class SmellToolFailureTest(BroomCase):
    def outcomes(self, r: Path) -> list:
        """What the ledger says became of the findings in `r`: the event and the rule of each."""
        rows = [json.loads(x) for x in (r / ".broom/ledger.jsonl").read_text().splitlines()]
        return [(x["event"], x["rule"], x.get("by")) for x in rows if x["event"] in OUTCOME_EVENTS]

    def tries(self, rule: str, broken: str) -> tuple:
        """Three tries of a commit that adds the smell `rule`, ast-grep `broken` (a script, none for a missing one) at the
        second, and the outcomes on record then. The text differs each time, so nothing measured before stands in."""
        files, file, text = SMELLY[rule]
        r = self.repo({**files, ".broom.json": '{"format_on": "off"}'})
        works = self.fake_path(keep=("ast-grep",), fakes={"oxlint": NO_OXLINT_FINDINGS})
        breaks = self.fake_path(fakes={"oxlint": NO_OXLINT_FINDINGS, **({"ast-grep": broken} if broken else {})})
        said = []
        for n, env in enumerate((works, breaks, works)):
            (r / file).write_text(f"{text}// try {n}\n")
            self.sh(r, "git", "add", "-A")
            said.append(try_commit(self, r, env))
        return said, self.outcomes(r)

    def test_a_smell_ast_grep_reads_stays_open_while_ast_grep_gives_no_verdict(self) -> None:
        cases = [(rule, how) for rule in SMELLY for how in (f"echo 'error: {WHY}' >&2; exit 101", "")]
        with ThreadPoolExecutor(4) as pool:
            for (rule, how), (said, outcomes) in zip(cases, pool.map(lambda c: self.tries(*c), cases)):
                with self.subTest(rule, ast_grep="fails" if how else "missing"):
                    self.assertEqual([denied for denied, *_ in said], [True, False, True], said)
                    self.assertIn(WHY if how else "brew install ast-grep", said[1][1])
                    self.assertEqual(set(outcomes), {("block", rule, "ast-grep")}, "no fix is on record")

    def test_a_tool_that_failed_on_the_base_alone_stops_nothing_and_passes_nothing(self) -> None:
        """The tool fails on the base's text. An old smell would read as new, and a new one can't be told from it: the
        commit goes ahead with a note, and the same content is stopped on the new one once the tool works."""
        ts, wide = SMELLY["bool_params"].text, "def {}(a, b, c, d, e, f, g, h, i):\n    return a\n"
        cases = {"ast-grep": ("a.ts", "//", ts, ts.replace("f(on", "g(on")),
                 "ruff": ("a.py", "#", wide.format("f"), "\n\n" + wide.format("g"))}
        for tool, (file, mark, old, new) in cases.items():
            if not shutil.which(tool):
                continue
            with self.subTest(tool):
                r = self.repo({"package.json": "{}", file: f"{mark} base-text\n{old}",
                               ".broom.json": '{"format_on": "off", "smells_off": ["missing_docs"]}'})
                broken = (f"if /usr/bin/grep -rqs base-text . --include={file}; then echo 'error: {WHY}' >&2; exit 101; fi\n"
                          f'exec {shutil.which(tool)} "$@"')
                keep, fakes = ("ast-grep", "ruff"), {"oxlint": NO_OXLINT_FINDINGS}
                (r / file).write_text(f"{mark} now\n{old}{new}")
                self.sh(r, "git", "add", "-A")
                denied, said, _ = try_commit(self, r, self.fake_path([t for t in keep if t != tool], {**fakes, tool: broken}))
                self.assertFalse(denied, said)
                self.assertIn(f"{tool} smells not compared, as it failed measuring the base", said)
                denied, said, _ = try_commit(self, r, self.fake_path(keep, fakes))
                self.assertTrue(denied, "what was not compared is not passed")
                self.assertNotIn("2 more", said, "the old one is old")

    def test_what_a_failed_ast_grep_leaves_out_of_the_real_tree_is_noted(self) -> None:
        r = self.repo({**SMELLY["import_cycle"].files, "src/c.rs": SMELLY["import_cycle"].text})
        rows = [json.dumps({"message": {"code": {"code": "unused_variables"}, "message": "unused variable: `x`", "spans": [
            {"is_primary": True, "file_name": "src/b.rs", "line_start": 1}]}})]
        with mock.patch.dict(os.environ, {"PATH": self.fake_path()["PATH"]}):
            for read in (lambda notes: rust_import_cycles(r, ["src/c.rs"], notes),
                         lambda notes: rust_messages(r, r, rows[0], {}, notes),
                         lambda notes: function_spans(r, ["src/c.rs"], notes)):
                notes: list = []
                self.assertFalse(read(notes))
                self.assertEqual(notes, [MISSING])


if __name__ == "__main__":
    unittest.main()
