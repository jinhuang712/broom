"""Reading a Bash command for the git commits it makes, and working out which files each commit takes.

The PreToolUse hook runs before the command, so for `git add . && git commit` the add hasn't happened yet:
the files it will stage are predicted from its arguments. The words are filled in as the shell would, wildcards among
them, and git itself matches the paths. What only the shell can tell, such as `$(...)`, is marked (`Unread`), so the
commit check can say that it didn't see all of the commit.
"""

from __future__ import annotations

import glob
import os
import re
import shlex
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Match, NamedTuple, Optional, Set, Tuple

from .gitutil import git, git_root

COMMIT_LONG_VALUE = {
    "--message", "--file", "--reuse-message", "--reedit-message", "--author", "--date", "--template",
    "--fixup", "--squash", "--cleanup", "--trailer", "--pathspec-from-file",
}
COMMIT_SHORT_VALUE = set("mFCct")  # short options that take a value, attached or as the next argument
GIT_GLOBAL_VALUE = {"-C", "-c", "--git-dir", "--work-tree", "--namespace"}
WRAPPERS = {"command", "time", "nice", "nohup"}
KEYWORDS = {"if", "then", "elif", "else", "while", "until", "do", "!", "{"}  # a command of its own follows
SHELLS = {"bash", "sh", "zsh"}
SCRIPT_FLAG = re.compile(r"-[a-z]*c$")  # `-c`, `-lc`: the next word is a script
ASSIGNMENT = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)=(.*)$", re.S)
VAR_REF = re.compile(r"\$(?:\{([A-Za-z_][A-Za-z0-9_]*)\}|([A-Za-z_][A-Za-z0-9_]*))")
QUOTES = re.compile(r"""'[^']*'|"(?:\\.|[^"\\])*"|\\.""", re.S)
# Splitting a line drops its quotes, so what they keep from the shell gets a stand-in first, which `plain` takes back.
STAND_INS = {ord(c): chr(0xE000 + n) for n, c in enumerate("*?[~{$`")}
IN_DOUBLE_QUOTES = {c: mark for c, mark in STAND_INS.items() if chr(c) not in "$`"}  # the shell fills these in there too
PLAIN = {ord(mark): chr(c) for c, mark in STAND_INS.items()}
NO_WILDCARD = {ord(mark): f"[{chr(c)}]" if chr(c) in "*?[" else chr(c) for c, mark in STAND_INS.items()}
UNREADABLE = re.compile(r"[$`]|\{[^}]*(?:,|\.\.)")  # what is left of $(...), `...` and an unknown $NAME, and {a,b} or {1..3}
SUBSTITUTION = re.compile(r"\$\(([^()]*)\)")
FIRST_INNER = 0xE100  # `$` and the character at this plus N stand for the Nth `$(...)` of a line
INNER = re.compile(r"\$([\ue100-\uf8fe])")
ASKS_TOP = re.compile(r"\$\(\s*git\s+rev-parse\s+--show-toplevel\s*(?:2>\s*/dev/null\s*)?\)")
TOP_OF_REPO = "$\uf8ff"  # stands for that: the top of the repo the line has come to by then
ADD_FLAGS = (("all", ("--all", "--no-ignore-removal"), "A"), ("update", ("--update",), "u"), ("force", ("--force",), "f"))


class Unread(str):
    """A word of a command that only the shell can fill in: `$(...)`, a variable set elsewhere, what `xargs` reads."""


@dataclass
class GitOp:
    """One git command in a Bash line: its kind (`add` or `commit`), the directory it runs in, and its arguments."""
    kind: str  # "add" or "commit"
    cwd: Path
    args: List[str]
    lost: bool = False  # it runs in a directory that only the shell can tell, so `cwd` is none that exists


@dataclass
class CommitSpec:
    """What a `git commit` asks for: its directory, the -a, --no-verify and --dry-run flags, and any pathspecs."""
    cwd: Path
    all: bool = False
    no_verify: bool = False
    dry_run: bool = False
    pathspecs: List[str] = field(default_factory=list)
    unread: bool = False  # it takes paths that only the shell can tell


