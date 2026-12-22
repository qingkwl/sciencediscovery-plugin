import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from package.plugins.research import quick_review as quick, lab, recovery


def version(ident=1, name="reports/test.md", body="Original", status=None):
    """A declared Markdown version that already carries a quick_task."""
    v = dict(id=ident, file=name, request_id="r1", text=body, sha=lab.digest(body),
             origin="llm_declared", reply_request="r1", stage="report")
    task = dict(id=("%032x" % ident), toolCallId="abc", artifactVersionId="version-%d" % ident,
                artifactContentHash=v["sha"], sourceRunId="r1", reviewLevel="quick",
                origin="artifact_registered", status=status or "queued",
                createdAt=1000.0 + ident, dueAt=1060.0 + ident, reviewIds=[])
    v["quick_task"] = task
    return v


class QuickReviewQueue(unittest.TestCase):
    def setUp(self):
        self.v = version(1)
        self.state = {"automaticReviewEnabled": True, "versions": [self.v]}

    def tearDown(self):
        with quick._lock:
            quick._pending.clear()
            quick._jobs.clear()
            quick._timers.clear()

    # --- A13: 开关与终态随白名单持久化 ---

    def test_clean_keeps_review_switch_and_cancelled_state(self):
        self.v["quick_task"].update(status="cancelled", cancelledAt=1234.5)
        cleaned = recovery.clean(self.state)
        self.assertIs(cleaned.get("automaticReviewEnabled"), True)
        again = recovery.clean({"automaticReviewEnabled": False, "versions": []})
        self.assertIs(again.get("automaticReviewEnabled"), False)
        self.assertNotIn("automaticReviewEnabled", recovery.clean({"versions": []}))
        saved = cleaned["versions"][0]["quick_task"]
        self.assertEqual(saved["status"], "cancelled")
        self.assertEqual(saved["cancelledAt"], 1234.5)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "state.json"
            recovery.write(path, cleaned)
            loaded = recovery.read(path)
        self.assertIs(loaded["automaticReviewEnabled"], True)
        self.assertEqual(loaded["versions"][0]["quick_task"]["status"], "cancelled")
        self.assertEqual(loaded["versions"][0]["quick_task"]["cancelledAt"], 1234.5)

    def test_schedule_does_not_arm_non_queued(self):
        cancelled = version(2, status="cancelled")
        paused = version(3, status="paused")
        queued = version(4)
        for v, expected in ((cancelled, 0), (paused, 0), (queued, 1)):
            with tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / ("job-%d.json" % v["id"])
                with mock.patch.object(quick, "location", return_value=path), \
                        mock.patch.object(quick.threading, "Timer") as timer:
                    quick.schedule(None, None, self.state, v)
                self.assertEqual(timer.call_count, expected, v["quick_task"]["status"])


if __name__ == "__main__":
    unittest.main()
