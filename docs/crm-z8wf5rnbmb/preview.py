from pathlib import Path
import re
from playwright.sync_api import sync_playwright

root = Path(__file__).parent.resolve()
for source in root.glob("*CRM_*"):
    assert source.read_bytes() == (Path.home() / "Downloads" / source.name).read_bytes()
html = next(root.glob("*CRM_*.html")).read_text(encoding="utf8")
css = ""
for subset, ranges in [("latin","U+0000-024F,U+2000-206F,U+20B8"),("cyrillic","U+0400-052F")]:
    css += f"@font-face{{font-family:Inter;font-weight:100 900;src:url(files/inter-{subset}-wght-normal.woff2);unicode-range:{ranges}}}"
html = re.sub(r'<link href="https://fonts.googleapis.com/[^>]+>',"<style>"+css+"</style>",html)
html,count = re.subn(r'<a [^>]*>\s*Монтаж · скоро\s*</a>',"",html)
assert count == 1
target = root / "preview.html"
target.write_text(html, encoding="utf8")
with sync_playwright() as pw:
    browser = pw.chromium.launch(channel="chrome")
    page = browser.new_page(offline=True)
    errors = []
    page.on("pageerror", lambda err: errors.append(str(err)))
    page.goto(target.as_uri())
    for width in (1920, 1366):
        page.set_viewport_size({"width": width, "height": 960})
        for screen in ("funnel","deal","late","service","objects"):
            page.locator(f'.tab[data-go="{screen}"]').click()
            assert page.locator(".screen.on").get_attribute("id") == screen
            assert page.evaluate("async () => (await document.fonts.load('500 14px Inter','Сделка Entryx')).length") == 2
            print(width,screen,"OK")
    assert not errors, errors
    browser.close()
