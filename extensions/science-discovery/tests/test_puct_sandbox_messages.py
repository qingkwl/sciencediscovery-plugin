"""Operator-facing sandbox messages (A14).

The four message functions are ported from
packages/sandbox-capability/src/index.ts:272-371: the install hint for a
missing executable, the unusable-bwrap hint (three ordered checks), the
/proc fallback explanation, and the --disable-userns omission explanation.
``programs.capability`` keeps the leading refusal sentence it already had
(so existing message assertions hold) and appends the matching detail.
"""

import unittest
from unittest.mock import patch

from package.plugins.research import programs
from package.plugins.research.sciencediscovery_evolve.vendor.puct import sandbox

CAPABILITY = sandbox.SandboxCapability


class SandboxMessageTests(unittest.TestCase):
    def test_missing_message_install_hint(self):
        message = sandbox.missing_sandbox_message(
            "bubblewrap", "/missing/bwrap", "No such file")
        self.assertIn("bubblewrap is not available", message)
        self.assertIn("sudo apt-get install -y bubblewrap", message)
        self.assertIn("sudo dnf install -y bubblewrap", message)
        self.assertLessEqual(message.count("\n") + 1, 3)
        mac = sandbox.missing_sandbox_message(
            "seatbelt", "/usr/bin/sandbox-exec", "No such file")
        self.assertIn("ships with macOS", mac)
        self.assertIn("never falls back", sandbox.seatbelt_unusable_message(
            "/usr/bin/sandbox-exec",
            sandbox.SeatbeltCapability(sandbox_usable=False, detail="refused"),
        ))

    def test_unusable_message_three_checks_in_order(self):
        message = sandbox.sandbox_unusable_message(
            "/usr/bin/bwrap",
            CAPABILITY(backend=None, bwrap_path="/usr/bin/bwrap",
                       reason="sandbox-unusable", detail="refused"),
        )
        self.assertIn("could not build a sandbox: refused", message)
        for keyword in ("security profile", "AppArmor", "kernel.unprivileged_userns_clone"):
            self.assertIn(keyword, message)
        self.assertIn("kernel.apparmor_restrict_unprivileged_userns", message)

    def test_proc_fallback_message(self):
        message = sandbox.proc_fallback_message(
            "/usr/bin/bwrap",
            CAPABILITY(backend="bwrap", bwrap_path="/usr/bin/bwrap", proc_mode="bind",
                       proc_fallback=True, proc_detail="EPERM"),
        )
        self.assertIn("--ro-bind /proc /proc", message)
        self.assertIn("systempaths=unconfined", message)
        self.assertIn("Do not use privileged", message)

    def test_disable_userns_omitted_message(self):
        unknown = sandbox.disable_userns_omitted_message(
            "/usr/bin/bwrap",
            CAPABILITY(backend="bwrap", bwrap_path="/usr/bin/bwrap",
                       disable_userns=False, reason="option-unknown", detail="unknown"),
        )
        self.assertIn("bwrap >= 0.8", unknown)
        rejected = sandbox.disable_userns_omitted_message(
            "/usr/bin/bwrap",
            CAPABILITY(backend="bwrap", bwrap_path="/usr/bin/bwrap",
                       disable_userns=False, reason="option-rejected", detail="EROFS"),
        )
        self.assertIn("/proc/sys", rejected)
        self.assertIn("user.max_user_namespaces", rejected)

    def test_programs_capability_keeps_refusal_sentence_with_detail(self):
        cap = CAPABILITY(backend=None, reason="sandbox-unusable", detail="EPERM")
        with patch.object(sandbox, "detect_local_capability", return_value=cap):
            try:
                programs.capability()
            except programs.ExperimentError as error:
                text = str(error)
                self.assertIn("没有可用的隔离执行环境。", text)
                self.assertIn("EPERM", text)
            else:
                self.fail("capability() should refuse when no backend")


if __name__ == "__main__":
    unittest.main()
