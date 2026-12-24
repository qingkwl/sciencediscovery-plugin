import asyncio
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace as NS
import unittest
from unittest.mock import AsyncMock, patch
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from package.plugins.research import sd_runner as runner, extension


class RunnerTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        patcher = patch.object(runner, "ROOT", Path(root.name))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.host = extension.Research()
        self.host.render_targets = AsyncMock()
        self.sid = ("", "web_" + uuid.uuid4().hex)
        self.turn = {"user_query": "run pwd"}
        self.host.inflight[self.sid] = self.turn
        self.ops = NS(session_context=NS(session_id=self.sid[1], metadata={}),
                      tool=NS(check=AsyncMock(return_value=NS(decision="allow")), call=AsyncMock()))
        self.file = runner.path(self.sid[1])
        self.bind("fail")

    def bind(self, policy):
        self.b = runner.Binding(self.sid[1], 30001, uuid.uuid4().hex, policy, uuid.uuid4().hex)
        self.file.write_text(json.dumps(vars(self.b)))
        self.file.chmod(0o600)

    async def issue(self):
        return await runner.run(self.host, self.ops, self.turn, "pwd", self.b)

    def test_local_scope(self):
        self.assertIsNone(runner.binding(("other", self.sid[1])))
        self.assertIsNone(runner.path("web_../escape"))
        self.assertIsNone(runner.binding(("", "web_else")))
        self.assertEqual(runner.binding(self.sid), self.b)
        self.assertNotIn(self.b.token, repr(self.b))
        self.file.chmod(0o644)
        self.assertIs(runner.binding(self.sid), False)
        self.file.chmod(0o600)
        self.file.write_text("{}")
        self.assertIs(runner.binding(self.sid), False)

    async def test_unavailable_does_not_dispatch(self):
        with patch.object(runner, "capability", return_value=dict(ready=False, reason="dependency-unavailable")) as probe, \
             patch.object(runner, "dispatch") as send:
            result = await self.issue()
            self.assertNotIn("recovery", result)
            self.assertFalse(result["executed"])
            self.assertFalse(self.host.runner_blocks)
            self.assertEqual((await self.issue())["error"], "RUNNER_STOPPED")
            probe.assert_called_once()
            send.assert_not_called()
        self.ops.tool.call.assert_not_awaited()

    async def test_pending_cancel_is_scoped_to_operation(self):
        self.bind("ask")
        with patch.object(runner, "capability", return_value=dict(ready=False)), \
             patch.object(runner, "dispatch") as send:
            task = asyncio.create_task(self.issue())
            for _ in range(100):
                if self.host.runner_blocks:
                    break
                await asyncio.sleep(.01)
            block = self.host.runner_blocks[self.sid]
            self.assertFalse(task.done())
            target = NS(session_id=self.sid[1], slot_id=extension.BAR, instance_key="mode")
            event = NS(event_input=NS(target=target, payload=dict(action_id=block.action_id+"x")))
            passed = AsyncMock(return_value=NS(accepted=True))
            await self.host.handle(event, self.ops, passed)
            self.assertFalse(block.cancel.is_set())
            event.event_input.payload["action_id"] = block.action_id
            await self.host.handle(event, self.ops, passed)
            value = await asyncio.wait_for(task, 2)
            self.assertEqual(value["recovery"], dict(action="cancel", decisionId=block.id, operationId=block.operation))
            self.assertFalse(self.host.runner_blocks)
            send.assert_not_called()

    async def test_changed_target_and_permission(self):
        with patch.object(runner, "capability", return_value=dict(ready=True)), \
             patch.object(runner, "dispatch") as send:
            self.turn["user_query"] = "Use Runner " + uuid.uuid4().hex
            self.assertEqual((await self.issue())["error"], "RUNNER_NOT_BOUND")
            self.turn["user_query"] = "Use Runner " + self.b.runner
            for decision in ("deny", "ask"):
                self.ops.tool.check.return_value = NS(decision=decision)
                self.assertFalse((await self.issue())["executed"])
            self.file.unlink()
            self.assertFalse((await self.issue())["executed"])
            send.assert_not_called()
        self.ops.tool.call.assert_not_awaited()

    def test_execution_scoped_and_receipt_bound(self):
        with patch.object(runner, "request", return_value=(dict(executionId="other", exitCode=0), 200)) as post:
            result = runner.dispatch(self.b, "pwd", "operation")
            self.assertEqual(result["error"], "RUNNER_RESULT_UNKNOWN")
            self.assertFalse(result["retry"])
            payload = post.call_args.args[2]
            self.assertEqual(payload["runnerWorkspaceKey"], self.sid[1])
            self.assertEqual(payload["permissionEpoch"]["mounts"], [dict(source="workspace", mode="read-write")])
            self.assertEqual(payload["permissionEpoch"]["networkPolicy"], "none")
            self.assertNotIn("workspaceExternalRoot", payload)

    def test_dispatch_keeps_files_the_runner_says_it_wrote(self):
        """The runner snapshots the workspace before and after the shell and names
        the files it created or modified (upstream shell-session-manager.ts:504-509).
        The plugin used to drop those two fields; they are what the turn-files
        list under the reply is built from."""
        ok = dict(executionId="operation", exitCode=0, stdout="", stderr="", sandbox="bubblewrap",
                  networkPolicy="none", kernelMode="ephemeral")
        written = dict(ok, createdFiles=["report.md", "src/plot.py"],
                       modifiedFiles=["data.csv"])
        with patch.object(runner, "request", return_value=(written, 200)):
            result = runner.dispatch(self.b, "python plot.py", "operation")
        self.assertEqual(result["createdFiles"], ["report.md", "src/plot.py"])
        self.assertEqual(result["modifiedFiles"], ["data.csv"])
        # A runner that does not report them (older runner) still yields the two keys.
        with patch.object(runner, "request", return_value=(ok, 200)):
            result = runner.dispatch(self.b, "pwd", "operation")
        self.assertEqual(result["createdFiles"], [])
        self.assertEqual(result["modifiedFiles"], [])
        # Only lists of strings are kept; anything else is read as "nothing reported".
        with patch.object(runner, "request", return_value=(dict(ok, createdFiles="report.md"), 200)):
            result = runner.dispatch(self.b, "pwd", "operation")
        self.assertEqual(result["createdFiles"], [])

    async def test_another_session_s_run_is_not_recorded_on_this_turn(self):
        """Upstream turn-files.ts:206-210 leaves a remote host's and a subagent's
        executions out of the turn's file list: their paths are relative to
        another workspace, so the row would fail to open or open a same-named
        file of the session's own. The plugin has no remote runs; a subagent is
        another session, and run() only records onto the turn in flight for the
        calling session, so its files never reach the main turn's executions."""
        self.turn["executions"] = [dict(createdFiles=["main.md"], modifiedFiles=[], success=True)]
        other = NS(session_context=NS(session_id="web_" + uuid.uuid4().hex, metadata={}),
                   tool=NS(check=AsyncMock(return_value=NS(decision="allow"))))
        with patch.object(runner, "capability", return_value=dict(ready=True)), \
                patch.object(runner, "dispatch") as send:
            result = await runner.run(self.host, other, self.turn, "pwd", self.b)
        self.assertEqual(result["error"], "RUNNER_BINDING_INVALID")
        self.assertFalse(result["executed"])
        send.assert_not_called()
        self.assertEqual([f["createdFiles"] for f in self.turn["executions"]], [["main.md"]])
