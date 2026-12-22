"""Sandbox capability detection: bwrap probe semantics ported from the original SD.

The stub scripts model the environments bubblewrap actually refuses on:
Docker's readonlyPaths/maskedPaths (no fresh procfs) and a read-only /proc/sys
(no --disable-userns). Cases follow packages/sandbox-capability/src/index.test.ts.
"""

import os
import stat
import tempfile
import unittest
from pathlib import Path

from package.plugins.research.sciencediscovery_evolve.vendor.puct import sandbox

PROC_EPERM = "bwrap: Can't mount proc on /newroot/proc: Operation not permitted"
USERNS_EROFS = "bwrap: cannot open /proc/sys/user/max_user_namespaces: Read-only file system"
UNKNOWN_OPTION = "bwrap: Unknown option --disable-userns"


def shell_quote(value):
    return "'" + value.replace("'", "'\\''") + "'"


def stub_rejecting(rejects):
    """A bwrap stand-in that fails whenever the command line contains any of the rejected args."""
    lines = ["#!/bin/sh", 'for candidate in "$@"; do', "  :"]
    for argument, failure in rejects:
        lines += [
            f'  if [ "$candidate" = "{argument}" ]; then',
            f"    echo {shell_quote(failure)} >&2",
            "    exit 1",
            "  fi",
        ]
    lines += ["done", "exit 0", ""]
    return "\n".join(lines)


class _StubMixin:
    def setUp(self):
        self._workspace = tempfile.TemporaryDirectory(prefix="sd-sandbox-probe-")
        self.workspace = Path(self._workspace.name)

    def tearDown(self):
        self._workspace.cleanup()

    def write_stub(self, name, script):
        path = self.workspace / name
        path.write_text(script, encoding="utf-8")
        path.chmod(path.stat().st_mode | stat.S_IEXEC)
        return str(path)


