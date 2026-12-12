"""Tests for broom.jstree: the 6 TS/JS smells read via ast-grep across .ts, .tsx, .js, and .jsx."""

from __future__ import annotations

import shutil
import unittest
from typing import Dict, List, Tuple

from support import BroomCase

from broom.codelines import sg_code_lines
from broom.config import SMELL_LIMITS
from broom.jstree import js_text
from broom.reading import Reader


class JsTreeTest(BroomCase):
    def measure_tree(self, files: Dict[str, str], max_class: int = 250) -> Tuple[List[tuple], List[str]]:
        """Run `js_text` on `files` in a fresh repo with code lines computed from `sg_code_lines`."""
        r = self.repo(files)
        rels = sorted(files)
        notes: List[str] = []
        lim = {**SMELL_LIMITS, "type_lines": (max_class, max_class * 2)}
        reader = Reader(r, "ast-grep", notes)
        reader.code = {rel: sorted(lines) for rel, lines in sg_code_lines(r, rels, notes).items()}
        js_text(reader, rels, lim)
        rows = [(row.rel, row.line, row.metric, row.key, row.value, row.span) for row in reader.rows]
        return rows, notes

    @unittest.skipUnless(shutil.which("ast-grep"), "ast-grep missing")
    def test_classes_count_code_lines_and_ignore_comments_and_blanks(self) -> None:
        src = (
            "/** class doc */\n"
            "export class Big {\n"
            "  // leading comment\n"
            "  x = 1;\n\n"
            "  m() { return this.x; }\n"
            "  // trailing comment\n"
            "}\n"
            "export abstract class Small {\n"
            "  a() { return 1; }\n"
            "}\n"
        )
        rows, notes = self.measure_tree({"a.ts": src}, max_class=3)
        self.assertEqual(notes, [])
        types = [(line, key, val, span) for _, line, m, key, val, span in rows if m == "type_lines"]
        self.assertEqual(types, [(2, "Big", 4, 7)])

    @unittest.skipUnless(shutil.which("ast-grep"), "ast-grep missing")
    def test_bool_params_respects_setters_callbacks_and_object_or_fn_types(self) -> None:
        ts_src = (
            "/** doc */\nexport function flagFn(ok: boolean, opt?: boolean, def = false) { return [ok, opt, def]; }\n"
            "/** doc */\nexport function withOpts(opts: { ok: boolean }, cb: (flag: boolean) => void) { cb(opts.ok); }\n"
            "function setEnabled(v: boolean) { return v; }\n"
            "const setFlag = (v: boolean) => { const inner = (bad: boolean) => bad; return inner(v); };\n"
            "/** doc */\nexport class Box {\n"
            "  set active(v: boolean) {}\n"
            "  set(v: boolean) { return v; }\n"
            "  settle(v: boolean) { return v; }\n"
            "}\n"
            "[1, 2].map((_item, idxFlag = false) => idxFlag);\n"
        )
        js_src = (
            "export function jsFlag(flag = true) { return flag; }\n"
            "const setJs = (v = false) => v;\n"
            "items.filter((ok = false) => ok);\n"
        )
        rows, notes = self.measure_tree({"a.ts": ts_src, "b.js": js_src})
        self.assertEqual(notes, [])
        flags = [(rel, line, key) for rel, line, m, key, _, _ in rows if m == "bool_params"]
        self.assertEqual(flags, [
            ("a.ts", 2, "ok"), ("a.ts", 2, "opt"), ("a.ts", 2, "def"),
            ("a.ts", 6, "bad"), ("a.ts", 11, "v"), ("b.js", 1, "flag"),
        ])

    @unittest.skipUnless(shutil.which("ast-grep"), "ast-grep missing")
    def test_globals_catches_function_writes_and_respects_init_and_shadowing(self) -> None:
        src = (
            "let mutated = 0;\n"
            "let incMutated = 0;\n"
            "let topInit;\n"
            "if (true) { topInit = 1; }\n"
            "let shadowedParam = 0;\n"
            "let shadowedLocal = 0;\n"
            "let outerShadow = 0;\n"
            "/** doc */\nexport function bump() { mutated = 1; incMutated++; }\n"
            "/** doc */\nexport function paramFn(shadowedParam: number) { shadowedParam = 2; return shadowedParam; }\n"
            "/** doc */\nexport function localFn() { let shadowedLocal = 1; shadowedLocal = 2; return shadowedLocal; }\n"
            "/** doc */\nexport function closureFn() { const outerShadow = 1; return () => { outerShadow; }; }\n"
            "/** doc */\nexport function closureWrite() { let outerShadow = 1; return () => { outerShadow += 1; }; }\n"
        )
        rows, notes = self.measure_tree({"a.ts": src})
        self.assertEqual(notes, [])
        glob = [(line, key) for _, line, m, key, _, _ in rows if m == "globals"]
        self.assertEqual(glob, [(1, "mutated"), (2, "incMutated")])

    @unittest.skipUnless(shutil.which("ast-grep"), "ast-grep missing")
    def test_missing_docs_across_export_forms_directives_and_overloads(self) -> None:
        src = (
            "export function undoc() {}\n"
            "// eslint-disable-next-line\n"
            "export const undocArrow = () => 1;\n"
            "/** Valid JSDoc */\n"
            "export function documented() {}\n"
            "// Plain line comment\n"
            "export const docArrow = () => 1;\n"
            "export default function () {}\n"
            "export abstract class UndocAbstract {}\n"
            "export function ov(x: string): void;\n"
            "export function ov(x: number) {}\n"
            "export const NOT_A_FN = 42;\n"
            "export type Alias = string;\n"
        )
        rows, notes = self.measure_tree({"a.ts": src})
        self.assertEqual(notes, [])
        lines = [line for _, line, m, _, _, _ in rows if m == "missing_docs"]
        self.assertEqual(lines, [1, 3, 8, 9, 13], "an exported type alias needs a comment too")

    def missing_docs(self, name: str, src: str) -> List[int]:
        """The lines `missing_docs` is found on in `src`, measured as the file `name`."""
        rows, notes = self.measure_tree({name: src})
        self.assertEqual(notes, [])
        return [line for _, line, m, _, _, _ in rows if m == "missing_docs"]

    @unittest.skipUnless(shutil.which("ast-grep"), "ast-grep missing")
    def test_missing_docs_takes_exported_types_and_what_an_export_clause_names(self) -> None:
        src = (
            "function local() {}\n"                                   # 1: named by the export clause
            "const arrow = () => 1;\n"                                # 2
            "const NUMBER = 1;\n"
            "function unexported() {}\n"
            "class Later {\n"                                         # 5
            "  go(): void {}\n"                                       # 6: a method of a class exported by name
            "}\n"
            "class Hidden {\n"
            "  quiet(): void {}\n"
            "}\n"
            "interface Shape { x: number }\n"                         # 11
            "export { local, arrow as renamed, Shape, Later, NUMBER };\n"
            'export { other } from "./other";\n'
            "export enum Color { Red }\n"                             # 14
            "// A point.\n"
            "export interface Point { x: number }\n"
            "export type Alias = string;\n"                           # 17
            "function dflt() {}\n"                                    # 18
            "export default dflt;\n"
        )
        self.assertEqual(self.missing_docs("a.ts", src), [1, 2, 5, 6, 11, 14, 17, 18])

    @unittest.skipUnless(shutil.which("ast-grep"), "ast-grep missing")
    def test_missing_docs_takes_public_methods_and_a_comment_above_their_decorators(self) -> None:
        src = (
            "/** A shape. */\n"
            "export class K {\n"
            "  constructor() {}\n"
            "  run(): void {}\n"                                      # 4: public, no comment
            "  private hidden(): void {}\n"
            "  protected guarded(): void {}\n"
            "  #secret(): void {}\n"
            "  /** Its size. */\n"
            "  get size(): number { return 1; }\n"
            "  set size(v: number) {}\n"                              # the getter's comment covers it
            "  over(x: string): void;\n"                              # 11: the first overload carries it
            "  over(x: number): void {}\n"
            "}\n"
            "export abstract class Base {\n"                          # 14
            "  abstract plan(): void;\n"                              # 15
            "}\n"
            "/** Fires. */\n"
            "export class C {\n"
            "  /** Fires too. */\n"
            "  @Input()\n"
            "  @Output({\n"
            "    alias: 'x',\n"
            "  })\n"
            "  fire(): void {}\n"                                     # a comment above its decorators counts
            "  @Input() bare(): void {}\n"                            # 25
            "}\n"
        )
        self.assertEqual(self.missing_docs("a.ts", src), [4, 11, 14, 15, 25])

    @unittest.skipUnless(shutil.which("ast-grep"), "ast-grep missing")
    def test_in_js_missing_docs_takes_public_methods_and_what_an_export_clause_names(self) -> None:
        src = (
            "// A runner.\n"
            "export class R {\n"
            "  start() {}\n"                                          # 3
            "  #stop() {}\n"
            "}\n"
            "function helper() {}\n"                                  # 6
            "export { helper };\n"
        )
        for name in ("a.js", "a.tsx"):
            with self.subTest(name):
                self.assertEqual(self.missing_docs(name, src), [3, 6])

    @unittest.skipUnless(shutil.which("ast-grep"), "ast-grep missing")
    def test_broad_catch_handles_try_catch_promise_and_exclusions(self) -> None:
        src = (
            "/** doc */\nexport function f() {\n"
            "  try { a(); } catch {}  // empty block: swallowed_error, not broad_catch\n"
            "  try { a(); } catch (e) { log(e); }\n"
            "  try { a(); } catch (e) { cleanup(); }\n"
            "  try { a(); } catch ({ message }) { cleanup(); }\n"
            "  try { a(); } catch (e) { throw wrap(); }\n"
            "  try { a(); } catch { recover(); }\n"
            "  fetch('/').catch((e) => log(e));\n"
            "  fetch('/').catch(() => {});\n"
            "  fetch('/').catch((e) => cleanup());\n"
            "  fetch('/').catch(({ code }) => cleanup());\n"
            "  fetch('/').catch((e: unknown) => { throw e; });\n"
            "}\n"
        )
        rows, notes = self.measure_tree({"a.ts": src})
        self.assertEqual(notes, [])
        lines = [line for _, line, m, _, _, _ in rows if m == "broad_catch"]
        self.assertEqual(lines, [5, 8, 10, 11])

    @unittest.skipUnless(shutil.which("ast-grep"), "ast-grep missing")
    def test_commented_code_in_ts_tsx_and_js_rejects_prose_and_jsdoc(self) -> None:
        ts_src = (
            "/** const x = 1; JSDoc is never flagged */\n"
            "// const x = 1;\n"
            "const keep = 0;\n"
            "// if (ready) {\n"
            "//   run();\n"
            "// }\n\n"
            "// Note: foo(bar)\n"
            "// if (unclosed) {\n"
            "// read/write\n"
            "// This computes the sum (x + y).\n"
            "// prose above a commented call:\n"
            "// compute(1);\n"
        )
        tsx_src = (
            "/** doc */\nexport function View() {\n"
            "  // <Button onClick={save} />\n"
            "  // hello world\n"
            "  return <div />;\n"
            "}\n"
        )
        js_src = "// eslint-disable-next-line\n// const y = 2;\n"
        rows, notes = self.measure_tree({"a.ts": ts_src, "b.tsx": tsx_src, "c.jsx": js_src})
        self.assertEqual(notes, [])
        found = [(rel, line) for rel, line, m, _, _, _ in rows if m == "commented_code"]
        self.assertEqual(found, [("a.ts", 2), ("a.ts", 4), ("a.ts", 13), ("b.tsx", 3), ("c.jsx", 2)])


if __name__ == "__main__":
    unittest.main()
