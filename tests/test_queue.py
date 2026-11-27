import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tools.queue import inspect_queue, next_step


class QueueTests(unittest.TestCase):
    def test_resume_active_before_starting_more_work(self):
        steps = [dict(id="one", state="ready"), dict(id="two", state="active")]
        self.assertEqual(next_step(steps), "two")

    def test_skip_blocked_task_and_its_dependents(self):
        steps = [
            dict(id="deploy", state="blocked", reason="Apple 계정 승인 대기"),
            dict(id="install", state="ready", needs=["deploy"]),
            dict(id="backup", state="ready"),
        ]
        self.assertEqual(next_step(steps), "backup")

    def test_unverified_completion_is_rejected(self):
        with self.assertRaises(ValueError):
            next_step([dict(id="import", state="done")])

    def test_release_evidence_cannot_override_an_unfinished_device_install(self):
        steps = [
            dict(id="ios_install", state="blocked", reason="실제 iPhone 설치 확인 대기"),
            dict(id="release", state="done", needs=["ios_install"], evidence="운영 웹 확인"),
        ]
        with self.assertRaisesRegex(ValueError, "release"):
            next_step(steps)

    def test_dependency_becomes_ready_after_checkpoint(self):
        steps = [
            dict(id="compare", state="done", evidence="가상 3건 합계 일치"),
            dict(id="ledger", state="ready", needs=["compare"]),
        ]
        self.assertEqual(next_step(steps), "ledger")

    def test_all_blocked_or_done_has_no_runnable_step(self):
        steps = [dict(id="deploy", state="blocked", reason="운영 권한 대기")]
        self.assertIsNone(next_step(steps))

    def test_unresolvable_dependency_is_rejected(self):
        for dependency in ("absent", "ledger"):
            with self.subTest(dependency=dependency), self.assertRaises(ValueError):
                next_step([dict(id="ledger", state="ready", needs=[dependency])])

    def test_project_can_deploy_web_independently_and_release_waits_for_every_gate(self):
        path = Path(__file__).resolve().parents[1] / "tasks.json"
        steps = json.loads(path.read_text(encoding="utf-8"))
        for step in steps:
            if step["id"] in {"ios", "ios_install", "private_remote"}:
                step.update(state="blocked", reason="테스트에서 외부 조건 대기")
            elif step["id"] in {"parity_review", "web_deploy", "release"}:
                step.update(state="ready")
            else:
                step.update(state="done", evidence="테스트에서 선행 작업 검증 완료")

        report = inspect_queue(steps)
        self.assertEqual(set(report["runnable"]), {"parity_review", "web_deploy"})
        unmet = {entry["id"]: set(entry["unmet"]) for entry in report["waiting"]}
        self.assertEqual(unmet["release"], {"parity_review", "web_deploy", "ios", "ios_install"})


class QueueCLITests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.script = self.root / "tools" / "queue.py"
        self.script.parent.mkdir()
        shutil.copyfile(Path(__file__).resolve().parents[1] / "tools/queue.py", self.script)

    def save_tasks(self, steps):
        (self.root / "tasks.json").write_text(json.dumps(steps), encoding="utf-8")

    def run_queue(self, *args):
        return subprocess.run(
            [sys.executable, str(self.script), *args],
            check=True,
            capture_output=True,
            encoding="utf-8",
        ).stdout

    def test_restart_resumes_saved_implementation_while_ios_is_blocked(self):
        checkpoint = "web-parity 브랜치에서 통계 화면까지 수정. 390px 재검사부터 이어간다."
        self.save_tasks([
            dict(id="ios", state="blocked", reason="macOS 실행기 대기"),
            dict(
                id="web", state="active", title="웹 통계",
                acceptance="화면과 월 합계 대조", checkpoint=checkpoint,
            ),
            dict(id="backup", state="ready"),
        ])
        output = self.run_queue()
        self.assertIn(checkpoint, output)
        self.assertIn("macOS 실행기 대기", output)

        report = json.loads(self.run_queue("--json"))
        self.assertEqual(report["status"], "resume")
        self.assertEqual(report["next"]["id"], "web")
        self.assertEqual(report["next"]["checkpoint"], checkpoint)
        self.assertEqual(report["runnable"], ["web", "backup"])

    def test_independent_web_work_can_start_while_ios_install_waits(self):
        self.save_tasks([
            dict(id="ios", state="blocked", reason="macOS 실행기 대기"),
            dict(id="ios_install", state="ready", needs=["ios"]),
            dict(id="web_deploy", state="ready"),
            dict(id="release", state="ready", needs=["web_deploy", "ios", "ios_install"]),
        ])
        report = json.loads(self.run_queue("--json"))
        self.assertEqual(report["status"], "ready")
        self.assertEqual(report["next"]["id"], "web_deploy")
        self.assertEqual(report["runnable"], ["web_deploy"])

    def test_exhausted_queue_calls_for_parity_reconciliation_and_lists_release_dependencies(self):
        self.save_tasks([
            dict(id="web_deploy", state="done", evidence="운영 HTTPS에 재접속 후 원장 보존 확인"),
            dict(id="ios", state="blocked", reason="macOS 실행기 대기"),
            dict(id="ios_install", state="ready", needs=["ios"]),
            dict(id="release", state="ready", needs=["web_deploy", "ios", "ios_install"]),
        ])
        report = json.loads(self.run_queue("--json"))
        self.assertEqual(report["status"], "reconcile")
        self.assertIsNone(report["next"])
        self.assertEqual(report["runnable"], [])
        self.assertEqual(report["blocked"], [{"id": "ios", "reason": "macOS 실행기 대기"}])
        self.assertEqual(report["waiting"], [
            {"id": "ios_install", "unmet": ["ios"]},
            {"id": "release", "unmet": ["ios", "ios_install"]},
        ])
        output = self.run_queue()
        for text in ("DECISIONS.md", "웹", "iOS", "[release]", "macOS 실행기 대기"):
            self.assertIn(text, output)

    def test_evidenced_queue_with_all_release_gates_complete_reports_completion(self):
        self.save_tasks([
            dict(id="web_deploy", state="done", evidence="운영 HTTPS와 백업 복원 확인"),
            dict(id="ios", state="done", evidence="Xcode 빌드 및 시뮬레이터 사용자 흐름 확인"),
            dict(id="ios_install", state="done", needs=["ios"], evidence="실제 iPhone 설치·업데이트와 데이터 보존 확인"),
            dict(id="release", state="done", needs=["web_deploy", "ios", "ios_install"], evidence="인수 기준과 운영 인계 확인"),
        ])
        report = json.loads(self.run_queue("--json"))
        self.assertEqual(report["status"], "complete")
        self.assertIsNone(report["next"])
        self.assertEqual(report["blocked"], [])
        self.assertEqual(report["waiting"], [])
