"""Run the bundled structure reader with WebGL unavailable (requires Playwright)."""
import json
from pathlib import Path
import shutil
import sys
import zipfile

from playwright.sync_api import sync_playwright

sample = Path(sys.argv[2])
content = sample.read_text(encoding="utf-8")
count = sum(line.startswith(("ATOM  ", "HETATM")) for line in content.splitlines())
assert count > 0
with zipfile.ZipFile(sys.argv[1]) as archive, sync_playwright() as pw:
    browser = pw.chromium.launch(executable_path=shutil.which("chromium"), args=["--disable-3d-apis"])
    page = browser.new_page()
    errors = []
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    payload = json.dumps(dict(name=sample.name, content=content)).replace("<", r"\u003c")
    page.set_content(f'<div id="root"></div><script type="application/json" id="data">{payload}</script>')
    # Chromium builds with SwiftShader may ignore launch switches.
    page.evaluate("""() => {
        window.OffscreenCanvas = undefined;
        const original = HTMLCanvasElement.prototype.getContext;
        HTMLCanvasElement.prototype.getContext = function(kind, ...args) {
            if (kind.includes("webgl")) return null;
            return original.call(this,kind,...args);
        };
    }""")
    assets = "plugins/research/assets/"
    page.add_style_tag(content=archive.read(assets+"reader.css").decode())
    for name in ("3Dmol.js", "reader.js"):
        page.add_script_tag(content=archive.read(assets+name).decode())
    canvas = page.locator(".stage canvas[aria-label]")
    canvas.wait_for(timeout=5000)
    page.wait_for_function("""() => {
        const c = document.querySelector('.stage canvas');
        return c.getContext('2d').getImageData(0,0,c.width,c.height).data.some(x=>x);
    }""", timeout=5000)
    assert f"{count:,} 个原子" in page.locator("body").inner_text()
    original = canvas.screenshot()
    box = canvas.bounding_box()
    page.mouse.move(box["x"]+60,box["y"]+80)
    page.mouse.down()
    page.mouse.move(box["x"]+150,box["y"]+120,steps=6)
    page.mouse.up()
    rotated = canvas.screenshot()
    assert original != rotated
    assert not page.locator(".is-expanded").count()
    # Crossing the drag threshold and returning to the origin is still a drag.
    page.mouse.down()
    page.mouse.move(box["x"]+140,box["y"]+120)
    page.mouse.move(box["x"]+150,box["y"]+120)
    page.mouse.up()
    assert not page.locator(".is-expanded").count()
    canvas.click()
    close = page.get_by_role("button", name="退出放大")
    close.wait_for(state="visible")
    assert page.locator(".geometry-name").inner_text() == sample.name
    page.keyboard.press("Escape")
    close.wait_for(state="hidden")
    assert rotated == canvas.screenshot()
    page.get_by_role("button", name="放大查看").click()
    close.click()
    assert not page.locator(".is-expanded").count()
    page.get_by_text("居中", exact=True).click()
    assert original == canvas.screenshot()
    picker = page.locator("input[type=file]")
    picker.set_input_files(dict(name="broken.pdb",mimeType="text/plain",buffer=b"HEADER no coordinates\nEND\n"))
    page.get_by_role("alert").wait_for()
    assert not page.locator(".stage canvas").count()
    assert page.get_by_role("button", name="放大查看").is_disabled()
    picker.set_input_files(sample)
    canvas.wait_for(timeout=5000)
    assert not page.get_by_role("alert").count()
    assert original == canvas.screenshot()
    formats = "PDB · mmCIF · CIF · SDF · MOL2 · XYZ，单个文件不超过 20 MB"
    open_local = page.get_by_role("button", name="打开本地文件")
    assert open_local.get_attribute("title") == formats, open_local.get_attribute("title")
    assert not errors, errors
    empty = browser.new_page()
    empty_errors = []
    empty.on("pageerror", lambda exc: empty_errors.append(str(exc)))
    payload = json.dumps({}).replace("<", r"\u003c")
    empty.set_content(f'<div id="root"></div><script type="application/json" id="data">{payload}</script>')
    empty.evaluate("""() => {
        window.OffscreenCanvas = undefined;
        const original = HTMLCanvasElement.prototype.getContext;
        HTMLCanvasElement.prototype.getContext = function(kind, ...args) {
            if (kind.includes("webgl")) return null;
            return original.call(this,kind,...args);
        };
    }""")
    empty.add_style_tag(content=archive.read(assets+"reader.css").decode())
    for name in ("3Dmol.js", "reader.js"):
        empty.add_script_tag(content=archive.read(assets+name).decode())
    drop_hint = empty.locator(".drop span").inner_text()
    assert drop_hint == formats, drop_hint
    assert "20 MB" in drop_hint
    assert not empty_errors, empty_errors
    print("local file entry title and empty-state hint OK")
    print(sample.name, count, "atoms, rotation, focus, Escape, reset and recovery OK")
    browser.close()
