from django import template

from listings.contact_text import hide_contact_details

register = template.Library()


@register.filter(is_safe=True)
def hide_contacts(value):
    """A listing's title or description with any phone number, email or
    WhatsApp link shown as "[contact details hidden]". The forms refuse
    these now; this covers listings saved before that."""
    return hide_contact_details(str(value or ""))
