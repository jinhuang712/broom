"""`broom` command line: sweep, fmt, doctor, init, setup and known for people and skills; `hook` and `lsp` for
Claude Code."""

from __future__ import annotations

import argparse
import json
import os
import time
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

from . import __version__
from .asked import ask_blocked
from .asks import add_ask_parsers
from .checks import run_checks
from .config import DEAD_CODE, SETTINGS, SMELL_LIMITS, SMELL_PRESENCE, excluded, setting, setting_source
from .fmt import format_files
from .gate import (
    accept_allowed, accept_blocked, baseline_keys, baseline_remove, baseline_under, changed_code, display, issue_key,
    note_text, render, select,
)
from .gitcmd import staged
from .hookmain import EVENTS, run_hook
from .gitutil import changed_since, ChangedLines, git, git_changed_files, git_root
from .scaffold import add_default_configs
from .smells import find_smells, old_count
from .state import say, warn
from .toolchain import lang_of


# ---------------------------------------------------------------- sweep and fmt


def scope_files(args: argparse.Namespace) -> Tuple[List[Path], ChangedLines, Optional[Path]]:
    """The files a sweep covers, how their changed lines are measured, and the repo."""
    root = git_root(Path.cwd().resolve())
    changed = ChangedLines()
    if root is None:
        files: List[Path] = []
    elif args.all:
        out = git(["ls-files", "--cached", "--others", "--exclude-standard"], root) or ""
        files = [(root / n).resolve() for n in out.splitlines() if n]
    elif args.base:
        found = changed_since(root, args.base)
        if found is None:
            raise SystemExit(f"broom: unknown revision {args.base!r}")
        files = found
        changed = ChangedLines(base=args.base)
    elif args.staged:
        files = sorted(staged(root))
        changed = ChangedLines(cached=True)
    else:
        files = git_changed_files(root)
    files = [f for f in dict.fromkeys(files) if f.is_file() and not excluded(f)]
    if args.paths:
        wanted = [Path(a).resolve() for a in args.paths]
        explicit = [p for p in wanted if p.is_file() and p not in files]
        files = [f for f in files if any(f == w or w in f.parents for w in wanted)] + explicit
    return files, changed, root


def sweep_smells(root: Path, code: List[Path], args: argparse.Namespace) -> int:
    """Print the code smells in scope: all of them with --all, else those the changes made worse and, counted apart,
    the old ones in the code they touch."""
    if setting("smells", root) == "off":
        return 0
    found, notes = find_smells(root, code, None if args.all else (args.base or "HEAD"))
    if found or notes:
        old = [s for s in found if s.touched]
        what = "in the repo" if args.all else "the changes made worse" + (f", and {old_count(old)}" if old else "")
        say(render(f"\n[broom] {len(found) - len(old)} code smell(s) {what}.", [s.issue() for s in found], notes, set()))
    return len(found)


def sweep_commit(args: argparse.Namespace) -> int:
    """`broom sweep --commit REV`: what that one commit changed, checked as its own tree held it, in a temporary
    checkout of it against its parent (against nothing for a first commit). `--base REV~1` would cover every later
    commit and the uncommitted work too, measured as they are now. Report only: a checkout that goes away is never
    formatted."""
    from .compare import checkout  # a checkout only for this scope

    root = git_root(Path.cwd().resolve())
    sha = (git(["rev-parse", "--verify", "-q", f"{args.commit}^{{commit}}"], root) or "").strip() if root else ""
    if not sha:
        raise SystemExit(f"broom: unknown revision {args.commit!r}")
    parent = (git(["rev-parse", "--verify", "-q", f"{sha}~1"], root) or "").strip()
    wanted = [Path(a).resolve() for a in args.paths]
    here = Path.cwd()
    with checkout(root, sha) as tree:
        args.paths = [str(tree / w.relative_to(root)) for w in wanted if w == root or root in w.parents]
        args.base = parent or empty_tree(root)
        args.commit, args.check, args.fix = None, True, False
        os.chdir(tree)
        try:
            return cmd_sweep(args)
        finally:
            os.chdir(here)


def empty_tree(root: Path) -> str:
    """The id of the empty tree in the repo at `root`, what a first commit is compared with."""
    return (git(["hash-object", "-t", "tree", "/dev/null"], root) or "").strip()


