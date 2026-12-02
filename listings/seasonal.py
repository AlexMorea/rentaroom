"""
Seasonal look for the home page hero - decorations only, no wording
changes (the way Google and other big sites dress up for the season).

December is festive (lights, baubles, holly, sparkles); from 1 January
the hero goes back to its normal look on its own, no deploy needed. The
date is South African time (settings.TIME_ZONE), so the switch happens
at midnight SAST.

SEASONAL_THEME (env/setting) overrides the calendar:
  auto    - the default: follow the date
  festive - force the festive look (e.g. to preview it)
  off     - never decorate
"""
from datetime import date

from django.conf import settings
from django.utils import timezone

FESTIVE = "festive"


def hero_season(today: date | None = None) -> str:
    """The decoration set the home hero should wear today: "festive" or ""."""
    mode = str(getattr(settings, "SEASONAL_THEME", "auto") or "auto").strip().lower()
    if mode in ("off", "none", "0", "false"):
        return ""
    if mode == FESTIVE:
        return FESTIVE
    today = today or timezone.localdate()
    if today.month == 12:
        return FESTIVE
    return ""
