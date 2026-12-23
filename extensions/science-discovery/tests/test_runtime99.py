"""Regression cases for the WorkSwarm-managed MCP adapters."""

import asyncio, json, os, re, sys, tempfile, time, unittest, zipfile
from pathlib import Path
from unittest.mock import patch, AsyncMock
from types import SimpleNamespace

base = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(base))
from package.plugins.research import (
    setup_sd as sd,
    runtime_client,
    experiment,
    programs,
    composer,
    memory,
)


class Cases(unittest.IsolatedAsyncioTestCase):
    async def test_integrity(self):
        version = json.loads(
            (base / "package" / "manifest.json").read_text(encoding="utf-8")
        )["package"]["version"]
        with zipfile.ZipFile(base / f"ScienceDiscovery-{version}.zip") as z:
            self.assertIsNone(z.testzip())
            assets = [i for i in z.infolist() if i.filename.startswith("plugins/research/assets/")]
            self.assertTrue(any("molstar-" in i.filename for i in assets))
            for asset in assets:
                self.assertLessEqual(asset.file_size, 1024 * 1024, asset.filename)
            self.assertEqual(
                json.loads(z.read("manifest.json"))["package_type"], "extension"
            )
            self.assertEqual(
                len(
                    [
                        s
                        for s in z.namelist()
                        if s.endswith("/SKILL.md") and "/experts/" not in s
                    ]
                ),
                17,
            )
            self.assertEqual(
                len(
                    [
                        s
                        for s in z.namelist()
                        if "/experts/" in s and s.endswith("/SKILL.md")
                    ]
                ),
                8,
            )
            self.assertEqual(
                len(
                    [
                        s
                        for s in z.namelist()
                        if "/experts/" in s and s.endswith("/manifest.json")
                    ]
                ),
                9,
            )
            for name in z.namelist():
                self.assertNotRegex(
                    z.read(name), rb"sk-[\w-]{25,}|/workspace/(?:scratch|SD-|shared/)"
                )
            self.assertIn(
                "plugins/research/engine_lib/agentdescent/domains/router.py",
                z.namelist(),
            )

    async def test_manifest_uses_composer_choice_or_explicit_override(self):
        from package.plugins.research import extension as ui

        async def read_file(path):
            return dict(file=dict(content=(base / "examples/project" / path).read_text()))

        ops = SimpleNamespace(session=SimpleNamespace(read_file=read_file))
        for msg, expected in [
            ("实验清单：experiment.json", "openevolve"),
            ("experiment.json", "openevolve"),
            ("Evolve：--algorithm puct experiment.json", "puct"),
        ]:
            state = ui.unpack(SimpleNamespace(exists=False))
            ui.update(state, "pick_evolve", None)
            self.assertTrue(ui.update(state, "ed_algorithm", "openevolve"))
            self.assertTrue(ui.update(state, "ed_confirm", "auto"))
            self.assertNotIn("design", state)
            self.assertTrue(await experiment.message(state, msg, [], ops))
            self.assertEqual(state["design"]["algorithm"], expected)
            self.assertFalse(state["design"]["auto"])
            self.assertNotIn("next_auto", state)
            self.assertFalse(ui.update(state, "ed_confirm", "auto"))
            self.assertFalse(ui.update(state, "ed_algorithm", "puct"))

    async def test_confirmation_is_a_choice_not_an_empty_experiment(self):
        from package.plugins.research import extension as ui

        for leave in (False, True):
            state = ui.unpack(SimpleNamespace(exists=False))
            self.assertFalse(ui.update(state, "ed_confirm", "auto"))
            ui.update(state, "pick_evolve", None)
            self.assertFalse(ui.update(state, "ed_confirm", "unknown"))
            self.assertTrue(ui.update(state, "ed_confirm", "auto"))
            self.assertNotIn("design", state)
            self.assertIn("消耗模型额度", str(ui.composer_controls(state)))
            if leave:
                ui.update(state, "pick_off", None)
                ui.update(state, "pick_evolve", None)
                self.assertNotIn("消耗模型额度", str(ui.composer_controls(state)))
            await experiment.message(state, "改写摘要|原文", [], None)
            self.assertEqual(state["design"]["auto"], not leave)
            self.assertNotIn("next_auto", state)

    async def test_frozen(self):
        async def read_file(path):
            src = (base / "examples/project" / path).read_text()
            return dict(file=dict(content=src + extra))

        extra = ""
        ops = SimpleNamespace(session=SimpleNamespace(read_file=read_file))
        state = dict(mode="off", active=0, branches=[dict(name="城市", notes=[])])
        await experiment.message(
            state, "/evolve-design --no-confirm experiment.json", [], ops
        )
        d = state["design"]
        self.assertFalse(d["auto"])
        self.assertEqual(d["kind"], "program")
        extra = "\n"
        with self.assertRaises(programs.ExperimentError):
            await programs.frozen(ops, d)

    def test_paths(self):
        for bad in (
            "/tmp/n.py",
            "../escape.py",
            "C:\\bad.py",
            "a/../x.py",
            "b//a.py",
            ".env.py",
            "foo.sh",
        ):
            with self.assertRaises(programs.ExperimentError):
                programs.path(bad, ".py")

    async def test_disabled(self):
        async def rpc(method, args):
            if method == "mcp.list":
                self.assertEqual(args["filter"], "local")
                return dict(items=[dict(name="sdresearch")])
            self.assertEqual(method, "mcp.show")
            return dict(item=dict(connection_state="disabled"))

        self.assertFalse(await sd.ready_server(rpc, "sdresearch"))

    async def test_wrong_owner(self):
        async def rpc(method, args):
            if method == "mcp.list":
                return dict(items=[dict(name=sd.SERVER, connection_state="connected")])
            self.assertEqual(method, "mcp.show")
            return dict(
                item=dict(
                    args=["-I", "/tmp/test.py"],
                    command=sys.executable,
                    transport="stdio",
                )
            )

        with self.assertRaises(ValueError):
            await sd.ensure_literature(rpc)

    async def test_ticket_cleanup(self):
        with (
            tempfile.TemporaryDirectory() as work,
            patch.object(sd, "STATE_DIR", Path(work)),
            patch.object(sd, "ready_server", AsyncMock(return_value=True)),
        ):

            async def rpc(method, args):
                t = args["arguments"]["ticket"]
                self.assertRegex(t, "^[0-9a-f]{48}$")
                p = Path(work, "jobs", runtime_client.engines.VERSION, t)
                self.assertEqual(p.stat().st_mode & 0o777, 0o600)
                self.assertNotIn("private", str(args))
                raise RuntimeError("no response")

            with self.assertRaises(RuntimeError):
                await runtime_client.submit(rpc, "memory_graph", {"private": True})
            self.assertFalse(list(Path(work, "jobs", runtime_client.engines.VERSION).iterdir()))

    def test_literature_commands(self):
        for k in (
            "arxiv",
            "arxivid",
            "openalex",
            "crossref",
            "pubmed",
            "doi",
            "europepmc",
            "all",
        ):
            self.assertEqual(
                composer.bibliography("查文献 " + k + "：heat"), (k, "heat")
            )
        self.assertEqual(composer.bibliography("查文献：heat"), ("all", "heat"))

    def test_no_direct(self):
        from package.plugins.research.sciencediscovery_evolve.vendor.puct import sandbox

        with patch.object(
            sandbox,
            "detect_local_capability",
            return_value=sandbox.SandboxCapability(backend="direct"),
        ):
            with self.assertRaises(programs.ExperimentError):
                programs.capability()
