"""Code smells, of two kinds. Sized ones (long functions, files and types, many parameters, deep nesting, high
complexity) have a soft and a hard limit; the rest count by occurrence (suppressions without a reason,
swallowed errors, commented-out code, magic numbers, TODOs, type escapes, and so on) at a fixed level.

They are measured against broom's own limits, apart from the project's lint config, so one bar holds in every
repo; `.broom.json` can move it. Only what a change made worse counts: each file is measured as it is and as it
was at the base revision. A sized smell counts when the change pushed it past a limit, or grew it while past
the hard one; an occurrence counts when the change added it. Legacy code a change leaves as it was never comes
up, except that an old sized smell in a function or file the change touches is told, and stops nothing (see touched).
"""

from __future__ import annotations

import tempfile
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Callable, Dict, List, NamedTuple, Optional, Set, Tuple

from .findings import Issue
from .fixes import fix_lines
from .change import Change
from .buildentries import build_entries
from .clones import Clone, Unused, find_clones, find_unused
from .codelines import CodeLines, code_lines
from .embeds import embedded
from .named import named_in_code
from .pages import page_scripts
from .config import (
    DEAD_CODE, NIT, NOTED, SMELL_PRESENCE, for_tests as for_tests, moved as moved, repo_config, repo_limits, setting,
)
from .gate import issue_key, note_text
from .gitutil import ChangedLines, git, renamed, run_bytes
from .maintained import Maintained, generated, generated_among
from .imports import import_lines
from .measure import SMELL_EXTS, Limits, Raw
from .ledger import note_tool
from .realtree import Budget, Found, find_in_real_tree
from .rowcache import RowCache
from .smell import ASSERTS_NOTHING, Scan, Smell, kind_of, level, made_worse, mark_test_shape, passed_limit
from .testcode import TestCode
from .testrot import UNTESTED_FILE, skip_rows, test_clones, untested_smells
from .touched import old_smells, touched, touches
from .toolchain import GO_EXTS, JS_EXTS, PY_EXTS, RS_EXTS, SWIFT_EXTS

GIT_TIMEOUT = 60
NO_VERDICT = ("timeout:", "failed:")  # a note of a run that broke off; a missing tool is missing on both sides

TOLD_SHOWN = 10  # the smells a message that stops nothing names before "and N more"
NIT_KINDS = 3  # how many kinds of smell a nit message gives the fix of


class RepoLimits:
    """broom's limits as the repo's .broom.json moves them: `limits` for all code, then for test files a file twice
    as long and `test_limits` on top, since tests grow long by listing cases rather than by doing more."""

    def __init__(self, repo: Path) -> None:
        self.code, self.test = repo_limits(repo)
        self.is_test = TestCode(repo)  # by its path, or because only tests use it
        # The tools report what is past the soft limit they get: the lower of the two, so neither set misses one.
        self.measured = {k: (min(self.code[k][0], self.test[k][0]), self.code[k][1]) for k in self.code}

    def of(self, rel: str) -> Limits:
        """The limits that apply to file `rel`: the test limits for test code, else the code limits."""
        return self.test if self.is_test(rel) else self.code


# ---------------------------------------------------------------- comparing versions


# What a test file doesn't owe: complexity counts every assertion's `if`, magic numbers are the fixtures, and a test
# or a helper beside it needs no doc comment.
TEST_NOISE = ("complexity", "magic_numbers", "missing_docs")


def noise(r: Raw, is_test: Callable[[str], bool]) -> bool:
    """Findings that measure the tool, not the code: in test code (`is_test`), what `TEST_NOISE` names. A test
    framework's describe/it callbacks, long by nature, are left out where they are measured
    (jsmeasure.drop_test_callbacks)."""
    return r.metric in TEST_NOISE and is_test(r.rel)


def compare_sizes(now: List[Raw], before: Optional[List[Raw]], lim: RepoLimits, repo: Path) -> List[Smell]:
    """Smells for the sized rows `now` past their limit and new or worse than in `before`; None means a first run."""
    was = {(r.rel, r.metric, r.key): r.value for r in before or []}
    out = []
    for r in now:
        old = was.get((r.rel, r.metric, r.key))
        pair = lim.of(r.rel)[r.metric]
        at = level(r.value, pair)
        if at and (before is None or made_worse(r.value, old, pair)):
            out.append(Smell(repo, repo / r.rel, r.line, r.metric, r.key, r.value, old, r.tool, at,
                             passed_limit(at, pair)))
    return out


