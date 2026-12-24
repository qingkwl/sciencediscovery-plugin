import copy
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import patch, AsyncMock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from package.plugins.research import (
    canvas, design, experiment, extension as ui, ideas, memory, programs, recovery,
)
from openjiuwen.core.extension.data.state_models import StateSnapshot


def research():
    node = dict(id="ROOT", parentId=None, kind="direction", hypothesis="</script>Q")
    study = dict(id="a", round=1, nodes=[node], materials="{}", status="paused")
    return dict(active=0, mode="tree", branches=[dict(name="Q", notes=[], research=study)])


class Cases(unittest.IsolatedAsyncioTestCase):
    def test_only_passive_version_selection_survives_recovery(self):
        s = dict(research(), page="versions", version=2, detail="diff", against=1,
                 versions=[{"id": 1}, {"id": 2, "sources": ["a", "b"]}, {"id": 3}],
                 reader="/private/file", export_version=1, source_index=1,
                 source_confirmation={"token": "old"}, trace_values=2)
        clean = recovery.clean(s)
        self.assertEqual((clean["version"], clean["detail"], clean["against"]), (2, "diff", 1))
        self.assertFalse({"reader", "export_version", "source_index", "source_confirmation", "trace_values"} & clean.keys())
        for detail in ("read", "trace", "sources"):
            clean = recovery.clean(dict(s, detail=detail))
            self.assertEqual(clean["detail"], detail)
            self.assertEqual(clean.get("source_index"), 1 if detail == "sources" else None)
            self.assertNotIn("against", clean)
        for other in (True, 2, -1, 9, "1", {}):
            self.assertNotIn("against", recovery.clean(dict(s, against=other)))
        for idx in (True, -1, 2, "0", []):
            self.assertNotIn("source_index", recovery.clean(dict(s, detail="sources", source_index=idx)))
        for delta in (dict(version=9), dict(version=True), dict(versions=[]), dict(page="tree")):
            self.assertFalse({"detail", "version", "against"} & recovery.clean(dict(s, **delta)).keys())
        self.assertNotIn("detail", recovery.clean(dict(s, detail="export")))
        del s["version"]
        self.assertEqual(recovery.clean(s)["version"], 3)

    async def test_pending_design_restored_without_approval(self):
        s = research()
        design = experiment.create(s, "改写摘要")
        design.update(step=3, auto=True, history=["已核对"], probe={"size": 55})
        ops = NS(session_context=NS(session_id="test", metadata={"user_id": "id"}),
                 state=NS(get=AsyncMock(return_value=StateSnapshot(False))))
        with tempfile.TemporaryDirectory() as root, patch.object(recovery.setup_sd, "STATE_DIR", Path(root)):
            recovery.write(recovery.location(ops, ui.STATE), recovery.clean(s))
            restored = (await recovery.get(ops,ui.STATE)).value["design"]
            self.assertEqual(restored["id"],design["id"])
            self.assertEqual(restored["step"],1)
            self.assertNotIn("probe",restored)
            self.assertFalse(restored["auto"])
            self.assertEqual(restored["history"],[])
            self.assertIn("已恢复原实验",str(ui.checkpoint(restored)))
            ops.state.get.return_value = StateSnapshot(True, s, 1)
            original = (await recovery.get(ops,ui.STATE)).value["design"]
            self.assertNotIn("restoredDesign", original)
            self.assertEqual(original["step"],3)

    async def test_host_missing_approval_and_scope(self):
        snap = StateSnapshot(False)
        async def put(ref, value, expected_version):
            nonlocal snap
            if expected_version != snap.version:
                return NS(is_set=False)
            snap = StateSnapshot(True, copy.deepcopy(value), snap.version + 1)
            return NS(is_set=True)
        ctx = NS(session_id="test", metadata={"user_id": "id"})
        ops = NS(session_context=ctx, state=NS(get=AsyncMock(side_effect=lambda ref:snap),set=put))
        state = research()
        d = experiment.create(state,"优化文本")
        d.update(status="running",step=4,auto=True,launch=True,request="request")
        state.update(pending={"grant":True},versions=[dict(id=1)],outputs={"file":1})
        with tempfile.TemporaryDirectory() as root, patch.object(recovery.setup_sd, "STATE_DIR", Path(root)):
            await recovery.put(ops, ui.STATE, state, expected_version=0)
            path = recovery.location(ops,ui.STATE)
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            with self.assertRaises(RuntimeError):
                await recovery.put(ops, ui.STATE, {}, expected_version=0)
            self.assertEqual((await recovery.get(ops, ui.STATE)).value, state)
            snap = StateSnapshot(False)
            restored = (await recovery.get(ops, ui.STATE)).value
            self.assertEqual(restored["design"]["id"], d["id"])
            self.assertEqual(restored["design"]["status"],"failed")
            self.assertEqual(restored["versions"],state["versions"])
            self.assertFalse(restored["design"]["auto"])
            self.assertNotIn("launch",restored["design"])
            self.assertNotIn("pending",restored)
            self.assertNotIn("outputs",restored)
            ctx.session_id="elsewhere"
            self.assertFalse((await recovery.get(ops,ui.STATE)).exists)
            ctx.session_id="test"
            ctx.metadata["user_id"]="other"
            self.assertFalse((await recovery.get(ops,ui.STATE)).exists)
            ctx.metadata["user_id"]="id"
            snap=StateSnapshot(False,version=2)
            self.assertFalse((await recovery.get(ops,ui.STATE)).exists)
            path.write_bytes(path.read_bytes()+b'x')
            with self.assertRaises(ValueError):
                recovery.read(path)

    async def test_auto_node_manual_review(self):
        p = Path(__file__).resolve().parents[1]/"examples/project"
        draft=dict(contract="predict(series)", baseline=(p/"baseline.py").read_text(),
                   evaluator=(p/"evaluate.py").read_text(), metric="mae", bounds=[0,20],direction="minimize")
        s=research()
        with patch("package.plugins.research.assist.session_model",AsyncMock(return_value="test")), \
             patch("package.plugins.research.assist.configured_model"), \
             patch("package.plugins.research.runtime_client.model_answer",AsyncMock(return_value=dict(content=json.dumps(draft)))), \
             patch("package.plugins.research.runtime_client.one", AsyncMock()) as probe:
            self.assertTrue(await experiment.message(s, "自动验证节点 1", [], None))
            probe.assert_not_awaited()
        d=s["design"]
        self.assertEqual(d["status"],"design")
        self.assertFalse(d["auto"])
        self.assertEqual(d["link"]["tree"],"a")
        self.assertEqual(await programs.frozen(None,d),[draft["baseline"],draft["evaluator"]])
        self.assertIn("核对基线",str(ui.checkpoint(d)))
        self.assertTrue(ui.update(s,"draft_"+d["id"],None))
        d.update(status="failed",step=4)
        await experiment.message(s, "重试", [], None)
        self.assertEqual(s["design"]["status"],"design")
        self.assertNotEqual(d["id"],s["design"]["id"])
        s["design"]["draft"]["baseline"]+="\nprint(0)"
        with self.assertRaises(programs.ExperimentError):
            await programs.frozen(None,s["design"])

    def test_graph_and_canvas(self):
        s=research()
        self.assertTrue(ui.update(s,"tree_canvas",None))
        self.assertNotIn("</script>Q",canvas.html(s["branches"][0]))
        s["branches"][0]["notes"]=["shared"]
        a=memory.project(s)
        graph=memory.merge(a,[("s1","saved",a)])
        self.assertEqual(len([n for n in graph["nodes"] if n["kind"]=="证据"]),1)
        self.assertEqual(len([n for n in graph["nodes"] if n["kind"]=="问题"]),2)
        self.assertIn(["s1/","s1/b0","研究问题"],graph["edges"])

    def test_partial_does_not_change_live_record(self):
        r=research()["branches"][0]["research"]
        r.update(batch=["x"],calls=4,status="running")
        copy=ideas.partial(r,3)
        self.assertEqual((copy["calls"],copy["status"]),(7,"interrupted"))
        self.assertEqual((r["calls"],r["status"]),(4,"running"))

    def test_composer_preserves_draft_controls_without_anchor(self):
        s = research()
        d = experiment.create(s, "numeric")
        d.update(kind="program", status="design", draft={"contract":"function"},
                 metric="mae", direction="minimize", request="local")
        self.assertNotIn("ed_yes_", str(ui.reply_main(s,"local")))
        for key in ("local",None):
            d["request"]=key
            view = str(ui.composer_controls(s))
            self.assertIn("核对基线和评估器", view)
            self.assertIn("ed_yes_"+d["id"]+"_1",view)
            self.assertIn("ed_stop_", view)

    def test_ui_and_agent_context_share_only_verified_local_checkpoint(self):
        ctx = NS(session_id="web_example", metadata={"user_id":""})
        ops = NS(session_context=ctx)
        path = recovery.location(ops, ui.STATE)
        ctx.metadata={}
        with patch("jiuwenswarm.server.runtime.session.session_metadata.get_session_metadata") as lookup:
            saved = dict(user_id="", session_id=ctx.session_id, mode="agent.work.normal",channel_id="web")
            lookup.return_value=saved
            self.assertEqual(recovery.location(ops,ui.STATE),path)
            lookup.assert_called_once_with(ctx.session_id,enable_writeback=False)
            for k, v in (("team_name","other"),("session_id","other"),("user_id","bob"),("channel_id","mail")):
                lookup.return_value=dict(saved,**{k:v})
                self.assertIsNone(recovery.location(ops,ui.STATE))