class BwrapProbeTests(_StubMixin, unittest.TestCase):
    def setUp(self):
        super().setUp()
        sandbox.reset_capability_cache()

    def test_probe_proc_mode_fresh_ok(self):
        stub = self.write_stub("bwrap-ok", "#!/bin/sh\nexit 0\n")
        cap = sandbox.detect_bwrap_capability(stub)
        self.assertEqual(cap.backend, "bwrap")
        self.assertEqual(cap.proc_mode, "proc")
        self.assertFalse(cap.proc_fallback)
        self.assertEqual(cap.proc_detail, "")
        self.assertTrue(cap.disable_userns)
        self.assertEqual(cap.reason, "supported")
        self.assertTrue(cap.available)

    def test_probe_proc_mode_fallback_to_bind(self):
        stub = self.write_stub(
            "bwrap-proc-eperm", stub_rejecting([("--proc", PROC_EPERM)]),
        )
        cap = sandbox.detect_bwrap_capability(stub)
        self.assertEqual(cap.proc_mode, "bind")
        self.assertTrue(cap.proc_fallback)
        self.assertIn("Can't mount proc", cap.proc_detail)
        self.assertTrue(cap.disable_userns)
        self.assertEqual(cap.reason, "supported")
        self.assertEqual(cap.backend, "bwrap")
        self.assertEqual(
            sandbox.proc_mount_arguments("bind"), ["--ro-bind", "/proc", "/proc"],
        )
        self.assertEqual(sandbox.proc_mount_arguments("proc"), ["--proc", "/proc"])

    def test_probe_proc_mode_both_fail(self):
        stub = self.write_stub(
            "bwrap-broken",
            "#!/bin/sh\necho 'bwrap: No permissions to creating new namespace' >&2\nexit 1\n",
        )
        cap = sandbox.detect_bwrap_capability(stub)
        self.assertFalse(cap.available)
        self.assertIsNone(cap.backend)
        self.assertFalse(cap.disable_userns)
        self.assertFalse(cap.proc_fallback)
        self.assertEqual(cap.reason, "sandbox-unusable")
        self.assertIn("new namespace", cap.detail)

    def test_probe_disable_userns_supported(self):
        log = self.workspace / "args.log"
        stub = self.write_stub(
            "bwrap-args",
            f"#!/bin/sh\nprintf '%s\\n' \"$@\" >> {shell_quote(str(log))}\nexit 0\n",
        )
        sandbox.detect_bwrap_capability(stub)
        calls = log.read_text(encoding="utf-8").split("\n")
        # Two probes: baseline on the fresh procfs, then the hardened one.
        self.assertIn("--disable-userns", calls)
        self.assertIn("--unshare-user", calls)
        self.assertIn("--proc", calls)

    def test_probe_disable_userns_option_unknown(self):
        stub = self.write_stub(
            "bwrap-old", stub_rejecting([("--disable-userns", UNKNOWN_OPTION)]),
        )
        cap = sandbox.detect_bwrap_capability(stub)
        self.assertFalse(cap.disable_userns)
        self.assertEqual(cap.reason, "option-unknown")
        self.assertEqual(cap.proc_mode, "proc")
        self.assertEqual(cap.backend, "bwrap")

    def test_probe_disable_userns_option_rejected(self):
        stub = self.write_stub(
            "bwrap-userns-only", stub_rejecting([("--disable-userns", USERNS_EROFS)]),
        )
        cap = sandbox.detect_bwrap_capability(stub)
        self.assertEqual(cap.proc_mode, "proc")
        self.assertFalse(cap.proc_fallback)
        self.assertFalse(cap.disable_userns)
        self.assertEqual(cap.reason, "option-rejected")
        self.assertEqual(cap.backend, "bwrap")

    def test_probe_both_degradations_independent(self):
        stub = self.write_stub(
            "bwrap-proc-and-userns",
            stub_rejecting([("--proc", PROC_EPERM), ("--disable-userns", USERNS_EROFS)]),
        )
        cap = sandbox.detect_bwrap_capability(stub)
        self.assertEqual(cap.proc_mode, "bind")
        self.assertTrue(cap.proc_fallback)
        self.assertIn("Can't mount proc", cap.proc_detail)
        self.assertFalse(cap.disable_userns)
        self.assertEqual(cap.reason, "option-rejected")
        self.assertIn("max_user_namespaces: Read-only file system", cap.detail)
        self.assertEqual(cap.backend, "bwrap")

    def test_probe_arguments_match_upstream(self):
        hardened = sandbox.sandbox_probe_arguments(disable_userns=True, proc_mode="proc")
        baseline = sandbox.sandbox_probe_arguments(disable_userns=False, proc_mode="proc")
        self.assertIn("--disable-userns", hardened)
        self.assertNotIn("--disable-userns", baseline)
        self.assertEqual(
            [a for a in hardened if a != "--disable-userns"], baseline,
        )
        bound = sandbox.sandbox_probe_arguments(disable_userns=False, proc_mode="bind")
        self.assertIn("--proc", baseline)
        self.assertNotIn("--proc", bound)
        self.assertIn("--ro-bind /proc /proc", " ".join(bound))
        self.assertIn("--unshare-user", baseline)
        self.assertIn("--unshare-all", baseline)

    def test_probe_timeout_and_stderr_last_line(self):
        self.assertEqual(sandbox.SANDBOX_PROBE_TIMEOUT_S, 15.0)
        stub = self.write_stub(
            "bwrap-lines",
            "#!/bin/sh\necho 'first line' >&2\necho '  ' >&2\necho 'last failure line' >&2\nexit 1\n",
        )
        cap = sandbox.detect_bwrap_capability(stub)
        self.assertEqual(cap.detail, "last failure line")
        slow = self.write_stub("bwrap-slow", "#!/bin/sh\nsleep 5\nexit 0\n")
        cap = sandbox.detect_bwrap_capability(slow, timeout=0.3)
        self.assertFalse(cap.available)
        self.assertEqual(cap.reason, "sandbox-unusable")

    def test_probe_runs_once_per_binary(self):
        log = self.workspace / "calls.log"
        stub = self.write_stub(
            "bwrap-counted",
            f"#!/bin/sh\necho call >> {shell_quote(str(log))}\nexit 0\n",
        )
        first = sandbox.detect_bwrap_capability(stub)
        second = sandbox.detect_bwrap_capability(stub)
        self.assertEqual(first, second)
        calls = [line for line in log.read_text(encoding="utf-8").splitlines() if line]
        # One proc probe plus one --disable-userns probe; no fallback probe.
        self.assertEqual(len(calls), 2)


