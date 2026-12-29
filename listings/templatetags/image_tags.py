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
from itertools import islice

import cloudinary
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


# Built links, remembered per worker. A Browse page needs about 370 of
# them (every size of every card photo) and building one takes the
# Cloudinary library ~0.2 ms, which was over half the time a Browse page
# took. A photo's links never change: a new upload gets a new version, and
# the version is part of the key. Oldest entries are dropped past the cap
# (~20,000 links, a few MB).
_URL_CACHE: dict[tuple, str] = {}
_URL_CACHE_MAX = 20_000


def _remember(key: tuple, url: str) -> None:
    if len(_URL_CACHE) >= _URL_CACHE_MAX:
        for old in list(islice(_URL_CACHE, _URL_CACHE_MAX // 10)):
            _URL_CACHE.pop(old, None)
    _URL_CACHE[key] = url


def _build(image, preset, width=None) -> str:
    if not image:
        return ""
    build_url = getattr(image, "build_url", None)
    public_id = getattr(image, "public_id", None)
    if callable(build_url) and public_id:
        key = (
            cloudinary.config().cloud_name, public_id, getattr(image, "version", None),
            getattr(image, "format", None), getattr(image, "type", None),
            getattr(image, "resource_type", None), preset, width,
        )
        url = _URL_CACHE.get(key)
        if url is None:
            try:
                url = str(build_url(**_options(preset, width)))
            except Exception:  # noqa: BLE001 - never break a page over an image URL
                return _plain_url(image)
            _remember(key, url)
        return url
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