@dataclass
class CommitPlan:
    """The files a commit will contain, with the ones to re-add after formatting and the ones staged in part."""
    repo: Path
    files: Set[Path]  # what the commit will contain
    restage: Set[Path]  # staged in full and not re-added by the command: re-add after formatting
    partial: Set[Path]  # staged in part: formatting and re-adding would commit the unstaged hunks too
    unread: bool = False  # it can take more than `files`, which only the shell can tell


def split_commands(command: str) -> List[List[str]]:
    """Split a shell line at ; & | ( ) and newlines into one word list per command; quotes keep words whole."""
    lex = shlex.shlex(command, posix=True, punctuation_chars=";&|()\n")
    lex.whitespace = " \t\r"
    lex.whitespace_split = True
    lex.commenters = ""
    cmds: List[List[str]] = []
    cur: List[str] = []
    for tok in lex:
        if tok and set(tok) <= set(";&|()\n"):
            if cur:
                cmds.append(cur)
            cur = []
        elif tok.strip():
            cur.append(tok)
    if cur:
        cmds.append(cur)
    return cmds


HEREDOC = re.compile(r"(?<!<)<<(?!<)(-?)[ \t]*(['\"]?)([A-Za-z_][A-Za-z0-9_]*)\2")  # <<EOF, <<-EOF, <<'EOF'; not <<<


def without_heredocs(command: str) -> str:
    """The command without the bodies of its here-documents. A body is input for a command, such as a commit's
    message: it holds no command of its own, and an apostrophe in it is no quote. Read as shell, a body with one
    made the whole line unreadable, and a `git add` before the commit went unseen. A here-document that never ends
    is left as it is."""
    kept: List[str] = []
    ends: List[Tuple[str, bool]] = []  # the end word of each here-document still open, and whether tabs lead it
    for line in command.split("\n"):
        if ends:
            word, tabs = ends[0]
            if (line.lstrip("\t") if tabs else line) == word:
                ends.pop(0)
            continue
        kept.append(line)
        ends = [(m[3], bool(m[1])) for m in HEREDOC.finditer(line)]
    return command if ends else "\n".join(kept)


REDIRECTION = re.compile(r"^\d*(?:>>?|<<?<?|<>|>\|)(\S*)$")  # > >> < << <<< <> >|, after a file descriptor or not


def without_redirections(toks: List[str]) -> List[str]:
    """A command's words without its redirections: `> file`, `2>/dev/null`, `<<EOF`, the `2>` that `2>&1` leaves
    once `&` has ended the command. They name no path the command takes. Read as words, they made
    `git commit -m x 2>&1 | tail` a commit of the path `2>`, which no changed file matched, so nothing was checked."""
    out: List[str] = []
    target_next = False
    for tok in toks:
        found = None if target_next else REDIRECTION.match(tok)
        if target_next:
            target_next = False
        elif found:
            target_next = not found[1]  # `> file`: the file is the next word
        else:
            out.append(tok)
    return out


def _commit_in_unquotable(command: str, cwd: Path) -> List[GitOp]:
    """A command shlex can't follow, such as an unquoted heredoc: read the commit's flags up to any quote. What a
    `git add` before it stages is left unread."""
    m = re.search(r"\bgit\b[^\n;&|]*?\bcommit\b(?P<rest>[^\n;&|'\"]*)", command)
    if not m:
        return []
    adds = [GitOp("add", cwd, [Unread("")])] if re.search(r"\bgit\b[^\n;&|]*?\badd\b", command[:m.start()]) else []
    return [*adds, GitOp("commit", cwd, re.findall(r"(?<!\S)-{1,2}[A-Za-z][\w-]*", m["rest"]))]


def mark_quoted(command: str) -> str:
    """`command` with a stand-in for each wildcard, `~`, `{` and `$` that a quote or a backslash keeps from the shell."""
    return QUOTES.sub(lambda m: m[0].translate(IN_DOUBLE_QUOTES if m[0][0] == '"' else STAND_INS), command)


def plain(word: str) -> str:
    """A word as the command gets it, its stand-ins taken back."""
    return word.translate(PLAIN)


