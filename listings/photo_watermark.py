"""
Preparing a room photo before it's stored.

Every photo a landlord uploads is re-saved here before it goes to
Cloudinary:

- a small "Rooms4You.co.za" mark goes in the bottom-right corner, so a
  photo copied into a fake Facebook or WhatsApp ad still shows where the
  real listing is;
- the photo's hidden data (EXIF) is dropped. Phone photos carry the GPS
  position they were taken at, which would give away the exact address
  we keep private until a tenant gets in touch;
- it's turned the right way up, and made no larger than the site ever
  shows (1600px on the long side), as a JPEG.

The mark doesn't say "Verified": most landlords aren't verified yet, and a
stolen photo saying so would help the scammer, not the tenant.
"""
from __future__ import annotations

import io
import logging
from functools import lru_cache
from pathlib import Path

from django.core.files.uploadedfile import SimpleUploadedFile
from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps

logger = logging.getLogger(__name__)

WATERMARK_TEXT = "Rooms4You.co.za"
FONT_PATH = Path(__file__).resolve().parent / "assets" / "Inter-SemiBold.ttf"

# The largest the site ever shows a photo (RoomImage stores no bigger).
MAX_SIDE = 1600
JPEG_QUALITY = 88

# The mark's text is this share of the photo's shorter side: about 9px
# tall on a phone-sized card, and never wider than MAX_MARK_WIDTH of it.
MARK_SIZE = 0.036
MAX_MARK_WIDTH = 0.42
MARK_MARGIN = 0.03
MARK_ALPHA = 190      # white text, out of 255
SHADOW_ALPHA = 140    # soft dark glow behind it, so it reads on white walls

# Decoding a photo takes width x height x 4 bytes of memory. A JPEG is
# decoded at reduced size (Image.draft), so it can be large; other
# formats are decoded in full, so they're capped lower. Above these a
# small file could hold enough pixels to run the server out of memory.
MAX_JPEG_PIXELS = 120_000_000
MAX_OTHER_PIXELS = 30_000_000


def too_many_pixels(img: Image.Image) -> bool:
    limit = MAX_JPEG_PIXELS if img.format == "JPEG" else MAX_OTHER_PIXELS
    return img.width * img.height > limit


@lru_cache(maxsize=32)
def _font(size: int):
    try:
        return ImageFont.truetype(str(FONT_PATH), size)
    except OSError:
        logger.warning("Watermark font missing at %s; using Pillow's built-in font", FONT_PATH)
        return ImageFont.load_default(size=size)


def _flatten(img: Image.Image) -> Image.Image:
    """RGB, with any transparent parts (PNG, WebP) on white."""
    if img.mode in ("RGBA", "LA", "PA") or (img.mode == "P" and "transparency" in img.info):
        rgba = img.convert("RGBA")
        background = Image.new("RGB", rgba.size, "white")
        background.paste(rgba, mask=rgba.getchannel("A"))
        return background
    return img if img.mode == "RGB" else img.convert("RGB")


def _add_mark(img: Image.Image) -> Image.Image:
    width, height = img.size
    short = min(width, height)
    size = max(11, round(short * MARK_SIZE))
    font = _font(size)
    while size > 11 and font.getbbox(WATERMARK_TEXT)[2] > width * MAX_MARK_WIDTH:
        size -= 1
        font = _font(size)

    left, top, right, bottom = (int(v) for v in font.getbbox(WATERMARK_TEXT))
    text_w, text_h = right - left, bottom - top
    pad = max(4, round(size * 0.35))
    margin = max(6, round(short * MARK_MARGIN))

    # Drawn on a patch just big enough for the text and its glow, not a
    # layer the size of the photo - far less memory and blur work.
    patch = (text_w + pad * 2, text_h + pad * 2)
    origin = (-left + pad, -top + pad)

    glow = Image.new("RGBA", patch, (0, 0, 0, 0))
    ImageDraw.Draw(glow).text(
        origin, WATERMARK_TEXT, font=font, fill=(0, 0, 0, SHADOW_ALPHA),
        stroke_width=max(1, size // 14), stroke_fill=(0, 0, 0, SHADOW_ALPHA),
    )
    glow = glow.filter(ImageFilter.GaussianBlur(radius=max(1.0, size * 0.12)))

    text = Image.new("RGBA", patch, (0, 0, 0, 0))
    ImageDraw.Draw(text).text(origin, WATERMARK_TEXT, font=font, fill=(255, 255, 255, MARK_ALPHA))
    mark = Image.alpha_composite(glow, text)

    x = width - margin - text_w - pad
    y = height - margin - text_h - pad
    img.paste(mark, (x, y), mark)
    return img


def watermark_photo(source) -> bytes:
    """The photo in `source` (a file or file-like object) as JPEG bytes:
    the right way up, at most MAX_SIDE, without EXIF, with the mark."""
    with Image.open(source) as original:
        if too_many_pixels(original):
            raise ValueError(f"Photo is too large to process ({original.width}x{original.height})")
        if original.format == "JPEG":
            # Decodes a 12-50 megapixel phone photo at 1/2-1/8 scale.
            original.draft(original.mode, (MAX_SIDE, MAX_SIDE))
        img = ImageOps.exif_transpose(original)
        img = _flatten(img)
    img.thumbnail((MAX_SIDE, MAX_SIDE), Image.Resampling.LANCZOS)
    img = _add_mark(img)

    out = io.BytesIO()
    # No exif= argument: nothing from the original's metadata is kept.
    img.save(out, "JPEG", quality=JPEG_QUALITY, optimize=True, progressive=True)
    return out.getvalue()


def _jpeg_name(name: str) -> str:
    stem = Path(name or "photo").stem[:80] or "photo"
    return f"{stem}.jpg"


def prepare_room_photo(upload) -> tuple[object, bool]:
    """(file to store, watermarked?) for an uploaded photo that already
    passed is_valid_room_image. If it can't be processed, the original
    is stored as before - a landlord never loses a photo over this - and
    the hourly watermark_room_photos job tries it again later."""
    try:
        data = watermark_photo(upload)
    except Exception:  # noqa: BLE001 - Pillow raises many kinds; never block an upload
        logger.exception("Could not watermark photo %s; storing it as uploaded", getattr(upload, "name", ""))
        upload.seek(0)
        return upload, False
    return SimpleUploadedFile(_jpeg_name(upload.name), data, content_type="image/jpeg"), True
