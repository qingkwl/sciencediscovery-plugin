"""常驻后台任务客户端面测试（J 路 0.9.261）。

对应 D1 方案提交序 1–8；用例名 ↔ D3 编号映射见类 docstring。
"""
import asyncio
import json
from pathlib import Path
import sys
import tempfile
import time
from types import SimpleNamespace as NS
import unittest
from unittest.mock import AsyncMock, patch
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from package.plugins.research import sd_runner as runner, extension, recovery, setup_sd


def _record(**over):
    base = dict(id=uuid.uuid4().hex, state="queued", queuedAt="2026-12-23T00:00:00Z",
                workspaceKey="ws", sessionId="s", agentId="desktop", receipt={})
    base.update(over)
    return base


class ExecutionsTests(unittest.IsolatedAsyncioTestCase):
    """D3 映射：test_request_accepts_202_and_200→A10；
    test_submit_persists_intent_and_projects_fields→B7/G8/G7；
    test_status_and_logs_owner_params_and_cursor→C4/C6/D6；
    test_reconcile_settles_terminal_keeps_unknown_never_resubmits→G9/J5/J6/J7；
    test_reconcile_does_not_revive_cancelled→J7；
    test_run_shell_background_and_wait_ms→J1/J2；
    test_execution_status_wait_budget_copy→J4；
    test_execution_cancel_waits_terminal→D1/D2；
    test_submit_timeout_passthrough→J10；
    test_activity_card_renders_states→J8/J12（extension 侧，另行覆盖）。
    """

    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        patcher = patch.object(runner, "ROOT", Path(root.name))
        patcher.start()
        self.addCleanup(patcher.stop)
        state_root = tempfile.TemporaryDirectory()
        self.addCleanup(state_root.cleanup)
        state_patcher = patch.object(setup_sd, "STATE_DIR", Path(state_root.name))
        state_patcher.start()
        self.addCleanup(state_patcher.stop)
        self.exec_root = Path(tempfile.TemporaryDirectory().name)
        self.host = extension.Research()
        self.host.render_targets = AsyncMock()
        self.sid = ("", "web_" + uuid.uuid4().hex)
        self.turn = {"user_query": "run pwd"}
        self.host.inflight[self.sid] = self.turn
        self.ops = NS(session_context=NS(session_id=self.sid[1], metadata={}),
                      tool=NS(check=AsyncMock(return_value=NS(decision="allow")), call=AsyncMock()))
        self.file = runner.path(self.sid[1])
        self.b = runner.Binding(self.sid[1], 30001, uuid.uuid4().hex, "fail", uuid.uuid4().hex)
        self.file.write_text(json.dumps(vars(self.b)))
        self.file.chmod(0o600)

    # ---------- 提交 1：request 放行 202/200（A10） ----------
    def test_request_accepts_202_and_200(self):
        """A10：受理（202）与重复提交（200）两种状态码都解析并透传 accepted。"""
        with patch.object(runner.http.client, "HTTPConnection") as Conn:
            Conn.return_value.getresponse.return_value = NS(status=202, read=lambda n=65536: json.dumps(
                dict(executionId="e1", state="queued", accepted=True)).encode())
            data, code = runner.request(self.b, "/shell-executions", dict(a=1))
            self.assertEqual(code, 202)
            self.assertTrue(data["accepted"])
            Conn.return_value.getresponse.return_value = NS(status=200, read=lambda n=65536: json.dumps(
                dict(executionId="e1", state="running")).encode())
            data, code = runner.request(self.b, "/shell-executions", dict(a=1))
            self.assertEqual(code, 200)
            self.assertNotIn("accepted", data)
        # 4xx/5xx 仍拒绝
        with patch.object(runner.http.client, "HTTPConnection") as Conn:
            Conn.return_value.getresponse.return_value = NS(status=409, read=lambda n=65536: b"{}")
            with self.assertRaises(ValueError):
                runner.request(self.b, "/shell-executions", dict(a=1))

    # ---------- 提交 2：submit 受理 + 意图落盘 + project 投影（B7/G8/G7） ----------
    def test_submit_persists_intent_and_projects_fields(self):
        """B7/G8/G7：submit 受理落盘、投影剥离内部字段、旧格式消毒重写。"""
        with patch.object(runner.http.client, "HTTPConnection") as Conn:
            Conn.return_value.getresponse.return_value = NS(status=202, read=lambda n=65536: json.dumps(
                dict(executionId="e2", state="queued", queuedAt="2026-12-23T01:00:00Z",
                     receipt=dict(submittedAt="x"))).encode())
            record = runner.submit(self.b, "e2", "ls -la", background=True)
            self.assertEqual(record["executionId"], "e2")
            self.assertEqual(record["state"], "queued")
            self.assertEqual(record["phase"], "pending")
        saved = runner.load_records(self.b.session)
        rec = next(r for r in saved if r["executionId"] == "e2")
        # 投影：落盘记录不含 receipt 等内部字段
        self.assertNotIn("receipt", rec)
        self.assertEqual(rec["commandDigest"], runner.command_digest("ls -la"))
        self.assertEqual(rec["commandPreview"], "ls -la")
        self.assertEqual(rec["session"], self.b.session)
        self.assertEqual(rec["agentId"], "desktop")
        # 旧格式消毒：带内部字段的记录，读取后消毒一次并重写
        stale = runner.records_path(self.b.session)
        recovery.write(stale, [dict(rec, internalToken="secret")])
        records = runner.load_records(self.b.session)
        self.assertEqual(len(records), 1)
        self.assertNotIn("internalToken", records[0])
        again = recovery.read(stale)
        self.assertNotIn("internalToken", again[0])

    # ---------- 提交 3：status/logs 端点函数（C4/C6/D6） ----------
    def test_status_and_logs_owner_params_and_cursor(self):
        """C4/C6/D6：owner 查询参数来自 Binding、游标透传 nextCursor/truncated、404 错误码。"""
        with patch.object(runner.http.client, "HTTPConnection") as Conn:
            Conn.return_value.getresponse.return_value = NS(status=200, read=lambda n=65536: json.dumps(
                dict(executionId="e9", state="running", exitCode=None)).encode())
            data = runner.status(self.b, "e9")
            self.assertEqual(data["executionId"], "e9")
            self.assertEqual(data["state"], "running")
            method, route = Conn.return_value.request.call_args.args[0], \
                Conn.return_value.request.call_args.args[1]
            self.assertEqual(method, "GET")
            self.assertIn("/shell-executions/e9", route)
            self.assertIn("sessionId=" + self.b.session, route)
            self.assertIn("agentId=desktop", route)
        # logs 游标透传
        with patch.object(runner.http.client, "HTTPConnection") as Conn:
            Conn.return_value.getresponse.return_value = NS(status=200, read=lambda n=65536: json.dumps(
                dict(chunks=["line1", "line2"], nextCursor=42, truncated=False,
                     retentionTruncated=False)).encode())
            data = runner.logs(self.b, "e9", 40)
            self.assertEqual(data["chunks"], ["line1", "line2"])
            self.assertEqual(data["nextCursor"], 42)
            self.assertFalse(data["truncated"])
            method, route = Conn.return_value.request.call_args.args[0], \
                Conn.return_value.request.call_args.args[1]
            self.assertEqual(method, "GET")
            self.assertIn("cursor=40", route)
            self.assertIn("agentId=desktop", route)
        # 404 → EXECUTION_NOT_FOUND
        with patch.object(runner.http.client, "HTTPConnection") as Conn:
            Conn.return_value.getresponse.return_value = NS(status=404, read=lambda n=65536: b"{}")
            with self.assertRaises(ValueError) as ctx:
                runner.status(self.b, "e9")
            self.assertIn("EXECUTION_NOT_FOUND", str(ctx.exception))
            with self.assertRaises(ValueError) as ctx:
                runner.logs(self.b, "e9", 0)
            self.assertIn("EXECUTION_NOT_FOUND", str(ctx.exception))

    # ---------- 提交 4：reconcile 对账（G9/J5/J6/J7） ----------
    def test_reconcile_settles_terminal_keeps_unknown_never_resubmits(self):
        """G9/J5/J6/J7：终态结算、unknown 保持、Runner 不可达保持 pending、绝不重发 POST。"""
        # 造三条受理记录：terminal(pending→completed)、unknown、running
        base = dict(workspaceKey=self.b.session, session=self.b.session, agentId="desktop",
                    background=True, commandPreview="c", commandDigest=runner.command_digest("c"),
                    queuedAt="2026-12-23T00:00:00Z", acceptedAt="2026-12-23T00:00:01Z",
                    submissionDigest=None, phase="pending")
        records = [dict(base, executionId="t1", state="queued"),
                   dict(base, executionId="u1", state="queued"),
                   dict(base, executionId="r1", state="queued")]
        recovery.write(runner.records_path(self.b.session), records)

        def reply(route):
            eid = route.split("/shell-executions/")[1].split("?")[0]
            if eid == "t1":
                return dict(executionId="t1", state="completed", outcome="success", finishedAt="2026-12-23T00:10:00Z")
            if eid == "u1":
                return dict(executionId="u1", state="unknown")
            return dict(executionId="r1", state="running")

        posts = []
        with patch.object(runner.http.client, "HTTPConnection") as Conn:
            def fake_request(method, route, content=None, headers=None):
                posts.append((method, route))
                return None
            Conn.return_value.request.side_effect = fake_request
            Conn.return_value.getresponse.return_value.read = lambda n=65536: b"{}"
            # 用 status 层面 mock：每条 GET 的响应按 eid 返回
            responses = {}
            orig_request = runner.request

            def status_mock(b, route, payload=None):
                if payload is None:
                    data = reply(route)
                    return data, 200
                return orig_request(b, route, payload)

            with patch.object(runner, "request", side_effect=status_mock):
                summary = runner.reconcile(self.b)
            # 对账只发 GET，绝无 POST
            self.assertTrue(all(m == "GET" for m, _ in posts))
        saved = runner.load_records(self.b.session)
        by_id = {r["executionId"]: r for r in saved}
        # 终态结算：pending→settled，带 outcome/finishedAt
        self.assertEqual(by_id["t1"]["phase"], "settled")
        self.assertEqual(by_id["t1"]["state"], "completed")
        self.assertEqual(by_id["t1"]["outcome"], "success")
        self.assertEqual(by_id["t1"]["finishedAt"], "2026-12-23T00:10:00Z")
        # unknown 保持：pending + state=unknown + 不重放标注
        self.assertEqual(by_id["u1"]["phase"], "pending")
        self.assertEqual(by_id["u1"]["state"], "unknown")
        self.assertIn("不重放", by_id["u1"].get("note", ""))
        # running：保持 pending，更新观察时间
        self.assertEqual(by_id["r1"]["phase"], "pending")
        self.assertEqual(by_id["r1"]["state"], "running")
        self.assertTrue(by_id["r1"].get("observedAt"))
        # 幂等：再对账一次，settled 条目（t1）不再查询，pending 条目照常刷新
        queried = []
        def status_probe(b, execution_id):
            queried.append(execution_id)
            return dict(executionId=execution_id, state="running")
        with patch.object(runner, "status", side_effect=status_probe):
            runner.reconcile(self.b)
        self.assertNotIn("t1", queried)
        self.assertIn("u1", queried)
        self.assertIn("r1", queried)

    def test_reconcile_does_not_revive_cancelled(self):
        """J7：取消后读到 cancelled 即结算，不复活。"""
        records = [dict(executionId="c1", state="queued", phase="pending",
                        workspaceKey=self.b.session, session=self.b.session, agentId="desktop",
                        background=True, commandPreview="c", commandDigest="d",
                        queuedAt=None, acceptedAt=None, submissionDigest=None)]
        recovery.write(runner.records_path(self.b.session), records)

        def status_mock(b, route, payload=None):
            if payload is None:
                return dict(executionId="c1", state="cancelled", finishedAt="2026-12-23T00:05:00Z"), 200
            return dict(), 200

        with patch.object(runner, "request", side_effect=status_mock):
            runner.reconcile(self.b)
        saved = runner.load_records(self.b.session)
        self.assertEqual(saved[0]["phase"], "settled")
        self.assertEqual(saved[0]["state"], "cancelled")
        # Runner 不可达：保持 pending，不抛异常
        with patch.object(runner, "request", side_effect=OSError("connection refused")):
            summary = runner.reconcile(self.b)
        saved = runner.load_records(self.b.session)
        self.assertEqual(saved[0]["phase"], "settled")  # settled 条目不再动
        # 造一条 pending 再验不可达
        recovery.write(runner.records_path(self.b.session), [
            dict(saved[0], phase="pending", state="running")])
        with patch.object(runner, "request", side_effect=OSError("connection refused")):
            summary = runner.reconcile(self.b)
        saved = runner.load_records(self.b.session)
        self.assertEqual(saved[0]["phase"], "pending")


if __name__ == "__main__":
    unittest.main()
