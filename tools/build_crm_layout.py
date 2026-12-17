"""Compile only styles, SVGs and element structure. No example customer data."""

from pathlib import Path
from bs4 import BeautifulSoup
import json

base = Path(__file__).resolve().parents[1]
doc = BeautifulSoup(
    (base / "docs/crm-z8wf5rnbmb/ENTRYX_CRM_макеты.html").read_text(encoding="utf8"),
    "html.parser",
)
styles = []


def encode(tag):
    if tag.name == "svg":
        return str(tag).replace("viewbox=", "viewBox=")
    style = tag.get("style", "")
    if style not in styles:
        styles.append(style)
    return [
        tag.name,
        styles.index(style),
        [encode(c) for c in tag.find_all(recursive=False)],
    ]


screens = {e["id"]: encode(e.find(recursive=False)) for e in doc.select(".screen")}
output = (
    "/* Generated from approved layouts by tools/build_crm_layout.py */\nconst CRM_LAYOUT="
    + json.dumps(
        dict(styles=styles, screens=screens), ensure_ascii=False, separators=(",", ":")
    )
    + ";\n"
)
(base / "bridge/static/crm-layout.js").write_text(output, encoding="utf8")
