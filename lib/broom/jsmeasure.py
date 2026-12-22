"""Smells in TS and JS, measured with oxlint: its own rules, and broom's for what it has none for."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Callable, Dict, List, Optional, Set, Tuple

from .config import SMELL_PRESENCE
from .findings import FINISHED
from .gitutil import run
from .jstree import js_text
from .reading import TOOL_TIMEOUT, Limits, Reader, number, quoted_name
from .smell import nothing_key
from .syntax import Rules, matches
from .toolchain import resolve_bin

OXLINT_METRICS = {
    "max-lines-per-function": "function_lines", "max-params": "params", "max-depth": "nesting",
    "complexity": "complexity", "no-nested-ternary": "nested_ternary",
    "ban-ts-comment": "suppression", "no-empty": "swallowed_error", "no-useless-catch": "swallowed_error",
    "no-magic-numbers": "magic_numbers", "no-console": "debug_output", "no-warning-comments": "todo",
    "no-explicit-any": "type_escape", "no-non-null-assertion": "type_escape", "no-unused-vars": "unused_params",
    "require-to-throw-message": "broad_test_asserts", "expect-expect": "broad_test_asserts",
}
OXLINT_CATEGORIES = ("correctness", "suspicious", "perf", "pedantic", "style", "restriction", "nursery")
OXLINT_MAGIC = {"ignore": [-1, 0, 1, 2], "ignoreArrayIndexes": True, "ignoreDefaultValues": True, "ignoreEnums": True}


def oxlint_config(lim: Limits) -> dict:
    """The oxlint config for one run: its size and complexity rules at the limits in `lim`, and the smell rules."""
    code = {"skipBlankLines": True, "skipComments": True}  # a length is in code lines (decision 039)
    sized = {
        "max-lines-per-function": ["warn", {"max": lim["function_lines"][0], **code}],
        "max-params": ["warn", {"max": lim["params"][0]}],
        "max-depth": ["warn", {"max": lim["nesting"][0]}],
        "complexity": ["warn", {"max": lim["complexity"][0]}],
    }
    present = {rule: "warn" for rule, metric in OXLINT_METRICS.items() if metric in SMELL_PRESENCE}
    return {"plugins": ["typescript", "jest", "vitest"], "categories": {c: "off" for c in OXLINT_CATEGORIES},
            "rules": {**{rule_name(r): v for r, v in present.items()}, f"vitest/{EXPECT_EXPECT}": "warn",
                      "no-magic-numbers": ["warn", OXLINT_MAGIC], "no-nested-ternary": "warn",
                      "no-unused-vars": ["warn", {"args": "all", "argsIgnorePattern": "^_"}], **sized}}


def oxlint_metric(rule: str, msg: str) -> Optional[str]:
    """The metric an oxlint finding stands for. no-unused-vars also reports variables and imports, which the
    project's own linter already covers, so only its parameters count."""
    metric = OXLINT_METRICS.get(rule)
    return None if metric == "unused_params" and not msg.startswith("Parameter") else metric


TS_RULES = {"ban-ts-comment", "no-explicit-any", "no-non-null-assertion"}
# A test with no assertion: Jest's and Vitest's `expect-expect`, with their defaults. Each takes the other's assertion
# for none (Jest's knows no `assert`), so a test counts only when both say it asserts nothing (`asserting_nothing`).
EXPECT_EXPECT = "expect-expect"
JEST_RULES = {"require-to-throw-message", EXPECT_EXPECT}


def rule_name(rule: str) -> str:
    """The name oxlint takes a rule by: the TypeScript and Jest plugins' rules carry their plugin's."""
    if rule in TS_RULES:
        return f"typescript/{rule}"
    return f"jest/{rule}" if rule in JEST_RULES else rule


def oxlint_value(metric: str, msg: str) -> Optional[int]:
    """The value oxlint's message `msg` gives a rule of `metric`: 1 for a presence smell, else the number in it."""
    if metric == "nested_ternary" or metric in SMELL_PRESENCE:
        return 1
    return number(r"complexity of (\d+)", msg) if metric == "complexity" else number(r"\((\d+)\)", msg)


def run_oxlint(r: Reader, exe: str, name: str, config: dict, rels: List[str]) -> List[dict]:
    """The findings of one oxlint run, with `config` written to a file named for `name`."""
    cfg = r.root.parent / f"{r.root.name}-{name}.json"
    cfg.write_text(json.dumps(config))
    done = run([exe, "-c", str(cfg), "-f", "json", "--no-error-on-unmatched-pattern", *rels], r.root,
               timeout=TOOL_TIMEOUT)
    r.tool = "oxlint"
    return r.json(done, {}, FINISHED).get("diagnostics", [])


