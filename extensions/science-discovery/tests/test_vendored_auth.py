"""Loopback Bearer auth for the vendored memory-graph service (B9, PLG-EVOLVE-MEM-01).

Mirrors upstream services/memory-graph test_auth.py's two cases: the dependency
is permissive when SCIENCE_AGENT_MEMORY_GRAPH_INTERNAL_TOKEN is unset (local
dev, loopback binding is the boundary) and 401s on a wrong Bearer when set.

The vendored auth module imports fastapi at module scope; the plugin runtime
never loads the HTTP sidecar, so the test injects lightweight stubs for the
three fastapi names it uses (Depends, Header, HTTPException).
"""
import os
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


class _HTTPException(Exception):
    def __init__(self, status_code, detail=""):
        self.status_code = status_code
        self.detail = detail
        super().__init__(f"{status_code}: {detail}")


def _load_auth():
    """Import the vendored auth module with fastapi stubbed out."""
    if "package.plugins.research.sciencediscovery_memory_graph.auth" in sys.modules:
        del sys.modules["package.plugins.research.sciencediscovery_memory_graph.auth"]
    stub = types.ModuleType("fastapi")
    stub.Depends = lambda *a, **k: None
    stub.Header = lambda *a, **k: None
    stub.HTTPException = _HTTPException
    saved = sys.modules.get("fastapi")
    sys.modules["fastapi"] = stub
    try:
        from package.plugins.research.sciencediscovery_memory_graph import auth
        return auth
    finally:
        if saved is not None:
            sys.modules["fastapi"] = saved
        else:
            sys.modules.pop("fastapi", None)


class RequireInternalToken(unittest.TestCase):
    def _call(self, authorization=None):
        auth = _load_auth()
        return auth.require_internal_token(authorization)

    def test_no_token_configured_is_permissive(self):
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("SCIENCE_AGENT_MEMORY_GRAPH_INTERNAL_TOKEN", None)
            self.assertIsNone(self._call(None))
            self.assertIsNone(self._call("Bearer anything"))

    def test_configured_token_rejects_wrong_bearer(self):
        with patch.dict(os.environ, {"SCIENCE_AGENT_MEMORY_GRAPH_INTERNAL_TOKEN": "s3cret"}):
            self.assertIsNone(self._call("Bearer s3cret"))
            for bad in (None, "", "Bearer wrong", "s3cret", "bearer s3cret"):
                with self.assertRaises(_HTTPException) as ctx:
                    self._call(bad)
                self.assertEqual(ctx.exception.status_code, 401)
            # Module reloaded per _call; the last state is the patched env — ok.


if __name__ == "__main__":
    unittest.main()
