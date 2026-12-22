"""TypeScript and JavaScript smells ast-grep reads from syntax trees (replacing defaults/oxlint-rules.mjs).

Covers the six smells broom's own oxlint plugin used to check — long classes (`type_lines`), boolean flag
parameters (`bool_params`), module-level mutable state (`globals`), undocumented exports (`missing_docs`),
broad catch handlers (`broad_catch`) and commented-out code (`commented_code`) — so none of them require Node
or an oxlint plugin pass."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Set, Tuple

from .reading import TOOL_TIMEOUT, Limits, Reader
from .setters import camel_setter
from .state import DEFAULTS
from .syntax import AST_GREP, Match, Rules, by_file, matches, parsed, text_matches

SMELL_RULES = Rules(only="-smell-")
PROBE_RULES = Rules(config=DEFAULTS / "sg" / "probe" / "sgconfig.yml", only="^(js|tsx)-probe-")
DIRECTIVE_PREFIXES = ("eslint-", "oxlint-", "@ts-", "prettier-", "biome-", "istanbul ", "c8 ", "v8 ")
PROSE_PREFIXES = ("todo:", "fixme:", "note:", "xxx:", "hack:", "review:", "safety:", "e.g.", "i.e.", "http://", "https://")
CODE_MARKS = ";{}=()"
MIN_CODE_LENGTH = 3


def _read_bytes(root: Path, rel: str) -> bytes:
    """Raw bytes of `rel` under `root`; empty when unreadable."""
    try:
        return (root / rel).read_bytes()
    except OSError:
        return b""


def _slice(data: bytes, m: Match) -> str:
    """Text of syntax node `m` in `data`."""
    return data[m.start:m.stop].decode("utf-8", errors="replace")


def _contains(outer: Match, inner: Match) -> bool:
    """Whether byte span of `outer` encloses `inner`."""
    return outer.start <= inner.start and inner.stop <= outer.stop


def _tightest_enclosing(target: Match, containers: List[Match]) -> int:
    """Index in `containers` (already sorted smallest-first) of the tightest container enclosing `target`, or -1."""
    for idx, c in enumerate(containers):
        if _contains(c, target):
            return idx
    return -1


# ---------------------------------------------------------------- classes and boolean parameters


def _record_classes(r: Reader, rel: str, items: List[Match], soft: int) -> None:
    """Record classes in `rel` longer than `soft` code lines."""
    for m in items:
        if m.rule.endswith("-smell-class"):
            name = m.caught.get("NAME") or m.caught.get("VAR") or "class"
            r.add_length(rel, (m.line, m.end), "type_lines", soft, name)


def _is_setter_fn(fn: Match) -> bool:
    """Whether a `*-smell-fn` match is a `set` accessor (no NAME captured) or a camelCase setter."""
    name = fn.caught.get("NAME")
    return True if name is None else camel_setter(name)


def _param_name(raw: str) -> str:
    """Parameter identifier from a TS/JS parameter source slice (`flag?: boolean = false`)."""
    head = raw.split("=", 1)[0].split(":", 1)[0].strip()
    return head[:-1].strip() if head.endswith("?") else head


def _record_bool_params(r: Reader, rel: str, data: bytes, items: List[Match]) -> None:
    """Record boolean flag parameters outside callbacks (filtered in SG) and setters (decision 042)."""
    fns = sorted((m for m in items if m.rule.endswith("-smell-fn")), key=lambda m: m.stop - m.start)
    for m in items:
        if not m.rule.endswith("-smell-bool-param"):
            continue
        owner = _tightest_enclosing(m, fns)
        if owner >= 0 and _is_setter_fn(fns[owner]):
            continue
        r.add(rel, m.line, "bool_params", 1, _param_name(_slice(data, m)))


# ---------------------------------------------------------------- module state (globals)


def _record_globals(r: Reader, rel: str, data: bytes, items: List[Match]) -> None:
    """Record module-level `let`/`var` bindings assigned or updated inside a function without shadowing."""
    mod_vars: Dict[str, Match] = {}
    for m in items:
        if m.rule.endswith("-smell-module-var"):
            mod_vars.setdefault(_slice(data, m), m)
    if not mod_vars:
        return
    scopes = sorted((m for m in items if m.rule.endswith("-smell-fn-scope")), key=lambda m: m.stop - m.start)
    locals_by_scope: Dict[int, Set[str]] = {}
    for loc in items:
        if loc.rule.endswith("-smell-fn-local"):
            idx = _tightest_enclosing(loc, scopes)
            if idx >= 0:
                locals_by_scope.setdefault(idx, set()).add(_slice(data, loc))
    written = _written_module_vars(data, items, scopes, locals_by_scope, set(mod_vars))
    for name, decl in mod_vars.items():
        if name in written:
            r.add(rel, decl.line, "globals", 1, name)


def _written_module_vars(
    data: bytes, items: List[Match], scopes: List[Match], locals_by_scope: Dict[int, Set[str]], names: Set[str]
) -> Set[str]:
    """Subset of `names` written inside at least one function where no enclosing function shadows that name."""
    written: Set[str] = set()
    for w in items:
        if not w.rule.endswith("-smell-fn-write"):
            continue
        name = _slice(data, w)
        if name not in names or name in written:
            continue
        enclosing = [idx for idx, sc in enumerate(scopes) if _contains(sc, w)]
        if enclosing and not any(name in locals_by_scope.get(idx, ()) for idx in enclosing):
            written.add(name)
    return written


# ---------------------------------------------------------------- undocumented exports


def _comment_body(raw: str) -> str:
    """Strip leading comment delimiters (`//` or `/*` ... `*/` with optional `*` prefix) for directive checks."""
    if raw.startswith("//"):
        return raw[2:].lstrip("/* ").strip()
    inner = raw[2:-2] if raw.endswith("*/") else raw[2:]
    return inner.lstrip("* \t\r\n")


def _is_directive(raw: str) -> bool:
    """Whether `raw` is a linter/type-checker directive rather than a doc comment."""
    return _comment_body(raw).lower().startswith(DIRECTIVE_PREFIXES)


def _first_of_each(units: List[Match]) -> List[Match]:
    """`units` in the file's order, less each one named as the one right before it: an overload's signatures and its
    body, or a getter and its setter, share the first one's comment."""
    out: List[Match] = []
    last = None
    for m in sorted(units, key=lambda m: (m.line, m.start)):
        name = m.caught.get("NAME")
        if name is None or name != last:
            out.append(m)
        last = name
    return out


