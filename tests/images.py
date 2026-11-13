"""Real images for tests: icons are decoded, so signatures alone won't do."""

from __future__ import annotations

import io

from PIL import Image


def image(size: int = 16, image_format: str = "PNG") -> bytes:
    """A square image of `size` pixels, in a format Pillow writes."""
    out = io.BytesIO()
    picture = Image.new("RGBA", (size, size), (200, 30, 90, 255))
    if image_format == "JPEG":  # no transparency
        picture = picture.convert("RGB")
    picture.save(out, image_format)
    return out.getvalue()
