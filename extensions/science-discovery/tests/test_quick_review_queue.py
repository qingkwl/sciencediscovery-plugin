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

    # --- A9/A16: 取消只动 queued/paused，幂等，兄弟隔离 ---

    def test_cancel_only_moves_queued_or_paused(self):
        for status in ("queued", "paused"):
            v = version(5, status=status)
            task = quick.cancel(v)
            self.assertIs(task, v["quick_task"])
            self.assertEqual(task["status"], "cancelled")
            self.assertIn("cancelledAt", task)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "done.json"
            done = version(6)
            recovery.write(path, quick.check(done["quick_task"], "reports/test.md", done["text"], set()))
            quick.cancel(done, path)
            self.assertEqual(done["quick_task"]["status"], "queued")
            self.assertNotIn("cancelledAt", done["quick_task"])
        failed = version(7, status="failed")
        quick.cancel(failed)
        self.assertEqual(failed["quick_task"]["status"], "failed")
        self.assertNotIn("cancelledAt", failed["quick_task"])
        plain = dict(id=8, file="x.md")
        self.assertIsNone(quick.cancel(plain))
        self.assertIsNone(quick.cancel(None))

    def test_cancel_is_idempotent_and_isolated(self):
        one = version(1)
        two = version(2)
        state = {"versions": [one, two]}
        quick.cancel(one)
        first = one["quick_task"]["cancelledAt"]
        quick.cancel(one)
        self.assertEqual(one["quick_task"]["cancelledAt"], first)
        self.assertEqual(two["quick_task"]["status"], "queued")
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(quick, "location", return_value=Path(tmp) / "two.json"), \
                mock.patch.object(quick.threading, "Timer") as timer:
            self.v = two
            quick.schedule(None, None, state, two)
        self.assertEqual(timer.call_count, 1)

    def test_cancel_unknown_version_is_ignored(self):
        state = {"versions": [version(1)]}

        def handler(vid):
            return next((v for v in state["versions"]
                         if str(v["id"]) == vid and v.get("quick_task")), None)

        self.assertIsNone(handler("999"))
        self.assertEqual(state["versions"][0]["quick_task"]["status"], "queued")
        self.assertNotIn("cancelledAt", state["versions"][0]["quick_task"])
        self.assertIsNone(quick.cancel({"id": 999}))
        self.assertIsNone(quick.cancel(None))

    # --- A8: 队列列表与 versions 页「检查队列」卡 ---

    def test_list_jobs_sorted_and_all_states(self):
        queued = version(1, name="reports/a.md")
        paused = version(2, name="reports/b.md", status="paused")
        cancelled = version(3, name="reports/c.md", status="cancelled")
        done = version(4, name="reports/d.md")
        failed = version(5, name="reports/e.md")
        state = {"versions": [done, cancelled, failed, paused, queued]}
        results = {
            done["id"]: quick.check(done["quick_task"], "reports/d.md", done["text"], set()),
            failed["id"]: dict(task=dict(failed["quick_task"], status="failed", finishedAt=2000.5)),
        }
        jobs = quick.list_jobs(state, results)
        self.assertEqual([j["versionId"] for j in jobs], [1, 2, 3, 4, 5])
        self.assertEqual([j["status"] for j in jobs],
                         ["queued", "paused", "cancelled", "completed", "failed"])
        self.assertEqual([j["label"] for j in jobs],
                         ["等待审查", "已暂停", "已取消", "已完成", "未得出结论"])
        for job in jobs:
            self.assertEqual(job["reviewLevel"], "quick")
            self.assertEqual(job["id"], ("%032x" % job["versionId"]))
            self.assertEqual(job["dueAt"], 1060.0 + job["versionId"])
        self.assertEqual(jobs[0]["finishedAt"], None)
        self.assertEqual(jobs[0]["decision"], None)
        self.assertEqual(jobs[3]["decision"], results[4]["review"]["decision"])
        self.assertEqual(jobs[3]["finishedAt"], results[4]["task"]["finishedAt"])
        self.assertEqual(jobs[4]["finishedAt"], 2000.5)
        self.assertEqual(jobs[4]["decision"], None)
        self.assertEqual(jobs[1]["file"], "reports/b.md")
        # 结果文件说了算：state 还是 queued、但结果已 completed 的按 completed 显示
        stale = {"versions": [version(6)]}
        self.assertEqual(quick.list_jobs(stale, {6: results[4]})[0]["status"], "completed")
        # 取消优先于结果文件
        both = {"versions": [dict(version(7, status="cancelled"))]}
        self.assertEqual(quick.list_jobs(both, {7: results[4]})[0]["status"], "cancelled")
        # 没有 quick_task 的版本不进队列
        self.assertEqual(quick.list_jobs({"versions": [dict(id=9, file="x.md")]}, None), [])

    def test_list_jobs_tie_breaks_by_id(self):
        first = version(1, name="reports/a.md")
        second = version(2, name="reports/b.md")
        first["quick_task"].update(id="b" * 32, dueAt=1000.0)
        second["quick_task"].update(id="a" * 32, dueAt=1000.0)
        jobs = quick.list_jobs({"versions": [first, second]})
        self.assertEqual([j["versionId"] for j in jobs], [2, 1])

    def versions_state(self):
        state = {"mode": "literature", "page": "versions", "active": 0,
                 "branches": [{"name": "来源", "notes": []}], "automaticReviewEnabled": True}
        lab.save(state, "t1", "body one", collect=False)
        v = state["versions"][-1]
        v.update(file="reports/r.md", origin="llm_declared", reply_request="r1")
        v["quick_task"] = dict(
            id="a" * 32, toolCallId="abc", artifactVersionId="version-%d" % v["id"],
            artifactContentHash=v["sha"], sourceRunId="r1", reviewLevel="quick",
            origin="artifact_registered", status="queued", createdAt=1.0, dueAt=1061.0, reviewIds=[])
        return state, v

    def test_versions_page_shows_queue_card(self):
        from package.plugins.research import extension
        state, waiting = self.versions_state()
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(quick, "location", return_value=Path(tmp) / "none.json"):
            board = str(extension.view(extension.PANEL, state))
        self.assertIn("检查队列", board)
        self.assertIn("r.md · 等待审查", board)
        self.assertIn("audit_cancel_%d" % waiting["id"], board)
        # 队列卡排在版本卡之前（control 之后马上是队列）
        self.assertLess(board.find("检查队列"), board.find("选择版本"))
        # 已取消的记录留在队列里作为历史，只显示状态，不给取消按钮
        waiting["quick_task"].update(status="cancelled", cancelledAt=2.0)
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(quick, "location", return_value=Path(tmp) / "none.json"):
            board = str(extension.view(extension.PANEL, state))
        self.assertIn("检查队列", board)
        self.assertIn("r.md · 已取消", board)
        self.assertNotIn("audit_cancel_%d" % waiting["id"], board)
        # 会话里没有任何 quick_task 时不画「检查队列」卡（页面与现在一致）
        empty = {"mode": "literature", "page": "versions", "active": 0,
                 "branches": [{"name": "来源", "notes": []}], "automaticReviewEnabled": True}
        lab.save(empty, "t1", "body one", collect=False)
        self.assertNotIn("检查队列", str(extension.view(extension.PANEL, empty)))

    def test_versions_page_card_shows_settled_result(self):
        from package.plugins.research import extension
        state, done = self.versions_state()
        data = quick.check(done["quick_task"], "reports/r.md", "body one", set())
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "done.json"
            recovery.write(path, data)
            with mock.patch.object(quick, "location", return_value=path):
                results = quick.stored(None, None, state)
            board = str(extension.view(extension.PANEL, state, results=results))
        self.assertEqual(results[done["id"]]["task"]["status"], "completed")
        self.assertIn("检查队列", board)
        self.assertIn("r.md · 已完成", board)
        self.assertNotIn("audit_cancel_%d" % done["id"], board)


if __name__ == "__main__":
    unittest.main()
