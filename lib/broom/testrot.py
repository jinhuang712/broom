"""What a repo's tests lose that no linter sees: a test marked skipped, a code file added with no test file beside it
by name, and tests that repeat one another. A skip is read from a test file's syntax tree in Python, Go and TS/JS
(treefacts; ast-grep for Go and TS/JS) and from its text in the other languages; the rest from file names or from
the clones the smell scan already found.

A test file is told by its path (`TEST_FILE`). A skip counts for the smell when no condition decides it: `skipIf`,
`skipUnless` and the like say when a test runs, which is how a suite fits the machine it is on (a tool that is missing),
not a test that was switched off. `broom stats` and the check-up still count those, as a pile of them is worth seeing."""

from __future__ import annotations

import re
from collections import Counter
from pathlib import Path
from typing import Callable, Dict, Iterable, List, Optional, Set, Tuple

from .clones import Clone
from .codelines import code_lines
from .config import SMELL_PRESENCE
from .coverage import Reach
from .gitutil import git
from .maintained import Maintained, generated
from .reading import BROOM, Limits, Raw
from .rustmeasure import files_with_tests
from .smell import Smell, level
from .swiftcalls import skips
from .swiftkit import MISSING as SOURCEKIT_MISSING
from .swiftkit import UNREAD, library, open_text
from .syntax import AST_GREP
from .toolchain import lang_of
from .treefacts import TREE_LANGS, skip_trees

# A test file is test code by its path. Besides the names test runners collect, the helpers a runner names count
# (decision 045): a Go file in a folder named for a test-helper package, as `httptest` or `iotest` (Go names a package
# after its folder), pytest's `conftest.py`, Jest's manual mocks under `__mocks__/`, and the setup files
# `setupTests.*`, `jest.setup.*` and `vitest.setup.*`.
TEST_FILE = re.compile(r"(^|/)(tests?|__tests__|__mocks__|Tests)/|_test\.(go|py)$|(^|/)test_[^/]*\.py$|"
                       r"\.(test|spec)\.[cm]?[jt]sx?$|Tests?\.swift$|(^|/)[^/]+test/[^/]+\.go$|(^|/)conftest\.py$|"
                       r"(^|/)(setupTests|jest\.setup|vitest\.setup)\.[cm]?[jt]sx?$")
SKIPPED_TEST = "skipped_test"
def tree_skip_rows(texts: Dict[str, str], notes: List[str]) -> List[Raw]:
    """A row for each skip no condition decides in the test files `texts` of a tree language, read from their trees."""
    out = []
    for rel, tree in skip_trees({rel: t for rel, t in texts.items() if lang_of(Path(rel)) in TREE_LANGS}, notes).items():
        rows, tool = texts[rel].splitlines(), BROOM if lang_of(Path(rel)) == "py" else AST_GREP
        out += [Raw(rel, n, SKIPPED_TEST, rows[n - 1].strip(), 1, tool) for n, guarded in tree.skips if not guarded]
    return out


def skip_rows(texts: Dict[str, str], notes: List[str]) -> List[Raw]:
    """A row for each skipped or disabled test that no condition decides, in the test files among `texts` (path to
    text; Rust files all count). The key is the line's text, which matches a skip across versions of the file. What
    keeps ast-grep or SourceKit, which reads Swift's, from reading them goes to `notes`."""
    tests = {rel: text for rel, text in texts.items() if TEST_FILE.search(rel) or rel.endswith(".rs")}
    out = tree_skip_rows(tests, notes)
    for rel, text in tests.items():
        out += swift_skip_rows(rel, text, notes) if lang_of(Path(rel)) == "swift" else []
    return out


def swift_skip_rows(rel: str, text: str, notes: List[str]) -> List[Raw]:
    """A row for each skipped or disabled test of a Swift test file that no condition decides, from its tree; none and
    a note when SourceKit doesn't read it."""
    source = open_text(text)
    if source is None:
        notes.append(SOURCEKIT_MISSING if library() is None else UNREAD.format(rel))
        return []
    rows = text.splitlines()
    return [Raw(rel, line, SKIPPED_TEST, rows[line - 1].strip(), 1, "sourcekitd")
            for line, conditional in skips(source) if not conditional and line <= len(rows)]


# ---------------------------------------------------------------- code with no test beside it

