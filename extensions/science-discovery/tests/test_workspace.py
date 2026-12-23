from pathlib import Path
import sys, unittest, json
from types import SimpleNamespace
from unittest.mock import patch, AsyncMock

base = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(base))
from package.plugins.research import (
    artifacts,
    computation,
    programs,
    prompt_sd,
    setup_sd,
    extension,
)


class Workspace(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.body = (base / "examples/water.pdb").read_text()
        self.state = dict(
            mode="analysis", active=0, branches=[dict(name="Q", notes=[])]
        )

    def test_extract(self):
        files = artifacts.extract("参考\n```pdb\n" + self.body + "```\n")
        self.assertEqual(len(files), 1)
        self.assertEqual(files[0]["atoms"], 3)
        self.assertEqual(files[0]["body"], self.body)
        self.assertIsNone(artifacts.pdb(self.body.replace("0.757", "  nan")))
        self.assertIsNone(artifacts.pdb("HETATM    1  O\nEND"))
        self.assertEqual(artifacts.extract("```python\nprint(7)"), [])

    def test_attach(self):
        tool = SimpleNamespace(
            tool_name="write_file",
            arguments=json.dumps(dict(file_path="../x/y.pdb", content=self.body)),
        )
        file = artifacts.proposed(tool)
        self.assertEqual(file["name"], "y.pdb")
        for _ in range(2):
            artifacts.save(self.state, "t", "r", [file])
        self.assertEqual(len(artifacts.for_reply(self.state, "r")), 1)
        self.assertFalse(artifacts.for_reply(self.state, "other"))
        self.assertEqual(self.state["versions"][0]["file"], "y.pdb")

    def test_scope(self):
        for name in ("write_file", "edit_file", "bash", "read_file"):
            self.assertTrue(
                extension.permitted(SimpleNamespace(tool_name=name), self.state)
            )
        for name in ("delegate", "mcp_unknown_upload", "dynamic_shell"):
            self.assertFalse(
                extension.permitted(SimpleNamespace(tool_name=name), self.state)
            )

    async def test_host_veto(self):
        obj = extension.Research()
        handler = AsyncMock(return_value=extension.ToolCheckOutput("deny", "host"))
        ops = SimpleNamespace(
            session_context=SimpleNamespace(session_id="s", metadata={})
        )
        for name in ("write_file", "edit_file", "bash"):
            ev = SimpleNamespace(event_input=SimpleNamespace(tool_name=name))
            out = await obj.check(ev, ops, handler)
            self.assertEqual((out.decision, out.reason), ("deny", "host"))
        self.assertEqual(handler.await_count, 3)

    def test_numeric(self):
        try:
            programs.capability()
        except programs.ExperimentError:
            self.skipTest("isolation unavailable")
        result = computation.run("import statistics\nprint(statistics.mean([2,4,9]))")
        self.assertEqual(result["stdout"], "5\n")
        self.assertEqual(
            computation.run("print(" + repr(self.body.strip()) + ")")["file"]["atoms"],
            3,
        )

    def test_constraints(self):
        for code in (
            "import os",
            'open("s")',
            "import subprocess",
            'eval("1")',
            "foo.__class__",
            "from math import *",
        ):
            with self.assertRaises(ValueError):
                computation.check(code)
        with (
            patch.object(
                programs, "capability", side_effect=programs.ExperimentError("missing")
            ),
            patch("subprocess.run") as run,
        ):
            with self.assertRaises(programs.ExperimentError):
                computation.run("print(1)")
            run.assert_not_called()

    def test_numbers(self):
        self.state["versions"] = [
            dict(
                id=4, branch=0, calculation=dict(stdout="平均值 = 5\nUNTRUSTED text 3")
            )
        ]
        self.assertIn("平均值 = 5", prompt_sd.numeric_record(self.state))
        self.assertNotIn("UNTRUSTED", prompt_sd.numeric_record(self.state))
        self.state["active"] = 1
        self.assertFalse(prompt_sd.numeric_record(self.state))

    def test_upgrade(self):
        pkg = Path("/tmp/science.discovery.native/0.9.261/plugins/research")
        script = pkg / "literature/server.py"
        with patch.object(setup_sd, "SCRIPT", script):
            for file in (script, pkg / "runtime_server.py", pkg / "sources_server.py"):
                details = dict(
                    transport="stdio",
                    command=sys.executable,
                    args=["-I", str(file).replace("0.9.261", "0.9.9")],
                )
                self.assertTrue(setup_sd.owned_prior(details, file))
                self.assertFalse(
                    setup_sd.owned_prior(dict(details, enabled=False), file)
                )
                self.assertFalse(
                    setup_sd.owned_prior(dict(details, env=dict(CUSTOM="1")), file)
                )
                self.assertFalse(
                    setup_sd.owned_prior(
                        dict(details, args=["-I", "/tmp/other.py"]), file
                    )
                )
