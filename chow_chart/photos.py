"""Recipe photos saved under the profile, never under web/.

Magic bytes decide the type. Pillow strips EXIF and limits the long edge.
If Pillow is missing the original file is not stored.
"""

from __future__ import annotations

import io
import re
from pathlib import Path

from .services.common import HearthError

MAX_PHOTO_BYTES = 8 * 1024 * 1024
MAX_PHOTO_PIXELS = 40_000_000
MAX_PHOTO_EDGE = 12_000
_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,180}$")


def sniff(data: bytes) -> str:
    if data.startswith(b"\xff\xd8\xff"):
        return "jpeg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    raise HearthError("bad_photo", "Use a JPEG, PNG, or WebP image.")


def safe_name(name: str) -> bool:
    if not name or "/" in name or "\\" in name or ".." in name:
        return False
    return _NAME.fullmatch(name) is not None


def upload_file(home: Path, name: str) -> Path:
    if not safe_name(name):
        raise HearthError("bad_path", "That action does not exist.")
    root = (Path(home) / "uploads").resolve()
    path = (root / name).resolve()
    try:
        path.relative_to(root)
    except ValueError as exc:
        raise HearthError("bad_path", "That action does not exist.") from exc
    return path


def prepare(data: bytes) -> tuple[bytes, str]:
    """Return encoded bytes and a file extension. Does not write a file."""
    if len(data) > MAX_PHOTO_BYTES:
        raise HearthError("too_large", "That photo is larger than 8 MB.")
    kind = sniff(data)
    image_mod, ops = _pillow()
    try:
        image = image_mod.open(io.BytesIO(data))
        width, height = image.size
        if width <= 0 or height <= 0 or width * height > MAX_PHOTO_PIXELS or max(width, height) > MAX_PHOTO_EDGE:
            raise HearthError("bad_photo", "That image has too many pixels to store.")
        image.load()
    except HearthError:
        raise
    except image_mod.DecompressionBombError as exc:
        raise HearthError("bad_photo", "That image is too large to open.") from exc
    except (image_mod.UnidentifiedImageError, OSError) as exc:
        raise HearthError("bad_photo", "That file could not be read as an image.") from exc
    image = ops.exif_transpose(image) or image
    long_edge = max(image.size) if image.size else 0
    if long_edge > 1200:
        resample = getattr(getattr(image_mod, "Resampling", image_mod), "LANCZOS")
        image.thumbnail((1200, 1200), resample)
    if kind == "webp":
        if image.mode not in {"RGB", "RGBA"}:
            image = image.convert("RGBA" if "A" in image.getbands() else "RGB")
        clean = image_mod.new(image.mode, image.size)
        clean.paste(image)
        buf = io.BytesIO()
        try:
            clean.save(buf, format="WEBP", quality=80, method=4)
        except OSError as exc:
            raise HearthError("bad_photo", "That image could not be saved as WebP.") from exc
        return buf.getvalue(), ".webp"
    clean = _rgb(image, image_mod)
    buf = io.BytesIO()
    try:
        clean.save(buf, format="JPEG", quality=85, optimize=True)
    except OSError as exc:
        raise HearthError("bad_photo", "That image could not be saved as JPEG.") from exc
    return buf.getvalue(), ".jpg"


def _rgb(image, image_mod):
    if image.mode == "RGB":
        flat = image
    else:
        rgba = image.convert("RGBA")
        flat = image_mod.new("RGB", rgba.size, (255, 255, 255))
        flat.paste(rgba, mask=rgba.getchannel("A"))
    clean = image_mod.new("RGB", flat.size)
    clean.paste(flat)
    return clean


def _pillow():
    try:
        from PIL import Image, ImageOps
    except ImportError as exc:
        raise HearthError(
            "needs_pillow",
            "Pillow is not installed, so the photo was not stored. Install Pillow and try again.",
        ) from exc
    return Image, ImageOps