class RestartRecovery(unittest.IsolatedAsyncioTestCase):
    """L3: an active research session survives a restart from the private copy."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        patcher = patch.object(recovery.setup_sd, "STATE_DIR", Path(self.tmp.name))
        patcher.start()
        self.addCleanup(patcher.stop)

    class Host:
        def __init__(self):
            self.snap = StateSnapshot(False)
            self.sets = 0

        async def get(self, ref):
            if getattr(ref, "scope", "") == "application":
                return StateSnapshot(False)
            return StateSnapshot(
                self.snap.exists, copy.deepcopy(self.snap.value), self.snap.version)

        async def set(self, ref, value, *, expected_version):
            if getattr(ref, "scope", "") == "application":
                return NS(is_set=True, version=expected_version + 1)
            self.sets += 1
            if expected_version != self.snap.version:
                return NS(is_set=False)
            self.snap = StateSnapshot(
                True, copy.deepcopy(value), self.snap.version + 1)
            return NS(is_set=True, version=self.snap.version)

    def ops(self, host):
        return NS(
            session_context=NS(session_id="restart-l3", metadata={"user_id": "id"}),
            state=NS(get=host.get, set=host.set),
            ui=NS(render=AsyncMock(), release_resources=AsyncMock()),
            tool=NS(register=AsyncMock()),
            session=NS(model=AsyncMock(return_value="model-must-not-run")),
        )

    async def seed(self):
        """Start a research turn with a pending design, then clear the host."""
        host = self.Host()
        ops = self.ops(host)
        state = ui.unpack(NS(exists=False))
        state.update(mode="tree", page="tree", branches=[{"name": "主问题", "notes": []}])
        design = experiment.create(state, "改写摘要")
        design.update(step=3, auto=True, launch=True, history=["已核对"], probe={"size": 55})
        await recovery.put(ops, ui.STATE, state, expected_version=0)
        # The host snapshot is lost on restart; only the private copy remains.
        restart = self.Host()
        return restart, self.ops(restart), design

    async def test_restart_restores_research_mode_for_active_ready_and_prompt(self):
        from dataclasses import dataclass

        @dataclass(frozen=True)
        class Result:
            sections: tuple

        host, ops, design = await self.seed()
        self.assertFalse(host.snap.exists)
        path = recovery.location(ops, ui.STATE)
        self.assertTrue(path.is_file())
        snap = await recovery.get(ops, ui.STATE)
        self.assertTrue(snap.exists)
        self.assertEqual(snap.value["mode"], "evolve")
        restored = ui.unpack(snap)
        self.assertEqual(restored["mode"], "evolve")
        self.assertEqual(restored["design"]["id"], design["id"])
        self.assertEqual(restored["design"]["step"], 1)
        self.assertTrue(restored["design"]["restoredDesign"])
        self.assertFalse(restored["design"]["auto"])
        self.assertEqual(restored["design"]["history"], [])
        self.assertNotIn("launch", restored["design"])
        self.assertNotIn("probe", restored["design"])
        self.assertFalse({"pending", "outputs", "export_token"} & set(restored))

        plugin = ui.Research()
        active = await plugin.active(ops)
        self.assertIsNotNone(active)
        self.assertEqual(active["mode"], "evolve")
        self.assertTrue(active["design"]["restoredDesign"])

        done = AsyncMock(return_value="rendered")
        event = NS(event_input=NS(target=NS(
            slot_id=ui.PANEL, instance_key="notebook",
            session_id="restart-l3", package_id="")))
        self.assertEqual(await plugin.ready(event, ops, done), "rendered")
        ops.ui.render.assert_awaited_once_with(
            ui.UiRenderInput(ui.RenderTarget("restart-l3", ui.PANEL, ui.PKG, "notebook")))
        done.assert_awaited_once()

        turn_state = copy.deepcopy(restored)
        plugin.inflight[plugin.sid(ops)] = dict(
            mode="evolve", state=turn_state, state_version=snap.version,
            ix=0, turn="t2", facts="", control="", user_query="继续")
        with patch.object(recovery, "get", AsyncMock(
                side_effect=AssertionError("prompt re-read state"))) as read, \
                patch.object(recovery, "view", wraps=recovery.view) as view:
            rendered = await plugin.prompt(
                NS(event_input=NS(tools=())), ops, AsyncMock(return_value=Result(())))
            read.assert_not_awaited()
        body = rendered.sections[0].text
        self.assertIn("SD_RESEARCH", body)
        self.assertIn("Evolve", body)
        self.assertTrue(any(
            call.args[:2] == (turn_state, "prompt") for call in view.call_args_list))

    async def test_refresh_shows_progress_card_without_rerunning_experiment(self):
        host, ops, design = await self.seed()
        path = recovery.location(ops, ui.STATE)
        before = path.read_bytes()
        plugin = ui.Research()
        event = NS(
            event_type="ui.render",
            event_input=ui.UiRenderInput(
                ui.RenderTarget("restart-l3", ui.PANEL, ui.PKG, "notebook")))
        done = AsyncMock(return_value=NS(status="delivered"))
        with patch.object(experiment, "message", AsyncMock(
                side_effect=AssertionError("experiment rerun"))) as message, \
                patch.object(ui.runtime_client, "one", AsyncMock(
                    side_effect=AssertionError("runtime rerun"))) as runtime, \
                patch.object(ui.assist, "session_model", AsyncMock(
                    side_effect=AssertionError("model rerun"))) as model:
            self.assertEqual(await plugin.render(event, ops, done), NS(status="delivered"))
        done.assert_awaited_once()
        card = str(done.await_args.args[0].event_input.root)
        self.assertIn("实验进展", card)
        self.assertIn("等待确认", card)
        self.assertIn("改写摘要", card)
        self.assertIn("什么算更好", card)
        self.assertIn("步骤 1 / 4", card)
        message.assert_not_awaited()
        runtime.assert_not_awaited()
        model.assert_not_awaited()
        ops.session.model.assert_not_awaited()
        self.assertEqual(host.sets, 0)
        self.assertEqual(path.read_bytes(), before)

        restored = ui.unpack(await recovery.get(ops, ui.STATE))
        self.assertEqual(restored["design"]["id"], design["id"])
        controls = str(ui.composer_controls(restored))
        self.assertIn("已恢复原实验", controls)
        self.assertIn("检查点 1/4", controls)


class ExperimentRecovery(unittest.IsolatedAsyncioTestCase):
    """L4: experiment state-machine recovery across a restart and migration."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        patcher = patch.object(recovery.setup_sd, "STATE_DIR", Path(self.tmp.name))
        patcher.start()
        self.addCleanup(patcher.stop)

    def ops(self, host):
        return NS(
            session_context=NS(session_id="exp-l4", metadata={"user_id": "id"}),
            state=NS(get=host.get, set=host.set),
            ui=NS(render=AsyncMock(), release_resources=AsyncMock()),
            tool=NS(register=AsyncMock()),
            session=NS(model=AsyncMock(return_value="model-must-not-run")),
        )

    async def test_restart_interrupts_checking_and_running_experiments(self):
        cases = (
            ("checking", "design", "上次验证已中断。请重新验证，搜索尚未启动。", False),
            ("running", "failed", "服务已重启，上次搜索已中断。", True),
        )
        for status, expected, error, interruption in cases:
            with self.subTest(status=status):
                host = RestartRecovery.Host()
                ops = self.ops(host)
                state = ui.unpack(NS(exists=False))
                state.update(mode="evolve", page="evolve",
                             branches=[{"name": "主问题", "notes": []}])
                d = experiment.create(state, "改写摘要")
                d.update(status=status, step=4, auto=True, launch=True,
                         request="req", history=["已核对"], pendingModel={"phase": "model"})
                if status == "checking":
                    d.update(probe={"stage": 2}, probeStage="baseline")
                else:
                    d.update(progress=[{"index": 1, "score": 0.5}])
                state.update(pending={"grant": True}, outputs={"req": ["a"]},
                             export_token="token")
                await recovery.put(ops, ui.STATE, state, expected_version=0)

                restart = RestartRecovery.Host()
                ops2 = self.ops(restart)
                restored = ui.unpack(await recovery.get(ops2, ui.STATE))
                d2 = restored["design"]
                self.assertEqual(d2["id"], d["id"])
                self.assertEqual(d2["status"], expected)
                self.assertEqual(d2["error"], error)
                self.assertFalse(d2["auto"])
                self.assertEqual(bool(d2.get("interruption")), interruption)
                for key in ("launch", "request", "pendingModel"):
                    self.assertNotIn(key, d2)
                self.assertFalse({"pending", "outputs", "export_token"} & set(restored))
                card = str(ui.view(ui.PANEL, restored))
                if status == "checking":
                    self.assertEqual(d2["step"], 1)
                    self.assertEqual(d2["history"], [])
                    self.assertNotIn("probe", d2)
                    self.assertNotIn("probeStage", d2)
                    self.assertIn("上次验证已中断", card)
                else:
                    self.assertIn("已中断", card)
                    self.assertIn("搜索中断", card)
                    self.assertIn("服务已重启，上次搜索已中断。", card)

    async def test_unapproved_design_does_not_start_search_after_restart(self):
        host = RestartRecovery.Host()
        ops = self.ops(host)
        state = ui.unpack(NS(exists=False))
        state.update(mode="evolve", page="evolve",
                     branches=[{"name": "主问题", "notes": []}])
        d = experiment.create(state, "改写摘要")
        d.update(step=3, auto=True, launch=True, request="req-x", adjust=True,
                 probe={"size": 55}, pendingModel={"phase": "model"}, history=["已核对"])
        state.update(pending={"grant": True}, outputs={"req-x": ["a"]})
        await recovery.put(ops, ui.STATE, state, expected_version=0)

        restart = RestartRecovery.Host()
        ops2 = self.ops(restart)
        restored = ui.unpack(await recovery.get(ops2, ui.STATE))
        d2 = restored["design"]
        self.assertEqual(d2["status"], "design")
        self.assertEqual(d2["step"], 1)
        self.assertFalse(d2["auto"])
        self.assertTrue(d2["restoredDesign"])
        self.assertEqual(d2["history"], [])
        for key in ("launch", "request", "adjust", "pendingModel", "probe"):
            self.assertNotIn(key, d2)
        self.assertNotIn("pending", restored)
        self.assertNotIn("outputs", restored)
        card = str(ui.view(ui.PANEL, restored))
        self.assertIn("实验进展", card)
        self.assertIn("等待确认", card)
        self.assertIn("什么算更好", card)
        self.assertIn("步骤 1 / 4", card)
        controls = str(ui.composer_controls(restored))
        self.assertIn("已恢复原实验", controls)
        self.assertIn("检查点 1/4", controls)

        plugin = ui.Research()
        event = NS(
            event_type="ui.render",
            event_input=ui.UiRenderInput(
                ui.RenderTarget("exp-l4", ui.PANEL, ui.PKG, "notebook")))
        with patch.object(experiment, "message", AsyncMock(
                side_effect=AssertionError("search rerun"))) as message, \
                patch.object(ui.Research, "launch", AsyncMock(
                    side_effect=AssertionError("search rerun"))) as launch, \
                patch.object(ui.runtime_client, "one", AsyncMock(
                    side_effect=AssertionError("search rerun"))) as runtime, \
                patch.object(ui.runtime_client, "transport", AsyncMock(
                    side_effect=AssertionError("probe rerun"))) as transport, \
                patch.object(ui.assist, "session_model", AsyncMock(
                    side_effect=AssertionError("model rerun"))) as model:
            result = await plugin.render(
                event, ops2, AsyncMock(return_value=NS(status="delivered")))
        self.assertEqual(result, NS(status="delivered"))
        message.assert_not_awaited()
        launch.assert_not_awaited()
        runtime.assert_not_awaited()
        transport.assert_not_awaited()
        model.assert_not_awaited()
        ops2.session.model.assert_not_awaited()
        self.assertEqual(restart.sets, 0)

    async def test_migrated_legacy_run_sets_flag_and_restores_mode_page(self):
        host = RestartRecovery.Host()
        ops = self.ops(host)
        legacy = dict(
            mode="tree",
            page="tree",
            active=0,
            branches=[dict(name="主问题", notes=[],
                           run=dict(objective="优化无损压缩率", method="open"))],
        )
        recovery.write(recovery.location(ops, ui.STATE), legacy)

        restart = RestartRecovery.Host()
        ops2 = self.ops(restart)
        snap = await recovery.get(ops2, ui.STATE)
        self.assertTrue(snap.exists)
        restored = ui.unpack(snap)
        self.assertEqual(restored["schemaVersion"], recovery.SCHEMA_VERSION)
        self.assertEqual(restored["mode"], "tree")
        self.assertEqual(restored["page"], "tree")
        d = restored["design"]
        self.assertTrue(d["migrated"])
        self.assertEqual(d["objective"], "优化无损压缩率")
        self.assertEqual(d["algorithm"], "openevolve")
        self.assertEqual(d["kind"], "codec")
        self.assertEqual(d["status"], "design")
        self.assertEqual(d["step"], 1)
        self.assertFalse(d["auto"])

    async def test_validate_dataset_conflict_returns_changed_state_message(self):
        state = ui.unpack(NS(exists=False))
        state.update(mode="evolve", page="evolve",
                     branches=[{"name": "主问题", "notes": []}])
        d = experiment.create(state, "改写摘要")
        d.update(step=1, auto=False)
        saved = copy.deepcopy(state)
        plugin = ui.Research()
        plugin.repaint = AsyncMock()

        ops = NS(state=NS(
            get=AsyncMock(return_value=StateSnapshot(True, copy.deepcopy(saved), 1)),
            set=AsyncMock(return_value=NS(is_set=False)),
        ))
        with patch.object(programs, "frozen", AsyncMock(
                side_effect=AssertionError("search started"))) as frozen, \
                patch.object(ui.runtime_client, "transport", AsyncMock(
                    side_effect=AssertionError("probe started"))) as transport:
            reply = await plugin.validate_dataset(ops, state, NS(version=1))
        self.assertEqual(reply, "实验状态已变化，请查看当前进度。")
        ops.state.set.assert_awaited_once()
        frozen.assert_not_awaited()
        transport.assert_not_awaited()
        plugin.repaint.assert_not_awaited()

        # A stale snapshot version also returns the same retryable message.
        state2 = copy.deepcopy(saved)
        ops2 = NS(state=NS(
            get=AsyncMock(return_value=StateSnapshot(True, copy.deepcopy(saved), 2)),
            set=AsyncMock(),
        ))
        reply = await plugin.validate_dataset(ops2, state2, NS(version=1))
        self.assertEqual(reply, "实验状态已变化，请查看当前进度。")
        ops2.state.set.assert_not_awaited()
