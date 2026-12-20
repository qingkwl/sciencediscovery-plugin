"""Only explicit experiment controls own Evolve's message slot."""
import copy
import json
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from package.plugins.research import experiment, extension as ui, recovery


class Interactions(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.state = dict(mode="evolve", page="evolve", active=0,
                          branches=[dict(name="Q", notes=[])])
        self.plan = experiment.create(self.state, "优化压缩算法")
        self.plan.update(request="original", step=4, status="failed",
                         error="模型达到输出上限", auto=True)

    def test_numbered_progress_is_read_only(self):
        rid = self.plan["id"]
        original = copy.deepcopy(self.state)
        for suffix in (rid, "runId="+rid, "`"+rid.upper()+"`"):
            text = ui.entry_guide(self.state, "查看 Evolve 进度 "+suffix, [])
            self.assertIn(rid, text)
            self.assertIn("执行失败", text)
        self.assertIsNone(ui.experiment_progress(self.state, "查看 Evolve 进度 "+rid+" 并启动"))
        self.assertIn("未找到", ui.experiment_progress(self.state, "查 Evolve 结果 "+"a"*32))
        self.assertEqual(original, self.state)
        self.state["active"] = 1
        self.assertIn("未找到", ui.experiment_progress(self.state, "查 Evolve 结果 "+rid))

    def test_historical_progress_requires_branch_and_execution_receipt(self):
        rid, jid = "1"*32, "2"*32
        self.state["sd_history"] = {rid: dict(
            runId=rid, jobId=jid, kind="program", algorithm="puct", evaluated=3, expansions=4,
            status="done", version=5, result="saved measurement",
        )}
        self.state["versions"] = [dict(branch=0, id=5, tools=[dict(name="mcp_sdresearch_evolve_run",id=jid)])]
        original = copy.deepcopy(self.state)
        for suffix in (rid, "jobId="+jid):
            q = "查询 Evolve 进度："+suffix
            text = ui.experiment_progress(self.state,q)
            for expected in (rid,jid,"成果 v5","saved measurement","已评测 3"):
                self.assertIn(expected,text)
        self.assertEqual(self.state,original)
        for branch,identifier in ((1,jid),(0,"3"*32)):
            self.state["versions"][0].update(branch=branch,tools=[dict(name="mcp_sdresearch_evolve_run",id=identifier)])
            self.assertIn("未找到",ui.experiment_progress(self.state,q))
        self.assertEqual(experiment.lookup_run(self.state,jid)["runId"],rid)

    def test_progress_follows_current_experiment_without_approving_it(self):
        for values, expected in [
            (dict(status="failed"), "模型达到输出上限"),
            (dict(status="design", step=3, error=None, model="test-model"), "确认并启动"),
            (dict(status="running", step=4, progress=[]), "已评估 0 /"),
            (dict(status="cancelled"), "已取消"),
            (dict(status="done", result="measured result", version=2), "已完成 · 成果 v2"),
        ]:
            self.plan.update(values)
            before = copy.deepcopy(self.state)
            for q in ("查看 Evolve 进度", "刚才搜索的进展如何", "实验进度"):
                reply = ui.entry_guide(self.state, q, [])
                self.assertIn(expected, reply)
                self.assertRegex(reply, r"\d{2}:\d{2}:\d{2} 查询记录")
            self.assertEqual(before, self.state)

    def test_progress_is_explicit_after_exit_and_scoped_to_branch(self):
        self.state["mode"] = "off"
        self.assertIsNone(ui.experiment_progress(self.state, "刚才搜索的进展如何"))
        self.assertIsNone(ui.experiment_progress(self.state, "查看 Evolve 进度并启动实验"))
        self.assertIn("执行失败", ui.experiment_progress(self.state, "查看 Evolve 进度"))
        self.state["active"] = 1
        self.assertIn("没有可查询", ui.experiment_progress(self.state, "查看 Evolve 进度"))
        self.assertNotIn("输出上限", ui.experiment_progress(self.state, "查看 Evolve 进度"))

    def test_only_budget_review_opens_experiment_panel(self):
        self.plan.update(status="design", auto=False)
        for step in (1, 2, 3):
            self.plan["step"] = step
            button = ui.confirm_experiment(self.plan)
            self.assertEqual(button.props.get("openPanel"), "notebook" if step == 2 else None)
            self.assertEqual(button.props["value"], ("确认，继续", "核对预算", "确认并启动")[step - 1])
            self.assertEqual(button.events["ui.click"]["id"], "ed_yes_" + ui.checkpoint_token(self.plan))
        self.plan.update(step=4, status="failed")
        self.assertIn("查看原因", str(ui.composer_controls(self.state)))
        self.plan.update(status="done")
        self.assertIn("查看结果", str(ui.composer_controls(self.state)))
        self.state["mode"] = "off"
        self.assertNotIn("查看结果", str(ui.composer_controls(self.state)))

    def test_dropped_expansions_are_explained_on_the_card(self):
        # SD's evolveDroppedNotice: a score that rests on fewer attempts says
        # why. The engine already counts 422 refusals; the card must show it.
        self.plan.update(kind="program", status="done", step=4, auto=True, rounds=8, ix=0)
        nodes = [dict(index=0, score=.9), dict(index=1, score=1.)]
        job = dict(attempts=6, winner=1, nodes=nodes, stop="")
        self.plan["job"] = job
        without = str(ui.view(ui.PANEL, self.state))
        self.assertNotIn("因服务端 422 丢弃", without)

        job["dropped"] = 2
        with_drop = str(ui.view(ui.PANEL, self.state))
        self.assertIn("有 2 个扩展因服务端 422 丢弃，本次评分只基于更少的尝试。", with_drop)

        # No recorded winner: say only that expansions were lost, never refer
        # to a score. Mirrors droppedExpansionsFailed.
        job["winner"] = None
        self.assertIn("有 2 个扩展因服务端 422 丢弃。", str(ui.view(ui.PANEL, self.state)))
        self.assertNotIn("本次评分只基于更少的尝试", str(ui.view(ui.PANEL, self.state)))

    def test_exit_keeps_draft_but_hides_live_confirmation(self):
        self.plan.update(step=1, status="design", auto=False)
        self.plan.pop("error")
        before = copy.deepcopy(self.plan)
        ui.update(self.state, "pick_off", None)
        panel = str(ui.view(ui.PANEL, self.state))
        self.assertIn("草案已保留", panel)
        self.assertIn("步骤 1 / 4", panel)
        self.assertNotIn("等待确认", panel)
        for part in (panel, ui.view(ui.BAR, self.state), ui.reply_view(self.state, "original")):
            self.assertNotIn("ed_yes_", str(part))
        ui.update(self.state, "pick_evolve", None)
        self.assertEqual(self.plan, before)
        self.assertIn("等待确认", str(ui.view(ui.PANEL, self.state)))
        self.assertIn("ed_yes_", str(ui.reply_view(self.state, "original")))
        self.plan.update(status="cancelled")
        ui.update(self.state, "pick_off", None)
        self.assertNotIn("草案已保留", str(ui.view(ui.PANEL, self.state)))

    async def test_stop_during_generation(self):
        d = self.plan
        d.pop("error")
        d.update(status="running", kind="program", input="run.json", launch=True,
                 pendingModel=dict(number=2, phase="model", payload="secret"), modelTokens=17)
        self.assertTrue(await experiment.message(self.state, "停止实验", [], None))
        self.assertFalse(d["auto"])
        self.assertNotIn("launch", d)
        self.assertNotIn("pendingModel", d)
        self.assertEqual(d["stoppedRequest"], {"number": 2, "phase": "model"})
        for state in (self.state, recovery.clean(self.state)):
            summary = experiment.summary(state["design"])
            self.assertTrue(summary["usageIncomplete"])
            self.assertEqual(summary["evaluated"], 0)
            self.assertNotIn("secret", str(summary))
            panel = str(ui.view(ui.PANEL, state))
            self.assertIn("等待第 2 次模型回复时已停止", panel)
            self.assertIn("仍可能计费", panel)
            self.assertIn("重新验证", panel)
            self.assertNotIn("重新验证", str(ui.reply_view(state, "original")))

    def test_previous_probe_error_does_not_hide_cancelled_receipt(self):
        d = self.plan
        d.update(kind="program", status="design", step=1, error="隔离试跑失败")
        experiment.cancel(d)
        self.assertEqual("已取消本次实验。", experiment.draft_reply(d))
        self.assertEqual("隔离试跑失败", d["errorBeforeCancel"])
        self.assertIsNone(experiment.summary(d)["error"])
        d.update(error="旧错误")
        experiment.migrate(self.state)
        self.assertNotIn("error", d)
        self.assertIn("已取消", experiment.describe(d))

    def test_cancelled_legacy_reply_is_not_pending(self):
        d = self.plan
        d.update(status="cancelled", kind="program", modelTokens=44,
                 pendingModel=dict(phase="returned", number=1))
        experiment.migrate(self.state)
        experiment.migrate(self.state)
        self.assertNotIn("pendingModel", d)
        self.assertIn("评估完成前已停止", experiment.describe(d))
        self.assertFalse(experiment.summary(d)["usageIncomplete"])
        self.assertFalse(experiment.can_retry(d))
        self.assertFalse(experiment.can_retry(dict(d, input="example", step=2)))

    def test_agent_submission_receipt_is_scoped_and_read_only(self):
        d = self.plan
        d.update(kind="text", status="done", version=1, ix=0,
                 job=dict(id="job", winner=0), error=None)
        def view(req="original"):
            return str(ui.reply_view(self.state, req))
        self.assertNotIn("已完成", view())
        d["queuedRequest"] = "original"
        self.assertIn("Evolve 已完成 · 保留原稿 · 成果 v1", view())
        self.assertNotIn("已完成", view("later"))
        self.state.update(mode="off")
        self.assertNotIn("已完成", view())
        self.state.update(mode="evolve")
        d["ix"] = 1
        self.assertNotIn("已完成", view())
        d.update(ix=0, kind="program")
        d["job"]["deliverySkipped"] = "budget_exhausted"
        self.assertIn("预算停止 · 未发布", view())
        self.assertNotIn("成果 v", view())
        for status, label in (("failed", "执行失败"), ("cancelled", "已取消")):
            d["status"] = status
            self.assertIn(label, view())
            self.assertNotIn("重新验证", view())
            self.assertNotIn("ed_", view())
            self.assertNotIn(label, view("later"))

    async def test_terminal_and_live_turns_are_read_only(self):
        for status in ["failed", "cancelled", "done", "running"]:
            self.plan.update(status=status)
            before = copy.deepcopy(self.state)
            for q in ("你好", "17 + 25", "上次为什么失败", "查 Evolve 状态",
                      "对比 PUCT 和 OpenEvolve", "查看报告 example.json"):
                self.assertFalse(await experiment.message(self.state, q, [], None))
                self.assertEqual(self.state, before)

    async def test_design_is_not_implicit_authorization(self):
        for kind in ["program", "codec", "text"]:
            self.plan.update(kind=kind, status="design", step=1)
            before = copy.deepcopy(self.state)
            for q in ("PUCT 和 OpenEvolve 有何不同？", "解释 3 次扩展是什么意思", "你好"):
                self.assertFalse(await experiment.message(self.state, q, [], None))
                self.assertEqual(self.state, before)
            self.assertTrue(await experiment.message(self.state, "改用 OpenEvolve", [], None))
            self.assertEqual(self.plan["algorithm"], "openevolve")

    async def test_failed_card_only_on_board(self):
        self.state["checkpoints"] = {"old": "模型达到输出上限"}
        for s in (self.state, recovery.clean(self.state)):
            for view in [ui.view(ui.BAR, s), *(ui.reply_view(s, req) for req in
                                             ("old", "original", "other"))]:
                for label in ("步骤 4/4", "模型达到输出上限", "重新验证"):
                    self.assertNotIn(label, str(view))
            panel = str(ui.view(ui.PANEL, s))
            for label in ("模型达到输出上限", "重新验证", "ed_retry_" + self.plan["id"]):
                self.assertIn(label, panel)
        self.plan.update(status="running")
        self.assertIn("停止实验", str(ui.reply_view(self.state, "original")))
        self.assertNotIn("停止实验", str(ui.reply_view(self.state, "other")))
        self.assertTrue(await experiment.message(self.state, "停止实验", [], None))
        self.assertEqual(self.plan["status"], "cancelled")

    async def test_ordinary_chat_does_not_rebind_or_launch(self):
        host = ui.Research()
        snap = NS(exists=True, version=1, value=self.state)
        ops = NS(session_context=NS(session_id="test", metadata={}),
                 state=NS(get=AsyncMock(return_value=snap), set=AsyncMock()),
                 tool=NS(register=AsyncMock()))
        host.launch = AsyncMock()
        host.repaint = AsyncMock()
        for status in ["failed", "running", "done", "design"]:
            self.plan.update(status=status, step=1 if status=="design" else 4)
            event = NS(event_input=NS(turn_id="new", reason="completed", answer="42",
                text="你收到一条消息：\n" + json.dumps(dict(type="user input",
                origin_kind="external_user_authored", source="web", content="17 加 25"))))
            await host.start(event, ops, AsyncMock())
            turn = host.inflight[host.sid(ops)]
            self.assertTrue(turn["passive"])
            self.assertTrue(turn["attached"])
            self.assertNotIn("design", turn)
            await host.complete(event, ops, AsyncMock())
            self.assertEqual(self.plan["request"], "original")
        ops.state.set.assert_not_awaited()
        host.launch.assert_not_awaited()
        host.repaint.assert_not_awaited()

    async def test_manifest_does_not_invoke_a_chat_model(self):
        host = ui.Research()
        snap = NS(exists=True, version=1, value=self.state)
        ops = NS(session_context=NS(session_id="test", metadata={}),
                 state=NS(get=AsyncMock(return_value=snap), set=AsyncMock()),
                 tool=NS(register=AsyncMock()))
        question = "Evolve：--algorithm puct work/run.json"
        event = NS(event_input=NS(turn_id="manifest", index=0, text="你收到一条消息：\n" +
            json.dumps(dict(type="user input", origin_kind="external_user_authored",
                            source="web", content=question))))
        manifest = dict(input="work/run.json", objective="Test objective", rounds=2,
                        metric="mae", bounds=[0, 20], direction="minimize", local=False,
                        hashes=["x", "y", "z"], files=["baseline.py", "evaluate.py"])
        with patch.object(experiment.programs, "load", AsyncMock(return_value=(manifest, []))):
            await host.start(event, ops, AsyncMock())
        invoke = AsyncMock()
        output = await host.step(event, ops, invoke)
        invoke.assert_not_awaited()
        self.assertNotIn("尚未运行", output.answer)
        self.assertIn("确认后试跑基线", output.answer)
        self.assertIn("Test objective", output.answer)
        self.assertFalse(output.tool_uses)


def _nodes(node, component):
    """Every node of one component type below ``node``, in document order."""
    found = [node] if node.component == component else []
    for child in node.children:
        found.extend(_nodes(child, component))
    return found


class CardEditInput(unittest.IsolatedAsyncioTestCase):
    """The confirm card lists answered steps and takes the edit in its own box."""

    def setUp(self):
        self.state = dict(mode="evolve", page="evolve", active=0,
                          branches=[dict(name="Q", notes=[])])
        self.plan = experiment.create(self.state, "改写这段文案")
        self.plan.update(request="original", auto=False, local=True,
                         seed="原文内容", rubric="依据任务约束与清晰度盲评。")
        assert self.plan["kind"] == "text"

    async def at_step_two(self):
        await experiment.forward(self.plan, None)
        self.assertEqual((self.plan["step"], self.plan["status"]), (2, "design"))
        self.assertEqual(self.plan["history"], [experiment.describe(dict(self.plan, step=1))])

    def event(self, key, value=None, slot=None):
        return NS(event_input=NS(
            target=ui.RenderTarget("test", slot or ui.AFTER, ui.PKG, "original"),
            payload=dict(action_id=key) if value is None else dict(action_id=key, data=dict(value=value)),
        ))

    def ops(self):
        snap = NS(exists=True, version=1, value=self.state)
        return NS(session_context=NS(session_id="test", metadata={}),
                  state=NS(get=AsyncMock(return_value=snap), set=AsyncMock()),
                  ui=NS(render=AsyncMock()))

    async def test_card_input_lists_answered_steps_without_auto(self):
        await self.at_step_two()
        card = ui.checkpoint(self.plan)
        first = experiment.describe(dict(self.plan, step=1))
        self.assertIn("1 " + first, " ".join(n.props.get("value", "") for n in _nodes(card, "Text")))
        self.plan["history"] = []
        self.assertNotIn("1 " + first, " ".join(
            n.props.get("value", "") for n in _nodes(ui.checkpoint(self.plan), "Text")))

    async def test_card_input_shows_the_box_only_after_adjust(self):
        await self.at_step_two()
        token = ui.checkpoint_token(self.plan)
        self.assertEqual(_nodes(ui.checkpoint(self.plan), "Input"), [])
        self.plan["adjust"] = True
        boxes = _nodes(ui.checkpoint(self.plan), "Input")
        self.assertEqual([b.events["ui.press_enter"]["id"] for b in boxes], ["ed_adjust_" + token])
        self.assertEqual(boxes[0].events["ui.press_enter"]["args"], {})
        self.assertIn("回车", " ".join(n.props.get("value", "") for n in _nodes(ui.checkpoint(self.plan), "Text")))
        # While the box is open the key that opened it gives way to one that closes it.
        clicked = [b.events["ui.click"]["id"] for b in _nodes(ui.checkpoint(self.plan), "Button")]
        self.assertEqual([k.split("_", 2)[:2] for k in clicked], [["ed", "yes"], ["ed", "fold"], ["ed", "stop"]])
        labels = [b.props["value"] for b in _nodes(ui.checkpoint(self.plan), "Button")]
        self.assertEqual(labels, ["核对预算", "收起调整", "取消"])

    async def test_card_input_applies_an_edit_and_closes_the_box(self):
        self.plan.update(kind="program", adjust=True, rounds=3, local=False)
        self.plan["step"] = 3
        before = copy.deepcopy(self.plan)
        key = "ed_adjust_" + ui.checkpoint_token(self.plan)
        ops = self.ops()
        with patch.object(ui.Research, "launch", AsyncMock()) as launch, \
                patch.object(ui.Research, "repaint", AsyncMock()) as repaint:
            await ui.Research().handle(self.event(key, "  改成 8 次扩展  "),
                                       ops, AsyncMock(return_value=NS(accepted=True)))
        # handle() works on the copy it read from the host, so check what it wrote back.
        saved = ops.state.set.await_args.args[1]["design"]
        self.assertEqual(saved["rounds"], 8)
        self.assertNotIn("adjust", saved)
        self.assertEqual((saved["status"], saved["step"]), ("design", 3))
        self.assertEqual(launch.await_args.args[1]["id"], before["id"])
        self.assertEqual(repaint.await_args.args[1]["id"], before["id"])
        self.assertEqual({k: v for k, v in saved.items() if k != "rounds"},
                         {k: v for k, v in before.items() if k != "rounds" and k != "adjust"})

    async def test_card_input_can_be_folded_without_sending_anything(self):
        self.plan["adjust"] = True
        before = copy.deepcopy(self.state)
        key = "ed_fold_" + ui.checkpoint_token(self.plan)
        ops = self.ops()
        with patch.object(ui.Research, "launch", AsyncMock()), patch.object(ui.Research, "repaint", AsyncMock()):
            await ui.Research().handle(self.event(key), ops, AsyncMock(return_value=NS(accepted=True)))
        saved = ops.state.set.await_args.args[1]["design"]
        self.assertNotIn("adjust", saved)
        self.assertEqual({k: v for k, v in saved.items()}, {k: v for k, v in before["design"].items() if k != "adjust"})
        self.assertEqual(_nodes(ui.checkpoint(saved), "Input"), [])
        self.assertIn("需要调整", [b.props["value"] for b in _nodes(ui.checkpoint(saved), "Button")])

    async def test_card_input_ignores_a_sentence_that_is_not_an_edit(self):
        self.plan.update(kind="program", adjust=True, rounds=3, local=False)
        self.plan["step"] = 3
        before = copy.deepcopy(self.state)
        key = "ed_adjust_" + ui.checkpoint_token(self.plan)
        for value in ("求解 10 轮比赛", "", None, 8):
            ops = self.ops()
            await ui.Research().handle(self.event(key, value), ops, AsyncMock(return_value=NS(accepted=True)))
            ops.state.set.assert_not_awaited()
            self.assertEqual(self.state, before)
        # A stale card from a replaced design is refused by its token.
        await ui.Research().handle(self.event("ed_adjust_" + "0" * 8, "改成 8 次扩展"),
                                   self.ops(), AsyncMock(return_value=NS(accepted=True)))
        self.assertEqual(self.state, before)
        # The box only belongs to a design that is still being confirmed.
        self.plan["status"] = "running"
        running = copy.deepcopy(self.state)
        await ui.Research().handle(self.event(key, "改成 8 次扩展"),
                                   self.ops(), AsyncMock(return_value=NS(accepted=True)))
        self.assertEqual(self.state, running)
