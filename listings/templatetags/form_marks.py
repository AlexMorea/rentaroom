"""
Required / optional markers for form labels, the same on every form:

    <label for="{{ form.title.id_for_label }}">Title {% mark form.title %}</label>

A required field gets a red asterisk (and "required" for screen readers),
an optional one gets "(optional)". The marker comes from the form field
itself, so a label can't call a field optional while the form refuses it
blank, or the other way round.

A field the form only requires in some cases - a landlord's address at
signup, which the page shows only once "Landlord" is picked - passes
required=True (or False) where the template already knows which case it
is in.

{% form_legend %} explains the asterisk once at the top of a longer form.

Loaded for every template (settings.TEMPLATES "builtins"), so there's no
{% load %} to forget.
"""
from django import template
from django.utils.safestring import mark_safe

register = template.Library()

REQUIRED_HTML = '<span class="f-req" aria-hidden="true">*</span><span class="sr-only"> (required)</span>'
OPTIONAL_HTML = '<span class="f-opt">(optional)</span>'


def is_required(field) -> bool:
    return bool(getattr(getattr(field, "field", None), "required", False))


@register.simple_tag
def mark(field=None, required=None):
    if required is None:
        required = is_required(field)
    return mark_safe(REQUIRED_HTML if required else OPTIONAL_HTML)


@register.simple_tag
def form_legend():
    return mark_safe(
        '<p class="f-legend"><span class="f-req" aria-hidden="true">*</span> '
        "Required. Everything else is optional.</p>"
    )
