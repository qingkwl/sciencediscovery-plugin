"""Preserve local expert identities and resolve them again when reviewing."""
import json
import unittest
from contextlib import asynccontextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock, patch

from package.plugins.research import setup_sd, assist, lab


class Experts(unittest.IsolatedAsyncioTestCase):
    async def test_prefer_host_even_if_draft_and_never_match_display_label(self):
        templates = [
            dict(id="sd-report-writer", installed=True),
            dict(id="report-writer", installed=False),
            dict(id="sd-result-evaluator", installed=True),
            dict(id="project", displayName="code-engineer", installed=True),
        ]
        rpc = AsyncMock(side_effect=[dict(templates=templates), dict(id="sd-code-engineer"), {}])
        results = dict(experts=[], inactive=[], skipped=[], failed=[])
        with TemporaryDirectory() as d:
            for role in ("report-writer", "result-evaluator", "code-engineer"):
                (Path(d) / ("sd-" + role)).mkdir()
            await setup_sd.import_experts(rpc, Path(d), results)
        self.assertEqual(results["reusedExperts"], {
            "sd-report-writer": "report-writer",
            "sd-result-evaluator": "sd-result-evaluator",
        })
        self.assertEqual(results["expertDrafts"], ["report-writer"])
        self.assertEqual(results["experts"], ["sd-code-engineer"])
        self.assertEqual(rpc.await_count, 3)

    def setUp(self):
        self.catalog = [
            dict(id="sd-evidence-extractor", installed=True),
            dict(id="evidence-extractor", installed=True),
            dict(id="sd-result-evaluator", installed=True),
        ]
        self.details = dict(source="local", installed=True, persona="review", connection_state="connected")

        @asynccontextmanager
        async def gateway():
            async def rpc(method, args):
                if method == "agent_templates.list":
                    return dict(templates=self.catalog)
                self.assertEqual(method, "agent_templates.show")
                return dict(template={"id": args["id"], **self.details})
            yield rpc

        self.enterContext(patch.object(setup_sd, "local_gateway", gateway))

    async def test_review_uses_actual_template_identity_and_prompt_hash(self):
        self.details["persona"] = "x" * 4120
        state = dict(active=0, mode="review", branches=[dict(name="topic", notes=[])])
        with patch.object(assist, "configured_model"), patch.object(
            assist, "invoke", AsyncMock(return_value="OK")
        ) as invoke:
            await assist.execute(state, "review", "model")
        record = state["versions"][0]["reviewers"]
        self.assertEqual([x["template"] for x in record], ["evidence-extractor", "sd-result-evaluator"])
        self.assertEqual(record[0]["role_sha"], lab.digest("x" * 4120))
        self.assertTrue(invoke.await_args_list[0].args[1].endswith("x" * 4120))

    async def test_block_draft_or_changed_persona_without_falling_back(self):
        self.catalog[1]["installed"] = False
        with self.assertRaises(ValueError):
            await assist.roles()
        self.catalog[1]["installed"] = True
        for key, value in [("installed", False), ("id", "unrelated"), ("connection_state", "disabled"),
                           ("persona", "  "), ("source", "unknown")]:
            with patch.dict(self.details, {key: value}), self.assertRaises(ValueError):
                await assist.roles()

    async def test_confirmation_binds_session_model_templates_and_content(self):
        state = dict(active=0, mode="review", branches=[dict(name="topic", notes=[])])
        with patch.object(assist, "session_model", AsyncMock(return_value="local")) as model, \
                patch.object(assist, "configured_model") as client:
            self.assertIsNone(await assist.prepare_review(None, state))
            job = state.pop("pending")
            self.assertEqual(list(job["reviewers"]), ["evidence-extractor", "sd-result-evaluator"])
            self.assertEqual(job["reviewers"]["evidence-extractor"], lab.digest("review"))
            model.return_value = "other"
            self.assertIn("模型", await assist.confirm_review(None, state, job))
            model.return_value = "local"
            self.details["persona"] = "changed"
            self.assertIn("说明", await assist.confirm_review(None, state, job))
            self.details["persona"] = "review"
            self.catalog.pop(1)
            self.assertIn("专家", await assist.confirm_review(None, state, job))
            self.details["persona"] = "x" * 24001
            self.assertIn("24,000", await assist.prepare_review(None, state))
            self.assertNotIn("pending", state)
            client.assert_not_called()

    async def test_reject_partial_review(self):
        from types import SimpleNamespace
        model = SimpleNamespace(invoke=AsyncMock(return_value=SimpleNamespace(
            content="partial", finish_reason="length"
        )))
        with self.assertRaises(ValueError):
            await assist.invoke(model, "review", {})

    def test_native_preview_keeps_exponents(self):
        from package.plugins.research.extension import review_text
        self.assertEqual(review_text("**结果**：`x**2 + y**2`"), "结果：x**2 + y**2")
        self.assertEqual(review_text("**说明**：内容", 3), "说明：…")