# How a test file is named after the code it tests, per language; the pattern matches the file name without its
# extension and holds the code's name in its groups.
PAIRING = {"py": re.compile(r"test_(.+)|(.+)_test"), "go": re.compile(r"(.+)_test"),
           "js": re.compile(r"(.+)\.(?:test|spec)"), "swift": re.compile(r"(.+?)Tests?")}
NO_TEST_NEEDED = {"__init__.py", "conftest.py"}
MIN_CODE_LINES = 30  # a smaller file is a glue file, and a test for it would say less than the code
MOVED_SHARE = 0.8  # a new file this share of whose code lines the change took out of other files holds moved code
UNTESTED_FILE = "untested_file"


def stem_of(rel: str) -> str:
    """A file's name without its folder and its extension."""
    return rel.rsplit("/", 1)[-1].rsplit(".", 1)[0]


def subject_of(rel: str, lang: str) -> Optional[str]:
    """The name of the code a test file is named for (`test_foo.py` and `foo_test.py`, `foo_test.go`, `foo.test.ts` and
    `foo.spec.ts`, `FooTests.swift` are for `foo` or `Foo`), or None when its name follows no such form."""
    pattern = PAIRING.get(lang)
    m = pattern.fullmatch(stem_of(rel)) if pattern else None
    return next((g for g in m.groups() if g), None) if m else None


def tested(files: Iterable[Tuple[str, Optional[str]]]) -> Set[Tuple[str, Optional[str]]]:
    """The (language, name) of the code that each test file among `files` (path, language pairs) is named for."""
    return {(lang, subject_of(rel, lang)) for rel, lang in files if lang and TEST_FILE.search(rel)}


def needs_test(rel: str, lang: Optional[str]) -> bool:
    """Whether the file takes part in the pairing: code of a language with a naming form, and not a test or a file
    that holds nothing to test (`__init__.py`, `conftest.py`)."""
    return lang in PAIRING and not TEST_FILE.search(rel) and rel.rsplit("/", 1)[-1] not in NO_TEST_NEEDED


# Rust keeps unit tests in the file they test, so a file needs a test file only when it holds no test. These files
# hold none to test, or are tests, benchmarks and examples themselves.
RUST_NO_TEST_NEEDED = {"main.rs", "lib.rs", "mod.rs", "build.rs"}
RUST_NOT_CODE = re.compile(r"(^|/)(tests|benches|examples)/")


def rust_untested(rel: str, with_tests: Set[str], listed: Set[str]) -> bool:
    """Whether the Rust file `rel` has no test: it isn't among the files `with_tests` (those with tests inside, read
    from their syntax trees), and no `tests/<stem>.rs`, `<stem>/tests.rs` or `<stem>_test.rs` is among the repo's
    files `listed`."""
    if rel.rsplit("/", 1)[-1] in RUST_NO_TEST_NEEDED or RUST_NOT_CODE.search(rel) or rel in with_tests:
        return False
    stem, base = stem_of(rel), rel[:-3]
    beside = {f"{base}/tests.rs", f"{base}_test.rs"}
    return not (beside & listed or any(f == f"tests/{stem}.rs" or f.endswith(f"/tests/{stem}.rs") for f in listed))


def taken_out(now: Dict[str, str], old: Dict[str, str], gone: Dict[str, str]) -> Counter:
    """The trimmed lines the change took out of the files it kept (`old` against `now`) and of those it deleted
    (`gone`, path to text at the base), each as many times as it went."""
    out: Counter = Counter()
    for rel, before in old.items():
        if rel in now:
            out.update(Counter(r.strip() for r in before.splitlines()) - Counter(r.strip() for r in now[rel].splitlines()))
    for before in gone.values():
        out.update(r.strip() for r in before.splitlines())
    return out


def moved_here(text: str, lines: Iterable[int], pool: Counter) -> bool:
    """Whether at least MOVED_SHARE of the code `lines` of a new file's `text` are among the lines the change took out
    of other files (`pool`): the code was there before, and moving it untested makes nothing less tested."""
    rows = text.splitlines()
    wanted = Counter(rows[n - 1].strip() for n in lines if 0 < n <= len(rows))
    found = sum(min(count, pool[row]) for row, count in wanted.items())
    return found >= MOVED_SHARE * sum(wanted.values())


