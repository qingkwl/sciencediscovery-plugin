import unittest
from copy import deepcopy
from types import SimpleNamespace
from dataclasses import dataclass
from unittest.mock import AsyncMock, patch

from package.plugins.research import conversation, extension as ui


class StudyProgress(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.state = dict(schemaVersion=1, mode="off", active=0, width=1, budget=100, depth=5,
                          branches=[dict(name="主问题", notes=[])])
        conversation.prepare(self.state, "研究树：比较求积误差", [])

    def test_running_controls_only_change_with_run_token(self):
        s = self.state
        s["idea_live"] = dict(token="fresh", message="正在启动研究")
        bar = str(ui.composer_controls(s))
        self.assertIn("it_stop_fresh", bar)
        self.assertIn("pick_off", bar)
        self.assertIn("it_board", bar)
        s["idea_live"]["message"] = "第 1 轮 · 3 节点"
        conversation.current(s)["research"] = dict(nodes=[dict(hypothesis="a")])
        self.assertEqual(bar, str(ui.composer_controls(s)))
        s["idea_live"]["token"] = "other"
        self.assertNotIn("it_stop_fresh", str(ui.composer_controls(s)))

    async def test_active_bar_has_no_progress_subscription(self):
        @dataclass
        class Input:
            target: object
            root: object = None

        ops = SimpleNamespace(session_context=SimpleNamespace(session_id="test", metadata={}))
        plugin = ui.Research()
        plugin.study_controls[plugin.sid(ops)] = "current"
        request = Input(SimpleNamespace(slot_id=ui.BAR))
        event = SimpleNamespace(event_input=request, event_type="ui.render")
        capture = AsyncMock()
        with patch.object(ui.recovery, "get", AsyncMock()) as read:
            await plugin.render(event, ops, capture)
            read.assert_not_awaited()
        self.assertIn("it_stop_current", str(capture.await_args.args[0].event_input.root))

    async def test_only_notebook_updates_between_start_and_stop(self):
        s = self.state
        s["chat_request"] = "message"
        snapshot = SimpleNamespace(exists=True, version=1, value=deepcopy(s))
        ops = SimpleNamespace(session_context=SimpleNamespace(session_id="test", metadata={}))
        plugin = ui.Research()
        renders = []

        async def save(ops, key, value, *, expected_version):
            self.assertEqual(expected_version, snapshot.version)
            snapshot.value = deepcopy(value)
            snapshot.version += 1

        async def render(ops, targets):
            renders.append(targets)
            if targets == [(ui.PANEL, "notebook")]:
                plugin.stops[plugin.sid(ops)].set()

        execute = AsyncMock()

        with patch.object(ui.recovery, "get", AsyncMock(return_value=snapshot)), \
             patch.object(ui.recovery, "put", save), \
             patch.object(ui.assist, "session_model", AsyncMock(return_value="test")), \
             patch.object(ui.assist, "configured_model", return_value=None), \
             patch.object(ui.ideas, "execute", execute), \
             patch.object(plugin, "render_targets", render):
            await plugin.run_study(ops, s, "once")

        execute.assert_not_awaited()
        full = [(ui.BAR, "mode"), (ui.PANEL, "notebook"), (ui.AFTER, "message")]
        self.assertEqual(renders, [full, [(ui.PANEL, "notebook")], full])
        self.assertNotIn("idea_live", snapshot.value)
        self.assertIn("已暂停", snapshot.value["chat_note"])
        self.assertFalse(plugin.study_controls)
        self.assertFalse(plugin.jobs)
        self.assertFalse(plugin.stops)

    async def test_running_graph_navigation_never_writes_the_study(self):
        s = self.state
        s.update(idea_live=dict(token="live"), versions=[dict(id=8)])
        snapshot = SimpleNamespace(exists=True, version=3, value=deepcopy(s))
        ops = SimpleNamespace(session_context=SimpleNamespace(session_id="A", metadata={"user_id": "U"}))
        plugin = ui.Research()
        sid = plugin.sid(ops)
        plugin.jobs.add(sid)
        plugin.study_controls[sid] = "live"
        event = SimpleNamespace(event_input=SimpleNamespace(
            target=SimpleNamespace(slot_id=ui.PANEL, instance_key="notebook"),
            payload={"action_id": "memory"}))
        receipt = SimpleNamespace(accepted=True)
        with patch.object(ui.recovery, "get", AsyncMock(return_value=snapshot)), \
             patch.object(ui.recovery, "put", AsyncMock()) as write, \
             patch.object(plugin, "render_targets", AsyncMock()) as render:
            for action, center in (("memory_version","v8"), ("memory","b0")):
                event.event_input.payload["action_id"] = action
                await plugin.handle(event, ops, AsyncMock(return_value=receipt))
                render.assert_awaited_with(ops, [(ui.PANEL, "reader")])
                write.assert_not_awaited()
                restored = deepcopy(s)
                for other in (("U","B"), ("V","A")):
                    plugin.apply_study_graph(other, "live", restored)
                plugin.apply_study_graph(sid, "stale", restored)
                self.assertEqual(restored, s)
                plugin.apply_study_graph(sid, "live", restored)
                self.assertEqual(restored, dict(s, reader="@memory", memory_center=center))
            self.assertEqual(snapshot.value, s)

    def test_live_graph_does_not_publish_worker_details(self):
        from package.plugins.research import memory
        graph = dict(nodes=[], edges=[])
        state = dict(reader="@memory", idea_live=dict(token="private-token", message="pending"))
        html = memory.html(state, graph)
        self.assertIn('"studying": true', html)
        self.assertNotIn("private-token", html)
        self.assertNotIn("studying", graph)
        self.assertNotIn('"studying": true', memory.html(dict(state, reader="@project"), graph))
        self.assertNotIn('"studying": true', memory.html(dict(reader="@memory"), graph))
