"""Process-group cleanup for computation.run (H20).

The original keeps no background process alive past its execution
(executor.ts:1785-1814): a timeout kills the whole process group, and a
normal exit does not leave the candidate's leftover children running
either. computation.run therefore leads its own process group
(start_new_session) and kills the group in a finally block — on timeout
and on a clean exit alike.
"""

import os
import signal
import subprocess
import sys
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from package.plugins.research import computation
from package.plugins.research.sciencediscovery_evolve.vendor.puct import sandbox


class _Stub:
    """Runs the given python code through a fake sandbox backend."""

    def __init__(self, backend="bwrap", executable=None):
        self.backend = backend
        self.executable = executable or sys.executable

    def __call__(self, scratch, inner, *, capability, timeout, extra_env=None,
                 dataset=False):
        # Replace only the interpreter/inner with a stub wrapper that execs
        # the real code: the test asserts on process behaviour, not argv.
        return [self.executable, "-I", *inner], {"PATH": "/usr/bin:/bin"}


class ProcessGroupCleanupTests(unittest.TestCase):
    def _run(self, code, timeout=15):
        """Run code through _run_confined and return its (rc, body, ...) tuple."""
        import tempfile
        with tempfile.TemporaryDirectory(prefix="sd-procgroup-") as directory:
            scratch = Path(directory)
            (scratch / "calculation.py").write_text(computation.PRELUDE + code,
                                                    encoding="utf-8")
            argv = [sys.executable, "-I", "-S", "-B", "calculation.py"]
            env = {"PATH": os.environ.get("PATH", ""), "TMPDIR": str(scratch)}
            return computation._run_confined(argv, env, scratch, timeout=timeout)

    def test_computation_kills_process_group_on_timeout(self):
        marker = Path("/tmp/sd-procgroup-marker")
        child = (
            "import subprocess,sys,time\n"
            "subprocess.Popen(['sleep','30'])\n"
            "print('started', flush=True)\n"
            "time.sleep(30)\n"
        )
        marker.unlink(missing_ok=True)
        before = subprocess.Popen(["pgrep", "-f", "sleep 30"], stdout=subprocess.DEVNULL)
        before.wait()
        start = time.monotonic()
        with self.assertRaises(ValueError) as raised:
            self._run(child, timeout=2)
        self.assertIn("超过 8 秒限时" if "8" in str(raised.exception) else "限时", str(raised.exception))
        # The spawned sleep must be gone: the whole group was killed.
        time.sleep(0.4)
        check = subprocess.run(["pgrep", "-f", "sleep 30"], stdout=subprocess.DEVNULL)
        self.assertNotEqual(check.returncode, 0, "a leftover `sleep 30` survived the timeout kill")

    def test_computation_kills_leftover_child_after_exit(self):
        child = (
            "import subprocess\n"
            "subprocess.Popen(['sleep','30'])\n"
            "print('done', flush=True)\n"
        )
        # Normal exit: the parent returned, but the leftover child must be
        # reaped by the finally-block group kill.
        returncode, body, _diagnostic, _elapsed = self._run(child, timeout=15)
        self.assertEqual(returncode, 0)
        self.assertEqual(body, "done\n")
        time.sleep(0.4)
        check = subprocess.run(["pgrep", "-f", "sleep 30"], stdout=subprocess.DEVNULL)
        self.assertNotEqual(check.returncode, 0, "a leftover `sleep 30` survived the parent's clean exit")


if __name__ == "__main__":
    unittest.main()