def one_per_line(rows: List[Raw]) -> List[Raw]:
    """A line counts once per smell: nolintlint reports one `//nolint` up to three times, one per rule it breaks."""
    seen = {(r.rel, r.metric, r.line): r for r in rows}
    return sorted(seen.values(), key=lambda r: (r.rel, r.line))


# Where a smell is found by a guess, not a parse, it is only a nit even when the same smell blocks in another
# language. In Rust `let _ = f();` drops a Result by design as often as by mistake, and clippy can't tell which. A
# test that asserts nothing is sure in TS/JS and Go, where nothing but a crash can fail it; elsewhere a helper of the
# test's own may assert. The keys are kinds (`kind_of`).
GUESSED = {"commented_code": JS_EXTS | GO_EXTS | RS_EXTS | SWIFT_EXTS, "swallowed_error": RS_EXTS,
           ASSERTS_NOTHING: PY_EXTS | RS_EXTS | SWIFT_EXTS}


def presence_level(metric: str, rel: str, key: str = "") -> str:
    """The level of a presence smell of the row key `key` in file `rel`: a nit for a kind guessed, else its normal
    level."""
    return NIT if Path(rel).suffix in GUESSED.get(kind_of(metric, key), ()) else SMELL_PRESENCE[metric]


def example(metric: str, rows: list) -> str:
    """The key of an occurrence smell: its metric, for a NOTED smell what its first finding says, and for another kind
    of the metric (`kind_of`) that kind."""
    if metric in NOTED:
        return rows[0].key
    return kind_of(metric, rows[0].key)


def occurrence_smell(repo: Path, where: Tuple[str, str], rows: list, value: int, was: Optional[int]) -> Smell:
    """The finding of the occurrence rows `rows` of one kind of a metric in a file, `where` (the file, the metric),
    `value` of them in the file and `was` at the base (None for none to compare with)."""
    rel, metric = where
    key = example(metric, rows)
    return Smell(repo, repo / rel, rows[0].line, metric, key, value, was, rows[0].tool, presence_level(metric, rel, key),
                 0, [r.line for r in rows])


def compare_occurrences(now: List[Raw], before: Optional[List[Raw]], repo: Path) -> List[Smell]:
    """Per file and smell, the lines the change added, matched by text against the base: a moved line stays old,
    an edited one is new."""
    now = one_per_line(now)
    before = None if before is None else one_per_line(before)
    old = Counter((r.rel, r.metric, r.key) for r in before or [])
    added: Dict[Tuple[str, str, str], List[Raw]] = {}
    for r in now:
        if old[(r.rel, r.metric, r.key)] > 0:
            old[(r.rel, r.metric, r.key)] -= 1
        else:
            added.setdefault(kind_key(r), []).append(r)
    total = Counter(kind_key(r) for r in now)
    was = Counter(kind_key(r) for r in before or [])
    # An edited line that keeps its occurrence is new by text but adds nothing: only a higher count counts.
    return [occurrence_smell(repo, k[:2], rows, total[k], None if before is None else was[k])
            for k, rows in added.items() if before is None or total[k] > was[k]]


def kind_key(r: Raw) -> Tuple[str, str, str]:
    """What the occurrences of a row are counted under: its file, its metric and its kind (`kind_of`)."""
    return r.rel, r.metric, kind_of(r.metric, r.key)


def counted(now: List[Raw], off: Tuple[str, ...], is_test: Callable[[str], bool]) -> List[Raw]:
    """The rows that count: of a smell the repo hasn't turned off, and not the tool's noise in test code."""
    return [r for r in now if r.metric not in off and not noise(r, is_test)]


def compare(now: List[Raw], before: Optional[List[Raw]], lim: RepoLimits, repo: Path,
            off: Tuple[str, ...] = ()) -> List[Smell]:
    """`before` is None to report every finding (a whole-repo sweep), else the base version's findings. `off`
    names smells the repo turned off."""
    kept = counted(now, off, lim.is_test)
    sizes = [r for r in kept if r.metric not in SMELL_PRESENCE]
    found = (compare_sizes(sizes, before, lim, repo)
             + compare_occurrences([r for r in kept if r.metric in SMELL_PRESENCE],
                                   None if before is None else [r for r in before if r.metric in SMELL_PRESENCE],
                                   repo))
    return sorted(found, key=lambda s: (s.level != "block", str(s.file), s.line))


