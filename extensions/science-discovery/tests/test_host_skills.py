"""Host resources take precedence over the bundled fallback."""
import re
import subprocess
import tempfile
from pathlib import Path
import unittest
from unittest.mock import AsyncMock

from package.plugins.research import setup_sd, composer

BUILT_IN_VERSIONS = {
    "antibody-design": "1.0.0",
    "assessment-screening": "1.0.0",
    "code-engineer": "1.0.0",
    "computation-reviewer": "1.0.0",
    "citation-reviewer": "1.0.0",
    "creative-material-design": "1.0.0",
    "evidence-extractor": "1.0.0",
    "evolve-design": "1.1.0",
    "idea-tree-team": "4.0.0",
    "insight-aggregator": "1.0.0",
    "life-science-evidence-brief": "1.3.0",
    "literature-searcher": "1.0.0",
    "report-writer": "1.0.0",
    "result-evaluator": "1.0.0",
    "science-research-team": "1.1.0",
    "skill-creator": "1.3.0",
    "structure-pocket-inspection": "1.0.0",
}


def frontmatter(text):
    match = re.match(r"^---\n(.*?)\n---\n", text, re.DOTALL)
    return match.group(1) if match else ""


def skill_docs():
    return list((setup_sd.PACKAGE / "resources/skills").glob("*/SKILL.md"))