class SeatbeltProbeTests(_StubMixin, unittest.TestCase):
    def setUp(self):
        super().setUp()
        sandbox.reset_capability_cache()

    def test_seatbelt_probe_profile_and_cache(self):
        args_log = self.workspace / "seatbelt-args.log"
        stub = self.write_stub(
            "sandbox-exec-ok",
            f"#!/bin/sh\nprintf '%s\\n' \"$@\" > {shell_quote(str(args_log))}\nexit 0\n",
        )
        cap = sandbox.detect_seatbelt_capability(stub)
        self.assertTrue(cap.sandbox_usable)
        self.assertEqual(cap.reason, "supported")
        self.assertEqual(cap.detail, "")
        args = args_log.read_text(encoding="utf-8")
        self.assertIn("-p", args)
        self.assertIn("(deny default)", args)
        self.assertIn("(allow process-exec)", args)
        self.assertIn("(allow file-read*)", args)
        self.assertIn("/usr/bin/true", args)

        # Second call reuses the cached result: the stub's log is not rewritten.
        args_log.write_text("untouched\n", encoding="utf-8")
        again = sandbox.detect_seatbelt_capability(stub)
        self.assertEqual(again, cap)
        self.assertEqual(args_log.read_text(encoding="utf-8"), "untouched\n")

    def test_seatbelt_probe_failure_reports_unusable(self):
        stub = self.write_stub(
            "sandbox-exec-fails",
            "#!/bin/sh\necho 'first' >&2\necho 'sandbox-exec: sandbox_apply: Operation not permitted' >&2\nexit 1\n",
        )
        cap = sandbox.detect_seatbelt_capability(stub)
        self.assertFalse(cap.sandbox_usable)
        self.assertEqual(cap.reason, "sandbox-unusable")
        self.assertIn("Operation not permitted", cap.detail)

    def test_seatbelt_cache_is_per_path(self):
        other = self.write_stub("sandbox-exec-second", "#!/bin/sh\nexit 0\n")
        first = self.write_stub("sandbox-exec-first", "#!/bin/sh\nexit 0\n")
        self.assertTrue(sandbox.detect_seatbelt_capability(first).sandbox_usable)
        self.assertTrue(sandbox.detect_seatbelt_capability(other).sandbox_usable)
        sandbox.reset_capability_cache()
        self.assertTrue(sandbox.detect_seatbelt_capability(first).sandbox_usable)


class RefreshTests(_StubMixin, unittest.TestCase):
    def setUp(self):
        super().setUp()
        sandbox.reset_capability_cache()

    def test_detect_capability_refresh_resets_cache(self):
        stub = self.write_stub("bwrap-flaky", "#!/bin/sh\nexit 1\n")
        first = sandbox.detect_bwrap_capability(stub)
        self.assertFalse(first.available)
        # Repair the host: the stub now succeeds. Without a reset the cached
        # answer still says unusable.
        with open(stub, "w", encoding="utf-8") as handle:
            handle.write("#!/bin/sh\nexit 0\n")
        cached = sandbox.detect_bwrap_capability(stub)
        self.assertFalse(cached.available)
        sandbox.reset_capability_cache()
        repaired = sandbox.detect_bwrap_capability(stub)
        self.assertTrue(repaired.available)
        self.assertEqual(repaired.backend, "bwrap")
        self.assertEqual(repaired.reason, "supported")

    def test_refresh_argument_observes_repair(self):
        stub = self.write_stub("bwrap-flaky-refresh", "#!/bin/sh\nexit 1\n")
        # detect_local_capability(refresh=True) must drop cached probe results
        # before probing again, keeping the returned object contract unchanged.
        first = sandbox.detect_local_capability(refresh=True)
        self.assertIsInstance(first, sandbox.SandboxCapability)
        with open(stub, "w", encoding="utf-8") as handle:
            handle.write("#!/bin/sh\nexit 0\n")
        second = sandbox.detect_bwrap_capability(stub, refresh=True)
        self.assertTrue(second.available)
        self.assertEqual(second.backend, "bwrap")

    def test_health_reports_seatbelt_on_this_platform(self):
        # /health's sandbox_local goes through the refresh entry; on macOS the
        # Seatbelt probe passes and the reported backend is seatbelt.
        import sys as _sys
        if _sys.platform != "darwin":
            self.skipTest("macOS only")
        local = sandbox.detect_local_capability(refresh=True)
        self.assertEqual(local.backend or "none", "seatbelt")


if __name__ == "__main__":
    unittest.main()