def _git_op(toks: List[str], here: Path) -> Optional[GitOp]:
    """The `git add` or `git commit` a git command is, with the directory its `-C` options point it at."""
    i, gdir, lost = 1, here, False
    while i < len(toks) and toks[i].startswith("-"):
        if toks[i] == "-C" and i + 1 < len(toks):
            lost |= isinstance(toks[i + 1], Unread)
            gdir = (gdir / os.path.expanduser(toks[i + 1])).resolve()
        i += 2 if toks[i] in GIT_GLOBAL_VALUE else 1
    if i < len(toks) and toks[i] in ("add", "commit"):
        return GitOp(toks[i], gdir, toks[i + 1:], lost)
    return None


class _Shell:
    """What the commands of a line have set for the ones after them: the directory and the variables."""

    def __init__(self, cwd: Path, inner: Optional[List[str]] = None):
        self.here = cwd
        self.lost = False  # a `cd` went where only the shell can tell, so `here` is no directory that exists
        self.inner: List[str] = [] if inner is None else inner  # what stands in each `$(...)` of the line
        # Variables the command sets for itself (`T=~/repo; git -C $T commit`); anything else comes from the
        # environment the hook runs in, which is the one the Bash tool started from.
        self.names: Dict[str, str] = {}

    def expand(self, tok: str) -> str:
        if TOP_OF_REPO in tok:
            tok = tok.replace(TOP_OF_REPO, str(git_root(self.here) or "$"))
        return VAR_REF.sub(lambda m: self.names.get(m[1] or m[2], os.environ.get(m[1] or m[2], m[0])), tok)

    def assigns(self, toks: List[str]) -> bool:
        """A statement of its own that sets variables (`T=~/repo`): take them. False for any other command."""
        if not toks or not all(ASSIGNMENT.match(t) for t in toks):
            return False
        for t in toks:
            name, value = ASSIGNMENT.match(t).groups()  # type: ignore[union-attr]
            self.names[name] = self.expand(value)
        return True

    def words(self, toks: List[str]) -> List[str]:
        """A command's words, expanded, without the assignments set for it alone and the wrappers before it."""
        toks = without_redirections([self.expand(t) for t in toks])
        while toks and ASSIGNMENT.match(toks[0]):  # set for one command only, after its arguments are expanded
            toks = toks[1:]
        while toks and toks[0] in WRAPPERS:
            toks = toks[1:]
        return toks

    def take(self, toks: List[str]) -> List[str]:
        """Take one command: note what it sets (variables, the directory a `cd` goes to), and give its words, expanded;
        none for a command that only sets variables or changes directory."""
        if toks[0] == "export":
            toks = toks[1:]
        if self.assigns(toks):
            return []
        toks = self.words(toks)
        if toks and toks[0] == "cd" and len(toks) > 1:
            self.go(toks[1])
            return []
        return toks

    def go(self, to: str) -> None:
        """Take a `cd`. After one to a directory that only the shell can tell, only a full path is known again."""
        path = Path(os.path.expanduser(plain(to)))
        self.lost = to == "-" or bool(UNREADABLE.search(to)) or (self.lost and not path.is_absolute())
        self.here = (self.here / path).resolve()

    def set_apart(self, m: Match[str]) -> str:
        """Keep what stands in a `$(...)` for `within`, and give the stand-in it leaves in its line."""
        self.inner.append(m[1])
        return f"${chr(FIRST_INNER + len(self.inner) - 1)}"

    def script(self, command: str) -> List[GitOp]:
        """Take a whole script, and return the git adds and commits it makes, in order. ValueError when it can't be
        read."""
        line = ASKS_TOP.sub(TOP_OF_REPO, mark_quoted(without_heredocs(command)))
        while SUBSTITUTION.search(line):
            line = SUBSTITUTION.sub(self.set_apart, line)
        return [op for toks in split_commands(line) for op in self.run(toks)]

    def within(self, tok: str) -> List[GitOp]:
        """The git adds and commits in the `$(...)`s of a word, which run before its command and change nothing after
        them."""
        texts = [self.inner[ord(mark) - FIRST_INNER] for mark in INNER.findall(tok)]
        shells = [_Shell(self.here, self.inner) for _ in texts]
        for sub in shells:
            sub.names, sub.lost = dict(self.names), self.lost
        return [op for sub, text in zip(shells, texts) for op in sub.script(text)]

    def filled(self, word: str) -> List[str]:
        """What the shell makes of an expanded word: the paths its wildcards name, or the word itself when they name
        none. A `**` is left to git, which looks at the changed files alone and not at the whole tree."""
        if UNREADABLE.search(word):
            return [Unread(plain(word))]
        word = os.path.expanduser(word)
        if not glob.has_magic(word):
            return [plain(word)]
        pattern = os.path.join(glob.escape(str(self.here)), word.translate(NO_WILDCARD))
        return [f":(glob){pattern}"] if "**" in word else sorted(glob.glob(pattern)) or [plain(word)]

    def run(self, toks: List[str]) -> List[GitOp]:
        """Take one command, and return the git adds and commits it makes: its own, those in its `$(...)`s, and those of
        the script a shell gets (`bash -c "..."`)."""
        ops = [op for tok in toks for op in self.within(tok)]
        while toks and toks[0] in KEYWORDS:
            toks = toks[1:]
        toks = self.take(toks) if toks else []
        name = Path(toks[0]).name if toks else ""
        if name in SHELLS:
            scripts = [after for flag, after in zip(toks[1:], toks[2:]) if SCRIPT_FLAG.match(flag)]
            return ops + (_Shell(self.here).script(plain(scripts[0])) if scripts else [])
        if name == "xargs" and "git" in toks:
            toks = [*toks[toks.index("git"):], "$"]  # what it reads comes last
        elif name != "git":
            return ops
        op = _git_op([w for tok in toks for w in self.filled(tok)], self.here)
        if op:
            op.lost |= self.lost
        return [*ops, op] if op else ops