def current_texts(repo: Path, files: List[Path], keep: Maintained) -> Dict[str, str]:
    """The files' text, leaving out what nobody maintains here: decided by path before any file is read, then
    generated code by its header."""
    out = {}
    for f in files:
        try:
            rel = str(f.resolve().relative_to(repo))
        except ValueError:
            continue
        if f.suffix in SMELL_EXTS and keep.record(rel) and f.is_file():
            out[rel] = f.read_text(errors="replace")
    made = generated_among(repo, out)
    return {rel: text for rel, text in out.items() if rel not in made}


def deleted_texts(repo: Path, base: str) -> Dict[str, str]:
    """The files the work tree no longer has that `base` had, as `base` held them."""
    out = git(["diff", "--name-only", "--diff-filter=D", base], repo) or ""
    return base_texts(repo, base, [rel for rel in out.splitlines() if rel])


def base_texts(repo: Path, base: str, rels: List[str], was: Optional[Dict[str, str]] = None) -> Dict[str, str]:
    """The files as they were at `base`, read by one `git cat-file --batch`; files it lacks are left out. `was`
    maps a renamed file to its path at `base`."""
    was = was or {}
    query = "".join(f"{base}:{was.get(rel, rel)}\n" for rel in rels).encode()
    rc, out, _ = run_bytes(["git", "cat-file", "--batch"], repo, timeout=GIT_TIMEOUT, stdin=query)
    if rc is None or rc < 0:
        return {}
    texts, pos = {}, 0
    for rel in rels:
        end = out.find(b"\n", pos)
        if end < 0:
            break
        line, pos = out[pos:end], end + 1
        if line.endswith((b" missing", b" ambiguous")):
            continue  # "<name> missing" has no body; the name may hold spaces
        _, kind, size = line.split()  # "<sha> <type> <size>", then the body and a newline
        if kind == b"blob":
            texts[rel] = out[pos:pos + int(size)].decode(errors="replace")
        pos += int(size) + 1
    return texts


def clone_smells(keep: Maintained, clones: List[Clone], scope: set, base: Optional[str],
                 lim: RepoLimits) -> List[Smell]:
    """New duplicate blocks with a side in `scope`, the files measured (every clone when `base` is None), the other
    side code someone maintains. Clones between two test files are left out: tests repeat their setup on purpose.
    So are clones of legacy code, which the new code is there to replace. A block's size is the code lines of the span
    on the side measured (decision 039), so a clone of comments and blanks falls short of the limit."""
    repo = keep.repo
    out = []
    for c in clones:
        sides = [(c.rel, c.line, c.other, c.other_line, c.lines), (c.other, c.other_line, c.rel, c.line, c.other_lines)]
        mine = next((s for s in sides if s[0] in scope), None)
        if (base is not None and not c.new) or mine is None or not keep(mine[2]) or generated(repo / mine[2]):
            continue
        if keep.legacy(c.rel) or keep.legacy(c.other):
            continue
        pair = lim.of(mine[0])["duplicate_lines"]
        at = level(mine[4], pair)
        if at and not (lim.is_test(c.rel) and lim.is_test(c.other)):
            out.append(Smell(repo, repo / mine[0], mine[1], "duplicate_lines", f"{mine[2]}:{mine[3]}", mine[4],
                             None, "jscpd", at, passed_limit(at, pair)))
    return out


def unused_smells(repo: Path, unused: List[Unused], scope: set, base: Optional[str],
                  is_test: Callable[[str], bool]) -> List[Smell]:
    """Dead code in `scope` on lines the change added, a new file included (every finding when `base` is None):
    something Claude wrote and never wired in. A note only: what loads dynamically (a manifest's scripts, plugins)
    looks unused too. Test code is left out: jscpd calls a helper only tests use dead, and that is what it is for."""
    changed = ChangedLines(base) if base else None
    out = []
    for u in unused:
        if is_test(u.rel):
            continue
        lines = changed.get(repo / u.rel) if changed else None
        if u.rel in scope and (lines is None or u.line in lines):
            out.append(Smell(repo, repo / u.rel, u.line, DEAD_CODE, u.what, 1, None, "jscpd", NIT, 0))
    return out