def cmd_sweep(args: argparse.Namespace) -> int:
    """Run `broom sweep` on the scope given: format the changed files, then lint and type-check; 1 if issues remain."""
    if getattr(args, "commit", None):
        return sweep_commit(args)
    files, changed, root = scope_files(args)
    if not files:
        say("broom: nothing to sweep in that scope")
        return 0
    # Formatting a whole repo makes a huge diff: that takes an explicit --fix, which then means every line.
    if not args.check and (args.fix or not args.all):
        scope = "file" if args.all else (args.scope or setting("format_scope", Path.cwd()))
        fallbacks: List[str] = []
        for p, tool in format_files(files, scope=scope, changed=changed, notes=fallbacks):
            say(f"formatted {display(p)} ({tool})")
        for n in fallbacks:
            say(f"note: {n}")
    code = [f for f in files if lang_of(f)]
    issues, notes = run_checks(code, whole=args.all)
    every = select(issues, set(code), set(), changed, whole=args.all)
    known = set() if args.include_known else baseline_keys([*code, Path.cwd()])
    found = [i for i in every if issue_key(i) not in known]
    hidden = len(every) - len(found)
    scope = "in the repo" if args.all else "in the changed lines"
    collapsed = f"; {hidden} accepted as known, collapsed (`--include-known` lists them)" if hidden else ""
    if every or notes:  # a known issue counts in the total, and only an open one fails the sweep
        say(render(f"[broom] {len(every)} issue(s) {scope}{collapsed}.", found, notes, set() if args.all else set(code)))
    else:
        say(f"broom: clean ({len(code)} file(s))")
    smells = sweep_smells(root, code, args) if root else 0
    return 1 if found or smells else 0


def cmd_fmt(args: argparse.Namespace) -> int:
    """Run `broom fmt` on the changed files, or on the paths given, skipping excluded ones; always returns 0."""
    root = git_root(Path.cwd().resolve())
    files = git_changed_files(root) if root else []
    if args.paths:
        wanted = [Path(a).resolve() for a in args.paths]
        files = [f for f in files if any(f == w or w in f.parents for w in wanted)] + [w for w in wanted if w.is_file()]
    fallbacks: List[str] = []
    files = [f for f in dict.fromkeys(files) if not excluded(f)]
    changed = format_files(files, scope=args.scope or setting("format_scope", Path.cwd()), notes=fallbacks)
    for p, tool in changed:
        say(f"formatted {display(p)} ({tool})")
    for n in fallbacks:
        say(f"note: {n}")
    if not changed:
        say("broom: nothing to format")
    return 0


# ---------------------------------------------------------------- doctor, setup, init


def repo_or_exit() -> Path:
    """The git root of the current directory; exits with a message when it is not inside a repository."""
    root = git_root(Path.cwd().resolve())
    if root is None:
        raise SystemExit("broom: not inside a git repository")
    return root


def cmd_doctor(args: argparse.Namespace) -> int:
    """Run `broom doctor`: the repo's tools and configs with their fixes, as JSON with --json, or with --checks the
    checks that run and those that don't; 1 when not healthy."""
    from .doctor import answered_kinds, diagnose, gap_kind, render_text
    from .protection import protection

    repo = repo_or_exit()
    result = diagnose(repo)
    if args.json:
        known = answered_kinds()
        for i in result["items"]:  # answered in some repo already: setup doesn't raise it again
            i["answered"] = i["status"] != "ok" and gap_kind(i) in known
        result["settings"] = {name: dict(zip(("value", "source"), setting_source(name, repo))) for name in SETTINGS}
        result["checks"] = protection(repo, result).records()
        say(json.dumps(result, indent=1))
    else:
        say(protection(repo, result).text() if args.checks else render_text(result))
    return 0 if result["healthy"] else 1


def cmd_setup(args: argparse.Namespace) -> int:
    """Run `broom setup`: record the answer (done, dismissed or reset) and say how many gaps are left; returns 0."""
    from .doctor import gaps, record_setup, reset_setup

    if args.reset:
        say(f"broom: forgot {reset_setup()} setup answer(s); setup will ask about every gap again")
        return 0
    status = "dismissed" if args.dismiss else "done"
    result = record_setup(repo_or_exit(), status)
    left = len(gaps(result))
    say(f"broom: setup {status}" + (f"; {left} gap(s) left as they are, and broom won't ask about these kinds of "
                                     "gap again in any repo (`broom setup --reset` to undo)" if left else ""))
    return 0


def cmd_init(args: argparse.Namespace) -> int:
    """Add broom's default configs where the project has none. Never overwrites."""
    from .doctor import scan

    here = Path.cwd().resolve()
    root = Path(args.dir).resolve() if args.dir else (git_root(here) or here)
    # Configs are found by walking up: at a monorepo root they cover every package below.
    actions = add_default_configs(root, scan(root), dry_run=args.dry_run)
    say("\n".join(actions) if actions else f"broom: {display(root)} already has its configs")
    return 0


