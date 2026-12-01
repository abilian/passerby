"""Build the report's world map, src/passerby/web/static/world.svg, from Natural
Earth's 1:110m countries (public domain, https://www.naturalearthdata.com):

    curl -LO https://raw.githubusercontent.com/nvkelso/natural-earth-vector/master/geojson/ne_110m_admin_0_countries.geojson
    uv run python scripts/build_world_map.py ne_110m_admin_0_countries.geojson

The map is in the Natural Earth projection, without Antarctica, its outlines
simplified to stay small. Each country is a path whose id is its ISO 3166
alpha-2 code, as GeoIP gives it; all of them together make the group "land".
"""

from __future__ import annotations

import json
import math
import sys
from pathlib import Path

OUT = Path(__file__).parent.parent / "src/passerby/web/static/world.svg"
WIDTH = 1000  # the viewBox's
TOLERANCE = 0.6  # of the simplification, in viewBox units


def project(lon: float, lat: float) -> tuple[float, float]:
    """The Natural Earth projection (Šavrič et al., 2015), in radians."""
    lam, phi = math.radians(lon), math.radians(lat)
    p2 = phi * phi
    p4 = p2 * p2
    x = lam * (
        0.8707 - 0.131979 * p2 + p4 * (-0.013791 + p4 * (0.003971 * p2 - 0.001529 * p4))
    )
    y = phi * (
        1.007226 + p2 * (0.015085 + p4 * (-0.044475 + 0.028874 * p2 - 0.005916 * p4))
    )
    return x, y


def simplify(
    points: list[tuple[float, float]], tolerance: float
) -> list[tuple[float, float]]:
    """Douglas-Peucker: the points that keep the line within `tolerance`."""
    if len(points) < 3:
        return points
    (x1, y1), (x2, y2) = points[0], points[-1]
    length = math.hypot(x2 - x1, y2 - y1) or 1e-9
    distances = [
        abs((x2 - x1) * (y1 - y) - (x1 - x) * (y2 - y1)) / length
        for x, y in points[1:-1]
    ]
    farthest = max(range(len(distances)), key=distances.__getitem__)
    if distances[farthest] <= tolerance:
        return [points[0], points[-1]]
    split = farthest + 1
    return simplify(points[: split + 1], tolerance)[:-1] + simplify(
        points[split:], tolerance
    )


def simplify_ring(
    ring: list[tuple[float, float]], tolerance: float
) -> list[tuple[float, float]]:
    """A closed ring simplified: in two halves, from its first point to the
    farthest one and back (on a closed ring, the first and last points are
    the same, which leaves Douglas-Peucker no line to measure from)."""
    x0, y0 = ring[0]
    far = max(
        range(len(ring)), key=lambda i: math.hypot(ring[i][0] - x0, ring[i][1] - y0)
    )
    return simplify(ring[: far + 1], tolerance)[:-1] + simplify(ring[far:], tolerance)


def main(source: str) -> None:
    features = json.loads(Path(source).read_text())["features"]
    rings_by_code: list[tuple[str, list[list[tuple[float, float]]]]] = []
    for feature in features:
        props, geometry = feature["properties"], feature["geometry"]
        if props["NAME"] == "Antarctica":
            continue
        polygons = geometry["coordinates"]
        if geometry["type"] == "Polygon":
            polygons = [polygons]
        rings = [
            [project(lon, lat) for lon, lat in ring]
            for polygon in polygons
            for ring in polygon
        ]
        code = props["ISO_A2_EH"] if props["ISO_A2_EH"] != "-99" else ""
        rings_by_code.append((code, rings))

    xs = [x for _, rings in rings_by_code for ring in rings for x, _ in ring]
    ys = [y for _, rings in rings_by_code for ring in rings for _, y in ring]
    scale = WIDTH / (max(xs) - min(xs))
    height = round((max(ys) - min(ys)) * scale)

    def path(rings: list[list[tuple[float, float]]]) -> str:
        parts = []
        for ring in rings:
            points = [((x - min(xs)) * scale, (max(ys) - y) * scale) for x, y in ring]
            kept = simplify_ring(points, TOLERANCE)
            if len(kept) >= 3:
                parts.append("M" + "L".join(f"{x:.1f},{y:.1f}" for x, y in kept) + "Z")
        return "".join(parts)

    paths = []
    for code, rings in sorted(rings_by_code):
        d = path(rings)
        if d:
            paths.append(f'<path id="{code}" d="{d}"/>' if code else f'<path d="{d}"/>')
    OUT.write_text(
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {WIDTH} {height}">'
        "<!-- Natural Earth (public domain), built by scripts/build_world_map.py -->"
        f'<g id="land">{"".join(paths)}</g></svg>\n'
    )
    print(
        f"{OUT}: {len(paths)} paths, {OUT.stat().st_size // 1024} KB, {WIDTH}x{height}"
    )


if __name__ == "__main__":
    main(sys.argv[1])
