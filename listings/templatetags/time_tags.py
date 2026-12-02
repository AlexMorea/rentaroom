from django import template
from django.utils import timezone
from django.utils.timesince import timesince

register = template.Library()


@register.filter
def ago(value):
    """
    "3 hours ago": only the largest unit. Django's |timesince gives two
    ("3 hours, 58 minutes"), which wraps on room cards and overflowed the
    inbox on small phones, and the second unit adds nothing at a glance.
    """
    if not value:
        return ""
    if (timezone.now() - value).total_seconds() < 60:
        return "just now"
    # timesince() gives "3 hours, 58 minutes"; keep the first unit.
    return f"{timesince(value).split(',')[0]} ago"