LENGTHS = ("function_lines", "type_lines")  # broom counts these in code lines, over the lines oxlint labels


def label_lines(r: Reader, rel: str, span: dict) -> Optional[Tuple[int, int]]:
    """The first and last line of what an oxlint label marks in the file `rel`: its `offset` and `length` are bytes
    of the file. None for a label without them, or a file that can't be read."""
    line, start, length = (int(span.get(k) or 0) for k in ("line", "offset", "length"))
    if not line or not length:
        return None
    try:
        data = (r.root / r.rel(rel)).read_bytes()
    except OSError:
        return None
    return line, line + data[start:start + length].count(b"\n")


def place(d: dict) -> Tuple[str, int]:
    """The file and the line of an oxlint finding."""
    return d.get("filename", ""), int(((d.get("labels") or [{}])[0].get("span") or {}).get("line", 0))


def asserting_nothing(diagnostics: List[dict]) -> List[dict]:
    """`diagnostics` with one `expect-expect` finding where both Jest's and Vitest's give it, and none where only one
    does."""
    plugins: Dict[Tuple[str, int], Set[str]] = {}
    for d in diagnostics:
        if d.get("code", "").endswith(f"({EXPECT_EXPECT})"):
            plugins.setdefault(place(d), set()).add(d["code"])
    both = {at for at, codes in plugins.items() if len(codes) > 1}
    kept = []
    for d in diagnostics:
        if not d.get("code", "").endswith(f"({EXPECT_EXPECT})"):
            kept.append(d)
        elif place(d) in both:
            kept.append(d)
            both.discard(place(d))
    return kept


def read_oxlint(r: Reader, diagnostics: List[dict], metric_of: Callable[[str, str], Optional[str]],
                lim: Limits) -> None:
    """Add as rows the findings that `metric_of(rule, message)` gives a metric. A function or a class past its length
    limit is counted in code lines over the lines its label marks; without those, the number oxlint gives stands. A
    test that asserts nothing is keyed by its line's text (`nothing_key`)."""
    for d in asserting_nothing(diagnostics):
        rule = re.sub(r"^[\w-]+\(|\)$", "", d.get("code", ""))
        msg = d.get("message", "")
        metric = metric_of(rule, msg)
        if not metric:
            continue
        rel = d.get("filename", "")
        span = (d.get("labels") or [{}])[0].get("span") or {}
        lines = label_lines(r, rel, span) if metric in LENGTHS else None
        if lines:
            r.add_length(rel, lines, metric, lim[metric][0], quoted_name(msg))
        elif rule == EXPECT_EXPECT:
            line = int(span.get("line", 0))
            r.add(rel, line, metric, 1, nothing_key(r.line_text(r.rel(rel), line)))
        else:
            r.add(rel, int(span.get("line", 0)), metric, oxlint_value(metric, msg), quoted_name(msg))


CALLBACK_RULES = Rules(only="-test-callback$")  # js-test-callbacks.yml
CONTAINER_METRICS = ("function_lines", "complexity")


def drop_test_callbacks(r: Reader, rels: List[str]) -> None:
    """Leave out the length and complexity of each function a test framework's `describe`, `it` or the like is given:
    a container, long by nature. ast-grep's tree tells such a callback (js-test-callbacks.yml), by the line oxlint
    reports a function on, its first; without ast-grep they stay, with its note. `rels` are the TS/JS files."""
    mine = set(rels)
    sized = sorted({row.rel for row in r.rows if row.metric in CONTAINER_METRICS and row.rel in mine})
    if not sized:
        return
    found = {(m.file, m.line) for m in matches(r.root, sized, r.notes, TOOL_TIMEOUT, CALLBACK_RULES)}
    r.rows = [row for row in r.rows if row.metric not in CONTAINER_METRICS or (row.rel, row.line) not in found]


def measure_js(r: Reader, rels: List[str], lim: Limits, start: Path) -> None:
    """Measure the JS and TS files from their syntax trees (jstree), then with oxlint; no oxlint is a note."""
    js_text(r, rels, lim)
    exe = resolve_bin("oxlint", start, start)
    if not exe:
        r.notes.append("missing:oxlint (npm i -g oxlint), so TS/JS smells aren't measured")
        return
    read_oxlint(r, run_oxlint(r, exe, "oxlint", oxlint_config(lim), rels), oxlint_metric, lim)
    drop_test_callbacks(r, rels)