def _public_units(items: List[Match]) -> List[Match]:
    """What a module offers and so needs a doc comment: each function, class and type it exports, each public method
    of a class it exports, and each declaration an export clause or `export default` names. An exported overloaded
    function is left alone; an unexported one's first signature carries the comment."""
    named = {m.caught["NAME"] for m in items if m.rule.endswith("-smell-named") and "NAME" in m.caught}
    overloaded = {m.caught["NAME"] for m in items if m.rule.endswith("-smell-overload") and "NAME" in m.caught}
    exports = [m for m in items if m.rule.endswith("-smell-export") and m.caught.get("NAME") not in overloaded]
    decls = [m for m in _first_of_each([m for m in items if m.rule.endswith("-smell-decl")])
             if m.caught.get("NAME") in named]
    members = [m for m in _first_of_each([m for m in items if m.rule.endswith(("-smell-member", "-smell-member-of"))])
               if m.rule.endswith("-smell-member") or m.caught.get("CLASS") in named]
    return sorted(exports + decls + members, key=lambda m: (m.line, m.start))


def _head(unit: Match, decorators: Dict[int, int]) -> int:
    """The first line of `unit` with the decorators right above it, which the tree holds apart from a method;
    `decorators` gives each decorator's first line by its last."""
    line = unit.line
    while line - 1 in decorators and decorators[line - 1] < line:
        line = decorators[line - 1]
    return line


