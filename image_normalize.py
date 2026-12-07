"""Downscale oversized inline images before forwarding to an upstream model.

The upstream model may enforce a per-image byte cap (for example
gpt-6.1-sol rejects images larger than 1 MiB).  This module changes only
data: URLs in JSON request bodies; remote URLs are never fetched.
"""
from __future__ import annotations

import base64
import io
import re
from typing import Any

MAX_IMAGE_BYTES = 1024 * 1024
_DATA_URL = re.compile(r"^data:(image/[a-zA-Z0-9.+-]+);base64,", re.I)


def _encode(image, fmt: str, **kwargs) -> bytes:
    buffer = io.BytesIO()
    image.save(buffer, format=fmt, **kwargs)
    return buffer.getvalue()


def _shrink(data: bytes, max_bytes: int) -> tuple[bytes, str] | None:
    try:
        from PIL import Image
    except ImportError:
        return None
    try:
        source = Image.open(io.BytesIO(data))
        source.load()
    except Exception:
        return None
    if len(data) <= max_bytes:
        return data, (source.format or "PNG").upper()
    has_alpha = source.mode in ("RGBA", "LA") or (source.mode == "P" and "transparency" in source.info)
    image = source.convert("RGBA" if has_alpha else "RGB")
    width, height = image.size
    # Prefer JPEG for opaque photos; keep PNG when transparency matters.
    fmt = "PNG" if has_alpha else "JPEG"
    best = None
    for scale in (1.0, 0.9, 0.8, 0.7, 0.6, 0.5, 0.4, 0.3, 0.25):
        resized = image.resize((max(1, int(width * scale)), max(1, int(height * scale))), Image.Resampling.LANCZOS)
        if fmt == "JPEG":
            for quality in (88, 80, 72, 64, 56, 48):
                encoded = _encode(resized, "JPEG", quality=quality, optimize=True, progressive=True)
                if len(encoded) <= max_bytes:
                    return encoded, "JPEG"
                best = encoded
        else:
            encoded = _encode(resized, "PNG", optimize=True)
            if len(encoded) <= max_bytes:
                return encoded, "PNG"
            best = encoded
    if best is not None:
        return best, fmt
    return None


def normalize(value: Any, max_bytes: int = MAX_IMAGE_BYTES) -> tuple[Any, int]:
    """Return (value, number_of_images_changed).  Recurses into dict/list."""
    changed = 0
    if isinstance(value, dict):
        for key, item in list(value.items()):
            if key in ("image_url", "url") and isinstance(item, str):
                match = _DATA_URL.match(item)
                if not match:
                    continue
                try:
                    raw = base64.b64decode(item[match.end():], validate=True)
                except (ValueError, base64.binascii.Error):
                    continue
                if len(raw) <= max_bytes:
                    continue
                shrunk = _shrink(raw, max_bytes)
                if shrunk is None:
                    continue
                encoded, fmt = shrunk
                value[key] = f"data:image/{fmt.lower()};base64," + base64.b64encode(encoded).decode("ascii")
                changed += 1
            else:
                child, count = normalize(item, max_bytes)
                if count:
                    value[key] = child
                    changed += count
    elif isinstance(value, list):
        for index, item in enumerate(list(value)):
            child, count = normalize(item, max_bytes)
            if count:
                value[index] = child
                changed += count
    return value, changed
