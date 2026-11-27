import json
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from tools.watch_progress import observe


class WatchProgressTests(unittest.TestCase):
    def test_second_hour_observes_stalled_checkpoint_and_commit_clears_it(self):
        with TemporaryDirectory() as folder:
            state = Path(folder)
            report = {"status": "resume", "next": {"id": "ledger", "checkpoint": "check monthly totals"}}
            first = observe(state, "2026-11-27T01", "abc", report)
            self.assertEqual(first["action"], "resume")
            self.assertEqual(observe(state, first["slot"], "abc", report), first)
            stalled = observe(state, "2026-11-27T02", "abc", report)
            self.assertEqual(stalled["action"], "inspect_owner_and_resume")
            self.assertEqual(stalled["checkpoint"]["task"], "ledger")
            self.assertEqual(observe(state, stalled["slot"], "abc", report), stalled)
            self.assertEqual(observe(state, "2026-11-27T03", "def", report)["action"], "resume")

    def test_immediate_checkpoint_recovery_and_changed_work(self):
        with TemporaryDirectory() as folder:
            path = Path(folder)
            (path / "family-ledger-observation.json").write_text("{", encoding="utf-8")
            report = {"status": "ready", "next": {"id": "web"}}
            self.assertEqual(observe(path, "01", "abc", report)["action"], "ready")
            report["next"] = {"id": "ios"}
            self.assertEqual(observe(path, "02", "abc", report)["action"], "ready")
            for status in ["reconcile", "complete"]:
                empty = {"status": status, "next": None}
                self.assertEqual(observe(path, "03", "def", empty)["action"], status)
                self.assertEqual(observe(path, "04", "def", empty)["action"], status)

    def test_new_python_process_reads_previous_hour_and_reports_real_head(self):
        root = Path(__file__).resolve().parents[1]
        with TemporaryDirectory() as folder:
            copy = Path(folder)
            (copy / "tools").mkdir()
            for name in ("queue.py", "watch_progress.py"):
                (copy / "tools" / name).write_bytes((root / "tools" / name).read_bytes())
            (copy / "tasks.json").write_text(json.dumps([
                {"id": "ledger", "title": "거래 저장", "state": "active", "checkpoint": "합계 검증"},
                {"id": "private_remote", "state": "blocked", "reason": "원격 대기"},
            ]), encoding="utf-8")
            subprocess.run(["git", "init", "-q"], cwd=copy, check=True)
            subprocess.run(["git", "add", "."], cwd=copy, check=True)
            subprocess.run(["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                            "commit", "-qm", "checkpoint"], cwd=copy, check=True)
            command = [sys.executable, str(copy / "tools/watch_progress.py")]
            first = json.loads(subprocess.check_output(command, cwd=copy, text=True))
            self.assertEqual(first["recheck"], [])
            self.assertEqual(first["recovery"], [])
            subprocess.run(["git", "remote", "add", "test", "local-test-only"], cwd=copy, check=True)
            saved = copy / ".git/family-ledger-observation.json"
            first["slot"] = "2000-01-01T00"
            saved.write_text(json.dumps(first), encoding="utf-8")
            result = subprocess.run(command, cwd=copy, check=True, capture_output=True, text=True)
            second = json.loads(result.stdout)
            self.assertEqual(second["action"], "inspect_owner_and_resume")
            self.assertEqual(second["checkpoint"]["head"], first["checkpoint"]["head"])
            self.assertEqual(second["runnable"], ["ledger"])
            self.assertEqual(second["recheck"], ["private_remote"])
            self.assertIn("작업자", result.stderr)

    def test_new_processes_find_branch_progress_outside_the_main_checkout(self):
        root = Path(__file__).resolve().parents[1]
        with TemporaryDirectory() as folder:
            main = Path(folder) / "main"
            main.mkdir()
            worker = Path(folder) / "worker checkouts" / "large workbook"
            worker.parent.mkdir()

            def git(*args, checkout=main):
                return subprocess.check_output(["git", "-C", str(checkout), *args], text=True).strip()

            def watch():
                command = [sys.executable, str(main / "tools/watch_progress.py")]
                return json.loads(subprocess.check_output(command, cwd=main, text=True))

            (main / "tools").mkdir()
            for name in ("queue.py", "watch_progress.py"):
                shutil.copyfile(root / "tools" / name, main / "tools" / name)
            (main / "tasks.json").write_text(json.dumps([
                {"id": "legacy", "state": "active", "checkpoint": "already in progress"},
                {"id": "worker", "state": "active", "branch": "work/large-workbook"},
                {"id": "missing", "state": "active", "branch": "work/missing"},
                {"id": "waiting", "state": "ready", "branch": "work/large-workbook"},
            ]), encoding="utf-8")
            (main / "tracked.txt").write_text("initial contents\n", encoding="utf-8")
            (main / ".gitattributes").write_text("tracked.txt filter=test\n", encoding="utf-8")
            (main / ".gitignore").write_text("__pycache__/\nignored.txt\n", encoding="utf-8")
            git("init", "-q")
            git("config", "user.name", "Test")
            git("config", "user.email", "test@example.invalid")
            git("add", ".")
            git("commit", "-qm", "initial checkpoint")
            main_sha = git("rev-parse", "HEAD")
            git("worktree", "add", "-qb", "work/large-workbook", str(worker))
            expected = {"id": "worker", "branch": "work/large-workbook", "sha": main_sha,
                        "worktrees": [{"path": str(worker), "dirty": True}]}
            missing = {"id": "missing", "branch": "work/missing", "sha": None, "worktrees": []}

            (worker / "tracked.txt").write_text("changed contents\n", encoding="utf-8")
            (worker / "ignored.txt").touch()
            side_effect = Path(folder) / "watcher incorrectly ran a Git command"
            git("config", "filter.test.clean", f"touch {shlex.quote(str(side_effect))} && cat")
            git("config", "core.fsmonitor", f"touch {shlex.quote(str(side_effect))}")
            first = watch()
            self.assertEqual(first["recovery"], [expected, missing])
            self.assertEqual(first["action"], "resume")
            self.assertFalse(side_effect.exists())
            git("config", "--unset", "filter.test.clean")
            git("config", "--unset", "core.fsmonitor")

            git("commit", "-qam", "worker checkpoint", checkout=worker)
            expected["sha"] = git("rev-parse", "HEAD", checkout=worker)
            self.assertNotEqual(expected["sha"], main_sha)
            expected["worktrees"][0]["dirty"] = False
            committed = watch()
            self.assertEqual(committed["recovery"], [expected, missing])
            self.assertEqual(committed["checkpoint"], first["checkpoint"])
            if committed["slot"] == first["slot"]:
                self.assertEqual(committed["action"], first["action"])

            (worker / "untracked-placeholder.txt").touch()
            expected["worktrees"][0]["dirty"] = True
            self.assertEqual(watch()["recovery"], [expected, missing])
            self.assertEqual(git("status", "--porcelain"), "")

            shutil.rmtree(worker)
            expected["worktrees"] = []
            self.assertEqual(watch()["recovery"], [expected, missing])

    def test_verified_release_is_reported_with_optional_remote_pending(self):
        from tools.queue import inspect_queue

        report = inspect_queue([
            {"id": "web_deploy", "state": "done", "evidence": "verified HTTPS"},
            {"id": "ios_install", "state": "done", "evidence": "device result"},
            {"id": "release", "state": "done", "needs": ["web_deploy", "ios_install"],
             "evidence": "accepted both platforms"},
            {"id": "private_remote", "state": "blocked", "reason": "remote pending"},
        ])
        with TemporaryDirectory() as folder:
            result = observe(Path(folder), "01", "abc", report)
            self.assertEqual(result["action"], "report_release")
            self.assertEqual(report["blocked"][0]["id"], "private_remote")
