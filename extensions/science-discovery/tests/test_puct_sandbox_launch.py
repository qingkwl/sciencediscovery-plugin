"""Bubblewrap launch arguments and computation wiring.

The launcher follows the original Runner's argument order
(services/runner/src/executor.ts:1378-1412) with three deliberate absences
recorded in design/D1_沙箱探测与执行清理补齐.md (提交 4 实现备注):
  * no ``--seccomp 3``: the plugin carries no seccomp filter (D3 G13/G14);
  * no ``--tmpfs /tmp``: it would hide host paths under /tmp (sandbox.py);
  * no ``--new-session``: the original filters it out whenever the child
    leads its own process group (executor.ts:1898-1899), and every plugin
    bwrap caller starts a new session.
"""

import shlex
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from package.plugins.research import computation
from package.plugins.research.sciencediscovery_evolve.vendor.puct import sandbox


class _Workspace(unittest.TestCase):
    def setUp(self):
        self._dir = tempfile.TemporaryDirectory(prefix="sd-sandbox-launch-")
        self.workspace = Path(self._dir.name).resolve()
        self.scratch = self.workspace / "scratch"
        self.scratch.mkdir()

    def tearDown(self):
        self._dir.cleanup()

    def capability(self, **overrides):
        values = dict(
            backend="bwrap",
            bwrap_path="/usr/bin/bwrap",
            disable_userns=True,
            proc_mode="proc",
            reason="supported",
        )
        values.update(overrides)
        return sandbox.SandboxCapability(**values)

    def write_executable(self, path, script):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(script, encoding="utf-8")
        path.chmod(path.stat().st_mode | stat.S_IEXEC)
        return str(path)

    @staticmethod
    def triples(argv, flag):
        return [
            (argv[i], argv[i + 1], argv[i + 2])
            for i in range(len(argv) - 2)
            if argv[i] == flag
        ]


