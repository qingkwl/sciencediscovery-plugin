"""File-page base tests, aligned with SD upstream file-page.test.ts semantics."""

import tempfile
import unittest
from pathlib import Path

from package.plugins.research import file_page

# First bytes of a real PNG: signature, IHDR length, and chunk type.
PNG_HEADER = bytes(
    [
        0x89, 0x50, 0x4E, 0x47, 0x0D, 0x0A, 0x1A, 0x0A,
        0x00, 0x00, 0x00, 0x0D, 0x49, 0x48, 0x44, 0x52,
    ]
)

# Two ATOM records in the fixed-column PDB format; plain ASCII throughout.
PDB_SAMPLE = "\n".join(
    [
        "HEADER    HYDROLASE                               17-MAY-16   5FHC",
        "ATOM      1  N   MET A   1      38.428  17.323  25.061  1.00 41.28           N",
        "ATOM      2  CA  MET A   1      37.222  16.512  25.212  1.00 40.55           C",
        "END",
    ]
)


class BinaryClassificationTests(unittest.TestCase):
    def test_pdb_fasta_csv_and_utf8_are_text(self):
        """classification is content-based, so scientific text formats stay readable"""
        self.assertFalse(file_page.is_binary_content(PDB_SAMPLE.encode("utf-8")))
        self.assertFalse(file_page.is_binary_content(b"id,value\n1,2\n"))
        self.assertFalse(file_page.is_binary_content(b">seq1\nMKVLAA\n"))
        self.assertFalse(file_page.is_binary_content("温度,压力\n300,1\n".encode("utf-8")))
        self.assertFalse(file_page.is_binary_content(b""))

    def test_nul_and_invalid_utf8_are_binary(self):
        self.assertTrue(file_page.is_binary_content(PNG_HEADER))
        self.assertTrue(file_page.is_binary_content(bytes([0xFF, 0xFE, 0xFD, 0xFC])))

    def test_split_code_point_at_sniff_edge(self):
        """a code point split by the sniff window is not mistaken for binary"""
        split = "温度".encode("utf-8")[:4]
        self.assertFalse(file_page.is_binary_content(split, partial_sample=True))
        self.assertTrue(file_page.is_binary_content(split, partial_sample=False))


class MediaTypeTests(unittest.TestCase):
    def test_covers_scientific_formats(self):
        self.assertEqual(file_page.guess_media_type("lab/5FHC.pdb"), "chemical/x-pdb")
        self.assertEqual(file_page.guess_media_type("out/plot.PNG"), "image/png")
        self.assertEqual(file_page.guess_media_type("data/table.csv"), "text/csv")
        self.assertEqual(
            file_page.guess_media_type("model/weights.unknown"),
            "application/octet-stream",
        )

    def test_table_has_46_entries(self):
        self.assertEqual(len(file_page.MEDIA_TYPES), 46)


class DetectBinaryFileTests(unittest.TestCase):
    def test_pdb_on_disk_text_png_binary(self):
        with tempfile.TemporaryDirectory() as root:
            Path(root, "5FHC.pdb").write_text(PDB_SAMPLE + "\n", encoding="utf-8")
            Path(root, "plot.png").write_bytes(PNG_HEADER + bytes([7]) * 512)
            self.assertFalse(file_page.detect_binary_file(str(Path(root, "5FHC.pdb"))))
            self.assertTrue(file_page.detect_binary_file(str(Path(root, "plot.png"))))


class ReadTextFilePageTests(unittest.TestCase):
    def test_small_file_byte_identical(self):
        """a whole small file is returned byte-identically"""
        with tempfile.TemporaryDirectory() as root:
            body = "alpha\nbeta\n"
            path = Path(root, "notes.txt")
            path.write_text(body, encoding="utf-8")

            page = file_page.read_text_file_page(str(path))
            self.assertEqual(page["text"], body)
            self.assertFalse(page["hasMore"])
            self.assertEqual(page["totalLines"], 2)
            self.assertEqual(page["startLine"], 1)
            self.assertEqual(page["endLine"], 2)

    def test_large_file_paged_by_line(self):
        """a large file is paged by line without being loaded whole"""
        with tempfile.TemporaryDirectory() as root:
            path = Path(root, "big.log")
            path.write_text(
                "\n".join(f"line-{i + 1}" for i in range(10_000)), encoding="utf-8"
            )

            first = file_page.read_text_file_page(str(path), limit=100)
            self.assertEqual(first["startLine"], 1)
            self.assertEqual(first["endLine"], 100)
            self.assertTrue(first["hasMore"])
            self.assertEqual(first["nextOffset"], 101)
            self.assertIsNone(first.get("totalLines"))
            self.assertTrue(first["text"].startswith("line-1\n"))
            self.assertTrue(first["text"].endswith("line-100\n"))

            nxt = file_page.read_text_file_page(
                str(path), limit=100, offset=first["nextOffset"]
            )
            self.assertTrue(nxt["text"].startswith("line-101\n"))

            tail = file_page.read_text_file_page(str(path), limit=100, offset=9_951)
            self.assertFalse(tail["hasMore"])
            self.assertEqual(tail["totalLines"], 10_000)
            self.assertTrue(tail["text"].endswith("line-10000"))

    def test_default_page_capped_by_bytes(self):
        """the default page is capped by bytes, not only by line count"""
        with tempfile.TemporaryDirectory() as root:
            path = Path(root, "wide.txt")
            path.write_text(("w" * 1_000 + "\n") * 500, encoding="utf-8")

            page = file_page.read_text_file_page(str(path))
            self.assertLessEqual(page["bytes"], 40 * 1_024)
            self.assertTrue(page["hasMore"])
            self.assertFalse(page["partialLine"])

    def test_single_wide_line_cut_and_flagged(self):
        """one line wider than a page is cut and flagged so the caller can redirect"""
        with tempfile.TemporaryDirectory() as root:
            path = Path(root, "single-line.json")
            path.write_text("x" * 200_000, encoding="utf-8")

            page = file_page.read_text_file_page(str(path))
            self.assertTrue(page["partialLine"])
            self.assertTrue(page["hasMore"])
            self.assertLessEqual(page["bytes"], 40 * 1_024)

    def test_offset_past_end_empty_page(self):
        """an offset past the end returns an empty page instead of failing"""
        with tempfile.TemporaryDirectory() as root:
            path = Path(root, "short.txt")
            path.write_text("only\n", encoding="utf-8")

            page = file_page.read_text_file_page(str(path), offset=50)
            self.assertEqual(page["text"], "")
            self.assertFalse(page["hasMore"])
            self.assertEqual(page["endLine"], 49)


if __name__ == "__main__":
    unittest.main()
