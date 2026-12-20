"""
Cloudinary delivery URLs with real transformations.

The templates used to do `{{ img.image.url|add:'?f_auto,q_auto,w=700,c_fill' }}`.
Cloudinary ignores query strings - transformations only work as a path
segment (.../image/upload/f_auto,q_auto,w_700/...), and "w=700" isn't
even valid syntax - so every card silently downloaded the full-size
original phone photo (often 3-8 MB). On a page of eight cards that's tens
of MB of a tenant's prepaid data.

    {% load image_tags %}
    <img src="{{ img.image|cl_url:'card' }}" srcset="{{ img.image|cl_srcset:'card' }}" sizes="...">

f_auto serves WebP/AVIF to browsers that support them, q_auto picks the
lowest quality that still looks right, and srcset lets a small phone take
a small file. Anything that isn't a Cloudinary resource (local files in
development, a plain URL) is returned unchanged.
"""
from django import template

register = template.Library()

# preset -> (transformation, srcset widths). Heights follow the aspect
# ratio the layout shows (cards are 4:3).
PRESETS = {
    # Browse cards: the whole photo, fitted inside 600x450 (never cropped,
    # never bigger than the card needs). The card shows it on a blurred
    # copy of itself.
    "card": ({"width": 600, "height": 450, "crop": "limit"}, (360, 600, 900)),
    "detail": ({"width": 1200, "crop": "limit"}, (480, 800, 1200)),
    "thumb": ({"width": 320, "height": 240, "crop": "fill", "gravity": "auto"}, (160, 320)),
    # Small but whole (never cropped): landlords' photo tiles, so they see
    # the entire photo they uploaded.
    "preview": ({"width": 480, "crop": "limit"}, (240, 480)),
    # Fullscreen photo viewer on the room page: the whole photo, sharp on
    # big screens, never cropped.
    "full": ({"width": 2000, "crop": "limit"}, (800, 1200, 1600, 2000)),
    # Link previews (WhatsApp, Facebook, TikTok): fixed 1200x630 JPEG.
    # WhatsApp silently drops previews whose image is too heavy.
    "og": ({"width": 1200, "height": 630, "crop": "fill", "gravity": "auto", "fetch_format": "jpg", "quality": "auto:eco"}, ()),
}

BASE = {"fetch_format": "auto", "quality": "auto", "secure": True}


def _options(preset, width=None):
    transformation, _widths = PRESETS.get(preset, PRESETS["card"])
    options = {**BASE, **transformation}
    if width:
        if "height" in options:
            options["height"] = round(options["height"] * width / options["width"])
        options["width"] = width
    return options


def _plain_url(image) -> str:
    try:
        return str(getattr(image, "url", "") or image or "")
    except Exception:  # noqa: BLE001 - e.g. a file field with no file
        return ""


def _build(image, preset, width=None) -> str:
    if not image:
        return ""
    build_url = getattr(image, "build_url", None)
    if callable(build_url) and getattr(image, "public_id", None):
        try:
            return str(build_url(**_options(preset, width)))
        except Exception:  # noqa: BLE001 - never break a page over an image URL
            return _plain_url(image)
    return _plain_url(image)


@register.filter
def cl_url(image, preset="card") -> str:
    return _build(image, preset)


@register.filter
def cl_srcset(image, preset="card") -> str:
    if not image or not callable(getattr(image, "build_url", None)) or not getattr(image, "public_id", None):
        return ""
    _transformation, widths = PRESETS.get(preset, PRESETS["card"])
    return ", ".join(f"{_build(image, preset, w)} {w}w" for w in widths)