EXPERT_SKILL_BINDINGS = {
    "sd-literature-searcher": "literature-searcher",
    "sd-evidence-extractor": "evidence-extractor",
    "sd-code-engineer": "code-engineer",
    "sd-result-evaluator": "result-evaluator",
    "sd-report-writer": "report-writer",
    "sd-assessment-screener": "assessment-screening",  # 原版别名 builtins.ts:222-224
    "sd-creative-material-design": "creative-material-design",
    "sd-insight-aggregator": "insight-aggregator",
}


class ExpertSkillBindings(unittest.TestCase):
    def _experts_dir(self):
        return setup_sd.PACKAGE / "resources/experts"

    def test_expert_manifest_binds_skill_dirs(self):
        for expert, skill in EXPERT_SKILL_BINDINGS.items():
            manifest = json.loads(
                (self._experts_dir() / expert / "manifest.json").read_text(encoding="utf-8")
            )
            skills = manifest.get("skills")
            self.assertEqual(
                skills, [{"dir": f"./skills/{skill}"}],
                f"{expert} manifest skills 应绑定 {skill}",
            )
            # 模拟宿主 _build_skill_specs / _validate_manifest_import_skill_paths：
            # dir 必须是包相对目录、解析后不越出包根、内有 SKILL.md
            raw = skills[0]["dir"]
            self.assertFalse(Path(raw).is_absolute(), expert + " dir 不得为绝对路径")
            pkg_root = (self._experts_dir() / expert).resolve()
            resolved = (pkg_root / raw).resolve()
            self.assertTrue(
                resolved.is_relative_to(pkg_root), expert + " dir 不得越出包根"
            )
            self.assertTrue(
                (resolved / "SKILL.md").is_file(),
                f"{expert} 绑定目录缺 SKILL.md: {resolved}",
            )

    def test_sd_sciencediscovery_stays_unbound(self):
        manifest = json.loads(
            (self._experts_dir() / "sd-sciencediscovery" / "manifest.json")
            .read_text(encoding="utf-8")
        )
        self.assertEqual(manifest.get("skills"), [])

    def test_expert_skill_copies_match_global(self):
        for expert, skill in EXPERT_SKILL_BINDINGS.items():
            copy = (self._experts_dir() / expert / "skills" / skill / "SKILL.md").read_bytes()
            global_doc = (
                setup_sd.PACKAGE / "resources/skills" / skill / "SKILL.md"
            ).read_bytes()
            self.assertEqual(
                copy, global_doc,
                f"{expert} 包内技能副本应与全局 {skill} 同字节",
            )

    def test_expert_persona_has_loader_instruction(self):
        research_roles = {
            "sd-literature-searcher", "sd-evidence-extractor", "sd-code-engineer",
            "sd-result-evaluator", "sd-report-writer",
        }
        for expert, skill in EXPERT_SKILL_BINDINGS.items():
            persona = "\n".join(
                p.read_text(encoding="utf-8")
                for p in sorted((self._experts_dir() / expert / "persona").glob("*.md"))
            )
            if expert in research_roles:
                self.assertIn(
                    f"Load {skill} through the runtime's supported Skill loader.",
                    persona, expert + " 缺原版 skillLoadingInstructions 指令",
                )
            else:
                self.assertIn(
                    f"Use the {skill} skill", persona, expert + " 缺 Use 指令",
                )

    def test_persona_keeps_legacy_fallback_line(self):
        for expert, skill in EXPERT_SKILL_BINDINGS.items():
            persona = "\n".join(
                p.read_text(encoding="utf-8")
                for p in sorted((self._experts_dir() / expert / "persona").glob("*.md"))
            )
            # 兼容句保留：旧版 sd-<name> 沿用、不绕过停用
            self.assertIn("沿用", persona, expert + " 兼容句应保留")
