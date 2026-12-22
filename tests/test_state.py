"""Hooks that run at once, and the state files they share."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

from support import ROOT, BroomCase

from broom import commitgate, repodata, state
from broom.gate import save_commits
from broom.state import keep_newest, load_json, update_json

WORKER = """
import sys
sys.path.insert(0, {lib!r})
from pathlib import Path
from broom.state import update_json
def bump(data):
    data["n"] = data.get("n", 0) + 1
    data[sys.argv[2]] = True
for _ in range(40):
    update_json(Path(sys.argv[1]), {{}}, bump)
"""


class StateTests(BroomCase):
    def test_hooks_changing_a_file_at_once_lose_nothing(self) -> None:
        path = self.tmp / "shared.json"
        script = WORKER.format(lib=str(ROOT / "lib"))
        workers = [subprocess.Popen([sys.executable, "-I", "-c", script, str(path), f"w{i}"],
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) for i in range(6)]
        errors = [w.communicate()[1] for w in workers]
        self.assertEqual(errors, [""] * 6)
        data = json.loads(path.read_text())
        self.assertEqual(data["n"], 240, "every one of the 6 x 40 changes is in")
        self.assertTrue(all(data.get(f"w{i}") for i in range(6)))

    def test_a_lock_held_for_good_is_not_waited_for_for_good(self) -> None:
        path = self.tmp / "held.json"
        holder = subprocess.Popen([sys.executable, "-I", "-c",
                                   "import fcntl, os, sys, time; fd = os.open(sys.argv[1] + '.lock', os.O_CREAT | os.O_RDWR);"
                                   "fcntl.flock(fd, fcntl.LOCK_EX); print('held', flush=True); time.sleep(30)", str(path)],
                                  stdout=subprocess.PIPE, text=True)
        self.addCleanup(lambda: (holder.kill(), holder.wait(), holder.stdout.close()))
        self.assertEqual(holder.stdout.readline().strip(), "held")
        start = time.monotonic()
        with mock.patch("broom.state.LOCK_WAIT", 0.3):
            update_json(path, {}, lambda d: d.update(done=True))
        self.assertLess(time.monotonic() - start, 3)
        self.assertEqual(load_json(path, None), {"done": True}, "the change went ahead without the lock")

    def test_a_file_that_is_missing_or_broken_starts_over(self) -> None:
        path = self.tmp / "new.json"
        update_json(path, {}, lambda d: d.update(a=1))
        self.assertEqual(load_json(path, None), {"a": 1})
        path.write_text("{not json")
        update_json(path, {}, lambda d: d.update(b=2))
        self.assertEqual(load_json(path, None), {"b": 2})

    def test_a_change_can_return_a_new_value(self) -> None:
        path = self.tmp / "list.json"
        update_json(path, [], lambda items: items + ["x"])
        update_json(path, [], lambda items: sorted(items + ["a"]))
        self.assertEqual(load_json(path, None), ["a", "x"])

    def test_saving_one_repos_commit_state_leaves_the_others_as_they_are(self) -> None:
        path = repodata.OUTSIDE / repodata.COMMITS  # no repo: the folder outside any keeps them
        path.parent.mkdir(parents=True)
        # Another hook wrote /c after this run read the file; this run knows of /a and /b, and /b is settled.
        path.write_text(json.dumps({"/a": {"pending": {"k": 1}}, "/b": {"pending": {"j": 1}},
                                    "/c": {"pending": {"z": 1}}}))
        save_commits({"/a": {"pending": {"k": 2}}}, [Path("/a"), Path("/b")])
        self.assertEqual(load_json(path, None), {"/a": {"pending": {"k": 2}}, "/c": {"pending": {"z": 1}}})

    def touched(self, root: Path, names: list) -> None:
        """Make `names` in `root`, each modified after the one before; the first is the oldest."""
        root.mkdir(parents=True, exist_ok=True)
        for n, name in enumerate(names):
            (root / name).mkdir() if name.startswith("d") else (root / name).write_text("")
            os.utime(root / name, (1000 + n, 1000 + n))

    def test_the_last_touched_few_are_kept_and_age_decides_nothing(self) -> None:
        root = self.tmp / "keep"
        self.touched(root, ["d1", "f2", "d3", "f4"])  # all of them decades old
        keep_newest(root, 2)
        self.assertEqual(sorted(p.name for p in root.iterdir()), ["d3", "f4"])
        keep_newest(root, 2)
        keep_newest(self.tmp / "missing", 2)
        self.assertEqual(len(list(root.iterdir())), 2, "nothing over the count: nothing goes")

    def test_session_folders_are_kept_by_count(self) -> None:
        sessions = self.tmp / "data" / "sessions"
        self.touched(sessions, [f"d{n}" for n in range(state.KEEP_SESSIONS + 3)])
        with mock.patch.object(state, "DATA_ROOT", self.tmp / "data"):
            state.prune_sessions()
        left = sorted(int(p.name[1:]) for p in sessions.iterdir())
        self.assertEqual(left, list(range(3, state.KEEP_SESSIONS + 3)), "the 3 least recently touched went")

    def test_a_tool_call_is_claimed_once_and_the_claim_files_are_kept_by_count(self) -> None:
        claims = self.tmp / "data" / "claims"
        self.touched(claims, [f"old{n}" for n in range(commitgate.KEEP_CLAIMS + 5)])
        with mock.patch.object(commitgate, "DATA_ROOT", self.tmp / "data"):
            self.assertTrue(commitgate.claim("toolu_1"))
            self.assertFalse(commitgate.claim("toolu_1"))
        names = {p.name for p in claims.iterdir()}
        self.assertEqual(len(names), commitgate.KEEP_CLAIMS, "the new claim and the newest of the old ones")
        self.assertNotIn("old0", names)
        self.assertIn("toolu_1", names)

    def test_a_comment_is_dropped_and_what_a_string_holds_stays(self) -> None:
        for text, data in (
                ('{"exclude": ["src/**/gen/**"]}', {"exclude": ["src/**/gen/**"]}),
                ('{"exclude": ["a/*", "b/*.py", "*/c"]}', {"exclude": ["a/*", "b/*.py", "*/c"]}),
                ('{"a": "http://x/y", // a "note"\n "b": 1}', {"a": "http://x/y", "b": 1}),
                ('// first\n{"a": 1, /* two\n lines */ "b": [1, 2,], // last\n}', {"a": 1, "b": [1, 2]}),
                ('{"a": "x,}", "b": "say \\"//no\\" ,]"}', {"a": "x,}", "b": 'say "//no" ,]'}),
                ('{"a": 1}//end', {"a": 1}), ("[1]", {}), ('{"a": ', {})):
            self.assertEqual(state.parse_jsonc(text), data, text)

    def test_a_glob_with_two_stars_in_the_exclude_leaves_its_files_out(self) -> None:
        bad = "import os\n"
        r = self.repo({"src/a/gen/b.py": bad, "src/c.py": bad, ".broom.json": '{"exclude": ["src/**/gen/**"]}'})
        out = self.cli(r, "sweep", "--all", "--check").stdout
        self.assertIn("src/c.py", out)
        self.assertNotIn("gen/b.py", out)


if __name__ == "__main__":
    unittest.main()
