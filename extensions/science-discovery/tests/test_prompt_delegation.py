"""Group 3: delegation gating and orchestration wording in prompt_sd."""
import unittest
from dataclasses import dataclass

from package.plugins.research import prompt_sd


@dataclass(frozen=True)
class Result:
    sections: tuple


DELEGATION_TOOLS = ["task_tool", "subagent_spawn", "subagent_wait"]


def render(names, mode="off", brief=False):
    return prompt_sd.compose(Result(()), names, mode, "", brief=brief).sections[0].text


class DelegationPromptTest(unittest.TestCase):
    def test_limits_no_absolute_no_delegation_ban(self):
        # The LIMITS block must not contradict the delegation guidance by
        # banning delegation outright. LIMITS enters scoped modes only.
        for tools in (DELEGATION_TOOLS, ["bash"], []):
            for mode in ("analysis", "report", "tree"):
                body = render(tools, mode=mode)
                self.assertIn("不擅自联网安装依赖", body)
                self.assertNotIn("不委派", body)
            self.assertNotIn("不委派", render(tools, mode="off"))

    def test_orchestration_section_when_delegation_tools_visible(self):
        body = render(DELEGATION_TOOLS)
        for keyword in ("DECOMPOSE", "DELEGATE", "SYNTHESIZE", "自足", "相对路径"):
            self.assertIn(keyword, body)

    def test_no_orchestration_section_without_delegation_tools(self):
        for tools in ([], ["bash"], ["declare_artifact"], ["task_tool"]):
            body = render(tools)
            self.assertNotIn("DECOMPOSE", body)
            self.assertNotIn("DELEGATE", body)
            self.assertNotIn("SYNTHESIZE", body)

    def test_brief_mode_stays_compact(self):
        body = render(DELEGATION_TOOLS, brief=True)
        self.assertNotIn("DECOMPOSE", body)
        self.assertNotIn("subagent_spawn", body)

    def test_spawn_wait_pairing_wording_kept(self):
        body = render(DELEGATION_TOOLS)
        self.assertIn("subagent_spawn", body)
        self.assertIn("subagent_wait", body)
        self.assertIn("不可交给浏览器", body)


if __name__ == "__main__":
    unittest.main()
