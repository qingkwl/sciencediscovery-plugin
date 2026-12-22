"""Seatbelt profile escaping (G9).

The original escapes a value embedded in a Seatbelt Scheme string literal by
doubling backslashes, escaping double quotes, and wrapping the result in
double quotes (services/runner/src/seatbelt.ts:19-21). Newlines are left
alone: they are legal inside an SBPL string literal.
"""

import tempfile
import unittest
from pathlib import Path

from package.plugins.research.sciencediscovery_evolve.vendor.puct import sandbox


class SeatbeltEscapeTests(unittest.TestCase):
    def test_seatbelt_string_escapes_backslash_and_quote(self):
        self.assertEqual(sandbox._seatbelt_string("/tmp/plain"), '"/tmp/plain"')
        self.assertEqual(sandbox._seatbelt_string('path with "quotes"'), '"path with \\"quotes\\"\"')
        self.assertEqual(sandbox._seatbelt_string("back\\slash"), '"back\\\\slash"')
        self.assertEqual(sandbox._seatbelt_string('both\\and"'), '"both\\\\and\\"\"')
        self.assertEqual(sandbox._seatbelt_string(""), '""')

    def test_seatbelt_string_only_two_escapes(self):
        # Everything except backslash and double quote passes through
        # unchanged, including newlines (legal in SBPL strings).
        self.assertEqual(sandbox._seatbelt_string("a\nb"), '"a\nb"')
        self.assertEqual(sandbox._seatbelt_string("a\tb"), '"a\tb"')
        self.assertEqual(sandbox._seatbelt_string("a(b)"), '"a(b)"')

    def test_seatbelt_profile_escapes_scratch_in_policy(self):
        capability = sandbox.SandboxCapability(backend="seatbelt")
        with tempfile.TemporaryDirectory(prefix="sd-seatbelt-escape-") as directory:
            scratch = Path(directory).resolve()
            argv, _ = sandbox.sandbox_command(
                scratch, ["script.py"], capability=capability, timeout=8,
            )
            profile_path = Path(argv[2])
            policy = profile_path.read_text(encoding="utf-8")
            # The scratch path lands inside a properly escaped Scheme literal,
            # and for an ordinary path that is exactly the old plain format.
            escaped = sandbox._seatbelt_string(str(scratch))
            self.assertIn(f"(allow file-write* (subpath {escaped}))", policy)
            self.assertIn(f'(allow file-write* (subpath "{scratch}"))', policy)


if __name__ == "__main__":
    unittest.main()
