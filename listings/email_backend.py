import json
import logging
import os
import time
import urllib.error
import urllib.request
from email.utils import parseaddr

from django.conf import settings
from django.core.mail.backends.base import BaseEmailBackend

from utils import background

logger = logging.getLogger(__name__)

# Brevo normally answers in well under a second. Anything slower is an
# incident on their side, and waiting longer only ties up a thread.
BREVO_TIMEOUT_SECONDS = 10
BREVO_RETRY_DELAY_SECONDS = 2


class BrevoEmailBackend(BaseEmailBackend):
    """
    Django EmailBackend that sends emails via Brevo HTTP API.
    Safe for Render free tier (no SMTP).

    The HTTP call runs on the background pool (utils/background.py), not
    in the request: a slow or failing Brevo used to hold a gunicorn
    worker for up to 20s per email, so a signup spike during a Brevo
    hiccup froze the whole site. The payload is still built here, in the
    caller's thread, so template/addressing errors surface immediately.
    """

    API_URL = "https://api.brevo.com/v3/smtp/email"

    def send_messages(self, email_messages):
        api_key = os.environ.get("BREVO_API_KEY", "").strip()
        if not api_key:
            logger.error("BREVO_API_KEY missing. No emails sent.")
            return 0

        accepted = 0

        for m in email_messages:
            payload = self._build_payload(m)
            if payload is None:
                continue

            send_now = getattr(m, "r4y_send_now", False)
            if background.enabled() and not send_now:
                background.submit(_post_to_brevo, api_key, payload, retry=True)
                accepted += 1
                continue

            # Verification codes (send_now) wait for Brevo's answer, with
            # one retry on a network blip, and fail loudly if refused.
            try:
                if _post_to_brevo(api_key, payload, retry=send_now, raise_errors=True):
                    accepted += 1
                elif send_now and not self.fail_silently:
                    raise RuntimeError("Brevo did not accept the email")
            except Exception:
                if not self.fail_silently:
                    raise

        return accepted

    @staticmethod
    def _build_payload(m):
        # --- Resolve sender ---
        raw_from = (m.from_email or os.environ.get("DEFAULT_FROM_EMAIL") or "").strip()
        name, sender_email = parseaddr(raw_from)  # extracts pure email

        # fallback: if DEFAULT_FROM_EMAIL had no brackets, parseaddr may put email in name
        if not sender_email and "@" in raw_from and "<" not in raw_from:
            sender_email = raw_from
            name = "Rooms4You"

        if not sender_email:
            logger.error("No valid sender email. DEFAULT_FROM_EMAIL=%r", raw_from)
            return None

        sender_name = (name or os.environ.get("BREVO_SENDER_NAME") or "Rooms4You").strip()

        # --- Recipients ---
        to_emails = [addr for addr in (m.to or []) if addr]
        if not to_emails:
            logger.error("No recipients found for message subject=%r", m.subject)
            return None

        # --- Subject ---
        subject = (m.subject or "Rooms4You Notification").strip() or "Rooms4You Notification"

        # --- Extract HTML alternative (if exists) ---
        html_body = ""
        for content, mimetype in getattr(m, "alternatives", None) or []:
            if mimetype == "text/html" and content:
                html_body = content.strip()
                break

        # Brevo requires a non-empty textContent.
        text_body = (m.body or "").strip() or "Rooms4You\n\nPlease view this email in an HTML-capable mail app."

        payload = {
            "sender": {"name": sender_name, "email": sender_email},
            "to": [{"email": addr} for addr in to_emails],
            "subject": subject,
            "textContent": text_body,
        }
        if html_body:
            payload["htmlContent"] = html_body
        # Reply-To: the message's own (the contact form sets the visitor's
        # address, so staff can answer them), else support, so a reply to
        # any automatic email reaches a person instead of the sender.
        reply_name, reply_email = "", ""
        for addr in getattr(m, "reply_to", None) or []:
            reply_name, reply_email = parseaddr(addr)
            if reply_email:
                break
        if not reply_email:
            reply_name, reply_email = parseaddr(getattr(settings, "DEFAULT_REPLY_TO_EMAIL", "") or "")
        if reply_email:
            payload["replyTo"] = {"email": reply_email}
            if reply_name:
                payload["replyTo"]["name"] = reply_name
        return payload


def _post_to_brevo(api_key, payload, *, retry, raise_errors=False) -> bool:
    """One POST to Brevo (plus one retry on a network error / 5xx / 429
    when `retry`). Recipient addresses are deliberately not logged -
    they're personal information (POPIA)."""
    req = urllib.request.Request(
        BrevoEmailBackend.API_URL,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "accept": "application/json",
            "content-type": "application/json",
            "api-key": api_key,
        },
        method="POST",
    )
    recipients = len(payload.get("to") or [])
    attempts = 2 if retry else 1

    for attempt in range(1, attempts + 1):
        try:
            with urllib.request.urlopen(req, timeout=BREVO_TIMEOUT_SECONDS) as resp:
                body = resp.read().decode("utf-8", errors="ignore")
                if 200 <= resp.status < 300:
                    logger.info("Brevo OK (%s) to %s recipient(s): %s", resp.status, recipients, body[:200])
                    return True
                logger.error("Brevo non-2xx (%s): %s", resp.status, body[:500])
                return False
        except urllib.error.HTTPError as e:
            err_body = e.read().decode("utf-8", errors="ignore")
            transient = e.code >= 500 or e.code == 429
            logger.error("Brevo HTTPError %s (attempt %s/%s): %s", e.code, attempt, attempts, err_body[:500])
            if transient and attempt < attempts:
                time.sleep(BREVO_RETRY_DELAY_SECONDS)
                continue
            if raise_errors:
                raise
            return False
        except Exception:
            logger.exception("Brevo send failed (attempt %s/%s)", attempt, attempts)
            if attempt < attempts:
                time.sleep(BREVO_RETRY_DELAY_SECONDS)
                continue
            if raise_errors:
                raise
            return False
    return False
