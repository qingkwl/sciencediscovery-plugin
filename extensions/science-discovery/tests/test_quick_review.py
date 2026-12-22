import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from package.plugins.research import quick_review as quick, lab, recovery


class QuickReview(unittest.TestCase):
    def setUp(self):
        self.v = dict(id=1, file="reports/test.md", request_id="r1",
                      text="Original", sha=lab.digest("Original"))
        self.state = dict(automaticReviewEnabled=True)
        self.turn = {}
        quick.receipt(self.turn, "abc", json.dumps(dict(version_id="version-1", unchanged=False,
                                                       path=self.v["file"], sha256=self.v["sha"])))

    def admit(self):
        return quick.admit(self.state, [self.v], self.turn)

    def test_scope_and_deduplication(self):
        self.assertEqual(quick.admit({}, [self.v], self.turn), [])
        self.assertEqual(quick.admit(self.state, [self.v], {}), [])
        self.v["file"] = "other.md"
        self.assertEqual(self.admit(), [])
        self.v["file"] = "reports/test.md"
        self.assertEqual(self.admit(), [self.v])
        self.assertEqual(self.admit(), [])
        job = self.v["quick_task"]
        self.assertEqual(job["toolCallId"], "abc")
        self.assertEqual(job["dueAt"] - job["createdAt"], 60)

    def test_citations_and_limits(self):
        self.admit()
        def report(text, aliases=()):
            task = dict(self.v["quick_task"], artifactContentHash=lab.digest(text))
            return quick.check(task, "test.md", text, set(aliases))["review"]
        self.assertEqual(report("plain text")["decision"], "SKIPPED")
        self.assertTrue(report("10% [sourcefile1]")["findings"])
        self.assertTrue(report("A [1].")["findings"])
        review = report("10% [sourcefile1]", ["sourcefile1"])
        self.assertEqual(review["findings"], [])
        self.assertIn("claim_support", review["notChecked"])
        self.assertIn("computation", review["notChecked"])
        self.assertEqual(report("inline `[1]`")["decision"], "SKIPPED")

    def test_integrity_and_replay(self):
        self.admit()
        task = self.v["quick_task"]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "job.json"
            quick._run(path, task, "test.md", "changed", set())
            self.assertEqual(quick.result(path, task)["task"]["status"], "failed")
            quick._run(path, task, "test.md", self.v["text"], set())
            data = quick.result(path, task)
            self.assertEqual(data["task"]["reviewIds"], [data["review"]["id"]])
            with self.assertRaises(ValueError):
                quick.result(path, dict(task, sourceRunId="other"))
            data["review"]["toolCallId"] = "other"
            recovery.write(path, data)
            with self.assertRaises(ValueError):
                quick.result(path, task)

    # --- D7: 执行前复查、写盘前复查、只结算一次（调度路径 job 登记） ---

    def scheduled(self, tmp):
        """Build the registry entry a scheduled run carries and register its result path."""
        path = Path(tmp) / "job.json"
        job = dict(taskId=self.v["quick_task"]["id"], status="queued")
        with quick._lock:
            quick._pending.add(path)
            quick._jobs[path] = job
            quick._timers[path] = mock.Mock()
        return path, job

    def tearDown(self):
        with quick._lock:
            quick._pending.clear()
            quick._jobs.clear()
            quick._timers.clear()

    def test_run_skips_when_cancelled_before_start(self):
        self.admit()
        with tempfile.TemporaryDirectory() as tmp:
            path, job = self.scheduled(tmp)
            job["status"] = "cancelled"
            with mock.patch.object(quick, "check") as check:
                quick._run(path, self.v["quick_task"], "test.md", self.v["text"], set(), job=job)
            self.assertEqual(check.call_count, 0)
            self.assertFalse(path.exists())
            self.assertIsNone(quick.result(path, self.v["quick_task"]))

    def test_run_does_not_overwrite_when_cancelled_during_check(self):
        self.admit()
        with tempfile.TemporaryDirectory() as tmp:
            path, job = self.scheduled(tmp)
            real = quick.check

            def slow(task, filename, body, resolved):
                job["status"] = "cancelled"
                return real(task, filename, body, resolved)

            with mock.patch.object(quick, "check", side_effect=slow):
                quick._run(path, self.v["quick_task"], "test.md", self.v["text"], set(), job=job)
            self.assertEqual(job["status"], "cancelled")
            self.assertFalse(path.exists())
            self.assertIsNone(quick.result(path, self.v["quick_task"]))

    def test_run_settles_once_and_cleans_registry(self):
        self.admit()
        task = self.v["quick_task"]
        with tempfile.TemporaryDirectory() as tmp:
            path, job = self.scheduled(tmp)
            quick._run(path, task, "test.md", self.v["text"], set(), job=job)
            data = quick.result(path, task)
            self.assertEqual(data["task"]["status"], "completed")
            self.assertEqual(job["status"], "completed")
            with quick._lock:
                self.assertNotIn(path, quick._pending)
                self.assertNotIn(path, quick._jobs)
                self.assertNotIn(path, quick._timers)
            review_ids = data["task"]["reviewIds"]
            with mock.patch.object(quick, "check") as check:
                quick._run(path, task, "test.md", self.v["text"], set(), job=job)
            self.assertEqual(check.call_count, 0)
            self.assertEqual(quick.result(path, task)["task"]["reviewIds"], review_ids)

    def test_direct_run_without_job_keeps_legacy_behaviour(self):
        self.admit()
        task = self.v["quick_task"]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "legacy.json"
            quick._run(path, task, "test.md", self.v["text"], set())
            data = quick.result(path, task)
            self.assertEqual(data["task"]["status"], "completed")
            self.assertEqual(data["task"]["reviewIds"], [data["review"]["id"]])
            with quick._lock:
                self.assertNotIn(path, quick._pending)