def _record_missing_docs(r: Reader, rel: str, data: bytes, items: List[Match]) -> None:
    """Record each unit a module offers (`_public_units`) without a non-directive comment right above it, or above
    its decorators."""
    comments = [c for c in items if c.rule.endswith("-smell-comment") and not _is_directive(_slice(data, c))]
    decorators = {d.end: d.line for d in items if d.rule.endswith("-smell-decorator")}
    for unit in _public_units(items):
        head = _head(unit, decorators)
        if not any(c.end == head - 1 or (c.end == unit.line and c.stop <= unit.start) for c in comments):
            r.add(rel, unit.line, "missing_docs", 1)


# ---------------------------------------------------------------- broad catches


def _record_broad_catches(r: Reader, rel: str, data: bytes, items: List[Match]) -> None:
    """Record `catch` clauses (with bodies) and `.catch(...)` callbacks that neither use the error nor throw."""
    handlers = sorted(
        (m for m in items if m.rule.endswith(("-smell-catch", "-smell-promise-catch"))),
        key=lambda m: (m.line, m.start),
    )
    if not handlers:
        return
    tightest = sorted(handlers, key=lambda m: m.stop - m.start)
    throws = [m for m in items if m.rule.endswith("-smell-handler-throw")]
    idents = [m for m in items if m.rule.endswith("-smell-handler-body-ident")]
    owned_params = _handler_params(tightest, items)
    by_span = {(h.start, h.stop): idx for idx, h in enumerate(tightest)}
    for h in handlers:
        if any(_contains(h, t) for t in throws):
            continue
        if _handler_uses_error(h, owned_params.get(by_span[(h.start, h.stop)], []), idents, data):
            continue
        r.add(rel, h.line, "broad_catch", 1)


def _handler_params(handlers: List[Match], items: List[Match]) -> Dict[int, List[Match]]:
    """Map tightest handler index to its bound catch/promise parameter nodes, ordered left-to-right."""
    params = sorted((m for m in items if m.rule.endswith(("-smell-catch-param", "-smell-promise-param"))), key=lambda m: m.start)
    owned: Dict[int, List[Match]] = {}
    for p in params:
        idx = _tightest_enclosing(p, handlers)
        if idx >= 0:
            owned.setdefault(idx, []).append(p)
    return owned


def _handler_uses_error(h: Match, params: List[Match], idents: List[Match], data: bytes) -> bool:
    """Whether `h` destructures its first parameter or references its name in the handler body."""
    if not params:
        return False
    first = params[0]
    pname = _slice(data, first)
    if pname.startswith(("{", "[")):
        return True
    return any(_contains(h, i) and (i.start, i.stop) != (first.start, first.stop) and _slice(data, i) == pname for i in idents)


# ---------------------------------------------------------------- commented-out code


@dataclass(frozen=True)
class _Candidate:
    """A contiguous comment run (or single line from a failed multi-line run) queued for AST syntax probing."""
    rel: str
    line: int
    body: str
    suffix: str
    run: Tuple[Tuple[int, str], ...] = ()  # member (line, stripped_text) pairs when whole run has >1 line


def _line_comment_text(raw: str) -> str:
    """Inner text of a `//` line comment, keeping relative indentation after `//`."""
    return raw[2:] if raw.startswith("//") else raw


def _block_comment_text(raw: str) -> str:
    """Inner text of a non-JSDoc `/* ... */` comment, stripping leading `* ` gutters."""
    inner = raw[2:-2] if raw.endswith("*/") else raw[2:]
    lines = [line.lstrip()[1:].lstrip() if line.lstrip().startswith("*") else line for line in inner.splitlines()]
    return "\n".join(lines)


