"""Offline tests for .github/scripts/trade_loop.sh conflict recovery. Temp git repos only; no network."""
import sys
from pathlib import Path as _P
sys.path.insert(0, str(_P(__file__).resolve().parents[1]))
import json, os, shutil, subprocess, tempfile, unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / ".github" / "scripts" / "trade_loop.sh"
ENV = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t", GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t")

LEARN_STUB = '''import json, sys
from pathlib import Path
if "--merge-dashboard" in sys.argv:
    cfg = json.loads(Path("data/strategy_config.json").read_text())
    p = Path("docs/data.json")
    d = json.loads(p.read_text())
    d["strategy"] = cfg["version"]
    p.write_text(json.dumps(d, indent=1))
'''


def git(cwd, *args, check=True):
    r = subprocess.run(["git", *args], cwd=cwd, env=ENV, capture_output=True, text=True)
    if check and r.returncode != 0:
        raise AssertionError("git %s failed: %s %s" % (args, r.stdout, r.stderr))
    return r.stdout.strip()


def write(root, rel, obj):
    p = Path(root) / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(obj, indent=1))


def read(root, rel):
    return json.loads((Path(root) / rel).read_text())


def dash(tick, strategy):
    # adjacent keys so a tick edit and a learner edit conflict in git
    return {"tick": tick, "strategy": strategy}


class TradeLoopRecovery(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.origin = os.path.join(self.tmp, "origin.git")
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", self.origin], check=True)
        self.runner = os.path.join(self.tmp, "runner")
        self.learner = os.path.join(self.tmp, "learner")
        seed = os.path.join(self.tmp, "seed")
        subprocess.run(["git", "clone", "-q", self.origin, seed], env=ENV, check=True, capture_output=True)
        git(seed, "checkout", "-q", "-b", "main")
        write(seed, "docs/data.json", dash(0, 1))
        write(seed, "data/state.json", {"tick": 0})
        write(seed, "data/backtest.json", {"tick": 0})
        write(seed, "data/live_private.json", {"trades": []})
        write(seed, "docs/live.json", {"trades": []})
        write(seed, "data/strategy_config.json", {"version": 1})
        write(seed, "docs/learning.json", {"v": 1})
        (Path(seed) / "learn.py").write_text(LEARN_STUB)
        git(seed, "add", "-A")
        git(seed, "commit", "-q", "-m", "seed")
        git(seed, "push", "-q", "origin", "main")
        for d in (self.runner, self.learner):
            subprocess.run(["git", "clone", "-q", self.origin, d], env=ENV, check=True, capture_output=True)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def sh(self, body, **extra):
        env = dict(ENV, TRADE_LOOP_ROOT=self.runner, **extra)
        return subprocess.run(["bash", "-c", "source %s; %s" % (SCRIPT, body)], env=env, capture_output=True, text=True, cwd=self.runner)

    def learner_promotes(self):
        write(self.learner, "docs/data.json", dash(0, 2))
        write(self.learner, "data/strategy_config.json", {"version": 2})
        write(self.learner, "docs/learning.json", {"v": 2})
        git(self.learner, "add", "-A")
        git(self.learner, "commit", "-q", "-m", "learn v2")
        git(self.learner, "push", "-q", "origin", "main")

    def runner_ticks(self, order="order-A"):
        write(self.runner, "docs/data.json", dash(1, 1))
        write(self.runner, "data/state.json", {"tick": 1})
        write(self.runner, "data/backtest.json", {"tick": 1})
        write(self.runner, "data/live_private.json", {"trades": [order]})
        write(self.runner, "docs/live.json", {"trades": [order]})
        git(self.runner, "add", "-A")
        git(self.runner, "commit", "-q", "-m", "tick")

    def test_conflict_is_recovered_and_ledger_kept(self):
        self.learner_promotes()
        self.runner_ticks()
        # Plain rebase would conflict on docs/data.json (the 11:17 PM failure).
        self.assertNotEqual(subprocess.run(["git", "pull", "--rebase", "origin", "main"], cwd=self.runner, env=ENV, capture_output=True).returncode, 0)
        git(self.runner, "rebase", "--abort")
        r = self.sh("push_with_retry")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        git(self.learner, "pull", "-q", "--rebase", "origin", "main")
        # real-money ledger and this tick's state survived
        self.assertEqual(read(self.learner, "data/live_private.json"), {"trades": ["order-A"]})
        self.assertEqual(read(self.learner, "docs/live.json"), {"trades": ["order-A"]})
        self.assertEqual(read(self.learner, "data/state.json"), {"tick": 1})
        # learner's promotion was not clobbered, and the dashboard carries both
        self.assertEqual(read(self.learner, "data/strategy_config.json"), {"version": 2})
        self.assertEqual(read(self.learner, "docs/learning.json"), {"v": 2})
        self.assertEqual(read(self.learner, "docs/data.json"), dash(1, 2))
        self.assertEqual(git(self.runner, "status", "--porcelain"), "")

    def test_clean_push_path_unchanged(self):
        self.runner_ticks()
        r = self.sh("push_with_retry")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        git(self.learner, "pull", "-q", "--rebase", "origin", "main")
        self.assertEqual(read(self.learner, "data/live_private.json"), {"trades": ["order-A"]})

    def test_diverged_ledger_is_never_overwritten(self):
        self.runner_ticks("order-LOCAL")
        write(self.learner, "data/live_private.json", {"trades": ["order-OTHER"]})
        write(self.learner, "docs/data.json", dash(0, 2))
        git(self.learner, "add", "-A")
        git(self.learner, "commit", "-q", "-m", "someone else wrote the ledger")
        git(self.learner, "push", "-q", "origin", "main")
        r = self.sh("resync_and_reapply")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("LEDGER DIVERGED", r.stdout + r.stderr)
        self.assertEqual(read(self.runner, "data/live_private.json"), {"trades": ["order-LOCAL"]})

    def test_invalid_saved_ledger_blocks_resync(self):
        self.runner_ticks()
        (Path(self.runner) / "data/live_private.json").write_text("")
        r = self.sh("resync_and_reapply")
        self.assertNotEqual(r.returncode, 0)

    def test_failed_tick_does_not_end_the_loop(self):
        (Path(self.runner) / "bot.py").write_text("import sys; sys.exit(1)\n")
        git(self.runner, "add", "bot.py")
        git(self.runner, "commit", "-q", "-m", "bot")
        git(self.runner, "push", "-q", "origin", "main")
        env = dict(ENV, TRADE_LOOP_ROOT=self.runner, TICKS="1", SINGLE_SHOT="true")
        r = subprocess.run(["bash", str(SCRIPT)], env=env, capture_output=True, text=True, cwd=self.runner)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("bot.py failed on tick 1", r.stdout + r.stderr)
        self.assertIn("tick failures: 1", r.stdout + r.stderr)


if __name__ == "__main__":
    unittest.main()
