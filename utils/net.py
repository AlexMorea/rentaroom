"""
The visitor's real IP address, for rate limiting and abuse logs.

The old helper trusted the FIRST entry of X-Forwarded-For. Proxies
append to that header, so the first entry is whatever the client chose
to send: one header (`X-Forwarded-For: 1.2.3.4`) gave a script a fresh
"IP" per request and walked straight past every per-IP limit (signup,
login, contact form, password reset).

Order used now:
1. CLIENT_IP_HEADERS - headers set by the edge proxy that a client
   cannot forge. Render sits behind Cloudflare, which overwrites
   CF-Connecting-IP / True-Client-IP with the address that actually
   connected. Override with the CLIENT_IP_HEADERS env var on other hosts
   (set it empty to disable).
2. X-Forwarded-For, counted from the right by TRUSTED_PROXY_COUNT (the
   number of proxies you control that append to it). Only the entries
   those proxies added are trustworthy. With TRUSTED_PROXY_COUNT unset
   this falls back to the leftmost entry (the old behaviour), so a host
   that lacks the headers in (1) never lumps every visitor under one
   proxy IP and locks them all out of login at once.
3. REMOTE_ADDR.
"""
import ipaddress
import logging

from django.conf import settings

logger = logging.getLogger(__name__)

_logged_source = False


def _valid_ip(value: str) -> str:
    value = (value or "").strip()
    if not value:
        return ""
    # "1.2.3.4:5678" and "[::1]:80" forms from some proxies.
    if value.startswith("[") and "]" in value:
        value = value[1:value.index("]")]
    elif value.count(":") == 1:
        value = value.split(":", 1)[0]
    try:
        return str(ipaddress.ip_address(value))
    except ValueError:
        return ""


def _note_source(source: str):
    global _logged_source
    if not _logged_source:
        _logged_source = True
        logger.info("Client IP resolved from %s (logged once per process)", source)


def client_ip(request) -> str:
    meta = request.META

    for header in getattr(settings, "CLIENT_IP_HEADERS", ()):
        ip = _valid_ip(meta.get(header, ""))
        if ip:
            _note_source(header)
            return ip

    forwarded = [part.strip() for part in meta.get("HTTP_X_FORWARDED_FOR", "").split(",") if part.strip()]
    if forwarded:
        proxies = getattr(settings, "TRUSTED_PROXY_COUNT", 0)
        if proxies and len(forwarded) >= proxies:
            ip = _valid_ip(forwarded[-proxies])
        else:
            ip = _valid_ip(forwarded[0])
        if ip:
            _note_source("HTTP_X_FORWARDED_FOR")
            return ip

    return _valid_ip(meta.get("REMOTE_ADDR", "")) or "unknown"