def _looks_like_code(body: str) -> bool:
    """Cheap structural pre-filter matching oxlint-rules.mjs before launching the AST probe."""
    stripped = body.strip()
    if len(stripped) < MIN_CODE_LENGTH or not any(ch in CODE_MARKS for ch in stripped):
        return False
    return not stripped.lower().startswith((*PROSE_PREFIXES, *DIRECTIVE_PREFIXES))


def _comment_runs(rel: str, data: bytes, items: List[Match]) -> List[_Candidate]:
    """Group adjacent `//` line comments and non-JSDoc block comments in `rel` into probe candidates."""
    comments = sorted((m for m in items if m.rule.endswith("-smell-comment")), key=lambda m: (m.line, m.start))
    suffix = ".tsx" if rel.endswith((".tsx", ".jsx")) else ".ts"
    runs: List[List[Tuple[int, str]]] = []
    out: List[_Candidate] = []
    for c in comments:
        raw = _slice(data, c)
        if raw.startswith("///"):
            continue
        if raw.startswith("//"):
            body = _line_comment_text(raw)
            if runs and c.line == runs[-1][-1][0] + 1:
                runs[-1].append((c.line, body))
            else:
                runs.append([(c.line, body)])
        elif not raw.startswith("/**"):
            out.append(_Candidate(rel, c.line, _block_comment_text(raw), suffix))
    for run in runs:
        joined = "\n".join(text for _, text in run)
        out.append(_Candidate(rel, run[0][0], joined, suffix, tuple(run) if len(run) > 1 else ()))
    return out


def _probe_batch(cands: List[_Candidate], notes: List[str]) -> Set[int]:
    """Indices in `cands` whose body parses as valid code without errors under `js-probe` / `tsx-probe`."""
    texts = {f"c{idx}{cand.suffix}": cand.body for idx, cand in enumerate(cands) if _looks_like_code(cand.body)}
    if not texts:
        return set()
    found = text_matches(texts, notes, TOOL_TIMEOUT, PROBE_RULES)
    errors = {m.file for m in found if m.rule.endswith("-error")}
    code = {m.file for m in found if m.rule.endswith("-code")}
    return {idx for idx, cand in enumerate(cands) if f"c{idx}{cand.suffix}" in code - errors}


def _record_commented_code(r: Reader, cands: List[_Candidate]) -> None:
    """Probe all comment runs in two batches max (whole runs, then lines of failed multi-line runs)."""
    if not cands:
        return
    passed = _probe_batch(cands, r.notes)
    hits: List[Tuple[str, int]] = []
    fallback: List[_Candidate] = []
    for idx, cand in enumerate(cands):
        if idx in passed:
            hits.append((cand.rel, cand.line))
        elif cand.run:
            fallback.extend(_Candidate(cand.rel, line, text, cand.suffix) for line, text in cand.run)
    if fallback:
        for idx in _probe_batch(fallback, r.notes):
            hits.append((fallback[idx].rel, fallback[idx].line))
    for rel, line in sorted(hits):
        r.add(rel, line, "commented_code", 1)


# ---------------------------------------------------------------- entry point


def js_text(r: Reader, rels: List[str], lim: Limits) -> None:
    """Measure the TS/JS smells that read a syntax tree via ast-grep (`-smell-` and `-probe-` rules)."""
    if not rels:
        return
    r.tool = AST_GREP
    groups = parsed(by_file(matches(r.root, rels, r.notes, TOOL_TIMEOUT, SMELL_RULES), rels), r.notes)
    cands: List[_Candidate] = []
    soft_class = lim["type_lines"][0]
    for rel, items in groups.items():
        data = _read_bytes(r.root, rel)
        _record_classes(r, rel, items, soft_class)
        _record_bool_params(r, rel, data, items)
        _record_globals(r, rel, data, items)
        _record_missing_docs(r, rel, data, items)
        _record_broad_catches(r, rel, data, items)
        cands.extend(_comment_runs(rel, data, items))
    _record_commented_code(r, cands)