# ---------------------------------------------------------------- known issues


def cmd_smells(args: argparse.Namespace) -> int:
    """Run `broom smells`: the repo's code smells, worst first (JSON with --json), or dismiss them; returns 0."""
    from .hotspots import Ask, dismiss, render, report

    repo = repo_or_exit()
    if args.dismiss:
        say(dismiss(repo))
        return 0
    ask = Ask(args.top, args.base, args.by, tuple(args.only or ()))
    data = report(repo, [Path(p).resolve() for p in args.paths], ask)
    say(json.dumps(data, indent=1) if args.json else render(data))
    return 0


def known_repo(roots: List[Path]) -> Path:
    """The repo `broom known --accept` and `--ask` act on: the one the first of `roots` is in; exits outside any."""
    repo = git_root(roots[0] if roots[0].is_dir() else roots[0].parent)
    if repo is None:
        raise SystemExit("broom: not inside a git repository")
    return repo


def known_accept(args: argparse.Namespace, roots: List[Path]) -> int:
    """Accept the issues of the last blocked commit or turn end with a reason (and with the user's agreement, with
    `--agreed`); 1 when none is blocked."""
    if not accept_allowed():
        raise SystemExit("broom: accepting is off here (BROOM_NO_ACCEPT is set): fix the issues, or ask the user")
    why = args.accept.strip()
    if not why:
        raise SystemExit('broom: say why: broom known --accept "<why>"')
    repo = known_repo(roots)
    n, where = accept_blocked(repo, why, agreed=args.agreed)
    if not n:
        say(f"broom: no blocked commit or turn end to accept in {display(repo)}")
        return 1
    again = "stop again" if where.endswith("stop") else "commit again"
    say(f"broom: accepted {n} issue(s) as known ({why}); {again}")
    return 0


def known_ask(args: argparse.Namespace, roots: List[Path]) -> int:
    """Put a question to the user about the issues of the last blocked commit or turn end: they stay blocked and
    unknown, and the turn's end tells the user instead of blocking. 1 when none is blocked."""
    question = args.ask.strip()
    if not question:
        raise SystemExit('broom: say what the user must decide: broom known --ask "<question>"')
    repo = known_repo(roots)
    n = ask_blocked(repo, question)
    if not n:
        say(f"broom: no blocked commit or turn end to ask about in {display(repo)}")
        return 1
    say(f"broom: {n} issue(s) wait for the user's answer ({question}); nothing is accepted and they stay blocked. "
        "Stop now: that puts the question to them")
    return 0


def cmd_known(args: argparse.Namespace) -> int:
    """Run `broom known`: list the known issues here, accept the last blocked ones with a reason, ask the user about
    them, prune those whose code changed, or clear them."""
    roots = [Path(p).resolve() for p in args.paths] or [repo_or_exit()]
    if args.agreed and args.accept is None:
        raise SystemExit("broom: --agreed goes with --accept, to say the user agreed to leave the issues")
    if args.smell:
        from .standing import known_standing

        if args.accept is None:
            raise SystemExit("broom: --smell goes with --accept and --agreed, to accept a smell that stands")
        return known_standing(args)
    if args.accept is not None:
        return known_accept(args, roots)
    if args.ask is not None:
        return known_ask(args, roots)
    entries = baseline_under(roots)
    if args.clear:
        baseline_remove(list(entries), roots)
        say(f"broom: cleared {len(entries)} known issue(s)")
        return 0
    if not entries:
        say("broom: no known issues here")
        return 0
    from .moved import recover

    entries = recover(entries)  # an entry of a deleted worktree names the main checkout's file once proven
    spent = changed_code(entries)
    if args.prune:
        return known_prune(entries, spent, roots)
    known_list(entries, spent)
    return 0


def known_prune(entries: Dict[str, dict], spent: Set[str], roots: List[Path]) -> int:
    """Run `broom known --prune`: drop the known issues whose code changed (`spent`), and those of the rest that the
    checks, run again on their files, judged and didn't raise (decision 057)."""
    from .unraised import unraised

    quiet, notes = unraised({k: e for k, e in entries.items() if k not in spent})
    baseline_remove(sorted(spent | quiet), roots)
    left = len(entries) - len(spent) - len(quiet)
    say(f"broom: pruned {len(spent) + len(quiet)} known issue(s): {len(spent)} whose code changed, {len(quiet)} that "
        f"no check raises any more; {left} left")
    if notes:
        say("broom: a check that left a note can't tell, so the known issues it covers stay:")
        for n in sorted(set(notes)):
            say(f"note: {note_text(n)}")
    return 0