class BwrapLaunchArgumentsTests(_Workspace):
    def test_bwrap_argv_matches_upstream(self):
        argv, env = sandbox.sandbox_command(
            self.scratch, ["script.py"], capability=self.capability(), timeout=8,
        )
        self.assertEqual(argv[0], "/usr/bin/bwrap")
        prefix = [
            "--die-with-parent", "--unshare-all", "--unshare-user", "--disable-userns",
            "--cap-drop", "ALL",
            "--ro-bind", "/usr", "/usr",
            "--symlink", "usr/bin", "/bin",
            "--symlink", "usr/lib", "/lib",
            "--symlink", "usr/lib64", "/lib64",
            "--proc", "/proc",
            "--dev", "/dev",
        ]
        self.assertEqual(argv[1:1 + len(prefix)], prefix)
        self.assertLess(argv.index("--unshare-user"), argv.index("--disable-userns"))

        # Between --dev and the workspace bind: two /etc compatibility files
        # and the interpreter roots, all read-only.
        device = argv.index("--dev", 1)
        bind = argv.index("--bind", device)
        roots_section = argv[device + 2:bind]
        self.assertEqual(len(roots_section) % 3, 0)
        tries = self.triples(roots_section, "--ro-bind-try")
        self.assertEqual(len(tries) * 3, len(roots_section))
        self.assertIn(("--ro-bind-try", "/etc/ld.so.cache", "/etc/ld.so.cache"), tries)
        self.assertIn(("--ro-bind-try", "/etc/alternatives", "/etc/alternatives"), tries)
        for root in sandbox._python_roots():
            self.assertIn(("--ro-bind-try", root, root), tries)

        self.assertEqual(
            argv[bind:bind + 6],
            ["--bind", str(self.scratch), str(self.scratch),
             "--chdir", str(self.scratch), "--clearenv"],
        )
        # Environment is delivered only through --setenv after --clearenv, and
        # mirrors the dict returned to the caller.
        setenv_part = argv[bind + 6:-3]
        self.assertEqual(len(setenv_part) % 3, 0)
        pairs = self.triples(setenv_part, "--setenv")
        self.assertEqual(len(pairs) * 3, len(setenv_part))
        delivered = {name: value for _, name, value in pairs}
        self.assertEqual(delivered, env)
        self.assertEqual(delivered["TMPDIR"], str(self.scratch))
        self.assertEqual(delivered["PATH"], "/usr/bin:/bin")
        self.assertEqual(delivered["OPENBLAS_NUM_THREADS"], "1")
        self.assertEqual(argv[-3:], [sys.executable, "-I", "script.py"])

        # Deliberate absences (see module docstring) and no whole-root bind.
        for absent in ("--new-session", "--seccomp", "--tmpfs", "--unshare-net"):
            self.assertNotIn(absent, argv)
        self.assertNotIn(("--ro-bind", "/", "/"), self.triples(argv, "--ro-bind"))

    def test_bwrap_argv_proc_bind_uses_ro_bind(self):
        argv, _ = sandbox.sandbox_command(
            self.scratch, ["script.py"],
            capability=self.capability(proc_mode="bind"), timeout=8,
        )
        self.assertNotIn("--proc", argv)
        self.assertIn(("--ro-bind", "/proc", "/proc"), self.triples(argv, "--ro-bind"))
        fresh, _ = sandbox.sandbox_command(
            self.scratch, ["script.py"], capability=self.capability(proc_mode="proc"), timeout=8,
        )
        def strip(items):
            # Replace the three-token proc mount (`--proc /proc` or
            # `--ro-bind /proc /proc`) with one placeholder, leaving every
            # other argument (including --ro-bind /usr /usr) in place.
            out, index = [], 0
            while index < len(items):
                if items[index:index + 2] in (["--proc", "/proc"], ["--ro-bind", "/proc"]):
                    out.append("@proc@")
                    index += 3 if items[index] == "--ro-bind" else 2
                else:
                    out.append(items[index])
                    index += 1
            return out
        self.assertEqual(strip(argv), strip(fresh))

    def test_bwrap_argv_userns_omitted_without_losing_unshare_user(self):
        hardened, _ = sandbox.sandbox_command(
            self.scratch, ["script.py"], capability=self.capability(disable_userns=True), timeout=8,
        )
        degraded, _ = sandbox.sandbox_command(
            self.scratch, ["script.py"], capability=self.capability(disable_userns=False), timeout=8,
        )
        self.assertNotIn("--disable-userns", degraded)
        # Upstream keeps --unshare-user even when --disable-userns is refused:
        # only the nested-userns switch is dropped, isolation is not weakened.
        self.assertIn("--unshare-user", degraded)
        self.assertIn("--unshare-all", degraded)
        self.assertEqual([a for a in hardened if a != "--disable-userns"], degraded)

    def test_bwrap_argv_binds_absolute_inner_program_read_only(self):
        runner = self.workspace / "plugin" / "vendor" / "runner.py"
        runner.parent.mkdir(parents=True, exist_ok=True)
        runner.write_text("print(1)\n", encoding="utf-8")
        argv, _ = sandbox.sandbox_command(
            self.scratch, [str(runner), "arg"], capability=self.capability(), timeout=8,
        )
        binds = self.triples(argv, "--ro-bind")
        self.assertIn(("--ro-bind", str(runner.parent), str(runner.parent)), binds)
        # The runner bind sits before the scratch bind and the interpreter, so
        # the scratch directory's own --bind/--chdir stay last.
        self.assertLess(
            argv.index(str(runner.parent)), argv.index("--chdir"),
        )
        self.assertLess(
            argv.index(str(runner.parent)), argv.index(sys.executable),
        )
        self.assertEqual(argv[-4:], [sys.executable, "-I", str(runner), "arg"])

    def test_computation_run_under_bwrap_stub(self):
        log = self.workspace / "args.log"
        stub = self.write_executable(
            self.workspace / "bwrap-stub",
            f"#!/bin/sh\nprintf '%s\\n' \"$@\" > {shlex.quote(str(log))}\necho 5\n",
        )
        cap = self.capability(bwrap_path=stub)
        with patch.object(computation.programs, "capability", return_value=cap):
            result = computation.run("print(5)")
        self.assertEqual(result["stdout"], "5\n")
        self.assertEqual(result["backend"], "bwrap")
        invoked = log.read_text(encoding="utf-8").splitlines()
        self.assertIn("--unshare-all", invoked)
        self.assertNotIn("--unshare-net", invoked)
        for duplicate in ("--unshare-pid", "--unshare-ipc", "--unshare-uts"):
            self.assertNotIn(duplicate, invoked)
        self.assertIn(("--ro-bind", "/usr", "/usr"), self.triples(invoked, "--ro-bind"))
        self.assertNotIn(("--ro-bind", "/", "/"), self.triples(invoked, "--ro-bind"))
        scratch = Path(invoked[invoked.index("--chdir") + 1])
        self.assertEqual(invoked[invoked.index("--bind") + 1], str(scratch))
        self.assertEqual(
            invoked[-5:], [sys.executable, "-I", "-S", "-B", "calculation.py"],
        )


if __name__ == "__main__":
    unittest.main()
