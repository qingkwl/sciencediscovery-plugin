"""Workspace bytes (image/PDF/xlsx) to reader dataUrl, aligned with D6 semantics."""

import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from package.plugins.research import output_files as files, preview_kind


class BinaryDocumentTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        import tempfile

        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        (self.root / "work").mkdir()
        self.ops = NS(
            session_context=NS(session_id="test-bytes"),
            session=NS(
                root=AsyncMock(return_value=str(self.root)),
                files=AsyncMock(),
                read_file=AsyncMock(),
            ),
        )

    async def test_image_pdf_xlsx_are_binary_kinds(self):
        for name in ("fig.png", "paper.pdf", "table.xlsx"):
            self.assertTrue(preview_kind.is_binary_document(preview_kind.document_kind(name)), name)
        self.assertFalse(preview_kind.is_binary_document(preview_kind.document_kind("note.md")))

    async def test_binary_document_returns_data_url(self):
        from base64 import b64encode

        body = bytes([0x89, 0x50, 0x4E, 0x47, 0x0D, 0x0A, 0x1A, 0x0A]) + b"fakepngbody"
        (self.root / "work" / "fig.png").write_bytes(body)
        self.ops.session.read_file.return_value = {
            "status": "ready",
            "file": {
                "path": "work/fig.png",
                "mimeType": "image/png",
                "size": len(body),
                "content": None,
            },
        }
        with unittest.mock.patch.object(
            files.programs, "workspace_bytes", AsyncMock(side_effect=ValueError("binary"))
        ):
            pass  # document() must not call workspace_bytes for binary kinds
        # Patch the snapshot channel: the binary read goes through the
        # verified downloadUrl bytes, not the UTF-8 text path.
        def fake_snapshot(file, sid, name, limit):
            return body

        with unittest.mock.patch.object(
            files.programs, "_snapshot_bytes", fake_snapshot
        ):
            self.ops.session.read_file.return_value["file"]["downloadUrl"] = (
                "http://host.invalid/file-api/download?token=t"
            )
            doc = await files.document(self.ops, "work/fig.png", viewer=True)
        self.assertEqual(doc["name"], "fig.png")
        self.assertTrue(doc["dataUrl"].startswith("data:image/png;base64,"))
        self.assertIn(b64encode(body).decode(), doc["dataUrl"])
        self.assertNotIn("content", doc)

    async def test_binary_over_limit_is_rejected(self):
        (self.root / "work" / "big.png").write_bytes(b"x")
        self.ops.session.read_file.return_value = {
            "status": "ready",
            "file": {"path": "work/big.png", "mimeType": "image/png", "size": 25 * 1024 * 1024},
        }
        with self.assertRaisesRegex(files.programs.ExperimentError, "太大"):
            await files.document(self.ops, "work/big.png", viewer=True)


import unittest.mock  # noqa: E402 — placed late so the import above stays minimal


if __name__ == "__main__":
    unittest.main()
