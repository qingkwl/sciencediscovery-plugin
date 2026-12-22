"""Reader page CSP must let the DocumentPreview HTML sandbox iframe load."""

import unittest

from package.plugins.research import diagram


class ReaderCspTests(unittest.TestCase):
    def test_reader_html_allows_self_frame(self):
        """The HTML sandbox iframe (srcDoc) draws under frame-src 'self'.

        The srcDoc document itself does no external loading, so widening
        'none' to 'self' adds no remote attack surface while letting the
        sandboxed preview render (upstream DocumentPreview html kind).
        """
        import inspect

        html = inspect.getsource(diagram.reader)
        self.assertIn("frame-src 'self'", html)
        self.assertNotIn("frame-src 'none'", html)


if __name__ == "__main__":
    unittest.main()
