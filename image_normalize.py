"""Downscale inline images only to an explicit upstream per-image byte cap.

Callers must supply a positive byte limit parsed from a concrete upstream
rejection. Without that evidence this module leaves the request unchanged.
Only inline image data in JSON bodies is changed; remote URLs are never fetched.
"""
from __future__ import annotations

import base64
import io
import re
from typing import Any

# Compatibility value for callers that explicitly choose this byte cap.
# The default normalizer remains pass-through until a caller supplies a limit.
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
        if getattr(source, 'is_animated', False) or getattr(source, 'n_frames', 1) > 1:
            return None
        source.load()
    except Exception:
        return None
    if len(data) <= max_bytes:
        return data, (source.format or "PNG").upper()
    has_alpha = source.mode in ("RGBA", "LA") or "transparency" in source.info
    from PIL import ImageOps
    image = ImageOps.exif_transpose(source).convert("RGBA" if has_alpha else "RGB")
    width, height = image.size
    # Prefer JPEG for opaque photos; keep PNG when transparency matters.
    fmt = "PNG" if has_alpha else "JPEG"
    for scale in (1.0, 0.9, 0.8, 0.7, 0.6, 0.5, 0.4, 0.3, 0.25):
        resized = image.resize((max(1, int(width * scale)), max(1, int(height * scale))), Image.Resampling.LANCZOS)
        if fmt == "JPEG":
            for quality in (88, 80, 72, 64, 56, 48):
                encoded = _encode(resized, "JPEG", quality=quality, optimize=True, progressive=True)
                if len(encoded) <= max_bytes:
                    return encoded, "JPEG"
        else:
            encoded = _encode(resized, "PNG", optimize=True)
            if len(encoded) <= max_bytes:
                return encoded, "PNG"
    return None


_MIME = {"JPEG": "image/jpeg", "PNG": "image/png"}


def _shrink_b64(value: str, max_bytes: int, *, require_all=False) -> tuple[str, str] | None:
    try:
        raw = base64.b64decode(value, validate=True)
    except (ValueError, base64.binascii.Error):
        if require_all:
            raise
        return None
    if len(raw) <= max_bytes:
        return None
    shrunk = _shrink(raw, max_bytes)
    if shrunk is None:
        if require_all:
            raise ValueError("unencodable inline image")
        return None
    encoded, fmt = shrunk
    return base64.b64encode(encoded).decode("ascii"), _MIME.get(fmt, "image/png")


def normalize(value: Any, max_bytes: int | None = None, *, require_all=False) -> tuple[Any, int]:
    """Return (value, number_of_images_changed).

    Supports OpenAI image_url data URLs, Anthropic base64 image sources, and
    Gemini inline_data/inlineData blocks.  Remote URLs are never fetched.
    """
    if isinstance(max_bytes, bool) or not isinstance(max_bytes, int) or max_bytes <= 0:
        return value, 0
    changed = 0
    if isinstance(value, dict):
        # Anthropic: {"type":"image","source":{"type":"base64","media_type":"image/png","data":"..."}}
        source = value.get("source")
        if isinstance(source, dict) and source.get("type") == "base64":
            media = str(source.get("media_type") or "").lower()
            raw = source.get("data")
            if media.startswith("image/") and isinstance(raw, str):
                shrunk = _shrink_b64(raw, max_bytes, require_all=require_all)
                if shrunk is not None:
                    data, mime = shrunk
                    source["data"] = data
                    source["media_type"] = mime
                    changed += 1
        # Gemini: {"inline_data":{"mime_type":"image/png","data":"..."}}
        for block_key in ("inline_data", "inlineData"):
            block = value.get(block_key)
            if isinstance(block, dict):
                mime_key = "mime_type" if "mime_type" in block else "mimeType"
                media = str(block.get(mime_key) or "").lower()
                raw = block.get("data")
                if media.startswith("image/") and isinstance(raw, str):
                    shrunk = _shrink_b64(raw, max_bytes, require_all=require_all)
                    if shrunk is not None:
                        data, mime = shrunk
                        block["data"] = data
                        block[mime_key] = mime
                        changed += 1
        for key, item in list(value.items()):
            if key in ("image_url", "url", "image", "data") and isinstance(item, str):
                if key == "data" and isinstance(value.get("source"), dict):
                    continue
                match = _DATA_URL.match(item)
                if not match:
                    continue
                try:
                    raw = base64.b64decode(item[match.end():], validate=True)
                except (ValueError, base64.binascii.Error):
                    if require_all:
                        raise
                    continue
                if len(raw) <= max_bytes:
                    continue
                shrunk = _shrink(raw, max_bytes)
                if shrunk is None:
                    if require_all:
                        raise ValueError("unencodable inline image")
                    continue
                encoded, fmt = shrunk
                value[key] = f"data:{_MIME.get(fmt, 'image/png')};base64," + base64.b64encode(encoded).decode("ascii")
                changed += 1
            elif key in ("input", "output", "messages", "content", "contents", "parts", "image_url",
                        "image", "images", "request", "response", "instances", "data"):
                # Do not reinterpret metadata, tools, schemas or function arguments as image inputs.
                child, count = normalize(item, max_bytes, require_all=require_all)
                if count:
                    value[key] = child
                    changed += count
    elif isinstance(value, list):
        for index, item in enumerate(list(value)):
            child, count = normalize(item, max_bytes, require_all=require_all)
            if count:
                value[index] = child
                changed += count
    return value, changed
