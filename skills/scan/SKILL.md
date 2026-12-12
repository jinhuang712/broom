---
name: scan
description: Scan code or get a repo's numbers with broom without changing files - lint findings, type errors, code smells, line and test counts, coverage, suppressions, TODOs, churn, longest functions, dead code, missing docs, deprecated APIs, unused dependencies, or gate/tool history. Use for /broom:scan, when asked to scan, check, lint, or look over code quality, or before writing a script to count or measure anything in a repo.
argument-hint: "[what to scan or measure, in your words]"
---

The user ran this command to see what is wrong or to get a repo's numbers, not to have anything fixed. Change no file:
no edit, no format, no `broom known --accept`. Get every number and finding from broom, and write no script. Run
the commands from the repo root.

## 0. Repo numbers (skip the full scan)

When the user asks a specific question about the repo's numbers or hygiene rather than for a full scan, run only
the command the question needs (add `--json` when data helps) and answer directly without running `broom sweep --all`:

| Question | Command |
|---|---|
| Lines, tests, coverage, suppressions, TODOs, what changes most | `broom stats [paths]` |
| Smells ranked, or longest functions / types | `broom smells [paths]` (`--only function_lines`, `--only type_lines`) |
| Dead code, missing doc comments, deprecated APIs, duplicate tests, unused dependencies | `broom diagnose [paths]` |
| What broom blocked, fixed, and let through | `broom report` |
| Which tools and configs protect the repo | `broom doctor` |

## 1. Pick the scope

Turn the user's request or arguments (or the conversation) into one of two kinds of scan. With no scope given, scan the
whole repo.

An **area** scan lists everything that is there:

| The user says | Commands |
|---|---|
| nothing, "the whole repo", "everything" | `broom sweep --all --check`, then `broom diagnose` |
| "src/api", "this module", "these files" | `broom sweep --all --check <paths>`, then `broom diagnose <paths>` |

A **change** scan lists what a change made worse, and the old smells in the code it touched:

| The user says | Command |
|---|---|
| "my changes", "what I changed lately" | `broom sweep --check` |
| "what I staged", "what's about to be committed" | `broom sweep --check --staged` |
| "the last commit", "commit abc123" | `broom sweep --commit HEAD`, `broom sweep --commit abc123`: that commit alone, as its tree held it |
| "the last 3 commits", "since <commit or tag>" | `broom sweep --check --base HEAD~3`, `broom sweep --check --base <rev>`: the uncommitted work too |
| "this branch", "my PR" | `broom sweep --check --base "$(git merge-base HEAD <default branch>)"` |
| any of these "in src/api" | add the paths |

- Always pass `--check`: without it `broom sweep` formats the files.
- A scan from one commit covers every change since it, later commits and uncommitted work included. Say so when the
  user named one commit.
- The default branch is usually `main`; check with `git symbolic-ref refs/remotes/origin/HEAD` when unsure.
- `broom diagnose` measures with no time cut. On a repo of thousands of files say that it takes a while before you
  start it.
- Issues accepted earlier are collapsed: they count in the totals, the output says how many, and no list shows
  them. Add `--include-known` when the user asks to see them.

## 2. Report

Answer in a short reply, not in the commands' output.

1. **What was scanned**: the scope, the kind of scan and how many files.
2. **What was found**, most severe first: type and compile errors, lint findings, smells past the hard limit,
   hints, nits. Give each group its count and its worst places as `file:line`. For an area scan add the hotspot
   files and any check-up counter that stands out.
3. **What wasn't measured**: every tool broom names as missing, since counts without it read as cleaner than the
   code is. Offer `/broom:setup` for them.

When a list is cut short, say how many more there are. `broom diagnose --out <file>` writes the whole report to a
file: offer it, and write it only when the user says so.

Fix nothing, even a finding that would take one line. End by saying that you can fix what they pick, worst first,
and wait for their answer.
