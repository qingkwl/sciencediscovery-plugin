"""Workspace media tests, aligned with SD upstream workspace-media.test.ts."""

import unittest

from package.plugins.research import workspace_media as wm


def has(path):
    return path in ("gen_pillars.py", "figures/pillars.svg", "plot one.png")


class ImageDestinationTests(unittest.TestCase):
    def test_relative_image_path_is_workspace_image(self):
        self.assertEqual(
            wm.resolve_workspace_image_source("figures/pillars.svg"),
            {"kind": "workspace", "path": "figures/pillars.svg", "candidates": ["figures/pillars.svg"]},
        )
        self.assertEqual(
            wm.resolve_workspace_image_source("./figures/plot%20one.png"),
            {"kind": "workspace", "path": "figures/plot one.png", "candidates": ["figures/plot one.png"]},
        )
        self.assertEqual(
            wm.resolve_workspace_image_source("figures/%E6%9E%B6%E6%9E%84%E5%9B%BE.svg"),
            {"kind": "workspace", "path": "figures/架构图.svg", "candidates": ["figures/架构图.svg"]},
        )
        self.assertEqual(
            wm.resolve_workspace_image_source("plot.png?v=2#top"),
            {"kind": "workspace", "path": "plot.png", "candidates": ["plot.png"]},
        )

    def test_external_image_stays_external(self):
        self.assertEqual(
            wm.resolve_workspace_image_source("https://example.com/plot.png"),
            {"kind": "direct", "src": "https://example.com/plot.png"},
        )

    def test_refused_destinations(self):
        self.assertEqual(wm.resolve_workspace_image_source("../outside.png")["kind"], "unsupported")
        # Decoding happens before the climb check, so an encoded .. is refused too.
        self.assertEqual(wm.resolve_workspace_image_source("figures/%2e%2e/outside.png")["kind"], "unsupported")
        self.assertEqual(wm.resolve_workspace_image_source("/etc/passwd.png")["kind"], "unsupported")
        self.assertEqual(wm.resolve_workspace_image_source("javascript:alert(1)")["kind"], "unsupported")
        self.assertEqual(wm.resolve_workspace_image_source("gen_pillars.py")["kind"], "unsupported")
        self.assertEqual(wm.resolve_workspace_image_source("data:image/png;base64,AAAA")["kind"], "unsupported")


class DocumentRelativeTests(unittest.TestCase):
    def test_resolves_from_document_directory_then_root(self):
        self.assertEqual(wm.resolve_relative_to("reports/x.md", "fig.png"), "reports/fig.png")
        self.assertEqual(wm.resolve_relative_to("reports/x.md", "figures/a.png"), "reports/figures/a.png")
        self.assertEqual(wm.resolve_relative_to("reports/x.md", "../fig.png"), "fig.png")
        self.assertEqual(wm.resolve_relative_to("x.md", "figures/a.png"), "figures/a.png")
        self.assertEqual(
            wm.resolve_workspace_image_source("fig.png", "reports/x.md"),
            {"kind": "workspace", "path": "reports/fig.png", "candidates": ["reports/fig.png", "fig.png"]},
        )
        self.assertEqual(
            wm.resolve_workspace_image_source("figures/a.png", "reports/x.md"),
            {"kind": "workspace", "path": "reports/figures/a.png", "candidates": ["reports/figures/a.png", "figures/a.png"]},
        )

    def test_refuses_climb_above_workspace(self):
        self.assertIsNone(wm.resolve_relative_to("reports/x.md", "../../outside.png"))
        self.assertEqual(wm.resolve_workspace_image_source("../../outside.png", "reports/x.md")["kind"], "unsupported")
        self.assertEqual(
            wm.resolve_workspace_image_source("figures/%2e%2e/%2e%2e/%2e%2e/outside.png", "reports/x.md")["kind"],
            "unsupported",
        )


class FileLinkTests(unittest.TestCase):
    def test_resolves_relative_path_to_held_file(self):
        self.assertEqual(wm.resolve_workspace_file_link("gen_pillars.py", has), "gen_pillars.py")
        self.assertEqual(wm.resolve_workspace_file_link("./gen_pillars.py", has), "gen_pillars.py")
        self.assertEqual(wm.resolve_workspace_file_link("plot%20one.png", has), "plot one.png")

    def test_leaves_other_destinations_alone(self):
        self.assertIsNone(wm.resolve_workspace_file_link("missing.py", has))
        self.assertIsNone(wm.resolve_workspace_file_link("https://example.com/paper", has))
        self.assertIsNone(wm.resolve_workspace_file_link("#section", has))
        self.assertIsNone(wm.resolve_workspace_file_link("/abs/path", has))
        self.assertIsNone(wm.resolve_workspace_file_link("../gen_pillars.py", has))


class CacheTests(unittest.TestCase):
    def test_key_and_storage(self):
        key = wm.cache_key("/w", "figures/a.png", 1234, 56)
        self.assertIsNone(wm.cached_data_url(key))
        wm.store_data_url(key, "data:image/png;base64,AAAA")
        self.assertEqual(wm.cached_data_url(key), "data:image/png;base64,AAAA")

    def test_failure_is_not_cached(self):
        key = wm.cache_key("/w", "figures/a.png", 1234, 56)
        wm.store_data_url(key, None)
        self.assertIsNone(wm.cached_data_url(key))


if __name__ == "__main__":
    unittest.main()