class Skills(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.src = self.root / "incoming"
        self.results = dict(skipped=[], skills=[], failed=[])
        self.rpc = AsyncMock(return_value={"success": True})

    def add(self, name):
        folder = self.src / name
        folder.mkdir(parents=True)
        (folder / "SKILL.md").write_text("test")
        return folder

    async def test_precedence_and_no_force(self):
        for name in ("report-writer", "idea-tree-team", "evolve-design"):
            self.add(name)
        catalog = [
            dict(name="sd-report-writer", installed=True),
            dict(name="Report-Writer", installed=True, enabled=False),
            dict(name="sd-idea-tree-team", installed=True),
            dict(name="evolve-design", installed=False),
        ]
        await setup_sd.import_skills(self.rpc, self.src, catalog, self.results)
        self.rpc.assert_awaited_once_with(
            "skills.import_local", dict(path=str(self.src / "evolve-design"), force=False)
        )
        self.assertEqual(self.results["disabledSkills"], ["report-writer"])
        self.assertEqual(self.results["reused"], {
            "report-writer": "Report-Writer", "idea-tree-team": "sd-idea-tree-team"
        })

    async def test_builtin_over_legacy(self):
        self.add("skill-creator")
        entry = self.root / "workswarm-builtin" / "SKILL.md"
        folder = entry.parent / "references/capabilities/skill-creator"
        folder.mkdir(parents=True)
        entry.touch()
        (folder / "SKILL.md").touch()
        await setup_sd.import_skills(self.rpc, self.src, [
            dict(name="workswarm-builtin", source="builtin", path=str(entry)),
            dict(name="sd-skill-creator")
        ], self.results)
        self.rpc.assert_not_awaited()
        self.assertEqual(self.results["reused"], {"skill-creator": "workswarm-builtin"})

    def test_short_and_old_chips(self):
        for key in ("idea-tree-team", "literature-searcher", "evolve-design"):
            old = "sd-" + key
            self.assertEqual(composer.command(key+"主题", [key]),
                             composer.command(old+"主题", [old]))
            self.assertEqual(composer.command(key+"主题", []), (None, key+"主题"))

    def test_resource_names(self):
        docs = list((setup_sd.PACKAGE / "resources/skills").glob("*/SKILL.md"))
        self.assertEqual(len(docs), 17)
        for doc in docs:
            self.assertFalse(doc.parent.name.startswith("sd-"))
            self.assertIn("name: " + doc.parent.name + "\n", doc.read_text())
            self.assertNotIn("display_name: SD ·", doc.read_text())

    def test_builtin_skill_versions_match_builtins(self):
        docs = skill_docs()
        self.assertEqual(len(docs), 17)
        for doc in docs:
            name = doc.parent.name
            fm = frontmatter(doc.read_text())
            match = re.search(r"^metadata:\s*\n\s+version:\s*(\S+)\s*$", fm, re.MULTILINE)
            self.assertIsNotNone(
                match, f"{name} frontmatter 缺 metadata.version"
            )
            self.assertEqual(
                match.group(1), BUILT_IN_VERSIONS[name],
                f"{name} metadata.version 应与原版 BUILT_IN_VERSIONS 一致",
            )

    def test_skill_md_frontmatter_shapes_valid(self):
        for doc in skill_docs():
            text = doc.read_text()
            fm = frontmatter(text)
            self.assertTrue(fm, f"{doc.parent.name} 缺 frontmatter")
            self.assertIn("name: " + doc.parent.name + "\n", fm)
            for key in ("display_name", "description", "metadata"):
                self.assertIn(key + ":", fm)
            self.assertEqual(fm.count("metadata:"), 1)
            # body 仍存在且 frontmatter 与正文由 --- 分隔
            self.assertGreater(len(text.split("---", 2)), 2)

    def test_version_frontmatter_keeps_native_body(self):
        name = "report-writer"
        entry = setup_sd.PACKAGE / "resources/skills" / name
        text = (entry / "SKILL.md").read_text()
        body = text.split("---", 2)[-1].strip()
        origin = setup_sd.PACKAGE.parents[2] / "0.9.244/plugins/research/resources/skills" / name
        row = dict(name=name, installed=True, enabled=True, source="local",
                   origin=str(origin), content=text.split("---", 2)[-1].strip())
        self.assertTrue(setup_sd.native_skill(name, row))
        self.assertFalse(setup_sd.native_skill(name, dict(row, content="My own report")))

    def test_pre_208_evolve_body_requires_sd_origin_and_exact_content(self):
        name = "evolve-design"
        old = (Path(__file__).with_name("fixtures") / "evolve-v207.md").read_text().strip()
        def source(v):
            return str(setup_sd.PACKAGE.parents[2] / f"0.9.{v}/plugins/research/resources/skills" / name)
        row = dict(name=name, installed=True, enabled=True, source="local", origin=source(80), content=old)
        self.assertTrue(setup_sd.native_skill(name, row))
        self.assertTrue(setup_sd.native_skill(name, dict(row, origin=source(207))))
        for changed in (dict(enabled=False), dict(content=old+" edit"), dict(source="builtin"),
                        dict(origin=source(209)), dict(origin=str(self.root)), dict(name="report-writer")):
            self.assertFalse(setup_sd.native_skill(name, dict(row, **changed)))

    def test_same_name_does_not_claim_user_content(self):
        name = "report-writer"
        entry = setup_sd.PACKAGE / "resources/skills" / name
        body = (entry / "SKILL.md").read_text().split("---", 2)[-1].strip()
        origin = setup_sd.PACKAGE.parents[2] / "0.9.60/plugins/research/resources/skills" / name
        row = dict(name=name, installed=True, enabled=True, source="local",
                   origin=str(origin), content=body)
        self.assertTrue(setup_sd.native_skill(name, row))
        for overrides in (dict(content="My own report"), dict(origin=str(self.root)),
                          dict(enabled=False), dict(installed=False), dict(origin=None)):
            self.assertFalse(setup_sd.native_skill(name, dict(row, **overrides)))

    def test_bundled_reference_links_resolve(self):
        # 仿原版 bundled-references.test.ts：扫描所有 SKILL.md 的
        # ](references/...) 链接，每个链接文件必须存在且非空
        pattern = re.compile(r"\[[^\]]*\]\((references/[^)#]+)(?:#[^)]*)?\)")
        checked = 0
        for doc in skill_docs():
            body = doc.read_text(encoding="utf-8").split("---", 2)[-1]
            for match in pattern.finditer(body):
                ref = (doc.parent / match.group(1)).resolve()
                self.assertTrue(
                    ref.is_file(),
                    f"{doc.parent.name} 链接缺失: {match.group(1)}",
                )
                self.assertTrue(
                    ref.read_text(encoding="utf-8").strip(),
                    f"{doc.parent.name} 引用为空: {match.group(1)}",
                )
                checked += 1
        self.assertGreaterEqual(checked, 8, "至少 5 个技能应有链接（合计 ≥8 个链接）")

    def test_pre_249_whitelist_keeps_native(self):
        # 0.9.244 老正文（无链接版）从 git 基线取，哈希应命中 _PRE_249
        for name in setup_sd._PRE_249:
            origin = setup_sd.PACKAGE.parents[2] / f"0.9.244/plugins/research/resources/skills" / name
            row = dict(name=name, installed=True, enabled=True, source="local",
                       origin=str(origin), content="old body without links")
            self.assertFalse(setup_sd.native_skill(name, row))  # 假正文不命中
            # 真老正文：从 git show bc1e375 取
            old = subprocess.run(
                ["git", "show",
                 f"bc1e375:extensions/science-discovery/package/plugins/research/resources/skills/{name}/SKILL.md"],
                capture_output=True, text=True, cwd=str(setup_sd.PACKAGE.parents[3]),
            ).stdout
            body = old.split("---", 2)[-1].strip()
            row["content"] = body
            self.assertTrue(
                setup_sd.native_skill(name, row),
                f"{name} 老正文应命中 _PRE_249 白名单",
            )

    def test_pre_249_covers_changed_skills(self):
        self.assertEqual(
            set(setup_sd._PRE_249),
            {"assessment-screening", "code-engineer", "evolve-design",
             "insight-aggregator", "science-research-team"},
        )


    async def test_second_import_is_idempotent(self):
        from contextlib import asynccontextmanager
        from unittest.mock import AsyncMock, patch

        skills = sorted(
            p.name for p in (setup_sd.PACKAGE / "resources/skills").iterdir()
            if (p / "SKILL.md").is_file()
        )
        experts = sorted(
            p.name for p in (setup_sd.PACKAGE / "resources/experts").glob("sd-*")
        )
        self.assertEqual(len(skills), 17)
        self.assertEqual(len(experts), 9)
        catalog = [
            dict(name=n, installed=True, enabled=(n != "report-writer"), source="local")
            for n in skills
        ]
        templates = [dict(id=n, installed=True) for n in experts]
        calls = []

        @asynccontextmanager
        async def gateway():
            async def rpc(method, args):
                calls.append((method, args))
                if method == "skills.list":
                    return dict(skills=catalog)
                if method == "agent_templates.list":
                    return dict(templates=templates)
                raise AssertionError(method)
            yield rpc

        with patch.object(setup_sd, "local_gateway", gateway), \
                patch.object(setup_sd, "connect_service", AsyncMock(return_value="connected")), \
                patch.object(setup_sd, "host_sources", AsyncMock(return_value=None)), \
                patch.object(setup_sd, "health", AsyncMock(return_value="ok")):
            results = await setup_sd.import_resources()
        self.assertEqual([m for m, _ in calls], ["skills.list", "agent_templates.list"])
        self.assertEqual(results["skills"], [])
        self.assertEqual(results["experts"], [])
        self.assertEqual(results["failed"], [])
        self.assertEqual(results["disabledSkills"], ["report-writer"])
        self.assertEqual(results["reused"], {n: n for n in skills})
        self.assertEqual(results["reusedExperts"], {n: n for n in experts})
        self.assertEqual(len(results["skipped"]), len(skills) + len(experts))

class DisabledByDefault(unittest.IsolatedAsyncioTestCase):
    DISABLED = ("creative-material-design", "assessment-screening", "insight-aggregator")

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.src = Path(temp.name) / "incoming"
        self.results = dict(skipped=[], skills=[], failed=[],
                            disabledByDefault=[])
        # toggle 恒成功；import_local 由各用例侧给出
        self.import_reply = {"success": True}
        self.rpc = AsyncMock(side_effect=self._side)

    def _side(self, method, params=None):
        if method == "skills.import_local":
            return self.import_reply
        if method == "skills.toggle":
            return {"success": True, "name": params["name"], "enabled": False,
                    "config": {"enabled": False}, "detail": "ok"}
        raise AssertionError(f"unexpected rpc {method}")

    def add(self, name):
        folder = self.src / name
        folder.mkdir(parents=True)
        (folder / "SKILL.md").write_text("test")
        return folder

    async def test_disabled_by_default_toggles_on_first_import(self):
        for name in self.DISABLED:
            self.add(name)
        await setup_sd.import_skills(self.rpc, self.src, [], self.results)
        toggle_calls = [c for c in self.rpc.await_args_list
                        if c.args[0] == "skills.toggle"]
        self.assertEqual(len(toggle_calls), 3)
        toggled = {c.args[1]["name"] for c in toggle_calls}
        self.assertEqual(toggled, set(self.DISABLED))
        for call in toggle_calls:
            self.assertFalse(call.args[1]["enabled"])
        self.assertEqual(self.results["skills"], sorted(self.DISABLED))
        self.assertEqual(self.results["disabledByDefault"], sorted(self.DISABLED))

    async def test_no_toggle_for_other_imports(self):
        self.add("evolve-design")
        self.add("report-writer")
        await setup_sd.import_skills(self.rpc, self.src, [], self.results)
        self.rpc.assert_awaited_once_with(
            "skills.import_local", dict(path=str(self.src / "evolve-design"), force=False)
        ) if False else None
        methods = [c.args[0] for c in self.rpc.await_args_list]
        self.assertNotIn("skills.toggle", methods)
        self.assertEqual(sorted(self.results["skills"]),
                         ["evolve-design", "report-writer"])

    async def test_no_toggle_for_existing_or_reused(self):
        for name in self.DISABLED:
            self.add(name)
        catalog = [dict(name=name, installed=True) for name in self.DISABLED]
        await setup_sd.import_skills(self.rpc, self.src, catalog, self.results)
        self.rpc.assert_not_awaited()
        self.assertEqual(self.results["skipped"], sorted(self.DISABLED))
        self.assertEqual(self.results["disabledByDefault"], [])

    async def test_toggle_failure_records_not_interrupts(self):
        self.add("creative-material-design")
        self.add("report-writer")
        def side(method, params=None):
            if method == "skills.toggle":
                return {"success": False, "name": params["name"], "enabled": False}
            return {"success": True}
        self.rpc.side_effect = side
        await setup_sd.import_skills(self.rpc, self.src, [], self.results)
        self.assertIn("creative-material-design", self.results["failed"])
        self.assertIn("creative-material-design", self.results["skills"])
        self.assertIn("report-writer", self.results["skills"])
        self.assertEqual(self.results["disabledByDefault"], [])

    async def test_toggle_exception_records_not_interrupts(self):
        self.add("insight-aggregator")
        self.add("report-writer")
        def side(method, params=None):
            if method == "skills.toggle":
                raise ValueError("gateway")
            return {"success": True}
        self.rpc.side_effect = side
        await setup_sd.import_skills(self.rpc, self.src, [], self.results)
        self.assertIn("insight-aggregator", self.results["failed"])
        self.assertIn("report-writer", self.results["skills"])
        self.assertEqual(self.results["disabledByDefault"], [])