def dead_code(repo: Path, keep: Maintained, notes: List[str]) -> List[Unused]:
    """The dead code jscpd finds in the repo, where a file a Go or Rust program embeds, an HTML page loads, a build
    config names or other code names by path is an entry point: what loads it uses it, and it uses what it imports."""
    skips = keep.dead_code_skips()
    entries = embedded(repo, keep, skips, notes) + page_scripts(repo, keep, skips)
    entries += build_entries(repo, keep, skips, notes)
    return find_unused(repo, skips, notes, entries + named_in_code(repo, keep, skips, notes))


def touched_function(repo: Path, f: Found, lines: Set[int], lim: RepoLimits) -> List[Smell]:
    """A long function in the real tree whose first line the change didn't add, as an old smell when a changed
    line lies in it (the length is what its row says, which only a function's length does). No copy of the base says
    what it was, so the size now stands in for it."""
    pair = lim.of(f.rel).get(f.metric) if f.metric == "function_lines" else None
    at = level(f.value, pair) if pair else ""
    if not pair or not at:
        return []
    s = Smell(repo, repo / f.rel, f.line, f.metric, f.key, f.value, f.value, f.tool, at, passed_limit(at, pair),
              touched=True, span=f.span)
    return [s] if touches(s, lines, "") else []


def real_tree_smells(found: List[Found], change: Change, lim: RepoLimits, off: Tuple[str, ...]) -> List[Smell]:
    """What the tools run in the real tree found on lines the change added, a new file included (all of it when
    there is no base): without a copy of the base, that is what makes a smell the change's own. A long function the
    change only edited the inside of is the old smell of a function it touched. An occurrence on a line the change
    only moved is an old one."""
    repo = change.repo
    added: Dict[Tuple[str, str, str], List[Found]] = {}
    out = []
    for f in found:
        lines = change.lines(f.rel)
        if f.metric in off:
            continue
        if not (lines is None or f.line in lines):
            out += touched_function(repo, f, change.code_lines(f.rel) or set(), lim)
            continue
        if f.metric in SMELL_PRESENCE and change.only_moved(f.rel, f.line):
            continue
        if f.metric in SMELL_PRESENCE:
            added.setdefault((f.rel, f.metric, kind_of(f.metric, f.key)), []).append(f)
        elif f.metric == DEAD_CODE:
            out.append(Smell(repo, repo / f.rel, f.line, DEAD_CODE, f.key, 1, None, f.tool, NIT, 0))
        else:
            pair = lim.of(f.rel)[f.metric]
            at = level(f.value, pair)
            if at:
                out.append(Smell(repo, repo / f.rel, f.line, f.metric, f.key, f.value, None, f.tool, at,
                                 passed_limit(at, pair)))
    for (rel, metric, _), rows in added.items():
        out.append(occurrence_smell(repo, (rel, metric), rows, len(rows), None))
    return out


def drop_import_growth(rows: List[Raw], now: Dict[str, str], before: Optional[Dict[str, str]],
                       notes: List[str]) -> List[Raw]:
    """`rows` without the file length of files whose code lines besides imports didn't grow since `before`: rewired
    imports (a moved module's new paths, a formatter's line breaks) don't make a long file worse, and comments and
    blank lines are no code lines at all. The imports and the code lines are read from each version's tree."""
    was = before or {}
    long = sorted({r.rel for r in rows if r.metric == "file_lines" and r.rel in was and r.rel in now})
    if not long:
        return rows
    texts = {**{f"now/{rel}": now[rel] for rel in long}, **{f"was/{rel}": was[rel] for rel in long}}
    imports = import_lines(texts, notes)
    code = {key: len(lines - imports[key]) for key, lines in code_lines(texts, notes).items()}
    steady = {rel for rel in long if code[f"now/{rel}"] <= code[f"was/{rel}"]}
    return [r for r in rows if not (r.metric == "file_lines" and r.rel in steady)]