def untested_smells(repo: Path, now: Dict[str, str], old: Optional[Dict[str, str]],
                    gone: Callable[[], Dict[str, str]], is_test: Callable[[str], bool]) -> List[Smell]:
    """A hint for each code file among `now` (path to text) that `old`, the same files at the base, lacks, that holds at
    least `MIN_CODE_LINES` code lines and that no test covers: by the coverage report, written after it, where it
    speaks of the file; else with no test file named for it anywhere in the repo, as the pairing goes (in Rust, no
    test in it or beside it either). A file of code the change only moved there, out of files it kept or
    deleted (`gone` gives those at the base), is none. Without a base (`old` is None) a sweep of the whole repo is no
    change adding a file, so it finds none."""
    if old is None:
        return []
    new = {rel: text for rel, text in now.items() if rel not in old
           and (needs_test(rel, lang_of(Path(rel))) or lang_of(Path(rel)) == "rust")}
    sized = {rel: lines for rel, lines in code_lines(new, []).items() if len(lines) >= MIN_CODE_LINES}
    pool = taken_out(now, old, gone()) if sized else Counter()
    added = [rel for rel, lines in sized.items() if not moved_here(new[rel], lines, pool) and not is_test(rel)]
    if not added:
        return []
    listed = (git(["ls-files", "--cached", "--others", "--exclude-standard"], repo) or "").splitlines()
    named = tested((rel, lang_of(Path(rel))) for rel in listed)

    every = set(listed)
    with_tests = files_with_tests(repo, [rel for rel in added if lang_of(Path(rel)) == "rust"])

    reach = Reach(repo)

    def untested(rel: str) -> bool:
        """Whether the added file `rel` has no test: no test reached a line of it, where the coverage report speaks of
        it, else by its language's way of keeping tests; a Rust file whose tree can't be read is not taken for one."""
        if reach.knows(rel, lang_of(Path(rel))):
            return not reach.reached(rel)
        if lang_of(Path(rel)) == "rust":
            return with_tests is not None and rust_untested(rel, with_tests, every)
        return (lang_of(Path(rel)), stem_of(rel)) not in named

    return [Smell(repo, repo / rel, 1, UNTESTED_FILE, UNTESTED_FILE, 1, None, "broom", SMELL_PRESENCE[UNTESTED_FILE],
                  0, [1])
            for rel in added if untested(rel)]


# ---------------------------------------------------------------- tests that repeat one another

DUPLICATE_TESTS = "duplicate_tests"


def test_clones(keep: Maintained, clones: List[Clone], scope: Set[str], limits_of: Callable[[str], Limits],
                is_test: Callable[[str], bool]) -> List[Clone]:
    """The clones with both sides in test code (`is_test`) that someone maintains here (not generated, not legacy), a
    side in `scope`, and past the duplicate limit of tests: the largest first. The checks on a change leave these
    out."""
    out = []
    for c in clones:
        sides = (c.rel, c.other)
        if not all(is_test(rel) and keep(rel) and not keep.legacy(rel) for rel in sides):
            continue
        if scope.isdisjoint(sides) or any(generated(keep.repo / rel) for rel in sides):
            continue
        if level(c.lines, limits_of(c.rel)["duplicate_lines"]):
            out.append(c)
    return sorted(out, key=lambda c: (-c.lines, c.rel, c.line))


def newer_side(repo: Path, c: Clone) -> str:
    """The side of a clone that was written last, where the copy is likelier to be: the later path breaks a tie."""

    def written(rel: str) -> int:
        try:
            return (repo / rel).stat().st_mtime_ns
        except OSError:
            return 0

    return max((c.rel, c.other), key=lambda rel: (written(rel), rel))


def duplicate_counter(repo: Path, found: object, notes: List[str], off: Iterable[str]) -> Optional[Dict[str, int]]:
    """The check-up's count of duplicate test blocks per file, each block on its newer side, from the scan `found`. None
    when the scan can't say: no clones in it, the repo turned duplicates off, or jscpd was missing, failed or cut short,
    as a count that low would read as a fall."""
    clones = getattr(found, "duplicate_tests", None)
    if clones is None or {"duplicate_lines", DUPLICATE_TESTS} & set(off) or any("jscpd" in n for n in notes):
        return None
    counts: Dict[str, int] = {}
    for c in clones:
        rel = newer_side(repo, c)
        counts[rel] = counts.get(rel, 0) + 1
    return counts


def duplicate_rows(clones: List[Clone]) -> List[dict]:
    """The clones as the diagnosis shows them, largest first: both places and the lines they share."""
    return [{"file": c.rel, "line": c.line, "other": c.other, "other_line": c.other_line, "lines": c.lines}
            for c in clones]
