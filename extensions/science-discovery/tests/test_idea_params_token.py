"""Token budget ceiling (C1): the sixth idea-tree parameter.

对齐原版预算语义（research.py:499-501 预算检查拒绝启动 / 639-640 设上限时
串行评估 / 937-942 budget_exhausted 终态；上限 ≥1 或留空，原版 G2 范围）。
引擎侧 Settings.maxTokens 已存在，本提交只补插件参数层入口。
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


class TokenParam(unittest.TestCase):
    def test_param_command_sets_and_clears_token_ceiling(self):
        s = state()
        reply, kind = conversation.prepare(s, "研究参数：token 上限 50000", [])
        self.assertEqual(kind, "local")
        self.assertEqual(s["maxTokens"], 50000)
        self.assertIn("50,000", str(reply))
        # 「不设上限」清除（回到 None）
        reply, kind = conversation.prepare(s, "研究参数：token 上限 不设", [])
        self.assertEqual(kind, "local")
        self.assertIsNone(s["maxTokens"])

    def test_param_command_rejects_invalid_ceiling(self):
        s = state()
        # 0 与非数字都被拒，不进状态
        reply, kind = conversation.prepare(s, "研究参数：token 上限 0", [])
        self.assertEqual(kind, "local")
        self.assertIn("未修改", str(reply))
        self.assertNotIn("maxTokens", s)
        reply, kind = conversation.prepare(s, "研究参数：token 上限 abc", [])
        self.assertEqual(kind, "local")
        self.assertIn("未修改", str(reply))
        self.assertNotIn("maxTokens", s)

    def test_ceiling_reaches_engine_settings(self):
        s = state(maxTokens=50000)
        settings = ideas.effective_settings(ideas.config(s))
        self.assertEqual(settings["maxTokens"], 50000)
        # 未设时透传 None（引擎按无预算处理）
        s2 = state()
        settings2 = ideas.effective_settings(ideas.config(s2))
        self.assertIsNone(settings2["maxTokens"])

    def test_defaults_layer_can_set_ceiling(self):
        saved = {"maxTokens": 100000}
        cfg = ideas.config({}, saved)
        self.assertEqual(cfg["maxTokens"], 100000)
        # 会话显式值覆盖全局默认
        cfg2 = ideas.config({"maxTokens": 50000}, saved)
        self.assertEqual(cfg2["maxTokens"], 50000)

    def test_saved_defaults_roundtrip_keeps_ceiling(self):
        from package.plugins.research import extension as ui

        saved = ui.default_values({"maxTokens": 100000, "depth": 8})
        self.assertEqual(saved["maxTokens"], 100000)
        # 非法上限被清洗掉；保存入口整体拒绝
        self.assertNotIn("maxTokens", ui.default_values({"maxTokens": 0}))
        self.assertNotIn("maxTokens", ui.default_values({"maxTokens": "many"}))
        self.assertIsNone(ui.save_defaults({"maxTokens": 0}))
        self.assertIsNone(ui.save_defaults({"maxTokens": "many"}))

    def test_token_settings_menu_offers_ceiling_choices(self):
        from package.plugins.research import extension as ui

        s = state(maxTokens=50000)
        html = str(ui.tree_settings(s))
        self.assertIn("50,000", html)
        self.assertIn("token 上限", html)
        # 不设上限档位始终可见
        html2 = str(ui.tree_settings(state()))
        self.assertIn("不设上限", html2)
        self.assertIn("token 上限", html2)

    def test_settings_hint_mentions_ceiling(self):
        from package.plugins.research import extension as ui

        s = state(maxTokens=50000)
        html = str(ui.tree_settings(s))
        self.assertIn("token 上限", html)
        # 上限文案只在设了上限时带数字
        self.assertIn("50000", html)


if __name__ == "__main__":
    unittest.main()