def comparable(now: List[Raw], old_notes: List[str], notes: List[str]) -> List[Raw]:
    """The rows of `now` a base can be compared with. A tool that failed or ran out of time on the base (`old_notes`,
    of its measuring) found nothing there or a part, so what it finds now would read as new: its rows are left out, and
    a note says so. It is the note of a check with no verdict: what is left out is neither passed nor fixed."""
    blind = {note_tool(n): n for n in old_notes if n.startswith(NO_VERDICT)}
    for tool, n in blind.items():  # one that failed on both sides alike has said so, and found nothing to leave out
        if now and (n not in notes or any(r.tool == tool for r in now)):
            notes.append(f"failed:{tool} smells not compared, as it failed measuring the base: {note_text(n)}")
    return [r for r in now if r.tool not in blind]


def with_skips(rows: Optional[List[Raw]], texts: Optional[Dict[str, str]], notes: List[str]) -> Optional[List[Raw]]:
    """`rows` and the skipped tests of the files in `texts`; None stays None, as a sweep of the whole repo has no base
    to set the rows against."""
    return None if rows is None else rows + skip_rows(texts or {}, notes)


def find_smells(repo: Path, files: List[Path], base: Optional[str],
                budget: Optional[float] = None) -> Tuple[Scan, List[str]]:
    """Smells in `files` that are new or worse than at `base`; every smell when `base` is None. A file renamed
    since `base` is compared with its old path. `budget` is the seconds the tools that run in the real tree have
    between them (no limit when None)."""
    keep = Maintained(repo)
    now_text = current_texts(repo, files, keep)
    notes = [n for n in (keep.note(),) if n]
    if not now_text:
        return Scan(), notes
    lim = RepoLimits(repo)
    off = tuple(repo_config(repo).get("smells_off") or ())
    old_text = base_texts(repo, base, list(now_text), renamed(repo, [base])) if base else None
    rows = RowCache(repo, lim.measured)
    with tempfile.TemporaryDirectory(prefix="broom-smells-") as tmp, ThreadPoolExecutor(5) as pool:
        soft = {metric: pair[0] for metric, pair in lim.measured.items()}
        real = pool.submit(find_in_real_tree, repo, list(now_text), soft, notes, Budget(budget, off))
        now = pool.submit(rows.measure, Path(tmp) / "now", now_text, notes)
        old_notes: List[str] = []
        before = pool.submit(rows.measure, Path(tmp) / "before", old_text, old_notes) if old_text else None
        clones = None if "duplicate_lines" in off else pool.submit(
            find_clones, repo, base, lim.measured["duplicate_lines"][0] + 1, keep.clone_skips(), notes)
        unused = None if DEAD_CODE in off else pool.submit(dead_code, repo, keep, notes)
        unmeasured = [] if base else None  # a base with no file at it makes every row new; no base, a sweep
        old_rows = with_skips(before.result() if before else unmeasured, old_text, old_notes)
        rows_now = comparable(drop_import_growth(now.result(), now_text, old_text, notes) + skip_rows(now_text, notes),
                              old_notes, notes)
        found = compare(rows_now, old_rows, lim, repo, off)
        code = CodeLines(now_text, notes)
        if base:  # the old smells in what the change touches
            found += touched(old_smells(counted(rows_now, off, lim.is_test), old_rows, lim.of, repo), base, now_text,
                             code)
        cloned = clones.result() if clones else []
        found += clone_smells(keep, cloned, set(now_text), base, lim)
        found += unused_smells(repo, unused.result() if unused else [], set(now_text), base, lim.is_test)
        found += real_tree_smells(real.result(), Change(repo, base, now_text, old_text, code), lim, off)
        found += [] if UNTESTED_FILE in off else untested_smells(repo, now_text, old_text,
                                                                 lambda: deleted_texts(repo, base) if base else {},
                                                                 lim.is_test)
    rows.save()
    for s in found:
        s.compared = base is not None
        mark_test_shape(s, lim.is_test)
    ordered = sorted(found, key=lambda s: (s.level != "block", str(s.file), s.line))
    return Scan(ordered, test_clones(keep, cloned, set(now_text), lim.of, lim.is_test)), list(dict.fromkeys(notes))


