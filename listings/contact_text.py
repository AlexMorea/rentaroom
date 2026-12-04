"""
Phone numbers, email addresses and WhatsApp links typed into a listing's
own text (title, description, house rules).

Tenants contact a landlord with the listing's Call, WhatsApp and message
buttons, which use the contact details the landlord gives in their own
fields. Scammers put a number in the description instead, to move
tenants off Rooms4You and away from the safety checks. So the listing
forms refuse these (see contact_details_in), listings that already have
one show it hidden (hide_contact_details), and the risk review flags them
(listings.risk, "contact_in_text").
"""
from __future__ import annotations

import re

# What people put between digits: spaces, dashes, dots, slashes, brackets.
_SEP = r"[\s\-./()]*"

_PHONE_RE = re.compile(
    r"(?<![\d+])"
    r"(?:"
    rf"\+{_SEP}\d(?:{_SEP}\d){{8,13}}"   # +27 72 123 4567, +263 77 123 4567
    rf"|27(?:{_SEP}\d){{9}}"             # 27 72 123 4567 (country code, no +)
    rf"|0(?:{_SEP}\d){{8,10}}"           # 072 123 4567, 012-345-6789
    r")"
    r"(?!\d)"
)

# A letter O typed for a zero: "O72 123 4567", "07O 123 4567".
_LETTER_O_RE = re.compile(r"(?<=[\d\s\-./()])[oO](?=[\s\-./()]*\d)|(?<![A-Za-z])[oO](?=[\s\-./()]*\d\d)")

_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}")

_WHATSAPP_LINK_RE = re.compile(
    r"(?:https?://)?(?:www\.)?\b(?:wa\.me|api\.whatsapp\.com|chat\.whatsapp\.com|whatsapp\.com/send)\b\S*",
    re.IGNORECASE,
)

CONTACT_IN_TEXT_MESSAGE = (
    'Please take out "{found}". Phone numbers, email addresses and WhatsApp links '
    "can't go in the listing text: tenants reach you with the Call, WhatsApp and "
    "message buttons, which use the contact details further down this form."
)

HIDDEN_LABEL = "[contact details hidden]"


def _find(text: str):
    """(start, end) of each contact detail in `text`, in order."""
    if not text:
        return []
    # Same length as the original, so positions still line up.
    normalised = _LETTER_O_RE.sub("0", text)
    spans = []
    for pattern, source in ((_WHATSAPP_LINK_RE, text), (_EMAIL_RE, text), (_PHONE_RE, normalised)):
        for match in pattern.finditer(source):
            start, end = match.span()
            # Trim separators the phone pattern may have swallowed at the end,
            # and take in an opening bracket: "(072) 123 4567".
            while end > start and source[end - 1] in " -./(":
                end -= 1
            if start > 0 and source[start - 1] == "(":
                start -= 1
            if not any(start < e and s < end for s, e in spans):
                spans.append((start, end))
    return sorted(spans)


def contact_details_in(text: str) -> list[str]:
    """Each phone number, email address or WhatsApp link in `text`, as
    typed. Empty when there are none."""
    return [text[start:end] for start, end in _find(text)]


def hide_contact_details(text: str) -> str:
    """`text` with each contact detail replaced by HIDDEN_LABEL."""
    spans = _find(text)
    if not spans:
        return text
    out, pos = [], 0
    for start, end in spans:
        out.append(text[pos:start])
        out.append(HIDDEN_LABEL)
        pos = end
    out.append(text[pos:])
    return "".join(out)


def contact_error(text: str) -> str | None:
    """The form error for `text`, or None when it has no contact details."""
    found = contact_details_in(text)
    if not found:
        return None
    return CONTACT_IN_TEXT_MESSAGE.format(found=found[0].strip())
