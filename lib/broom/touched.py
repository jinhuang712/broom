"""Old smells in the code a change touches (decision touched-smells-told). A sized smell that is past its soft limit,
was already past it at the base and that the change didn't make worse is told when the change touches its own unit, at the
level its size has, and stops nothing. A smell in a function or file the change left alone never comes up.

A unit is touched when a changed code line lies in it (decision 039: a comment line or a blank line the change added
or edited touches nothing):

- a function or a type, from its first line through the lines it takes (its row's span, else its length); a Go type,
  whose methods lie apart in the file, takes its declaration and each of its methods there (go-type-lines.yml);
- a file, when it gained code lines besides imports (the caller leaves out the file length of one that didn't);
- a function with too many parameters, nesting or complexity, or a nested ternary in one: the tools give the line it
  starts on, or one in it, and the innermost function around that line takes its span, from `ast` in Python and from
  the syntax tree in Go, Rust, Swift and TS/JS (function-spans.yml). A file whose tree can't be read tells no touch.
"""

from __future__ import annotations

import ast
from functools import lru_cache
from pathlib import Path
from typing import Callable, Dict, List, Optional, Sequence, Set, Tuple

from .codelines import CodeLines
from .gitutil import ChangedLines
from .reading import TOOL_TIMEOUT, Limits, Raw
from .smell import Smell, level, made_worse, passed_limit
from .syntax import Rules, matches
from .toolchain import GO_EXTS, PY_EXTS, lang_of

SPANNED = ("function_lines", "type_lines")  # the row's line starts the unit, which takes its span of lines
FILE = "file_lines"
IN_FUNCTION = ("complexity", "params", "nesting", "nested_ternary")  # the function around the row's line is the unit
SPAN_LANGS = ("go", "rust", "swift", "js")  # outside Python, the languages whose functions function-spans.yml finds
SPAN_RULES = Rules(only="^span-function-")  # function-spans.yml
GO_TYPE_RULES = Rules(only="^go-(type|method)$")  # go-type-lines.yml: a Go type's declaration and its methods
Spans = Sequence[Tuple[int, int]]  # the first and last line of each function in a file


@lru_cache(maxsize=8)
def python_spans(text: str) -> Tuple[Tuple[int, int], ...]:
    """The first and last line of each function in Python source; none when it doesn't parse."""
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError):
        return ()
    return tuple((n.lineno, n.end_lineno or n.lineno) for n in ast.walk(tree)
                 if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)))


def span_around(spans: Spans, line: int) -> Optional[Tuple[int, int]]:
    """The first and last line of the innermost of the functions `spans` that holds `line`, None outside any."""
    inside = [s for s in spans if s[0] <= line <= s[1]]
    return max(inside) if inside else None


def function_spans(repo: Path, rels: List[str], notes: List[str]) -> Dict[str, List[Tuple[int, int]]]:
    """The functions of the files `rels` outside Python, from their syntax trees; a file ast-grep can't read has none,
    so it tells no touch, and a run that failed leaves a note."""
    out: Dict[str, List[Tuple[int, int]]] = {}
    for m in matches(repo, rels, notes, TOOL_TIMEOUT, SPAN_RULES) if rels else []:
        out.setdefault(m.file, []).append((m.line, m.end))
    return out


def go_type_pieces(repo: Path, rels: List[str], notes: List[str]) -> Dict[Tuple[str, str], List[Tuple[int, int]]]:
    """The lines each Go type of the files `rels` takes there, by file and name: its declaration and each method on it.
    A file ast-grep can't read has none, so it tells no touch, and a run that failed leaves a note."""
    out: Dict[Tuple[str, str], List[Tuple[int, int]]] = {}
    for m in matches(repo, rels, notes, TOOL_TIMEOUT, GO_TYPE_RULES) if rels else []:
        out.setdefault((m.file, m.caught.get("NAME", "")), []).append((m.line, m.end))
    return out


def telling(r: Raw) -> bool:
    """Whether a touch can be told for the row: a length in any language, and the rest in a language whose functions'
    spans are read."""
    if r.metric in SPANNED or r.metric == FILE:
        return True
    return r.metric in IN_FUNCTION and (Path(r.rel).suffix in PY_EXTS or lang_of(Path(r.rel)) in SPAN_LANGS)


def old_smells(rows: List[Raw], before: Optional[List[Raw]], limits_of: Callable[[str], Limits],
               repo: Path) -> List[Smell]:
    """The smells in `rows` that were already past their soft limit in `before` and that the change didn't make worse,
    each at the level its size has now: the ones `compare` leaves out. None for `before` is no base, so none."""
    was = {(r.rel, r.metric, r.key): r.value for r in before or []}
    out = []
    for r in rows:
        pair = limits_of(r.rel).get(r.metric)
        old = was.get((r.rel, r.metric, r.key))
        at = level(r.value, pair) if pair else ""
        if pair and at and telling(r) and old is not None and not made_worse(r.value, old, pair):
            out.append(Smell(repo, repo / r.rel, r.line, r.metric, r.key, r.value, old, r.tool, at,
                             passed_limit(at, pair), touched=True, span=r.span))
    return out


def touches(s: Smell, lines: Optional[Set[int]], text: str, spans: Optional[Spans] = None,
            pieces: Optional[Spans] = None) -> bool:
    """Whether a changed line (`lines`, None for every line) lies in the unit of `s`; `text` is the file's source. A
    unit in `pieces` (a Go type: its declaration and its methods) takes those lines. A function or a type takes its
    span of lines; a tool that gives none leaves its length, which is shorter. Any other smell lies in the innermost
    function around its line: `spans`, the file's functions outside Python, or those `ast` finds in `text`."""
    if s.metric == FILE or lines is None:
        return True
    if pieces is not None:
        return any(not lines.isdisjoint(range(first, last + 1)) for first, last in pieces)
    around = spans if spans is not None else python_spans(text)
    span = (s.line, s.line + (s.span or s.value) - 1) if s.metric in SPANNED else span_around(around, s.line)
    return span is not None and not lines.isdisjoint(range(span[0], span[1] + 1))


def changed_code(lines: Optional[Set[int]], code: Optional[Set[int]]) -> Optional[Set[int]]:
    """The changed `lines` that are code lines (`code`, the file's): a comment or a blank line touches nothing. None
    for every line stays None, and without the file's code lines every changed line counts."""
    return lines if lines is None or code is None else lines & code


def touched(old: List[Smell], base: str, texts: Dict[str, str], code: CodeLines) -> List[Smell]:
    """Those of the `old` smells whose unit the files' changes since `base` touch. `texts` holds each file's current
    source by path, which Python's functions are found in; `code` gives those files' code lines, and its notes take
    those of reading the functions elsewhere."""
    if not old:
        return []
    changed = ChangedLines(base)
    placed = [(s, str(s.file.relative_to(s.repo))) for s in old]
    lines = code.of(rel for s, rel in placed if s.metric != FILE)
    elsewhere = sorted({rel for s, rel in placed if s.metric in IN_FUNCTION and Path(rel).suffix not in PY_EXTS})
    spans = function_spans(old[0].repo, elsewhere, code.notes)
    go_types = sorted({rel for s, rel in placed if s.metric == "type_lines" and Path(rel).suffix in GO_EXTS})
    pieces = go_type_pieces(old[0].repo, go_types, code.notes)
    return [s for s, rel in placed
            if touches(s, changed_code(changed.get(s.file), lines.get(rel)), texts.get(rel, ""),
                       spans.get(rel, []) if rel in elsewhere else None,
                       pieces.get((rel, s.key), []) if rel in go_types else None)]
