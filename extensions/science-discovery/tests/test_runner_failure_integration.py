import asyncio
import json
import sys
import tempfile
import unittest
import uuid
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from package.plugins.research import extension, sd_runner


def walk(node):
    if isinstance(node, extension.Node):
        yield node
        for child in node.children or ():
            yield from walk(child)


class RecordFailureTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        patcher = patch.object(sd_runner, "ROOT", Path(root.name))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.host = extension.Research()
        self.host.render_targets = AsyncMock()
        self.sid = ("", "web_" + uuid.uuid4().hex)
        self.turn = {"user_query": "run pwd", "request_id": "req-1"}
        self.host.inflight[self.sid] = self.turn
        self.ops = NS(session_context=NS(session_id=self.sid[1], metadata={}),
                      tool=NS(check=AsyncMock(return_value=NS(decision="allow")),
                               call=AsyncMock()))
        self.b = sd_runner.Binding(self.sid[1], 30001, uuid.uuid4().hex, "fail", uuid.uuid4().hex)
        f = sd_runner.path(self.sid[1])
        f.write_text(json.dumps(vars(self.b)))
        f.chmod(0o600)

    async def test_run_failure_records_to_turn(self):
        # A binding-level failure (stopped) leaves a structured record on the
        # turn so the reply view can draw a failure card after completion.
        self.turn["runner_stop"] = True
        result = await sd_runner.run(self.host, self.ops, self.turn, "pwd", self.b)
        self.assertEqual(result["error"], "RUNNER_STOPPED")
        recorded = self.turn.get("runner_failures")
        self.assertTrue(recorded)
        self.assertEqual(recorded[0]["code"], "RUNNER_STOPPED")
        self.assertIn("time", recorded[0])

    async def test_success_does_not_record(self):
        def fake_dispatch(b, command, operation):
            # Mirror the real dispatch answer's keys (sd_runner.dispatch):
            # createdFiles/modifiedFiles are always present, cleaned lists.
            return dict(runnerId=b.runner, operationId=operation, success=True,
                        exitCode=0, stdout="", stderr="", sandbox="bubblewrap",
                        networkPolicy="none", createdFiles=[], modifiedFiles=[])
        with patch.object(sd_runner, "capability", return_value=dict(ready=True)), \
             patch.object(sd_runner, "dispatch", fake_dispatch):
            result = await sd_runner.run(self.host, self.ops, self.turn, "pwd", self.b)
        self.assertNotIn("error", result)
        self.assertNotIn("runner_failures", self.turn)
        # The merged turn-files record (from the item-25 line) is kept too.
        self.assertEqual(self.turn["executions"], [dict(createdFiles=[], modifiedFiles=[], success=True)])

    async def test_reply_view_includes_runner_failure_card(self):
        # After the turn completes, the AFTER view draws the Runner failure
        # card above the normal reply content.
        from package.plugins.research import runner_failures
        self.turn["runner_failures"] = [
            dict(code="RUNNER_UNAVAILABLE", reason="dependency-unavailable",
                 runnerId="a" * 32, message="RUNNER_UNAVAILABLE dependency-unavailable")
        ]
        state = {"mode": "off", "chat_history": {}, "chat_request": "req-1",
                 "chat_ix": 0, "active": 0, "chat_mode": "off",
                 "runner_failure_notes": {"req-1": self.turn["runner_failures"]}}
        root = extension.reply_view(state, "req-1")
        texts = []
        for n in walk(root):
            if n.component == "Text":
                texts.append(n.props.get("value", ""))
            elif n.component == "Tag":
                texts.append(n.props.get("children", ""))
        self.assertIn("隔离环境不可用", texts)
        self.assertIn("技术详情", texts)


if __name__ == "__main__":
    unittest.main()