def known_list(entries: Dict[str, dict], spent: Set[str]) -> None:
    """Print the known issues `entries`, marking those whose code changed (`spent`) and how to drop them."""
    shown = f", {len(spent)} of them with their code changed" if spent else ""
    say(f"broom: {len(entries)} known issue(s){shown}, not raised again:")
    for k, e in sorted(entries.items(), key=lambda kv: (str(kv[1].get("file")), kv[1].get("line", 0))):
        when = time.strftime("%Y-%m-%d", time.localtime(e.get("t", 0)))
        where = f"{display(Path(str(e.get('file', '?'))))}:{e.get('line', '?')}"
        why = f"  ({e['why']}{'; the user agreed' if e.get('agreed') else ''})" if e.get("why") else ""
        msg = e.get("msg", "(recorded by broom 0.2)")
        changed = "  (its code changed: no longer matches)" if k in spent else ""
        say(f"  {where}  {e.get('tool', '?')} {e.get('rule', '')}  {msg}  [{when}]{why}{changed}")
    if spent:
        say(f"broom: the {len(spent)} whose code changed hide nothing; `broom known --prune` drops them")


# ---------------------------------------------------------------- hooks


def cmd_install_hook(_args: argparse.Namespace) -> int:
    """Run `broom install-hook`: add broom's line to the repo's git hook; 1 when that hook belongs to another tool."""
    from .githook import LINE, install, installed

    repo = repo_or_exit()
    written, path = install(repo)
    if not written and installed(repo):
        say(f"broom: {display(path)} is another tool's hook, and it holds broom's line already")
        return 0
    if not written:
        say(f"broom: {display(path)} is another tool's hook; add this line to it instead:\n  {LINE}")
        return 1
    say(f"broom: added {display(path)}: commits Claude Code's commit hook doesn't see are checked too")
    return 0


def cmd_hook(args: argparse.Namespace) -> int:
    """Run `broom hook <event>`. bin/broom goes to hookmain itself, without loading this module."""
    return run_hook(args.event)


def cmd_lsp(_args: argparse.Namespace) -> int:
    """Become the language server this project needs. Claude Code starts it from the project directory, with
    stdin and stdout as the protocol channel, so the chosen server replaces this process."""
    from .lsp import typescript_server

    cmd, why = typescript_server(Path.cwd().resolve())
    if cmd is None:
        warn(f"broom: no TypeScript language server here: {why}. Run broom doctor.")
        return 1
    warn(f"broom: TypeScript language server: {why}")
    os.execvp(cmd[0], cmd)
    return 1  # not reached


SCOPE_HELP = "format changed lines, the functions holding them, or whole files (default: the format_scope setting)"


def add_sweep_parsers(sub: argparse._SubParsersAction) -> None:
    """Add the `sweep` subcommand and its scope and mode flags to the subparsers `sub`, with its handler."""
    s = sub.add_parser("sweep", help="format, then lint and type-check a scope (default: uncommitted changes)")
    scope = s.add_mutually_exclusive_group()
    scope.add_argument("--staged", action="store_true", help="only the staged changes")
    scope.add_argument("--base", metavar="REV", help="changes since REV, e.g. HEAD~3 or $(git merge-base HEAD main)")
    scope.add_argument("--commit", metavar="REV",
                       help="that one commit alone, as its tree held it, from a temporary checkout (report only)")
    scope.add_argument("--all", action="store_true", help="the whole repo, every line (report only unless --fix)")
    mode = s.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="report only, don't format")
    mode.add_argument("--fix", action="store_true", help="with --all, also format every file")
    s.add_argument("--include-known", action="store_true", help="also show issues accepted earlier")
    s.add_argument("--scope", choices=["changed", "function", "file"], help=SCOPE_HELP)
    s.add_argument("paths", nargs="*", help="narrow the scope to these files or directories")
    s.set_defaults(fn=cmd_sweep)
    f = sub.add_parser("fmt", help="format changed files (default: uncommitted changes)")
    f.add_argument("--scope", choices=["changed", "function", "file"], help=SCOPE_HELP)
    f.add_argument("paths", nargs="*")
    f.set_defaults(fn=cmd_fmt)


