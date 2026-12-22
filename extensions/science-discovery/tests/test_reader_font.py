"""Reader font arithmetic, aligned with SD upstream reader-font.test.ts."""

import unittest

from package.plugins.research import reader_font


class ReaderFontTests(unittest.TestCase):
    def test_three_sizes_and_default(self):
        self.assertEqual(list(reader_font.READER_FONT_SIZES), [15, 17, 20])
        self.assertEqual(reader_font.READER_FONT_DEFAULT, 15)

    def test_normalize_keeps_only_three(self):
        self.assertEqual(reader_font.normalize_reader_font_size(15), 15)
        self.assertEqual(reader_font.normalize_reader_font_size(17), 17)
        self.assertEqual(reader_font.normalize_reader_font_size(20), 20)
        self.assertEqual(reader_font.normalize_reader_font_size(0), reader_font.READER_FONT_DEFAULT)
        self.assertEqual(reader_font.normalize_reader_font_size(None), reader_font.READER_FONT_DEFAULT)
        self.assertEqual(reader_font.normalize_reader_font_size("17"), 17)

    def test_line_height_follows_size(self):
        self.assertEqual(reader_font.reader_line_height(15), 26)
        self.assertEqual(reader_font.reader_line_height(17), 29)
        self.assertEqual(reader_font.reader_line_height(20), 35)


if __name__ == "__main__":
    unittest.main()
