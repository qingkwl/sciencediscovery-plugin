"""Group 2: register sd-<role> subagent types through ops.agent.register."""
import sys
import unittest
from pathlib import Path
from unittest.mock import AsyncMock

from openjiuwen.core.foundation.tool import ToolCard
from openjiuwen.core.single_agent.schema.agent_card import AgentCard
from openjiuwen.harness.schema.config import SubAgentConfig

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from package.plugins.research import agent_tools


def make_ops(deny=None):
    ops = type("Ops", (), {})()
    ops.agent = type("Agent", (), {})()

    async def register(config):
        if deny is not None:
            raise RuntimeError(deny)
        return config

    ops.agent.register = register
    ops.agent.register_spy = AsyncMock(side_effect=register)
    # Route the callable through the spy so awaits are recorded.
    ops.agent.register = ops.agent.register_spy
    return ops


class RoleRegistration(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        agent_tools.forget_registered_roles()

    async def test_registers_five_roles_once_each(self):
        ops = make_ops()
        await agent_tools.register_role_subagents(ops)
        self.assertEqual(ops.agent.register_spy.await_count, 5)
        names = []
        for call in ops.agent.register_spy.await_args_list:
            config = call.args[0]
            self.assertIsInstance(config, SubAgentConfig)
            self.assertIsInstance(config.agent_card, AgentCard)
            self.assertTrue(config.agent_card.name.startswith("sd-"))
            self.assertIsInstance(config.system_prompt, str)
            self.assertTrue(config.system_prompt.strip())
            names.append(config.agent_card.name)
        self.assertEqual(
            sorted(names),
            [
                "sd-code-engineer",
                "sd-evidence-extractor",
                "sd-literature-searcher",
                "sd-report-writer",
                "sd-result-evaluator",
            ],
        )

    async def test_inactive_roles_not_registered(self):
        ops = make_ops()
        await agent_tools.register_role_subagents(ops)
        registered = {
            call.args[0].agent_card.name
            for call in ops.agent.register_spy.await_args_list
        }
        for inactive in (
            "sd-assessment-screener",
            "sd-creative-material-design",
            "sd-insight-aggregator",
        ):
            self.assertNotIn(inactive, registered)

    async def test_idempotent_second_call_skips_registered(self):
        ops = make_ops()
        await agent_tools.register_role_subagents(ops)
        await agent_tools.register_role_subagents(ops)
        self.assertEqual(ops.agent.register_spy.await_count, 5)

    async def test_deny_does_not_raise(self):
        ops = make_ops(deny="agent.register fields are not supported")
        try:
            await agent_tools.register_role_subagents(ops)
        except Exception as exc:  # pragma: no cover - regression guard
            self.fail(f"deny raised unexpectedly: {exc!r}")
        # Failed registrations stay unregistered so a later turn can retry.
        agent_tools.forget_registered_roles()
        retry = make_ops()
        await agent_tools.register_role_subagents(retry)
        self.assertEqual(retry.agent.register_spy.await_count, 5)

    async def test_persona_material_in_prompt(self):
        ops = make_ops()
        await agent_tools.register_role_subagents(ops)
        prompts = {
            call.args[0].agent_card.name: call.args[0].system_prompt
            for call in ops.agent.register_spy.await_args_list
        }
        # The persona description line is carried into the system prompt.
        self.assertIn("查找学术文献", prompts["sd-literature-searcher"])
        self.assertIn("提取有出处", prompts["sd-evidence-extractor"])
        self.assertIn("审阅数据处理代码", prompts["sd-code-engineer"])
        self.assertIn("审查分析方法", prompts["sd-result-evaluator"])
        self.assertIn("撰写报告", prompts["sd-report-writer"])


if __name__ == "__main__":
    unittest.main()
