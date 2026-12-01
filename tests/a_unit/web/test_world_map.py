"""The report's world map, as scripts/build_world_map.py draws it."""

from __future__ import annotations

import re

from passerby.web.ui import GLOBALS, STATIC_DIR

WORLD = (STATIC_DIR / "world.svg").read_text()


def test_the_countries_have_their_iso_codes() -> None:
    codes = set(re.findall(r'<path id="([A-Z]{2})"', WORLD))
    # France and Norway have no ISO_A2 in Natural Earth: ISO_A2_EH is used.
    assert {"FR", "NO", "US", "DE", "GB", "CN", "IN", "BR", "JP", "AU"} <= codes
    assert '<g id="land">' in WORLD


def test_the_pages_draw_it_in_its_own_viewbox() -> None:
    assert f'viewBox="{GLOBALS["world_viewbox"]}"' in WORLD
