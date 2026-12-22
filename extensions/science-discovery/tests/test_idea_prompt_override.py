"""Stage prompt overrides (G6+L4, in-plugin loop).

对齐原版 G6（设置页三阶段切换+1000 字符上限+切回默认只清除该阶段）与
L4（designSystemPrompt 进引擎 Settings → 设计阶段 system 带覆盖文本，
journey-idea-tree-fixture.spec.ts PUT 钉 designSystemPrompt）。
引擎侧 role_prompt（research.py:368-380）自动读取，本提交只补参数层。
"""
import unittest

from package.plugins.research import ideas, conversation


def state(**over):
    s = dict(
        mode="tree",
        active=0,
        width=1,
        budget=20,
        depth=3,
        branches=[dict(name="比较均值。", notes=[], objective="比较均值。")],
    )
    s.update(over)
    return s


class PromptParam(unittest.TestCase):
    def test_param_command_sets_stage_prompts(self):
        s = state()
        reply, kind = conversation.prepare(s, "提示词 设计：优先可验证的机制假设。", [])
        self.assertEqual(kind, "local")
        self.assertEqual(s["designPrompt"], "优先可验证的机制假设。")
        self.assertIn("设计", str(reply))
        # 汇总/回传两阶段同理
        reply, kind = conversation.prepare(s, "提示词 汇总：强调证据缺口。", [])
        self.assertEqual(kind, "local")
        self.assertEqual(s["aggregatePrompt"], "强调证据缺口。")
        reply, kind = conversation.prepare(s, "提示词 回传：转写为可复现实验。", [])
        self.assertEqual(kind, "local")
        self.assertEqual(s["propagatePrompt"], "转写为可复现实验。")

    def test_param_command_clears_only_that_stage(self):
        s = state(designPrompt="甲", aggregatePrompt="乙")
        reply, kind = conversation.prepare(s, "提示词 设计：默认", [])
        self.assertEqual(kind, "local")
        # 清除=键移除，config 层回落默认 None；其他阶段不受影响
        self.assertNotIn("designPrompt", s)
        self.assertEqual(ideas.config(s)["designPrompt"], None)
        self.assertEqual(s["aggregatePrompt"], "乙")

    def test_param_command_rejects_oversize_text(self):
        s = state()
        reply, kind = conversation.prepare(s, "提示词 设计：" + "长" * 1001, [])
        self.assertEqual(kind, "local")
        self.assertIn("未修改", str(reply))
        self.assertNotIn("designPrompt", s)

    def test_stage_prompts_reach_engine_settings(self):
        s = state(designPrompt="只看实测数据。")
        settings = ideas.effective_settings(ideas.config(s))
        self.assertEqual(settings["designSystemPrompt"], "只看实测数据。")
        # 未设阶段透传 None
        self.assertIsNone(settings["aggregatorSystemPrompt"])
        self.assertIsNone(settings["propagateInsightSystemPrompt"])

    def test_defaults_layer_can_set_stage_prompts(self):
        saved = {"designPrompt": "默认设计文本。"}
        cfg = ideas.config({}, saved)
        self.assertEqual(cfg["designPrompt"], "默认设计文本。")
        # 会话显式值覆盖全局默认
        cfg2 = ideas.config({"designPrompt": "会话文本。"}, saved)
        self.assertEqual(cfg2["designPrompt"], "会话文本。")

    def test_tree_instructions_snapshot_includes_prompts(self):
        from package.plugins.research import prompt_sd

        s = state(designPrompt="设计覆盖。")
        text = prompt_sd.tree_instructions(s)
        # json 快照默认 ascii 转义，断言键存在与转义后的值
        self.assertIn("designSystemPrompt", text)
        self.assertIn("设计覆盖。".encode("unicode_escape").decode(), text)
        # 白名单不含提示词时快照不受污染
        text2 = prompt_sd.tree_instructions(state())
        self.assertIn("templateId", text2)
        self.assertNotIn("designSystemPrompt", text2)

    def test_settings_panel_lists_stage_prompt_rows(self):
        from package.plugins.research import extension as ui

        s = state(designPrompt="设计覆盖。")
        html = str(ui.tree_settings(s))
        self.assertIn("提示词", html)
        # 已设阶段显示覆盖标记
        self.assertIn("设计覆盖。", html)


if __name__ == "__main__":
    unittest.main()
