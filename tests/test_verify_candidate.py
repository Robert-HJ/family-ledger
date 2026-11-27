import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path


class CandidateVerificationTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.report = self.root / "candidate.json"
        self.write(".gitignore", "__pycache__/\n.check-started\n")
        self.write("tools/queue.py", "print('ready')\n")
        self.write("tests/test_sample.py", "import unittest\n\nclass Sample(unittest.TestCase):\n    def test_example(self):\n        pass\n")
        self.write("tests/upgrade_smoke.py", "")
        self.write("tests/browser/sample_smoke.py", "")
        source = Path(__file__).resolve().parents[1] / "tools" / "verify_candidate.py"
        shutil.copyfile(source, self.root / "tools" / source.name)
        self.git("init", "-q")

    def write(self, name, content):
        file = self.root / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(content, encoding="utf-8")

    def git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.root, text=True).strip()

    def commit(self):
        self.git("add", ".")
        self.git("-c", "user.name=Candidate Test", "-c", "user.email=test@example.test", "commit", "-qm", "candidate")

    def command(self):
        return [sys.executable, "tools/verify_candidate.py", "--report", str(self.report)]

    def test_persists_a_failed_check_and_runs_later_checks_at_the_same_revision(self):
        self.write("tests/upgrade_smoke.py", "raise SystemExit(7)\n")
        self.commit()
        revision = self.git("rev-parse", "HEAD")
        result = subprocess.run(self.command(), cwd=self.root, capture_output=True, text=True)
        self.assertEqual(result.returncode, 1, result.stderr)
        report = json.loads(self.report.read_text(encoding="utf-8"))
        self.assertEqual(report["revision"], revision)
        self.assertFalse(report["dirty"])
        self.assertEqual(report["status"], "failed")
        self.assertIn("standalone Swift package suite", report["not_tested"])
        self.assertEqual([(item["name"], item["status"], item["exit_code"]) for item in report["checks"]], [
            ("unit", "passed", 0), ("upgrade", "failed", 7), ("queue", "passed", 0),
            ("browser/sample_smoke.py", "passed", 0),
        ])

    def test_terminal_signal_records_interruption_and_leaves_future_checks_pending(self):
        self.write("tests/upgrade_smoke.py", "import time\nfrom pathlib import Path\nPath('.check-started').touch()\ntime.sleep(30)\n")
        self.commit()
        process = subprocess.Popen(self.command(), cwd=self.root, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        try:
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline and process.poll() is None:
                if (self.root / ".check-started").exists():
                    report = json.loads(self.report.read_text(encoding="utf-8"))
                    self.assertEqual(report["checks"][1]["status"], "running")
                    break
                time.sleep(0.02)
            else:
                self.fail("Upgrade check did not start")
            process.send_signal(signal.SIGTERM)
            _, error = process.communicate(timeout=5)
            self.assertEqual(process.returncode, 143, error)
            report = json.loads(self.report.read_text(encoding="utf-8"))
            self.assertEqual(report["status"], "interrupted")
            self.assertEqual([item["status"] for item in report["checks"]], [
                "passed", "interrupted", "pending", "pending",
            ])
        finally:
            if process.poll() is None:
                process.kill()
            process.communicate()

    def test_timeout_kills_hung_descendants_and_runs_later_checks(self):
        descendant = (
            "import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); "
            "print('descendant running', flush=True); time.sleep(12)"
        )
        self.write(
            "tests/upgrade_smoke.py",
            "import subprocess, sys, time\n"
            f"subprocess.Popen([sys.executable, '-c', {descendant!r}])\n"
            "time.sleep(12)\n",
        )
        self.commit()
        # The descendant inherits the output pipe. A surviving descendant would keep it open.
        result = subprocess.run(
            self.command() + ["--timeout-seconds", "1"], cwd=self.root,
            capture_output=True, text=True, timeout=8,
        )
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("descendant running", result.stdout)
        self.assertIn("upgrade timed out after 1 s", result.stderr)
        report = json.loads(self.report.read_text(encoding="utf-8"))
        self.assertEqual(report["status"], "failed")
        checks = {check["name"]: check for check in report["checks"]}
        upgrade = checks["upgrade"]
        self.assertEqual((upgrade["status"], upgrade["exit_code"], upgrade["timeout_seconds"]), ("timed_out", 124, 1))
        self.assertGreaterEqual(upgrade["duration_seconds"], 1)
        self.assertEqual(checks["queue"]["status"], "passed")
        self.assertEqual(checks["browser/sample_smoke.py"]["status"], "passed")

    def test_checkout_changes_during_checks_invalidate_a_clean_candidate(self):
        self.write("tests/upgrade_smoke.py", "from pathlib import Path\nPath('extra.py').touch()\n")
        self.commit()
        result = subprocess.run(self.command(), cwd=self.root, capture_output=True, text=True)
        report = json.loads(self.report.read_text(encoding="utf-8"))
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(report["status"], "checkout_changed")
        self.assertFalse(report["dirty"])
        self.assertTrue(report["final_dirty"])

    def test_swift_option_records_missing_toolchain_as_a_failed_check(self):
        source = Path(__file__).resolve().parents[1] / "tools" / "verify_swift.py"
        shutil.copyfile(source, self.root / "tools" / source.name)
        self.commit()
        result = subprocess.run(
            self.command() + ["--swift"], cwd=self.root, capture_output=True, text=True,
            env={**os.environ, "SWIFT": str(self.root / "missing-swift")},
        )
        report = json.loads(self.report.read_text(encoding="utf-8"))
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("Swift executable", result.stderr)
        self.assertEqual(report["status"], "failed")
        swift = next(check for check in report["checks"] if check["name"] == "swift_package")
        self.assertEqual((swift["status"], swift["exit_code"]), ("failed", 127))
        self.assertNotIn("standalone Swift package suite", report["not_tested"])
        self.assertIn("Apple SDK / iPhone simulator", report["not_tested"])