def parse(command: str, cwd: Path) -> List[GitOp]:
    """The `git add` and `git commit` invocations in a shell command, in order, with the directory each runs in."""
    try:
        return _Shell(cwd).script(command)
    except ValueError:
        return _commit_in_unquotable(command, cwd)


def command_dirs(command: str, cwd: Path) -> List[Tuple[List[str], Path]]:
    """The commands of a shell line, each as its words with the directory it runs in: `cwd`, or where the `cd`s before
    it went. A command that only sets variables or changes directory is no entry. A line the shell reading can't follow
    raises ValueError."""
    shell = _Shell(cwd)
    out = []
    for toks in split_commands(ASKS_TOP.sub(TOP_OF_REPO, without_heredocs(command))):
        words = shell.take(toks)
        if words:
            out.append((words, shell.here))
    return out


def _short_flags(cluster: str, spec: CommitSpec) -> bool:
    """Read a cluster of short options such as `-am`; True when its last one takes the next argument as its value."""
    for j, c in enumerate(cluster[1:]):
        spec.all |= c == "a"
        spec.no_verify |= c == "n"
        if c in COMMIT_SHORT_VALUE:
            return j == len(cluster) - 2
    return False


def parse_commit(op: GitOp) -> CommitSpec:
    """Read a `git commit`'s flags (-a, --no-verify, --dry-run) and its pathspecs, the words that aren't flags."""
    spec = CommitSpec(op.cwd)
    args, i, paths_only = op.args, 0, False
    while i < len(args):
        a = args[i]
        if paths_only or not a.startswith("-") or a == "-":
            spec.pathspecs.append(a)
        elif a == "--":
            paths_only = True
        elif a.startswith("--"):
            name = a.split("=", 1)[0]
            spec.all |= name == "--all"
            spec.no_verify |= name == "--no-verify"
            spec.dry_run |= name == "--dry-run"
            spec.unread |= name == "--pathspec-from-file"
            if name in COMMIT_LONG_VALUE and "=" not in a:
                i += 1
        elif _short_flags(a, spec):
            i += 1
        i += 1
    spec.unread |= any(isinstance(p, Unread) for p in spec.pathspecs)
    return spec


class Paths(NamedTuple):
    """The paths a git command names, as git takes them, and the directory they are relative to."""

    cwd: Path
    specs: List[str]


