"""Check an actual exported package with two linked reports in bundled Chromium.

python tests/check_report_archive.py ScienceDiscovery-0.9.249.zip file.sdresearch 12 3 1
The last three arguments select the report version and the two citation numbers.
"""
from pathlib import Path
import argparse
import json
import shutil
import zipfile

from playwright.sync_api import sync_playwright


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("plugin", type=Path)
    parser.add_argument("archive", type=Path)
    parser.add_argument("version", type=int)
    parser.add_argument("artifact", type=int)
    parser.add_argument("evidence", type=int)
    args = parser.parse_args()
    with zipfile.ZipFile(args.plugin) as plugin, sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=shutil.which("chromium"))
        page = browser.new_page(viewport={"width": 740, "height": 680})
        page.set_default_timeout(5000)
        data = json.dumps(dict(name="", content=""))
        page.route("**/*", lambda route: route.abort())
        page.route("https://reader.invalid/", lambda route: route.fulfill(
            content_type="text/html; charset=utf-8",
            body=f'<div id="root"></div><script type="application/json" id="data">{data}</script>'))
        page.goto("https://reader.invalid/")
        assets = "plugins/research/assets/"
        page.add_style_tag(content=plugin.read(assets + "reader.css").decode())
        page.add_script_tag(content=plugin.read(assets + "reader.js").decode())
        picker = page.locator("input[type=file]")
        picker.set_input_files(args.archive)
        select = page.get_by_label("研究包文件")
        select.select_option(label=f"research/version-{args.version:04d}.md")
        parent = page.get_by_role("button", name=f"artifact{args.artifact}", exact=True).last
        parent.click()
        dialogs = page.locator("dialog[open]")
        child = dialogs.last.get_by_role("button", name=f"evidence{args.evidence}", exact=True).last
        child.press("Enter")
        assert dialogs.count() == 2
        dialogs.last.get_by_text("溯源", exact=True).click()
        assert "SHA-256" in dialogs.last.inner_text()
        for depth, trigger in [(1, child), (0, parent)]:
            page.keyboard.press("Escape")
            page.wait_for_function(
                "n => document.querySelectorAll('dialog[open]').length === n", arg=depth)
            assert trigger.evaluate("button => document.activeElement === button")
        browser.close()
        print("PASS: archive opens two levels of citations and restores focus after Escape")


if __name__ == "__main__":
    main()
