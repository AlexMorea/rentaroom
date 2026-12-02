import html
import logging
import re

from django.conf import settings
from django.core.mail import EmailMultiAlternatives
from django.template.loader import render_to_string
from django.utils.html import strip_tags

logger = logging.getLogger(__name__)


def _text_link(match) -> str:
    href = html.unescape(match.group(1)).strip()
    label = " ".join(html.unescape(strip_tags(match.group(2))).split())
    if not label:
        return ""  # an image link, such as the logo
    if href.lower().startswith("mailto:"):
        return label
    if not href or href.startswith("#"):
        return label
    if label and label not in href:
        return f"{label}: {href}"
    return href


def html_to_text(markup: str) -> str:
    """A readable plain-text version of an HTML email. The text part used
    to be the literal string "Rooms4You Notification" for every email, so
    text-only mail apps never saw the OTP code or link, and the mismatch
    between the two parts is a classic spam-filter signal."""
    text = re.sub(r"(?is)<(script|style|head)\b.*?</\1>", " ", markup or "")
    # The hidden inbox-preview line (and its spacer characters) is for the
    # HTML version only.
    text = re.sub(r"(?is)<div[^>]*display:\s*none[^>]*>.*?</div>", " ", text)
    text = re.sub("[\u200b\u2007\ufeff\u034f]", "", text)
    # Buttons and links keep their address ("Choose a new password:
    # https://..."), or a text-only mail app shows a button with no link.
    text = re.sub(r"""(?is)<a\s[^>]*href=["']([^"']*)["'][^>]*>(.*?)</a>""", _text_link, text)
    text = re.sub(r"(?i)<br\s*/?>|</(p|div|h[1-6]|li|tr)>", "\n", text)
    text = html.unescape(strip_tags(text))
    lines = [" ".join(line.split()) for line in text.splitlines()]
    text = "\n".join(line for line in lines if line)
    return text or "Rooms4You Notification"


def email_context(extra=None) -> dict:
    """What every email template can use: the site address and the
    company details shown in the footer. The template's own context wins."""
    base = {
        "site_url": (getattr(settings, "COMPANY_WEBSITE", "") or "https://www.rooms4you.co.za").rstrip("/"),
        "company": {
            "trading_name": getattr(settings, "COMPANY_TRADING_NAME", "Rooms4You"),
            "legal_name": getattr(settings, "COMPANY_LEGAL_NAME", "4You (Pty) Ltd"),
            "reg_number": getattr(settings, "COMPANY_REG_NUMBER", ""),
            "address": getattr(settings, "COMPANY_ADDRESS", ""),
            "email": getattr(settings, "COMPANY_EMAIL", ""),
            "support_email": getattr(settings, "COMPANY_SUPPORT_EMAIL", ""),
        },
    }
    base.update(extra or {})
    return base


def inline_css(markup: str) -> str:
    """Copies the template's <style> rules onto each element, so mail apps
    that strip <style> (some Gmail and Outlook set-ups) still show the
    design. The <style> block stays for apps that use it (phone layouts).
    Never fails an email: without the library, the HTML goes as written."""
    try:
        import css_inline
    except ImportError:
        return markup
    try:
        return css_inline.CSSInliner(keep_style_tags=True, load_remote_stylesheets=False).inline(markup)
    except Exception:  # noqa: BLE001 - a styling problem must not stop a sign-up code
        logger.warning("Could not inline email CSS", exc_info=True)
        return markup


def render_email(template, context) -> str:
    return inline_css(render_to_string(template, email_context(context)))


def send_template_email(subject, to_email, template, context, *, essential=False, send_now=False):
    """Renders and sends one email. Suspended or deactivated accounts are
    skipped (see accounts/contactability.py) unless `essential` - only
    for security emails someone needs to get into their account.

    `send_now` hands the email to Brevo inside this request instead of the
    background pool, so a rejected send raises here and the caller can tell
    the person straight away. Used for verification codes: queued in the
    background, a code Brevo refused (unverified sender, daily limit) still
    showed "we've sent you a code" and never arrived."""
    from accounts.contactability import email_is_suspended

    if not essential and email_is_suspended(to_email):
        logger.info("Skipped %r: the recipient's account is suspended or deactivated", template)
        return False

    html_content = render_email(template, {"subject": subject, **context})

    email = EmailMultiAlternatives(
        subject=subject,
        body=html_to_text(html_content),
        to=[to_email],
    )

    email.attach_alternative(html_content, "text/html")
    if send_now:
        email.r4y_send_now = True  # read by listings.email_backend
    email.send()
    return True