def _names(repo: Path, args: List[str], only: Optional[Paths] = None) -> Set[Path]:
    """The files git lists for `args`, as absolute paths: those in `repo`, or those that `only` names."""
    out = git([*args, "--", *only.specs] if only else args, only.cwd if only else repo) or ""
    return {(repo / n).resolve() for n in out.splitlines() if n}


def tracked_changes(repo: Path, only: Optional[Paths] = None) -> Set[Path]:
    """The tracked files with unstaged changes in `repo`, as absolute paths."""
    return _names(repo, ["diff", "--name-only", "--diff-filter=ACMR"], only)


def untracked(repo: Path, only: Optional[Paths] = None, *, ignored: bool = False) -> Set[Path]:
    """The files in `repo` that git doesn't track, as absolute paths; those it ignores only with `ignored`."""
    return _names(repo, ["ls-files", "--full-name", "--others", *([] if ignored else ["--exclude-standard"])], only)


def staged(repo: Path, only: Optional[Paths] = None) -> Set[Path]:
    """The files in `repo` with staged changes (added, copied, modified or renamed), as absolute paths."""
    return _names(repo, ["diff", "--cached", "--name-only", "--diff-filter=ACMR"], only)


def _add_args(args: List[str]) -> Optional[Tuple[Set[str], List[str]]]:
    """The mode flags ("all", "update", "force") and the paths of a `git add`, with "unread" among the flags when only
    the shell can tell some of them; None when it stages nothing, or something only a person picks."""
    flags: Set[str] = set()
    paths: List[str] = []
    paths_only = False
    for a in args:
        if isinstance(a, Unread) or a.startswith("--pathspec-from-file"):
            flags.add("unread")
        elif paths_only or not a.startswith("-"):
            paths.append(a)
        elif a == "--":
            paths_only = True
        elif a in ("-n", "--dry-run", "-p", "--patch", "-i", "--interactive", "-e", "--edit"):
            return None
        else:
            flags |= {name for name, long, short in ADD_FLAGS if a in long or (not a.startswith("--") and short in a)}
    return flags, paths


def add_targets(op: GitOp, repo: Path) -> Tuple[Set[Path], bool]:
    """The files a `git add` will stage, predicted from its arguments before it runs, and whether it can stage more
    that only the shell can tell."""
    parsed = _add_args(op.args)
    if parsed is None or op.lost or git_root(op.cwd) != repo:
        return set(), op.lost
    flags, paths = parsed
    if not paths and not flags & {"all", "update"}:
        return set(), "unread" in flags
    only = Paths(op.cwd, paths or [":/"])  # with no path, -A and -u take the whole work tree
    found = tracked_changes(repo, only) | staged(repo, only)
    if "update" not in flags:
        found |= untracked(repo, only, ignored="force" in flags)
    return found, "unread" in flags


def plan_commit(spec: CommitSpec, adds: List[GitOp]) -> Optional[CommitPlan]:
    """Predict what `spec` commits, after the `adds` before it on the same line; None when not in a repo."""
    repo = git_root(spec.cwd)
    if repo is None:
        return None
    index = staged(repo)
    unstaged = tracked_changes(repo)
    added: Set[Path] = set()
    unread = spec.unread
    for a in adds:
        more, untold = add_targets(a, repo)
        added |= more
        unread |= untold
    if spec.pathspecs:  # `git commit <paths>` commits those paths from the working tree
        only = Paths(spec.cwd, [p for p in spec.pathspecs if not isinstance(p, Unread)])
        named = tracked_changes(repo, only) | staged(repo, only) | untracked(repo, only, ignored=True) if only.specs else set()
        return CommitPlan(repo, named & (unstaged | index | added), set(), set(), unread)
    files = index | added | (unstaged if spec.all else set())
    reads_worktree = added | (unstaged if spec.all else set())
    partial = {f for f in index & unstaged if f not in reads_worktree}
    restage = {f for f in index - unstaged if f not in reads_worktree}
    return CommitPlan(repo, {f for f in files if f.is_file()}, restage, partial, unread)
