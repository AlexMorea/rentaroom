import html
import re

from django.core.mail import EmailMultiAlternatives
from django.template.loader import render_to_string
from django.utils.html import strip_tags


def html_to_text(markup: str) -> str:
    """A readable plain-text version of an HTML email. The text part used
    to be the literal string "Rooms4You Notification" for every email, so
    text-only mail apps never saw the OTP code or link, and the mismatch
    between the two parts is a classic spam-filter signal."""
    text = re.sub(r"(?is)<(script|style|head)\b.*?</\1>", " ", markup or "")
    text = re.sub(r"(?i)<br\s*/?>|</(p|div|h[1-6]|li|tr)>", "\n", text)
    text = html.unescape(strip_tags(text))
    lines = [" ".join(line.split()) for line in text.splitlines()]
    text = "\n".join(line for line in lines if line)
    return text or "Rooms4You Notification"


def send_template_email(subject, to_email, template, context):
    html_content = render_to_string(template, context)

    email = EmailMultiAlternatives(
        subject=subject,
        body=html_to_text(html_content),
        to=[to_email],
    )

    email.attach_alternative(html_content, "text/html")
    email.send()