def gate_smells(repo: Path, files: List[Path], known: set, base: str = "HEAD"
                ) -> Tuple[List[Issue], List[Smell], List[str], int]:
    """For the hooks: the smells that stop (as issues), the smells that are only told (nits, a test's shape, and
    old ones the change touched), tool notes, and how many known ones were collapsed: left out of the first two, and
    still counted."""
    if setting("smells", repo) == "off":
        return [], [], [], 0
    found, notes = find_smells(repo, files, base)
    every = [s.issue() for s in found if s.stops()]
    told = [s for s in found if not s.stops() and issue_key(s.issue()) not in known]
    # A smell that grew past the hard limit stays a block whatever was accepted: accepting it is refused.
    stops = [i for i in every if i.grown_from is not None or issue_key(i) not in known]
    return stops, told, notes, len(found) - len(stops) - len(told)


class Told(NamedTuple):
    """The smells of a change that stop nothing, by why: slight ones, the shape of its tests, and old ones in the code
    it touches. The last two can be as bad as any."""

    nits: List[Smell]
    tests: List[Smell]
    old: List[Smell]


def told_apart(told: List[Smell]) -> Told:
    """`told`, each smell under the one reason it stops nothing."""
    fresh = [s for s in told if not s.touched]
    return Told([s for s in fresh if s.level == NIT], [s for s in fresh if s.level != NIT],
                [s for s in told if s.touched])


def told_text(told: List[Smell]) -> List[str]:
    """What Claude is told of the smells of a change that stop nothing, each reason on its own."""
    nits, tests, old = told_apart(told)
    return ([nits_text(nits)] if nits else []) + ([tests_text(tests)] if tests else []) + ([old_text(old)] if old else [])


def listed(smells: List[Smell]) -> str:
    """The first TOLD_SHOWN of `smells`, each with its place and its text, and how many more there are."""
    shown = "; ".join(f"{s.file.relative_to(s.repo)}:{s.line} {s.text()}" for s in smells[:TOLD_SHOWN])
    return shown + (f"; and {len(smells) - TOLD_SHOWN} more" if len(smells) > TOLD_SHOWN else "")


def nits_text(nits: List[Smell]) -> str:
    """What Claude is told of the nits a change made: the first of them, and how to fix them."""
    return f"broom: {len(nits)} nit(s) this change made worse; nothing stops on them: {listed(nits)}{how_to_fix(nits)}"


def how_to_fix(shown: List[Smell]) -> str:
    """The end of a note on smells: the fix lines of the kinds of smell it names, at most NIT_KINDS."""
    fix = fix_lines(list(dict.fromkeys(s.metric for s in shown[:TOLD_SHOWN]))[:NIT_KINDS])
    return "\nHow to fix:\n" + "\n".join(fix) if fix else ""


def worst_first(smells: List[Smell]) -> List[Smell]:
    """`smells` with those past the hard limit first."""
    return sorted(smells, key=lambda s: s.level != "block")


def past_hard(smells: List[Smell]) -> str:
    """How many of `smells` are past the hard limit, as a count of them ends."""
    return f"{sum(s.level == 'block' for s in smells)} past the hard limit"


def tests_count(tests: List[Smell]) -> str:
    """How many smells of a test's shape a change made worse, and how many of them are past the hard limit."""
    return f"{len(tests)} smell(s) in the shape of tests, {past_hard(tests)}"


def tests_text(tests: List[Smell]) -> str:
    """What Claude is told of how the tests of a change read: how bad it is, the worst first, and how to fix it."""
    worst = worst_first(tests)
    return (f"broom: {tests_count(tests)}, that this change made worse. A test's shape changes nothing it proves, so "
            f"nothing stops on them: {listed(worst)}{how_to_fix(worst)}")


def old_count(old: List[Smell]) -> str:
    """How many old smells a change touched, and how many of them are past the hard limit."""
    return f"{len(old)} old smell(s) in the code this change touches, {past_hard(old)}"


def old_text(old: List[Smell]) -> str:
    """What Claude is told of the old smells in the code a change touches: how bad they are, the worst first. No fix
    lines come with them, since broom asks for no refactor."""
    return (f"broom: {old_count(old)}. The change made none of them worse, so nothing stops on them, and cleaning them "
            f"up is the user's to decide: {listed(worst_first(old))}")
