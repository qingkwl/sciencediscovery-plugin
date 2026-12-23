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
from package.plugins.research import agent_tools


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
        self.turn = {"user_query": "run pwd", "request_id": uuid.uuid4().hex}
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

    # ---------- 提交 5：run_shell background/wait_ms（J1/J2） ----------
    async def test_run_shell_background_and_wait_ms(self):
        """J1/J2：绑定受理返回 executionId、wait_ms 预算/越界拒绝、未绑定报错不降级。"""
        # 绑定 + background：受理路径
        with patch.object(runner, "submit", return_value=dict(
                executionId="ex1", state="queued", phase="pending", commandPreview="pwd")) as sub:
            result = await agent_tools.run_shell(self.host, self.ops, self.turn, dict(
                command="pwd", background=True))
            self.assertIn("executionId", result)
            self.assertEqual(result["executionId"], "ex1")
            self.assertIn("state", result)
            sub.assert_called_once()
            self.assertEqual(sub.call_args.args[2], "pwd")  # submit(b, execution_id, command, ...)
        # 受理记录已可查询
        # background + wait_ms：前台等待预算
        views = iter([dict(executionId="ex2", state="running"),
                      dict(executionId="ex2", state="completed", outcome="success",
                           finishedAt="2026-12-23T02:00:00Z")])
        with patch.object(runner, "submit", return_value=dict(
                executionId="ex2", state="queued", phase="pending")) as sub, \
             patch.object(runner, "status", side_effect=lambda b, eid: next(views)):
            result = await agent_tools.run_shell(self.host, self.ops, self.turn, dict(
                command="pwd", background=True, wait_ms=1000))
            self.assertEqual(result["executionId"], "ex2")
            self.assertEqual(result["state"], "completed")
        # wait_ms 越界拒绝（>300000）
        result = await agent_tools.run_shell(self.host, self.ops, self.turn, dict(
            command="pwd", background=True, wait_ms=300001))
        self.assertIn("error", result)
        # wait_ms 非整数拒绝
        result = await agent_tools.run_shell(self.host, self.ops, self.turn, dict(
            command="pwd", background=True, wait_ms="fast"))
        self.assertIn("error", result)
        # 未绑定时 background 请求明确报错，不降级到前台 bash
        self.file.unlink()
        result = await agent_tools.run_shell(self.host, self.ops, self.turn, dict(
            command="pwd", background=True))
        self.assertIn("error", result)
        self.assertIn("未绑定", result["error"])
        self.ops.tool.call.assert_not_awaited()

    # ---------- 提交 6：execution_status/logs/cancel 三工具（J4/D1/D6） ----------
    async def test_execution_status_wait_budget_copy(self):
        """J4：无 id 列本会话受理记录、wait_ms 等待终态、wait 结束文案。"""
        # 无 id：列本地受理表
        with patch.object(runner, "load_records", return_value=[dict(
                executionId="e1", state="running", phase="pending", commandPreview="pwd")]):
            result = await agent_tools.invoke(self.host, self.ops, "execution_status", dict())
            self.assertIn("executions", result)
            self.assertEqual(result["executions"][0]["executionId"], "e1")
        # 带 id + wait_ms：等到终态
        views = iter([dict(executionId="e2", state="running"),
                      dict(executionId="e2", state="completed", outcome="success")])
        with patch.object(runner, "status", side_effect=lambda b, eid: next(views)):
            result = await agent_tools.invoke(self.host, self.ops, "execution_status", dict(
                executionId="e2", wait_ms=500))
            self.assertEqual(result["state"], "completed")
        # wait_ms 预算到期：waitExpired + 「wait 结束不等于命令结束」文案
        with patch.object(runner, "status", side_effect=lambda b, eid: dict(
                executionId="e2", state="running")):
            result = await agent_tools.invoke(self.host, self.ops, "execution_status", dict(
                executionId="e2", wait_ms=0))
            self.assertEqual(result["state"], "running")
            self.assertTrue(result.get("waitExpired"))
            self.assertIn("wait 结束", result.get("hint", ""))

    async def test_execution_logs_tool(self):
        """C4/C6：execution_logs 游标增量读、截断提示续读。"""
        with patch.object(runner, "logs", return_value=dict(
                chunks=["line1", "line2"], nextCursor=42, truncated=True)):
            result = await agent_tools.invoke(self.host, self.ops, "execution_logs", dict(
                executionId="e2", cursor=40))
            self.assertEqual(result["chunks"], ["line1", "line2"])
            self.assertEqual(result["nextCursor"], 42)
            self.assertTrue(result["truncated"])
            self.assertIn("cursor", json.dumps(result, ensure_ascii=False))
        # EXECUTION_NOT_FOUND 透传
        with patch.object(runner, "logs", side_effect=ValueError("EXECUTION_NOT_FOUND: e2")):
            result = await agent_tools.invoke(self.host, self.ops, "execution_logs", dict(
                executionId="e2"))
            self.assertIn("EXECUTION_NOT_FOUND", str(result))
        # 游标越界拒绝
        result = await agent_tools.invoke(self.host, self.ops, "execution_logs", dict(
            executionId="e2", cursor=-1))
        self.assertIn("error", result)

    async def test_execution_cancel_waits_terminal(self):
        """D1/D2：取消后等终态、审计提示。"""
        # cancel 端点函数：POST /shell-executions/:id/cancel
        with patch.object(runner.http.client, "HTTPConnection") as Conn:
            Conn.return_value.getresponse.return_value = NS(
                status=200, read=lambda n=65536: json.dumps(
                    dict(executionId="e2", state="cancelled", requestedAt="t")).encode())
            data = runner.cancel(self.b, "e2")
            self.assertEqual(data["state"], "cancelled")
            method, route = Conn.return_value.request.call_args.args[0], \
                Conn.return_value.request.call_args.args[1]
            self.assertEqual(method, "POST")
            self.assertIn("/shell-executions/e2/cancel", route)
            self.assertIn("sessionId=" + self.b.session, route)
        # 工具面：取消后轮询到终态返回 + 审计提示
        views = iter([dict(executionId="e2", state="cancelling"),
                      dict(executionId="e2", state="cancelled", finishedAt="t2")])
        with patch.object(runner, "cancel", return_value=dict(executionId="e2", state="cancelling")), \
             patch.object(runner, "status", side_effect=lambda b, eid: next(views)):
            result = await agent_tools.invoke(self.host, self.ops, "execution_cancel", dict(
                executionId="e2"))
            self.assertEqual(result["state"], "cancelled")
            self.assertIn("execution_status", json.dumps(result, ensure_ascii=False))

    # ---------- 提交 7：活动执行 UI（J8/J12） ----------
    def test_activity_card_renders_states(self):
        """J8/J12：各状态徽标、Cancel 按钮、unknown 标注。"""
        records = [
            dict(executionId="a1", commandPreview="python train.py", state="queued",
                 phase="pending", queuedAt="2026-12-23T03:00:00Z"),
            dict(executionId="a2", commandPreview="python eval.py", state="running",
                 phase="pending", queuedAt="2026-12-23T03:01:00Z"),
            dict(executionId="a3", commandPreview="sleep 100", state="completed",
                 phase="settled", finishedAt="2026-12-23T03:02:00Z"),
            dict(executionId="a4", commandPreview="false", state="failed",
                 phase="settled", finishedAt="2026-12-23T03:03:00Z"),
            dict(executionId="a5", commandPreview="cat x", state="cancelled",
                 phase="settled", finishedAt="2026-12-23T03:04:00Z"),
            dict(executionId="a6", commandPreview="bash job.sh", state="unknown",
                 phase="pending", note="状态未验证，不重放，等 Runner 恢复后用 execution_status 查询。"),
        ]
        node = extension.executions_card(records)
        # 真机实测：宿主 schema 只接受 Box.gap ∈ none/sm/md/lg，xs 会让整个 AFTER 报 invalid Box.gap
        from jiuwenswarm.extensions_v2.webui.schema import validate_root
        report = validate_root(node)
        self.assertTrue(report.ok, report.message)
        note = extension.executions_card(records, {"a2": {"chunks": [{"cursor": 1, "stream": "stdout", "text": "tick-1\n"}]}})
        report = validate_root(note)
        self.assertTrue(report.ok, report.message)
        dumped_note = json.dumps(_walk(note), ensure_ascii=False)
        self.assertIn("日志（最近）", dumped_note)
        self.assertIn("tick-1", dumped_note)
        self.assertNotIn("'cursor'", dumped_note)
        # 已点 View logs 但任务尚未输出时也有可见反馈，而不是看起来没反应
        empty = extension.executions_card(records, {"a1": {"chunks": []}})
        self.assertTrue(validate_root(empty).ok)
        self.assertIn("暂无输出", json.dumps(_walk(empty), ensure_ascii=False))
        dumped = json.dumps(_walk(node), ensure_ascii=False)
        for state in ("queued", "running", "completed", "failed", "cancelled", "unknown"):
            self.assertIn(state, dumped)
        # 每条 pending 有 Cancel 按钮、View logs 入口
        for eid in ("a1", "a2", "a6"):
            self.assertIn("exec_cancel_" + eid, dumped)
        # unknown 有显式标注
        self.assertIn("状态未验证", dumped)
        self.assertIn("请勿重新提交", dumped)
        # 空记录 → None（不渲染空卡）
        self.assertIsNone(extension.executions_card([]))

    # ---------- 提交 8：超时参数化（J10） ----------
    def test_submit_timeout_passthrough(self):
        """J10：execution_timeout_ms 透传到 payload、0=不限。"""
        with patch.object(runner.http.client, "HTTPConnection") as Conn:
            Conn.return_value.getresponse.return_value = NS(status=202, read=lambda n=65536: json.dumps(
                dict(executionId="t9", state="queued")).encode())
            runner.submit(self.b, "t9", "long-job", background=True, execution_timeout_ms=600000)
            payload = json.loads(Conn.return_value.request.call_args.args[2])
            self.assertEqual(payload["executionTimeoutMs"], 600000)
        # 0 = 不限（透传 0，Runner 端取部署与请求较严值）
        with patch.object(runner.http.client, "HTTPConnection") as Conn:
            Conn.return_value.getresponse.return_value = NS(status=202, read=lambda n=65536: json.dumps(
                dict(executionId="t10", state="queued")).encode())
            runner.submit(self.b, "t10", "unbounded", background=True, execution_timeout_ms=0)
            payload = json.loads(Conn.return_value.request.call_args.args[2])
            self.assertEqual(payload["executionTimeoutMs"], 0)
        # 不传 → payload 不带该字段（Runner 端用部署默认）
        with patch.object(runner.http.client, "HTTPConnection") as Conn:
            Conn.return_value.getresponse.return_value = NS(status=202, read=lambda n=65536: json.dumps(
                dict(executionId="t11", state="queued")).encode())
            runner.submit(self.b, "t11", "default", background=True)
            payload = json.loads(Conn.return_value.request.call_args.args[2])
            self.assertNotIn("executionTimeoutMs", payload)

    # ---------- 提交 9：真机协议对齐（Runner ManagedExecution 用 id） ----------
    def test_runner_managed_execution_id_field(self):
        """真机实测：Runner 返回 {id: ...}，status/cancel 读取 id 而不是 executionId。"""
        managed = dict(id="m1", state="completed", outcome="succeeded",
                       queuedAt="2026-12-23T07:36:33.958Z", finishedAt="2026-12-23T07:36:34.985Z")
        with patch.object(runner.http.client, "HTTPConnection") as Conn:
            Conn.return_value.getresponse.return_value = NS(status=200, read=lambda n=65536: json.dumps(managed).encode())
            data = runner.status(self.b, "m1")
            self.assertEqual(data["id"], "m1")
            self.assertEqual(data["state"], "completed")
            # 缺 id 或缺匹配仍判 404 语义
            Conn.return_value.getresponse.return_value = NS(status=200, read=lambda n=65536: json.dumps(
                dict(id="other", state="running")).encode())
            with self.assertRaises(ValueError) as ctx:
                runner.status(self.b, "m1")
            self.assertIn("EXECUTION_NOT_FOUND", str(ctx.exception))
            Conn.return_value.getresponse.return_value = NS(status=200, read=lambda n=65536: json.dumps(
                dict(state="running")).encode())
            with self.assertRaises(ValueError):
                runner.status(self.b, "m1")
        with patch.object(runner.http.client, "HTTPConnection") as Conn:
            Conn.return_value.getresponse.return_value = NS(status=202, read=lambda n=65536: json.dumps(
                dict(id="m1", state="cancelled")).encode())
            data = runner.cancel(self.b, "m1")
            self.assertEqual(data["state"], "cancelled")

    def test_submit_reads_receipt_request_digest(self):
        """真机实测：受理响应 requestDigest 在 receipt.requestDigest 里。"""
        with patch.object(runner.http.client, "HTTPConnection") as Conn:
            Conn.return_value.getresponse.return_value = NS(status=202, read=lambda n=65536: json.dumps(dict(
                id="m2", state="queued", queuedAt="2026-12-23T07:40:31.297Z",
                receipt=dict(revision=1, requestDigest="sha256:abc", acceptedAt="2026-12-23T07:40:31.297Z"))).encode())
            record = runner.submit(self.b, "m2", "echo hi", background=True)
            self.assertEqual(record["submissionDigest"], "sha256:abc")
            self.assertEqual(record["executionId"], "m2")

    # ---------- 提交 11：绑定会话提示词与受管执行能力一致 ----------
    async def test_bound_runner_prompt_teaches_background_execution(self):
        """真机链路：绑定 Runner 的会话是唯一支持 background 的地方，提示词必须教模型用受管后台工具。"""
        from dataclasses import dataclass

        @dataclass(frozen=True)
        class Result:
            sections: tuple

        self.host.inflight[self.sid] = dict(runner_target="r1", base_only=True, user_query="q",
                                            request_id="req", trace=[])
        event = NS(event_input=NS(tools=("run_shell", "execution_status", "execution_logs", "execution_cancel"),
                                  text="run train.py in background"))
        out = await self.host.prompt(event, self.ops, AsyncMock(return_value=Result(())))
        body = out.sections[0].text
        for keyword in ("background=true", "execution_status", "execution_logs", "execution_cancel"):
            self.assertIn(keyword, body)
        self.assertNotIn("仅允许用 run_shell(command) 向此目标提交前台命令", body)

    async def test_bound_turn_completion_renders_activity_card(self):
        """绑定会话完成回复后必须触发 AFTER 渲染，活动卡才会出现在页面上。"""
        req = "req_after"
        self.host.inflight[self.sid] = dict(runner_target="r1", base_only=True, passive=True, mode="off",
                                            user_query="q", request_id=req, turn="t1", trace=[])
        runner.save_record(self.b, dict(executionId="e1", commandPreview="sleep 1", phase="pending",
                                        state="queued", background=True, session=self.b.session))
        ops = NS(session_context=NS(session_id=self.sid[1], metadata={}), ui=NS(render=AsyncMock()))
        event = NS(event_input=NS(turn_id="t1", reason="completed", answer='{"executionId":"e1"}'))
        out = await self.host.complete(event, ops, AsyncMock(return_value="done"))
        self.assertEqual(out, "done")
        calls = self.host.render_targets.await_args_list
        self.assertTrue(calls, "bound turn completion must render the activity card")
        self.assertEqual(calls[0].args[1], [(extension.AFTER, req)])

    async def test_ready_after_rerenders_card_for_bound_session(self):
        """绑定会话回复落地/页面刷新时 ui.ready 必须触发 AFTER 重渲染，活动卡才会显示。"""
        runner.save_record(self.b, dict(executionId="e2", commandPreview="sleep 2", phase="pending",
                                        state="running", background=True, session=self.b.session))
        ops = NS(session_context=NS(session_id=self.b.session, metadata={}), ui=NS(render=AsyncMock()))
        target = NS(slot_id=extension.AFTER, instance_key="req_live", session_id=self.b.session, package_id="")
        event = NS(event_input=NS(target=target))
        with patch.object(extension.recovery, "get", AsyncMock(return_value=NS(exists=False, version=0))):
            out = await self.host.ready(event, ops, AsyncMock(return_value="ready"))
        self.assertEqual(out, "ready")
        ops.ui.render.assert_awaited()
        sent = ops.ui.render.await_args.args[0].target
        self.assertEqual((sent.slot_id, sent.instance_key), (extension.AFTER, "req_live"))

    async def test_activity_card_buttons_refresh_clicked_message(self):
        """点击活动卡按钮后的刷新必须投到点击所在的 AFTER 消息实例，而非固定 reply 键。"""
        eid = "e_click"
        runner.save_record(self.b, dict(executionId=eid, commandPreview="echo hi", phase="pending",
                                        state="running", background=True, session=self.b.session))
        target = NS(slot_id=extension.AFTER, instance_key="req_clicked",
                    session_id=self.b.session, package_id=extension.PKG)
        receipt = NS(accepted=True)

        def event(action_id):
            return NS(event_input=NS(
                payload={"action_id": action_id, "args": {}, "data": {}, "node_key": "n1", "revision": 1},
                target=target,
            ))

        view = {"chunks": [{"cursor": 1, "stream": "stdout", "text": "hi\n"}], "nextCursor": 1}
        with patch.object(runner, "logs", return_value=view) as logs:
            out = await self.host.handle(event("exec_logs_" + eid), self.ops,
                                         AsyncMock(return_value=receipt))
        self.assertEqual(out, receipt)
        logs.assert_called_once()
        self.host.render_targets.assert_awaited_with(self.ops, [(extension.AFTER, "req_clicked")])
        self.assertEqual(self.host.exec_log_notes[self.sid][eid]["chunks"][0]["text"], "hi\n")
        # 取消按钮同样投回被点击的消息实例，并在 Runner 报终态后结算本地回执
        self.host.render_targets.reset_mock()
        with patch.object(runner, "cancel", return_value={"id": eid, "state": "running"}) as cancel, \
             patch.object(runner, "status", return_value={
                 "id": eid, "state": "cancelled", "finishedAt": "2026-12-23T12:00:00Z"}) as status:
            out = await self.host.handle(event("exec_cancel_" + eid), self.ops,
                                         AsyncMock(return_value=receipt))
        self.assertEqual(out, receipt)
        cancel.assert_called_once()
        status.assert_called()
        self.host.render_targets.assert_awaited_with(self.ops, [(extension.AFTER, "req_clicked")])
        settled = runner.load_records(self.b.session)[0]
        self.assertEqual((settled["state"], settled["phase"]), ("cancelled", "settled"))
        # 目标不是 AFTER 消息实例时退回本轮 turn 的 request_id，不投到摆件键 reply
        self.host.render_targets.reset_mock()
        other = NS(slot_id=extension.BAR, instance_key="mode", session_id=self.b.session, package_id=extension.PKG)
        with patch.object(runner, "logs", return_value=view):
            await self.host.handle(NS(event_input=NS(
                payload={"action_id": "exec_logs_" + eid, "args": {}, "data": {}, "node_key": "n1", "revision": 1},
                target=other,
            )), self.ops, AsyncMock(return_value=receipt))
        self.host.render_targets.assert_awaited_with(
            self.ops, [(extension.AFTER, self.turn["request_id"])])

    # ---------- 提交 10：绑定会话的受管执行工具注册与门控 ----------
    async def test_bound_session_registers_and_allows_execution_tools(self):
        """绑定 Runner 的会话仍须注册/放行 execution_status、execution_logs、execution_cancel。"""
        import uuid as _uuid
        from types import SimpleNamespace as NS2
        ns = NS2(tool=NS2(register=AsyncMock()), session_context=NS2(session_id=self.b.session, metadata={}))
        with patch.object(agent_tools, "SPECS", agent_tools.SPECS):
            await agent_tools.register(ns, runner_only=True)
        spec = ns.tool.register.await_args_list[0].args[0]
        registered = {c.args[0].card.name for c in ns.tool.register.await_args_list}
        self.assertIn("run_shell", registered)
        self.assertIn("execution_status", registered)
        self.assertIn("execution_logs", registered)
        self.assertIn("execution_cancel", registered)
        self.assertNotIn("search_literature", registered)
        # 门控：绑定会话中 execution_status 单条调用必须放行、两个执行工具同批也放行
        self.host.ops_ctx = None
        self.host.inflight[self.sid] = dict(runner_target="r1", base_only=True, user_query="q",
                                            request_id="req", trace=[])

        async def _state_get(_ref):
            return NS(exists=False, version=0)

        from types import SimpleNamespace as NS3
        gate_ops = NS3(session_context=self.ops.session_context,
                       state=NS3(get=_state_get),
                       tool=self.ops.tool)
        downstream = AsyncMock(return_value=(extension.ToolCallEventOutput("s1", text="ok"),))
        call = NS(tool_call_id="s1", tool_name="execution_status", arguments="{}")
        out = await self.host.call(NS(event_input=[call]), gate_ops, downstream)
        downstream.assert_awaited()
        self.assertEqual(out[0].text, "ok")
        # 绑定会话仍禁止本地回退：单条 bash 被拒
        blocked = AsyncMock()
        bash_call = NS(tool_call_id="b1", tool_name="bash", arguments="{}")
        out = await self.host.call(NS(event_input=[bash_call]), gate_ops, blocked)
        blocked.assert_not_awaited()
        self.assertIn("已绑定独立 Runner", out[0].text)


def _walk(node):
    """Flatten an extension UI node tree for structural assertions."""
    out = []
    def rec(n):
        if isinstance(n, (list, tuple)):
            for i in n:
                rec(i)
            return
        if hasattr(n, "children"):
            out.append(n.props or {})
            if getattr(n, "events", None):
                out.append(n.events)
            rec(n.children)
        elif isinstance(n, str):
            out.append(n)
    rec(node)
    return out


if __name__ == "__main__":
    unittest.main()