def add_setup_parsers(sub: argparse._SubParsersAction) -> None:
    """Add the `doctor` and `setup` subcommands and their flags to the subparsers `sub`, each with its handler."""
    d = sub.add_parser("doctor", help="languages, tools, configs and conflicts for this repo, with fixes")
    d.add_argument("--json", action="store_true")
    d.add_argument("--checks", action="store_true",
                   help="which checks run in this repo and which don't for lack of a tool, with the fix for each")
    d.set_defaults(fn=cmd_doctor)
    st = sub.add_parser("setup", help="record that setup is done, or declined; the answer holds in every repo")
    st_mode = st.add_mutually_exclusive_group(required=True)
    st_mode.add_argument("--done", action="store_true")
    st_mode.add_argument("--dismiss", action="store_true")
    st_mode.add_argument("--reset", action="store_true", help="forget every answer, so setup asks again everywhere")
    st.set_defaults(fn=cmd_setup)
    i = sub.add_parser("init", help="add default lint/format configs where a project has none")
    i.add_argument("dir", nargs="?", help="project directory (default: the repo root)")
    i.add_argument("--dry-run", action="store_true")
    i.set_defaults(fn=cmd_init)


def add_issue_parsers(sub: argparse._SubParsersAction) -> None:
    """Add the `known` and `smells` subcommands and their flags to the subparsers `sub`, each with its handler."""
    k = sub.add_parser("known", help="list, --accept, --ask about, --prune or --clear issues accepted as known")
    way = k.add_mutually_exclusive_group()
    way.add_argument("--accept", metavar="WHY",
                     help="accept the issues of the last blocked commit or turn end here, with the reason")
    way.add_argument("--ask", metavar="QUESTION",
                     help="put a question to the user about those issues: they stay blocked and unaccepted, and "
                          "the turn's end tells the user instead of blocking; then stop")
    way.add_argument("--prune", action="store_true",
                     help="drop the known issues that hide nothing: those whose code changed, and those the checks, "
                          "run again on their files, no longer raise")
    k.add_argument("--agreed", action="store_true", help="with --accept: the user agreed to leave them")
    k.add_argument("--smell", metavar="KIND", choices=sorted([*SMELL_LIMITS, *SMELL_PRESENCE, DEAD_CODE]),
                   help="with --accept and --agreed: accept the smells of this kind that stand at the paths, each "
                        "FILE or FILE:LINE, as `broom smells` lists them")
    k.add_argument("--clear", action="store_true")
    k.add_argument("paths", nargs="*", help="limit to these files or directories (default: the repo)")
    k.set_defaults(fn=cmd_known)
    m = sub.add_parser("smells", help="the code smells in the repo or some paths, worst first, for a cleanup")
    m.add_argument("paths", nargs="*", help="limit to these files or directories (default: the repo)")
    m.add_argument("--base", metavar="REV", help="only what the changes since REV made worse, e.g. HEAD or main")
    m.add_argument("--top", type=int, default=10, help="how many hotspot files and smells to list (default: 10)")
    m.add_argument("--by", choices=["churn", "smells"], default="churn",
                   help="order the hotspots by smells times recent changes, or by smells alone (default: churn)")
    m.add_argument("--only", metavar="SMELL", action="append", choices=sorted([*SMELL_LIMITS, *SMELL_PRESENCE, DEAD_CODE]),
                   help="only this kind of smell, e.g. function_lines for the longest functions; may repeat")
    m.add_argument("--json", action="store_true", help="the same as JSON")
    m.add_argument("--dismiss", action="store_true", help="cut the session note to its count until severe smells grow")
    m.set_defaults(fn=cmd_smells)
    ih = sub.add_parser("install-hook", help="add a git pre-commit hook for commits Claude Code's hook doesn't see")
    ih.set_defaults(fn=cmd_install_hook)


def add_internal_parsers(sub: argparse._SubParsersAction) -> None:
    """Commands for Claude Code and git, left out of --help."""
    h = sub.add_parser("hook")
    h.add_argument("event", choices=EVENTS)
    h.set_defaults(fn=cmd_hook)
    ls = sub.add_parser("lsp")  # for .lsp.json
    ls.add_argument("language", choices=["typescript"])
    ls.set_defaults(fn=cmd_lsp)


def main(argv: List[str]) -> int:
    """Parse `argv` with the broom subcommands, run the chosen one and return its exit code."""
    p = argparse.ArgumentParser(prog="broom", description="Format, lint and type-check with each project's own tools.")
    p.add_argument("--version", action="version", version=f"broom {__version__}")
    sub = p.add_subparsers(dest="cmd", required=True,
                           metavar="{sweep,smells,fixes,fmt,doctor,setup,init,known,report,stats,diagnose,compare,install-hook}")
    for add in (add_sweep_parsers, add_setup_parsers, add_issue_parsers, add_ask_parsers, add_internal_parsers):
        add(sub)
    args = p.parse_args(argv)
    if args.cmd == "sweep" and args.fix and not args.all:
        args.fix = False  # formatting is the default outside --all
    return args.fn(args)
