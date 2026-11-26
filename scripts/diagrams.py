"""The docs' diagrams, drawn from their Mermaid sources: `make diagrams`.

Each docs/diagrams/NAME.mmd becomes docs/src/images/diagrams/NAME.svg,
drawn by Mermaid in a headless Chromium. The docs show the SVG: drawn in
the reader's browser, the diagrams would load Mermaid from a CDN, and the
docs send no reader to a third party. On a white background, as the
screenshots are, so that they read in the dark theme too.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

from playwright.async_api import async_playwright

ROOT = Path(__file__).resolve().parent.parent
SOURCES = ROOT / "docs/diagrams"
OUT = ROOT / "docs/src/images/diagrams"
MERMAID = "https://unpkg.com/mermaid@12.3.0/dist/mermaid.min.js"
NAVY = "#0f3269"  # the app's brand (theme.css)
CONFIG = {
    "startOnLoad": False,
    "theme": "base",
    "themeVariables": {
        "fontFamily": "system-ui, sans-serif",
        "primaryColor": "#eef2f8",
        "primaryBorderColor": NAVY,
        "primaryTextColor": "#1a1a1a",
        "lineColor": NAVY,
        "clusterBkg": "#ffffff",
        "clusterBorder": NAVY,
        "edgeLabelBackground": "#ffffff",
    },
    # SVG text rather than HTML in a foreignObject: an SVG shown as an
    # image must be well-formed XML, and draws its own text alike everywhere.
    "htmlLabels": False,
    "flowchart": {"wrappingWidth": 240},  # the labels' width, in pixels
}
DRAW = """async ([id, text]) => {
    const {svg} = await mermaid.render(id, text);
    const drawn = new DOMParser().parseFromString(svg, "image/svg+xml");
    drawn.documentElement.style.backgroundColor = "white";
    return new XMLSerializer().serializeToString(drawn);
}"""


async def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch()
        page = await browser.new_page()
        await page.add_script_tag(url=MERMAID)
        await page.evaluate("config => mermaid.initialize(config)", CONFIG)
        for source in sorted(SOURCES.glob("*.mmd")):
            svg = await page.evaluate(DRAW, [source.stem, source.read_text()])
            (OUT / f"{source.stem}.svg").write_text(svg + "\n")
            print(f"{source.stem}.svg")
        await browser.close()


if __name__ == "__main__":
    asyncio.run(main())
