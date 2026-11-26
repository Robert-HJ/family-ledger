import unittest

from tools.queue import next_step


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
