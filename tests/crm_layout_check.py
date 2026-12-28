"""Compare live component geometry and styles with the approved offline HTML."""

from pathlib import Path
from io import BytesIO
from PIL import Image, ImageChops

WIDTH = {"deal": 1440, "late": 1440, "funnel": 2136, "service": 1920, "objects": 1920}


def compare_layout(page, screen, *, exact_raster=True):
    width = WIDTH[screen]
    page.set_viewport_size({"width": width, "height": 980})
    page.evaluate("window.scrollTo(0,0)")
    ref = page.context.browser.new_page()
    ref.set_viewport_size(page.viewport_size)
    ref.goto(
        (
            Path(__file__).resolve().parents[1] / "docs/crm-z8wf5rnbmb/preview.html"
        ).as_uri()
    )
    ref.locator(".tab[data-go=" + screen + "]").click()
    actual = page.locator(".crm-layout")
    expected = ref.locator(".screen.on>div")
    if screen in ("funnel", "late", "deal"):
        # Point 14 changes the deal palette only. Keep the reference geometry and service theme.
        expected.evaluate("""root => {
            const [header, hero] = root.children;
            for (const part of [header, hero]) {
                part.style.background = "white";
                part.style.color = "#16181d";
                part.style.borderColor = "#dadce0";
            }
            header.children[0].lastElementChild.style.color = "#16181d";
            const nav = header.children[1];
            for(const item of nav.children) item.style.color = "#5f6368";
            nav.firstElementChild.style.color = "#2457d6";
            nav.firstElementChild.style.borderColor = "#2457d6";
            const search = header.children[2].firstElementChild;
            search.style.background = "#f4f4f2";
            search.style.color = "#5f6368";
            hero.firstElementChild.style.color = "#5f6368";
            if(hero.querySelector("h1")) hero.querySelector("h1").style.color = "#16181d";
            if (hero.children[1].children.length===5) {
                for (const tile of hero.children[1].children) tile.style.background="#f7f7f5";
            }
        }""")
    for p in (page, ref):
        p.evaluate("document.fonts.ready")
    items = ["0", "0.0", "0.1", "0.2.0", "1", "1.0"]
    if screen in ("deal", "late"):
        items += ["1.1.0.0", "2.0", "2.0.0.0.0"]
    else:
        items += ["1.1", "1.1.0", "1.1.1", "1.1.2", "1.1.3", "1.1.4", "2.0"]
    measure = """(el,paths)=>paths.map(path=>{
       const e=path.split('.').reduce((x,i)=>x.children[i],el);
       const css=getComputedStyle(e), r=e.getBoundingClientRect();
       return [Math.round(r.y),Math.round(r.height),css.fontSize,css.fontWeight,css.backgroundColor,css.color,css.borderRadius,css.padding,css.gap]
    })"""
    live = actual.evaluate(measure, items)
    design = expected.evaluate(measure, items)
    violations = [
        (k, a[:2], b[:2])
        for k, a, b in zip(items, live, design)
        if a[2:] != b[2:] or abs(a[1] - b[1]) > 1 or abs(a[0] - b[0]) > 1
    ]
    print("layout", screen, "differences", violations)
    if violations:
        print(
            "actual v expected",
            live[items.index(violations[0][0])],
            design[items.index(violations[0][0])],
        )
        if screen in ("late", "deal"):
            for v in [actual, expected]:
                print(
                    v.evaluate(
                        "el=>[...el.children[2].children[0].children[0].children].map(e=>[e.offsetHeight,e.offsetWidth,getComputedStyle(e).fontSize])"
                    )
                )
    # Exact raster test on the invariant brand and navigation tabs, excluding badges.
    images = [
        Image.open(
            BytesIO(p.screenshot(clip={"x": 0, "y": 0, "width": 270, "height": 56}))
        ).convert("RGB")
        for p in (page, ref)
    ]
    diff = ImageChops.difference(*images)
    print("nav pixel difference", sum(bool(max(pixel)) for pixel in diff.getdata()))
    if exact_raster:
        assert not diff.getbbox(), "Navigation rendering differs from HTML"
    ref.close()
    page.set_viewport_size({"width": 1440, "height": 844})
    return violations
