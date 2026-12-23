"""Check an actual SD research branch in the packaged interactive viewer.

python tests/check_tree_canvas.py ScienceDiscovery-0.9.253.zip tree.json
Pass the exported research/tree.json containing one or more live research branches.
"""
import json
import shutil
import sys
import zipfile
from pathlib import Path
from playwright.sync_api import sync_playwright


def main():
    data = json.loads(Path(sys.argv[2]).read_bytes())
    branch = next(b for b in data["branches"] if b.get("research"))
    size = len(branch["research"]["nodes"])
    assert size > 1
    # Execute only the local, trusted package built from this checkout.
    with zipfile.ZipFile(sys.argv[1]) as pkg:
        source = pkg.read("plugins/research/canvas.py")
    assert source == (Path(__file__).resolve().parents[1] /
                      "package/plugins/research/canvas.py").read_bytes()
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from package.plugins.research import canvas

    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=shutil.which("chromium"))
        page = browser.new_page()
        page.route("**/*", lambda route: route.abort())
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.set_content(canvas.html(branch))
        for width, height in [(720, 700), (1280, 720), (1600, 900), (350, 640)]:
            page.set_viewport_size(dict(width=width, height=height))
            page.wait_for_timeout(250)
            visible = page.locator("#viewport").evaluate("""view=>{
              const r=view.getBoundingClientRect();
              return [...view.querySelectorAll('.node')].filter(n=>{
                const b=n.getBoundingClientRect();
                return b.top>=r.top&&b.bottom<=r.bottom&&b.left>=r.left&&b.right<=r.right
              }).length
            }""")
            assert visible == size, (width, height, visible)
            print(width, height, visible, "visible")
        page.locator("#query").fill("#1")
        page.locator("#matches button").first.click()
        page.get_by_text("折叠下级", exact=True).click()
        assert page.locator(".node").count() == 1
        page.get_by_text("展开下级", exact=True).click()
        assert page.locator(".node").count() == size
        page.locator("#plus").click()
        assert page.locator("#fit").get_attribute("aria-pressed") == "false"
        page.keyboard.press("Escape")
        assert page.locator("#fit").get_attribute("aria-pressed") == "true"
        assert not errors, errors[:2]
        browser.close()


if __name__ == "__main__":
    main()
