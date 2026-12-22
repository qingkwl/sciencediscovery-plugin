"""Result reporting of writable roots (G3).

The original reports the writable roots of every sandboxed launch
(executor.ts:1414: ``[workspaceMount ?? chdir, "/tmp"]`` for bwrap, and the
Seatbelt launch carries the workspace root) out to the execution result.
This plugin's calculation result gains the same field, scoped to what the
profile actually makes writable: the scratch bind (bwrap binds no /tmp
tmpfs — that absence is recorded in D1 四点五), and the scratch subpath allow
for Seatbelt.
"""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from package.plugins.research import computation
from package.plugins.research.sciencediscovery_evolve.vendor.puct import sandbox


class WritableRootsTests(unittest.TestCase):
    def test_writable_roots_reports_scratch_per_backend(self):
        scratch = Path("/tmp/sd-writable-example").resolve()
        bwrap = sandbox.SandboxCapability(backend="bwrap")
        seatbelt = sandbox.SandboxCapability(backend="seatbelt")
        self.assertEqual(sandbox.writable_roots(bwrap, scratch), [str(scratch)])
        self.assertEqual(sandbox.writable_roots(seatbelt, scratch), [str(scratch)])
        # A backend with no isolation claims no writable roots.
        self.assertEqual(sandbox.writable_roots(sandbox.SandboxCapability(backend=None), scratch), [])

    def _run_with(self, backend, argv_and_env):
        stub = sandbox.SandboxCapability(backend=backend)
        import subprocess as _subprocess
        with patch.object(computation.programs, "capability", return_value=stub), \
             patch.object(sandbox, "sandbox_command", return_value=argv_and_env), \
             patch.object(_subprocess, "run") as run:
            completed = _subprocess.CompletedProcess(
                argv_and_env[0], 0,
                stdout=b"2\n", stderr=b"",
            )
            run.return_value = completed
            return computation.run("print(2)")

    def test_computation_run_reports_writable_roots(self):
        result = self._run_with(
            "bwrap",
            (["/usr/bin/true"], {"PATH": "/usr/bin:/bin", "TMPDIR": "/tmp"}),
        )
        self.assertIn("writableRoots", result)
        self.assertEqual(len(result["writableRoots"]), 1)
        self.assertTrue(result["writableRoots"][0].startswith(str(Path(tempfile.gettempdir()))))
        self.assertEqual(result["backend"], "bwrap")

    def test_seatbelt_run_reports_scratch_only(self):
        result = self._run_with(
            "seatbelt", (["/usr/bin/true"], {"PATH": "/usr/bin:/bin"}),
        )
        self.assertEqual(len(result["writableRoots"]), 1)
        self.assertEqual(result["backend"], "seatbelt")


if __name__ == "__main__":
    unittest.main()
