import logging
import time
import unicodedata
from datetime import datetime, timedelta
from secrets import compare_digest
from urllib.parse import quote

import jwt
import requests
from django.conf import settings
from django.contrib import messages
from django.contrib.auth import authenticate, login, logout
from django.contrib.auth.decorators import login_required
from django.contrib.auth.models import User
from django.contrib.auth.views import PasswordResetView
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.db import transaction
from django.http import JsonResponse
from django.http.response import HttpResponseRedirectBase
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import dateformat, timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST

from accounts.devices import is_known_device, remember_device
from utils import ratelimit
from utils.email import send_template_email
from utils.net import client_ip
from accounts.state_engine import get_user_state

from ..forms import (
    apply_signup_details,
    AccountPasswordResetForm,
    BecomeLandlordForm,
    GoogleCompleteProfileForm,
    UserRegisterForm,
)
from ..models import PhoneOTP, Profile, Room
from ..utils import (
    clear_room_list_cache,
    generate_otp,
    send_new_device_otp_email,
    send_new_device_otp_whatsapp,
    send_otp_email,
    send_otp_whatsapp,
    send_welcome_email,
    send_welcome_whatsapp,
    is_disposable_email,
    parse_phone,
    unique_username_for,
)
from .helpers import get_display_name, get_or_create_membership

logger = logging.getLogger(__name__)

OTP_RESEND_SECONDS = 90
# How long an emailed code stays valid.
OTP_VALID_MINUTES = 15
DEVICE_OTP_PURPOSE = "device_verification"
# Deliberately distinct from the plain "otp_resend_{id}" key used by the
# signup/email-change OTP flows - sharing one key would mean triggering a
# device challenge could leave a stale cooldown that blocks an unrelated
# "resend signup OTP" request for the same user id (or vice versa).
DEVICE_OTP_RESEND_PREFIX = "device_otp_resend"
GOOGLE_TOKENINFO_URL = "https://oauth2.googleapis.com/tokeninfo"
GOOGLE_CERTS_URL = "https://www.googleapis.com/oauth2/v3/certs"
GOOGLE_ISSUERS = ("accounts.google.com", "https://accounts.google.com")
# Session key carrying a validated ?next= across the device-verification
# detour (see _start_device_challenge/verify_device) - a plain query
# param would be lost once the OTP screen redirects away from it.
POST_LOGIN_NEXT_SESSION_KEY = "post_login_next"


def _safe_next_url(request, raw_next):
    """
    Validates a `next` value (from Django's own login_required redirect,
    or carried through the login form) before ever redirecting to it -
    same purpose as Django's own LoginView.get_success_url(), just for
    this custom login view. An unvalidated `next` is a classic open-
    redirect vector, so anything that doesn't point back at this same
    host is silently dropped rather than followed.
    """
    if not raw_next:
        return ""
    if url_has_allowed_host_and_scheme(
        raw_next, allowed_hosts={request.get_host()}, require_https=request.is_secure()
    ):
        return raw_next
    return ""


def _clean_code(raw):
    """
    The digits of a typed or pasted code. Drops the spaces and dashes a
    paste can bring along, and turns other scripts' digits (some phone
    keyboards send full-width or Arabic-Indic ones) into plain 0-9 - those
    used to make compare_digest() raise TypeError, a 500 on the verify page.
    """
    digits = []
    for ch in raw or "":
        value = unicodedata.decimal(ch, None)
        if value is not None:
            digits.append(str(value))
    return "".join(digits)


def _remember_next(request, next_url):
    """Carries a validated ?next= across a detour (sign-up code, device
    code, Google profile step) so the person lands where they were headed -
    usually the room they wanted to contact. Clears a stale one otherwise."""
    if next_url:
        request.session[POST_LOGIN_NEXT_SESSION_KEY] = next_url
    else:
        request.session.pop(POST_LOGIN_NEXT_SESSION_KEY, None)


def _pop_next(request):
    return _safe_next_url(request, request.session.pop(POST_LOGIN_NEXT_SESSION_KEY, ""))


def _redirect_to_login(next_url):
    """Back to the login form, keeping `next` in the URL so a mistyped
    password doesn't lose where the user was headed."""
    if next_url:
        return redirect(f"{reverse('login')}?next={quote(next_url)}")
    return redirect("login")


def _client_ip(request):
    # The first X-Forwarded-For entry is client-controlled, so trusting it
    # let any script bypass every per-IP limit below - see utils/net.py.
    return client_ip(request)


# Codes a signed-in user can ask for (change email / phone): one per
# OTP_RESEND_SECONDS and at most this many an hour. Without a cap, any
# account could make Rooms4You email unlimited codes to any address.
CHANGE_CODE_MAX_PER_HOUR = 5
# Sign-up and new-device codes: one per OTP_RESEND_SECONDS, and at most
# this many an hour per account. The cooldown alone still allowed 40 an
# hour - each one an email to whatever address the account was given and
# a paid WhatsApp message.
CODES_MAX_PER_HOUR = 6
CODES_LIMIT_MESSAGE = (
    "You've asked for a lot of codes. Please use the newest one we sent, "
    "or try again in an hour."
)


def _hourly_codes_used_up(user_id, kind) -> bool:
    """Counts one more code of this kind ("signup" or "device") for the
    account; True if that's over CODES_MAX_PER_HOUR."""
    return ratelimit.hit(f"{kind}_codes_hourly_{user_id}", CODES_MAX_PER_HOUR, 3600)
# Wrong codes allowed per confirmation screen per 15 minutes.
OTP_MAX_ATTEMPTS = 5
OTP_ATTEMPT_WINDOW_SECONDS = 900


# Signup throttle - register() has no OTP/lockout of its own to fall
# back on the way login does, so without this a script can mass-create
# accounts (each still needs to clear email OTP to do anything, but a
# flood of unverified accounts is its own cost: DB rows, email volume,
# noise in every admin list). Counts every POST attempt, not just
# successful ones, so a script probing for valid form data still trips it.
# Generous on purpose: mobile networks put many people behind one shared
# IP (carrier-grade NAT), and so does campus or office WiFi - signing up a
# room of students at once used to hit the old limit of 20 within the
# hour. Each account still has to clear the emailed code to do anything.
SIGNUP_MAX_ATTEMPTS = 60
SIGNUP_WINDOW_SECONDS = 3600

# Failed logins per IP per 15 minutes. Same shared-IP reasoning as above;
# a single targeted account is protected separately (and more tightly)
# by ACCOUNT_LOGIN_MAX_ATTEMPTS below.
LOGIN_IP_MAX_ATTEMPTS = 30

# Login attempt limits. Two separate counters, not one:
# - IP-based (existing) stops one attacker hammering many accounts from
#   the same machine/botnet node.
# - Account-based (below) stops a targeted credential-stuffing attack on
#   ONE known account (e.g. a landlord's public email) spread across many
#   different IPs/proxies - the IP counter alone never triggers for that,
#   since no single IP crosses its threshold.
# Tighter limit + longer cooldown than the IP counter, since it's scoped
# to a single identifier and a legitimate user rarely needs 7 tries.
ACCOUNT_LOGIN_MAX_ATTEMPTS = 7
ACCOUNT_LOGIN_LOCKOUT_SECONDS = 1800

def register(request):
    # Where to land after the sign-up code - e.g. the room a new tenant
    # tapped "Create account" on, so they don't have to find it again.
    next_url = _safe_next_url(request, request.POST.get("next") or request.GET.get("next", ""))

    if request.method == "POST" and (request.POST.get("website") or "").strip():
        # Honeypot tripped - a scripted bot filled a field that's
        # invisible to real users. Fail silently (fresh empty form, no
        # error) rather than tipping the bot off to what caught it.
        logger.info("Signup honeypot triggered from IP %s", _client_ip(request))
        return render(request, "listings/register.html", {"form": UserRegisterForm(), "next_url": next_url})

    if request.method == "POST":
        signup_key = f"signup_attempts:{_client_ip(request)}"

        if ratelimit.hit(signup_key, SIGNUP_MAX_ATTEMPTS, SIGNUP_WINDOW_SECONDS):
            messages.error(
                request,
                "Too many sign-ups from this network. Please try again in an hour."
            )
            return render(
                request, "listings/register.html",
                {"form": UserRegisterForm(), "next_url": next_url}, status=429,
            )

    # ?role=landlord (or tenant, agent, agency) preselects the role - for
    # links sent to landlords and agencies - and is remembered for a
    # Google sign-in from this page.
    role_hint = _role_hint(request)
    form = UserRegisterForm(request.POST or None, initial={"role": role_hint} if role_hint else None)

    if request.method == "POST" and form.is_valid():

            if form.unfinished_user is not None:
                return _resume_signup(request, form, form.unfinished_user, next_url)

            user = form.save()   # <-- fixed

            user.is_active = True
            user.save()

            otp = generate_otp()

            PhoneOTP.objects.filter(user=user).delete()

            PhoneOTP.objects.create(
                user=user,
                phone_number=user.profile.phone_number,
                otp=otp
            )

            try:
                send_otp_email(user, otp)
            except Exception:
                logger.exception("Failed to send signup OTP email for user %s", user.pk)
                messages.warning(
                    request,
                    "Your account is created, but we couldn't email your code just now. "
                    "Tap \"Send a new code\" below in a minute, or contact our support team."
                )
            else:
                set_otp_cooldown(user.id)

                messages.success(
                    request,
                    "Account created. Enter the 6-digit code we just emailed you."
                )

            send_otp_whatsapp(user, otp)

            request.session["pending_user_id"] = user.id
            _remember_next(request, next_url)

            return redirect("verify_account")

    return render(
        request,
        "listings/register.html",
        {"form": form, "next_url": next_url}
    )



# What someone typed when signing up again over an unfinished sign-up,
# waiting for its code (see _resume_signup), and how long it may wait.
PENDING_SIGNUP_SESSION_KEY = "pending_signup_update"
PENDING_SIGNUP_MAX_AGE = timedelta(days=1)


def _signup_started(user) -> str:
    """"earlier today", "yesterday" or "on 12 December" - when this
    account's sign-up was started."""
    joined = timezone.localdate(user.date_joined)
    today = timezone.localdate()
    if joined == today:
        return "earlier today"
    if joined == today - timedelta(days=1):
        return "yesterday"
    return "on " + dateformat.format(joined, "j F" if joined.year == today.year else "j F Y")


def _resume_signup(request, form, user, next_url):
    """
    Signing up again with the email of a sign-up that was never finished
    (its code was never entered - often because the inbox wasn't to hand).
    "There's already an account" left them stuck: they couldn't log in
    to an account they'd never confirmed, and may not remember the
    password they chose. Instead, carry on with that account: send a new
    code and go to the code page.

    What they typed this time (password, name, phone, role) is kept aside
    and only saved once the code is entered, so nobody can change someone
    else's unfinished sign-up without access to its inbox.
    """
    request.session[PENDING_SIGNUP_SESSION_KEY] = {
        "user_id": user.pk,
        "at": timezone.now().isoformat(),
        **form.pending_signup_data(),
    }
    request.session["pending_user_id"] = user.pk
    _remember_next(request, next_url)

    intro = f"You started signing up with this email {_signup_started(user)}, but never entered your code."
    status = _send_signup_code(user, reuse_live_code=False)
    if status == "sent":
        messages.info(request, f"{intro} We've emailed you a new 6-digit code. Enter it below to finish signing up.")
    elif status == "waiting":
        messages.info(request, f"{intro} We emailed you a code a moment ago. Enter it below to finish signing up.")
    elif status == "limited":
        messages.warning(request, f"{intro} {CODES_LIMIT_MESSAGE}")
    else:
        messages.warning(
            request,
            f"{intro} We couldn't email you a new code just now, "
            "so tap \"Send a new code\" below in a minute.",
        )
    logger.info("Unfinished sign-up resumed from the register page for user %s", user.pk)
    return redirect("verify_account")


def _apply_pending_signup(request, user):
    """Once an unfinished sign-up's code is entered, save what was typed
    when they signed up again (see _resume_signup)."""
    pending = request.session.pop(PENDING_SIGNUP_SESSION_KEY, None)
    if not isinstance(pending, dict) or pending.get("user_id") != user.pk:
        return
    try:
        saved_at = datetime.fromisoformat(pending["at"])
    except (KeyError, TypeError, ValueError):
        return
    if timezone.now() - saved_at > PENDING_SIGNUP_MAX_AGE:
        return
    apply_signup_details(user, pending.get("details") or {}, pending.get("password_hash"))


def mask_email(email):
    """"thandi@gmail.com" -> "th••••@gmail.com": enough to spot a typo,
    without printing the whole address on the page."""
    local, _, domain = (email or "").partition("@")
    if not domain:
        return email or ""
    shown = local[:2] if len(local) > 3 else local[:1]
    return f"{shown}{'•' * min(4, max(2, len(local) - len(shown)))}@{domain}"


def _verify_page(request, user):
    return render(request, "listings/verify_account.html", {
        **_otp_timer_context(user),
        "masked_email": mask_email(user.email),
        "pending_email": user.email,
    })


# Fixing a mistyped address on the verify page: a few tries an hour.
PENDING_EMAIL_CHANGES_PER_HOUR = 3


@require_POST
def change_pending_email(request):
    """"Wrong email?" on the verify page. Someone who typed their address
    wrong at signup never got the code and had no way to fix it - they
    were stuck. Only for the account waiting for verification in this
    browser's session, before it's verified."""
    user_id = request.session.get("pending_user_id")
    if not user_id:
        return redirect("login")
    user = get_object_or_404(User, id=user_id)
    profile, _ = Profile.objects.get_or_create(user=user)
    if profile.is_email_verified:
        return redirect("login")

    new_email = (request.POST.get("email") or "").strip().lower()
    try:
        validate_email(new_email)
    except ValidationError:
        messages.error(request, "Please enter a valid email address.")
        return redirect("verify_account")
    if new_email == (user.email or "").lower():
        messages.info(request, "That's the address we already have. Check your spam folder, or send a new code.")
        return redirect("verify_account")
    if is_disposable_email(new_email):
        messages.error(request, "Please use an email address you'll keep using, not a temporary inbox.")
        return redirect("verify_account")
    if User.objects.filter(email__iexact=new_email).exclude(pk=user.pk).exists():
        messages.error(request, "That email address already has an account. Try logging in instead.")
        return redirect("verify_account")
    if ratelimit.hit(f"pending_email_change_{user.id}", PENDING_EMAIL_CHANGES_PER_HOUR, 3600):
        messages.error(request, "You've changed your email a few times already. Please try again in an hour, or contact support.")
        return redirect("verify_account")

    old_email = user.email
    user.email = new_email
    if user.username == old_email:
        user.username = unique_username_for(new_email)
    user.save(update_fields=["email", "username"])

    otp = generate_otp()
    PhoneOTP.objects.filter(user=user).delete()
    PhoneOTP.objects.create(user=user, phone_number="email_verification", otp=otp)
    cache.delete(f"otp_attempts_{user.id}")
    try:
        send_otp_email(user, otp)
    except Exception:
        logger.exception("Failed to send OTP after email change for user %s", user.pk)
        messages.warning(request, f"Email updated to {new_email}, but we couldn't send the code just now. Tap \"Send a new code\" in a minute.")
        return redirect("verify_account")
    set_otp_cooldown(user.id)
    messages.success(request, f"Done. We've sent a new code to {new_email}.")
    return redirect("verify_account")


@never_cache
def finish_signup(request, token):
    """The button in the "finish creating your account" email. GET shows a
    one-button page; the POST verifies the email and signs them in. (A
    plain GET mustn't do it: email security scanners open links before
    the person does.)"""
    from ..signup_resume import read_token

    user = read_token(token)
    if user is None:
        messages.info(
            request,
            "That link has expired. Log in with your email and password and we'll send you a new code.",
        )
        return redirect("login")

    profile, _ = Profile.objects.get_or_create(user=user)
    membership = getattr(user, "membership", None)
    if not user.is_active or (membership is not None and membership.status == "suspended"):
        messages.error(request, "This account can't be used. Please contact our support team.")
        return redirect("login")
    if profile.is_email_verified:
        if request.user.is_authenticated and request.user.pk == user.pk:
            return redirect(get_user_state(user)["next_route"])
        messages.info(request, "Your account is already verified. Log in to continue.")
        return redirect("login")

    if request.method != "POST":
        return render(request, "listings/finish_signup.html", {
            "first_name": user.first_name, "masked_email": mask_email(user.email),
        })

    _apply_pending_signup(request, user)
    profile.refresh_from_db()
    profile.is_email_verified = True
    profile.is_phone_verified = True
    profile.save(update_fields=["is_email_verified", "is_phone_verified"])
    PhoneOTP.objects.filter(user=user).delete()
    try:
        send_welcome_email(user)
    except Exception:
        logger.exception("Failed to send welcome email for user %s", user.pk)
    send_welcome_whatsapp(user)

    login(request, user, backend="django.contrib.auth.backends.ModelBackend")
    request.session.pop("pending_user_id", None)
    messages.success(request, "You're in. Your account is verified.")
    response = redirect(get_user_state(user)["next_route"])
    remember_device(response, request, user)
    return response


def _otp_timer_context(user, purpose=None):
    """Seconds until the newest code expires and until another can be
    sent - worked out on the server so a wrong phone clock can't skew
    the countdowns on the verify pages."""
    records = PhoneOTP.objects.filter(user=user, is_verified=False)
    if purpose:
        records = records.filter(phone_number=purpose)
    record = records.order_by("-created_at").first()
    if record is None:
        return {"otp_expires_in": 0, "otp_resend_in": 0}
    age = (timezone.now() - record.created_at).total_seconds()
    return {
        "otp_expires_in": max(0, int(OTP_VALID_MINUTES * 60 - age)),
        "otp_resend_in": max(0, int(OTP_RESEND_SECONDS - age)),
    }


def verify_account(request):
    user_id = request.session.get("pending_user_id")

    if not user_id:
        if request.user.is_authenticated:
            return redirect(get_user_state(request.user)["next_route"])
        # Usually the code page opened again later, in a session that's
        # since ended. Logging in picks the sign-up back up (see
        # _ensure_signup_code), so say that rather than just showing the
        # login form.
        messages.info(
            request,
            "To finish signing up, log in with the email and password you signed up with, "
            "and we'll send you a new code.",
        )
        return redirect("login")

    user = get_object_or_404(User, id=user_id)

    if request.method == "POST":

        otp_input = _clean_code(request.POST.get("otp"))

        attempt_key = f"otp_attempts_{user.id}"

        if ratelimit.over_limit(attempt_key, OTP_MAX_ATTEMPTS):
            messages.error(request, "Too many wrong codes. Send yourself a new code below, then try again.")
            return _verify_page(request, user)

        if not otp_input:
            messages.error(request, "Enter the 6-digit code from your email.")
            return _verify_page(request, user)

        record = PhoneOTP.objects.filter(
            user=user,
            is_verified=False,
            created_at__gte=timezone.now() - timedelta(minutes=OTP_VALID_MINUTES)
        ).order_by("-created_at").first()

        if record and compare_digest(record.otp, otp_input):

            record.is_verified = True
            record.save()

            _apply_pending_signup(request, user)

            profile, _ = Profile.objects.get_or_create(user=user)
            profile.is_email_verified = True
            profile.is_phone_verified = True
            profile.save()

            user.is_active = True
            user.save()

            PhoneOTP.objects.filter(user=user).delete()

            try:
                send_welcome_email(user)
            except Exception:
                logger.exception("Failed to send welcome email for user %s", user.pk)

            send_welcome_whatsapp(user)

            login(request, user)

            request.session.pop("pending_user_id", None)

            messages.success(
                request,
                "Your account is verified."
            )

            cache.delete(attempt_key)

            next_url = _pop_next(request)
            state = get_user_state(user)
            response = redirect(next_url or state["next_route"])
            # This device just completed a real OTP challenge (the signup
            # one) - no need to challenge it again on its very next
            # request, so it's trusted from here on.
            remember_device(response, request, user)
            return response

        messages.error(request, "That code didn't work. Check you typed the newest one (each new code replaces the last), or send a new code.")

        ratelimit.incr(attempt_key, OTP_ATTEMPT_WINDOW_SECONDS)

    return _verify_page(request, user)


@never_cache
def user_login(request):
    if request.method != "POST":
        next_url = _safe_next_url(request, request.GET.get("next", ""))
        if request.user.is_authenticated and not next_url:
            # Already signed in (e.g. Back after a Google sign-in): the
            # login form would look like the sign-in hadn't worked. With
            # ?next= the form still shows, since a page that refused this
            # account sends people here to switch accounts, and
            # redirecting there would loop.
            return redirect(get_user_state(request.user)["next_route"])
        return render(request, "listings/login.html", {"next_url": next_url})

    next_url = _safe_next_url(
        request, request.POST.get("next") or request.GET.get("next", "")
    )

    ip = _client_ip(request)
    login_key = f"login_attempts:{ip}"

    if ratelimit.over_limit(login_key, LOGIN_IP_MAX_ATTEMPTS):
        # Rendered, not redirected: this used to redirect to the login
        # page, which ran this same check again and redirected again -
        # a loop that left the whole network on "too many redirects".
        messages.error(request, "Too many login attempts from this network. Please wait 15 minutes and try again.")
        return render(request, "listings/login.html", {"next_url": next_url}, status=429)

    login_value = (request.POST.get("email") or "").strip()
    password = request.POST.get("password") or ""

    # Keyed on the raw submitted identifier (lowercased), not on whether
    # it resolves to a real account - checking/incrementing this the same
    # way regardless of account existence means the lockout itself can't
    # be used to probe which emails are registered.
    account_key = f"login_attempts_account:{login_value.lower()[:200]}"

    if login_value and ratelimit.over_limit(account_key, ACCOUNT_LOGIN_MAX_ATTEMPTS):
        messages.error(request, "Too many login attempts on this account. Please wait 30 minutes, or reset your password.")
        return _redirect_to_login(next_url)

    user_obj = (
        User.objects.filter(email__iexact=login_value).first()
        or User.objects.filter(username__iexact=login_value).first()
    )

    if not user_obj:
        ratelimit.incr(login_key, 900)
        ratelimit.incr(account_key, ACCOUNT_LOGIN_LOCKOUT_SECONDS)
        messages.error(request, "That email and password don't match. Please try again, or use \"Forgot password?\" to reset it.")
        return _redirect_to_login(next_url)


    user = authenticate(request, username=user_obj.username, password=password)

    if not user:
        ratelimit.incr(login_key, 900)
        ratelimit.incr(account_key, ACCOUNT_LOGIN_LOCKOUT_SECONDS)
        messages.error(request, "That email and password don't match. Please try again, or use \"Forgot password?\" to reset it.")
        return _redirect_to_login(next_url)

    cache.delete(account_key)

    profile = user.profile

    # SAFETY ROLE FIX (prevents corruption)
    if profile.role not in Profile.VALID_ROLES:
        logger.error(
            "invalid_role_detected",
            extra={
                "user_id": user.id,
                "role": profile.role,
            }
        )
        profile.role = "tenant"
        profile.save(update_fields=["role"])

    # OTP CHECK (ONLY ONE SYSTEM: verify_account)
    if not profile.is_phone_verified:
        request.session["pending_user_id"] = user.id
        _remember_next(request, next_url)
        logger.info(f"OTP BLOCK: user {user.id}")
        _ensure_signup_code(request, user)
        return redirect("verify_account")

    cache.delete(login_key)

    # NEW DEVICE CHECK - a device that hasn't completed this challenge
    # before doesn't get a session yet, no matter how correct the
    # password was. It has to prove it's really this person first.
    if not is_known_device(request, user) and not _device_check_waived(user):
        if next_url:
            request.session[POST_LOGIN_NEXT_SESSION_KEY] = next_url
        return _start_device_challenge(request, user)

    login(request, user)

    messages.success(
        request,
        f"Welcome back, {get_display_name(user)}."
    )

    # FORCE PASSWORD CHANGE
    if getattr(profile, "must_change_password", False):
        return remember_device(redirect("change_password"), request, user)

    # Someone who clicked "Contact landlord" (or any other
    # @login_required action) while logged out lands back on that exact
    # page instead of their role's generic default - see
    # POST_LOGIN_NEXT_SESSION_KEY for the same handling after the
    # device-verification detour.
    state = get_user_state(user)
    # Refreshes the remembered-device cookie, so trust lasts as long as
    # the person keeps using this device.
    return remember_device(redirect(next_url or state["next_route"]), request, user)


def _send_signup_code(user, reuse_live_code=True) -> str:
    """
    A new sign-up code for an account that never entered its first one.
    Returns "sent", "failed" (the email didn't go), "limited" (too many
    codes this hour), or "waiting": one was sent too recently to send
    another (the resend cooldown), or - with reuse_live_code - an earlier
    one is still valid, so it isn't replaced.
    """
    if cache.get(f"otp_resend_{user.id}"):
        return "waiting"
    if reuse_live_code:
        live_code = (
            PhoneOTP.objects.filter(
                user=user,
                is_verified=False,
                created_at__gte=timezone.now() - timedelta(minutes=OTP_VALID_MINUTES),
            )
            .exclude(phone_number__in=[DEVICE_OTP_PURPOSE, "email_change"])
            .exists()
        )
        if live_code:
            return "waiting"
    if _hourly_codes_used_up(user.id, "signup"):
        return "limited"

    otp = generate_otp()
    PhoneOTP.objects.filter(user=user).delete()
    PhoneOTP.objects.create(user=user, phone_number="email_verification", otp=otp)
    cache.delete(f"otp_attempts_{user.id}")

    try:
        send_otp_email(user, otp)
    except Exception:
        logger.exception("Failed to send sign-up OTP email for user %s", user.pk)
        return "failed"

    send_otp_whatsapp(user, otp)
    set_otp_cooldown(user.id)
    return "sent"


def _ensure_signup_code(request, user):
    """
    Someone who signed up but never entered their code, logging in later.
    The verify page says a code was emailed, so make that true: their old
    one has usually expired, and without this they had to work out that
    "Send a new code" was the only way forward.
    """
    intro = f"You started signing up {_signup_started(user)}, but haven't confirmed your email yet."
    status = _send_signup_code(user)
    if status == "sent":
        messages.info(request, f"{intro} We've emailed you a new 6-digit code. Enter it below to finish.")
    elif status == "waiting":
        messages.info(request, f"{intro} Enter the 6-digit code we emailed you to finish.")
    elif status == "limited":
        messages.warning(request, f"{intro} {CODES_LIMIT_MESSAGE}")
    else:
        messages.warning(
            request,
            f"{intro} We couldn't email your code just now, "
            "so tap \"Send a new code\" below to try again."
        )


def _device_check_waived(user) -> bool:
    """True once (then cleared) if staff verified this sign-up by hand in
    the last 24 hours ("Verify sign-up manually"). The new-device code
    stops someone using a stolen password; staff have just confirmed who
    this is, and during an email outage that code can't arrive either."""
    profile = getattr(user, "profile", None)
    until = getattr(profile, "device_check_waived_until", None)
    if profile is None or not until or until < timezone.now():
        return False
    Profile.objects.filter(pk=profile.pk).update(device_check_waived_until=None)
    return True


def _start_device_challenge(request, user):
    """
    Shared by the password login path and the Google sign-in path for an
    existing account: sends a one-time code to the account's email and
    parks the pending user id in session until verify_device confirms it.
    """
    otp = generate_otp()

    PhoneOTP.objects.filter(user=user).delete()

    PhoneOTP.objects.create(
        user=user,
        phone_number=DEVICE_OTP_PURPOSE,
        otp=otp,
    )

    try:
        send_new_device_otp_email(user, otp)
    except Exception:
        logger.exception("Failed to send new-device OTP email for user %s", user.pk)
        messages.error(
            request,
            "We couldn't send a verification code. Please try logging in again shortly."
        )
        return redirect("login")

    send_new_device_otp_whatsapp(user, otp)

    set_otp_cooldown(user.id, prefix=DEVICE_OTP_RESEND_PREFIX)

    request.session["pending_device_user_id"] = user.id

    messages.info(
        request,
        "To keep your account safe, we've emailed you a code to confirm it's you logging in on this device."
    )

    return redirect("verify_device")


def verify_device(request):
    user_id = request.session.get("pending_device_user_id")

    if not user_id:
        return redirect("login")

    user = get_object_or_404(User, id=user_id)

    if request.method == "POST":

        otp_input = _clean_code(request.POST.get("otp"))

        attempt_key = f"device_otp_attempts_{user.id}"

        if ratelimit.over_limit(attempt_key, OTP_MAX_ATTEMPTS):
            messages.error(request, "Too many wrong codes. Please wait 15 minutes, then log in again.")
            return render(request, "listings/verify_device.html", {**_otp_timer_context(user, DEVICE_OTP_PURPOSE), "masked_email": mask_email(user.email)})

        if not otp_input:
            messages.error(request, "Enter the 6-digit code from your email.")
            return render(request, "listings/verify_device.html", {**_otp_timer_context(user, DEVICE_OTP_PURPOSE), "masked_email": mask_email(user.email)})

        record = PhoneOTP.objects.filter(
            user=user,
            phone_number=DEVICE_OTP_PURPOSE,
            is_verified=False,
            created_at__gte=timezone.now() - timedelta(minutes=OTP_VALID_MINUTES),
        ).order_by("-created_at").first()

        if record and compare_digest(record.otp, otp_input):
            record.is_verified = True
            record.save()

            PhoneOTP.objects.filter(user=user, phone_number=DEVICE_OTP_PURPOSE).delete()

            login(request, user)

            request.session.pop("pending_device_user_id", None)
            next_url = _pop_next(request)
            cache.delete(attempt_key)

            messages.success(request, f"Welcome back, {get_display_name(user)}.")

            state = get_user_state(user)
            response = redirect(next_url or state["next_route"])
            remember_device(response, request, user)
            return response

        messages.error(request, "That code didn't work. Check you typed the newest one, or send a new code.")
        ratelimit.incr(attempt_key, OTP_ATTEMPT_WINDOW_SECONDS)

    return render(request, "listings/verify_device.html", {**_otp_timer_context(user, DEVICE_OTP_PURPOSE), "masked_email": mask_email(user.email)})


def resend_device_otp(request):
    user_id = request.session.get("pending_device_user_id")

    if not user_id:
        return JsonResponse({
            "level": "error",
            "message": "Your session has expired. Please log in again."
        }, status=400)

    user = get_object_or_404(User, id=user_id)

    cache_key = f"{DEVICE_OTP_RESEND_PREFIX}_{user.id}"

    if cache.get(cache_key):
        return JsonResponse({
            "level": "warning",
            "message": "Please wait before asking for another code.",
            "cooldown": OTP_RESEND_SECONDS
        }, status=429)

    if _hourly_codes_used_up(user.id, "device"):
        return JsonResponse({"level": "error", "message": CODES_LIMIT_MESSAGE}, status=429)

    cache.delete(f"device_otp_attempts_{user.id}")

    otp = generate_otp()

    PhoneOTP.objects.filter(user=user).delete()

    PhoneOTP.objects.create(
        user=user,
        phone_number=DEVICE_OTP_PURPOSE,
        otp=otp,
    )

    try:
        send_new_device_otp_email(user, otp)
    except Exception:
        logger.exception("Failed to send device-verification resend for user %s", user.pk)
        return JsonResponse({
            "level": "error",
            "message": "We couldn't send the code just now. Please try again in a minute."
        }, status=502)

    send_new_device_otp_whatsapp(user, otp)

    set_otp_cooldown(user.id, prefix=DEVICE_OTP_RESEND_PREFIX)

    return JsonResponse({
        "level": "success",
        "message": "We've sent you a new code.",
        "cooldown": OTP_RESEND_SECONDS,
        "expires_in": OTP_VALID_MINUTES * 60,
    })


@require_POST
@never_cache
def user_logout(request):
    # The automatic sign-out after inactivity (static/js/idle.js) says why,
    # and offers the way straight back to the page the person was on.
    idle = request.POST.get("reason") == "idle"
    next_url = _safe_next_url(request, request.POST.get("next", "")) if idle else ""
    logout(request)
    if idle:
        messages.info(
            request,
            "For your security, we logged you out after 15 minutes without activity. "
            "Log in to pick up where you left off."
        )
        return _redirect_to_login(next_url)
    messages.success(request, "You’ve been logged out.")
    return redirect("room_list")


def resend_account_otp(request):
    user_id = request.session.get("pending_user_id")

    if not user_id:
        return JsonResponse({
            "level": "error",
            "message": "Your session has expired. Please log in again."
        }, status=400)

    user = get_object_or_404(User, id=user_id)

    cache_key = f"otp_resend_{user.id}"

    if cache.get(cache_key):
        return JsonResponse({
            "level": "warning",
            "message": "Please wait before asking for another code.",
            "cooldown": OTP_RESEND_SECONDS
        }, status=429)

    if _hourly_codes_used_up(user.id, "signup"):
        return JsonResponse({"level": "error", "message": CODES_LIMIT_MESSAGE}, status=429)

    # reset failed attempts safely
    cache.delete(f"otp_attempts_{user.id}")

    otp = generate_otp()

    PhoneOTP.objects.filter(user=user).delete()

    PhoneOTP.objects.create(
        user=user,
        phone_number="email_verification",
        otp=otp
    )

    try:
        send_otp_email(user, otp)
    except Exception:
        logger.exception("Failed to send resend OTP email for user %s", user.pk)
        return JsonResponse({
            "level": "error",
            "message": "We couldn't send the code just now. Try again in a minute, or WhatsApp our support team."
        }, status=502)

    send_otp_whatsapp(user, otp)

    set_otp_cooldown(user.id)

    return JsonResponse({
        "level": "success",
        "message": "We've sent you a new code.",
        "cooldown": OTP_RESEND_SECONDS,
        "expires_in": OTP_VALID_MINUTES * 60,
    })


def _change_code_blocked(user_id):
    """Why a signed-in user can't be sent another change-email/phone code
    right now (cooldown or hourly cap), or None. Counts the request."""
    cooldown_key = f"change_code_cooldown_{user_id}"
    if cache.get(cooldown_key):
        return "Please wait a minute before asking for another code."
    if ratelimit.hit(f"change_code_hourly_{user_id}", CHANGE_CODE_MAX_PER_HOUR, 3600):
        return "You've asked for a lot of codes. Please try again in an hour."
    cache.set(cooldown_key, True, timeout=OTP_RESEND_SECONDS)
    return None


def set_otp_cooldown(user_id, prefix="otp_resend"):
    cache.set(
        f"{prefix}_{user_id}",
        True,
        timeout=OTP_RESEND_SECONDS
    )


@login_required
def confirm_email_change(request):

    if request.method == "POST":

        otp = _clean_code(request.POST.get("otp"))
        pending_email = request.session.get("pending_email")

        if not pending_email:
            return redirect("profile")

        attempt_key = f"email_change_attempts_{request.user.id}"
        if ratelimit.over_limit(attempt_key, OTP_MAX_ATTEMPTS):
            messages.error(request, "Too many attempts. Please request a new code in a few minutes.")
            return render(request, "listings/confirm_email.html", {"pending_email": pending_email}, status=429)

        record = PhoneOTP.objects.filter(
            user=request.user,
            phone_number="email_change",
            otp=otp,
            created_at__gte=timezone.now() - timedelta(minutes=OTP_VALID_MINUTES)
        ).last()
        
        if record and compare_digest(record.otp, otp):

            old_email = request.user.email
            request.user.email = pending_email
            request.user.save()

            # Tell the OLD address, so the owner would notice a change
            # they didn't make.
            if old_email and old_email != pending_email:
                try:
                    send_template_email(
                        essential=True,
                        subject="Your Rooms4You email address was changed",
                        to_email=old_email,
                        template="emails/confirm_email_change.html",
                        context={"user": request.user, "new_email": pending_email},
                    )
                except Exception:
                    logger.exception("Failed to send email-changed notice for user %s", request.user.pk)

            profile = request.user.profile
            profile.is_email_verified = True
            profile.save()

            PhoneOTP.objects.filter(
                user=request.user,
                created_at__gte=timezone.now() - timedelta(minutes=OTP_VALID_MINUTES)
            ).delete()

            request.session.pop("pending_email", None)

            messages.success(
                request,
                "Your email address has been changed."
            )

            return redirect("profile")

        ratelimit.incr(attempt_key, OTP_ATTEMPT_WINDOW_SECONDS)
        messages.error(request, "That code isn't right, or it has expired. Please check it and try again.")

    return render(request, "listings/confirm_email.html", {
        "pending_email": request.session.get("pending_email", ""),
    })


@login_required
@require_POST
def request_upgrade(request):
    membership = get_or_create_membership(request.user)

    membership.status = "pending"
    membership.save(update_fields=["status"])

    messages.success(request, "Payment request submitted.")
    return redirect("dashboard")


@login_required
def change_email(request):
    if request.method == "POST":

        new_email = (request.POST.get("email") or "").strip().lower()

        try:
            validate_email(new_email)
        except ValidationError:
            new_email = ""

        if not new_email:
            messages.error(request, "Please enter a valid email address.")
            return redirect("change_email")

        if User.objects.filter(email__iexact=new_email).exists():
            messages.error(request, "That email address already has an account.")
            return redirect("change_email")

        user = request.user

        blocked = _change_code_blocked(user.id)
        if blocked:
            messages.error(request, blocked)
            return redirect("change_email")

        otp = generate_otp()

        PhoneOTP.objects.filter(user=user).delete()

        PhoneOTP.objects.create(
            user=user,
            phone_number="email_change",
            otp=otp
        )

        # The code goes to the NEW address: entering it proves the person
        # actually owns that inbox before we switch the account over (a
        # typo would otherwise lock them out, and a hijacked session could
        # quietly move the account to an attacker's address).
        try:
            send_template_email(
                essential=True,
                send_now=True,
                subject="Your code to confirm your new email address",
                to_email=new_email,
                template="emails/change_email.html",
                context={"user": user, "otp": otp, "new_email": new_email},
            )
        except Exception:
            logger.exception("Failed to send email-change code for user %s", user.pk)
            messages.error(request, "We couldn't send a code to that address. Please check it and try again.")
            return redirect("change_email")

        request.session["pending_email"] = new_email

        messages.success(
            request,
            f"We've sent a 6-digit code to {new_email}. Enter it below to confirm the change."
        )

        return redirect("confirm_email_change")

    return render(request, "listings/change_email.html")


@login_required
def change_phone(request):
    if request.method == "POST":

        country_code = (request.POST.get("country_code") or "+27").strip()
        if country_code not in {"+27", "+1", "+44"}:
            country_code = "+27"

        # Same rules (and stored shape) as the signup form's phone number.
        phone = parse_phone(request.POST.get("phone_number"), country_code)

        if not phone:
            messages.error(request, "Please enter a valid phone number, e.g. 082 123 4567.")
            return redirect("change_phone")

        user = request.user

        blocked = _change_code_blocked(user.id)
        if blocked:
            messages.error(request, blocked)
            return redirect("change_phone")

        otp = generate_otp()

        # DELETE OLD OTPs
        PhoneOTP.objects.filter(user=user).delete()

        # STORE CLEAN NUMBER ONLY
        PhoneOTP.objects.create(
            user=user,
            phone_number=phone,
            otp=otp
        )

        try:
            send_otp_email(user, otp)
        except Exception:
            logger.exception("Failed to send phone-change code for user %s", user.pk)
            messages.error(request, "We couldn't send your code just now. Please try again shortly.")
            return redirect("change_phone")
        send_otp_whatsapp(user, otp)

        # Store BOTH for confirmation step
        request.session["pending_phone"] = phone
        request.session["pending_country_code"] = country_code

        messages.success(request, "We've emailed you a 6-digit code. Enter it below to confirm your new number.")
        return redirect("confirm_phone_change")

    return render(request, "listings/change_phone.html")


@login_required
def confirm_phone_change(request):
    if request.method == "POST":

        otp = _clean_code(request.POST.get("otp"))
        pending_phone = request.session.get("pending_phone")
        pending_country_code = request.session.get("pending_country_code")

        if not pending_phone:
            return redirect("profile")

        attempt_key = f"phone_change_attempts_{request.user.id}"
        if ratelimit.over_limit(attempt_key, OTP_MAX_ATTEMPTS):
            messages.error(request, "Too many attempts. Please request a new code in a few minutes.")
            return render(request, "listings/confirm_phone.html", status=429)

        record = PhoneOTP.objects.filter(
            user=request.user,
            phone_number=pending_phone,
            otp=otp,
            created_at__gte=timezone.now() - timedelta(minutes=OTP_VALID_MINUTES)
        ).last()

        if record:
            profile = request.user.profile

            profile.phone_number = pending_phone
            profile.country_code = pending_country_code
            profile.is_phone_verified = True
            profile.save()

            PhoneOTP.objects.filter(user=request.user).delete()

            request.session.pop("pending_phone", None)
            request.session.pop("pending_country_code", None)

            messages.success(
                request,
                "Your phone number has been changed."
            )

            return redirect("profile")

        ratelimit.incr(attempt_key, OTP_ATTEMPT_WINDOW_SECONDS)
        messages.error(request, "That code isn't right, or it has expired. Please check it and try again.")

    return render(request, "listings/confirm_phone.html")


@login_required
def delete_account(request):
    if request.method == "POST":
        user = request.user

        with transaction.atomic():
            logout(request)
            user.is_active = False
            user.save(update_fields=["is_active"])
            # Their rooms used to stay on Browse, so tenants kept
            # contacting someone who could never answer.
            hidden = Room.objects.filter(owner=user, is_available=True).update(is_available=False)

        if hidden:
            clear_room_list_cache(user.id)
        messages.success(request, "Your account is closed and your adverts have been taken down.")
        return redirect("room_list")

    return render(request, "listings/delete_account.html")


class RateLimitedPasswordResetView(PasswordResetView):
    form_class = AccountPasswordResetForm
    subject_template_name = "registration/password_reset_subject.txt"
    email_template_name = "registration/password_reset_email.html"
    html_email_template_name = "registration/password_reset_email.html"

    COOLDOWN_SECONDS = 60
    MAX_PER_HOUR = 5
    MAX_PER_IP_PER_HOUR = 20

    def form_valid(self, form):
        request = self.request

        email = (form.cleaned_data.get("email") or "").strip().lower()

        ip = _client_ip(request)

        base_key = f"pwreset:{ip}:{email}"

        # Per network as well: varying the email address used to dodge
        # the per-address limit and spray reset emails at many inboxes.
        if ratelimit.hit(f"pwreset_ip:{ip}", self.MAX_PER_IP_PER_HOUR, 3600):
            messages.error(request, "Too many reset requests. Please try again in an hour.")
            return self.form_invalid(form)

        if cache.get(base_key + ":cooldown"):
            messages.error(request, "Please wait a minute before asking for another link.")
            return self.form_invalid(form)

        count = cache.get(base_key + ":hour", 0)

        if count >= self.MAX_PER_HOUR:
            messages.error(request, "Too many reset requests. Please try again in an hour.")
            return self.form_invalid(form)

        cache.set(base_key + ":cooldown", 1, timeout=self.COOLDOWN_SECONDS)
        ratelimit.incr(base_key + ":hour", 3600)

        return super().form_valid(form)


def handle_phone_change(user_obj, profile_obj, new_phone):
    if not new_phone or new_phone == profile_obj.phone_number:
        return

    profile_obj.phone_number = new_phone
    profile_obj.is_phone_verified = False


# ---------------------------------------------------------------------
# "Continue with Google"
# ---------------------------------------------------------------------
class GoogleUnavailable(Exception):
    """Google couldn't be reached to check a sign-in. Not the same as a
    bad sign-in: the person should simply try again."""


_google_keys = None


def _google_key_client():
    """Google's public signing keys, fetched once and kept for 6 hours
    (Google rotates them every few days, with overlap; an unknown key
    makes the client fetch them again)."""
    global _google_keys
    if _google_keys is None:
        _google_keys = jwt.PyJWKClient(GOOGLE_CERTS_URL, cache_jwk_set=True, lifespan=6 * 3600, timeout=5)
    return _google_keys


def _google_claims_ok(data) -> bool:
    return (
        data.get("aud") == settings.GOOGLE_OAUTH_CLIENT_ID
        and data.get("iss") in GOOGLE_ISSUERS
        and str(data.get("email_verified", "")).lower() == "true"
    )


def _google_tokeninfo(credential):
    """Asks Google's tokeninfo endpoint about the token: the fallback
    when the keys can't be used. Tries twice on a network error or a
    Google-side error, then raises GoogleUnavailable."""
    for attempt in (1, 2):
        try:
            resp = requests.get(GOOGLE_TOKENINFO_URL, params={"id_token": credential}, timeout=(3.05, 6))
        except requests.RequestException as exc:
            logger.warning("Google tokeninfo request failed (attempt %s/2): %r", attempt, exc)
            resp = None
        if resp is not None and resp.status_code < 500 and resp.status_code != 429:
            if resp.status_code != 200:
                return None
            try:
                return resp.json()
            except ValueError:
                logger.warning("Google tokeninfo returned a non-JSON body")
                return None
        if attempt == 1:
            time.sleep(0.5)
    raise GoogleUnavailable()


def _verify_google_credential(credential):
    """
    Checks a Google Identity Services ID token and returns its claims, or
    None if it isn't a valid sign-in for this site (wrong audience or
    issuer, expired, unverified email, forged). Raises GoogleUnavailable
    when Google couldn't be reached to decide.

    The token is checked here against Google's public keys, which are
    cached, so most sign-ins need no call to Google at all. This used to
    ask Google's tokeninfo endpoint on every sign-in, adding a network
    round trip (and a way to fail) while the person waited; tokeninfo is
    now only the fallback when the keys can't be fetched or used.
    """
    if not credential:
        return None

    try:
        key = _google_key_client().get_signing_key_from_jwt(credential)
    except jwt.PyJWKClientError as exc:
        # Keys unreachable, or a key id we don't have: let Google decide.
        logger.warning("Google keys unavailable, using tokeninfo: %r", exc)
    except jwt.InvalidTokenError:
        return None  # not a token at all
    except Exception:  # noqa: BLE001 - never let a key problem block sign-in
        logger.exception("Google key lookup failed, using tokeninfo")
    else:
        try:
            data = jwt.decode(
                credential,
                key.key,
                algorithms=["RS256"],
                audience=settings.GOOGLE_OAUTH_CLIENT_ID,
                leeway=120,  # phones and servers with slightly wrong clocks
                options={"require": ["exp", "iat", "iss", "aud"]},
            )
        except jwt.InvalidTokenError as exc:
            logger.info("Google credential rejected: %r", exc)
            return None
        return data if _google_claims_ok(data) else None

    data = _google_tokeninfo(credential)
    if not data:
        return None
    if not _google_claims_ok(data):
        logger.warning("Google credential failed the audience, issuer or email check")
        return None
    return data


def _wants_json(request) -> bool:
    return request.headers.get("X-Requested-With") == "XMLHttpRequest"


def _google_fail(request, text):
    """A failed Google sign-in: shown on the page itself when its script
    asked (no reload), otherwise as a message on the login page."""
    if _wants_json(request):
        return JsonResponse({"ok": False, "error": text}, status=400)
    messages.error(request, text)
    return redirect("login")


@require_POST
@never_cache
def google_auth(request):
    """
    Receives the ID token from the "Continue with Google" button on
    login/register (listings/templates/listings/partials/_google_signin.html)
    and either logs the matching existing account in (still subject to
    the same new-device challenge as a password login) or, for a brand
    new email, parks it in session and sends them to
    google_complete_profile to pick a role/phone before an account is
    fully usable.

    The button's script posts here with fetch and gets JSON back
    ({"redirect": url} or {"error": text}), so the page can say what's
    happening and retry on a bad connection instead of looking frozen.
    A plain form post still gets the usual redirects.
    """
    response = _google_auth(request)
    if _wants_json(request) and isinstance(response, HttpResponseRedirectBase):
        answer = JsonResponse({"redirect": response.url})
        # Keep what the redirect set, e.g. the remembered-device cookie.
        answer.cookies = response.cookies
        return answer
    return response


def _google_auth(request):
    if not settings.GOOGLE_OAUTH_CLIENT_ID:
        return _google_fail(request, "Google sign-in isn't available right now.")

    next_url = _safe_next_url(request, request.POST.get("next", ""))

    try:
        data = _verify_google_credential(request.POST.get("credential"))
    except GoogleUnavailable:
        return _google_fail(request, "Google didn't answer in time. Please try again.")

    if not data:
        return _google_fail(request, "Google sign-in didn't work. Please try again.")

    email = (data.get("email") or "").strip().lower()
    if not email:
        return _google_fail(request, "Google sign-in didn't work. Please try again.")

    user = User.objects.filter(email__iexact=email).first()

    if user is None:
        first_name = (data.get("given_name") or "").strip()
        last_name = (data.get("family_name") or "").strip()

        user = User.objects.create(
            username=unique_username_for(email),
            email=email,
            first_name=first_name,
            last_name=last_name,
        )
        user.set_unusable_password()
        user.is_active = True
        user.save()

        profile, _ = Profile.objects.get_or_create(user=user)
        profile.is_email_verified = True
        profile.save(update_fields=["is_email_verified"])

        request.session["google_pending_user_id"] = user.id
        _remember_next(request, next_url)
        return redirect("google_complete_profile")

    # Checked before the onboarding branch below, so a deactivated account
    # can't be walked back in through the complete-profile step.
    if not user.is_active:
        return _google_fail(request, "This account can't be used. Please contact our support team.")

    profile = getattr(user, "profile", None)

    if profile is None or not profile.is_phone_verified:
        # An account that exists but never finished onboarding (e.g. it
        # was created outside the normal signup flow) - finish it the
        # same way a fresh Google signup would.
        request.session["google_pending_user_id"] = user.id
        _remember_next(request, next_url)
        return redirect("google_complete_profile")

    if is_known_device(request, user) or _device_check_waived(user):
        login(request, user)
        messages.success(request, f"Welcome back, {get_display_name(user)}.")
        state = get_user_state(user)
        return remember_device(redirect(next_url or state["next_route"]), request, user)

    if next_url:
        request.session[POST_LOGIN_NEXT_SESSION_KEY] = next_url
    return _start_device_challenge(request, user)


def google_complete_profile(request):
    user_id = request.session.get("google_pending_user_id")

    if not user_id:
        return redirect("login")

    user = get_object_or_404(User, id=user_id)

    if request.method == "POST":
        form = GoogleCompleteProfileForm(request.POST)

        if form.is_valid():
            form.apply_to(user)

            login(request, user)
            request.session.pop("google_pending_user_id", None)

            messages.success(request, f"Welcome to Rooms4You, {get_display_name(user)}.")

            next_url = _pop_next(request)
            state = get_user_state(user)
            response = redirect(next_url or state["next_route"])
            # Google's own auth just verified this person, and this
            # profile step stands in for the OTP step - this device is
            # trusted from here on, same as a fresh normal signup.
            remember_device(response, request, user)
            return response
    else:
        role_hint = request.session.get("signup_role_hint")
        form = GoogleCompleteProfileForm(initial={"role": role_hint} if role_hint else None)

    return render(request, "listings/google_complete_profile.html", {"form": form})


def _role_hint(request):
    """Reads ?role= on the signup page and keeps it in the session, so the
    Google path (which leaves the page) can preselect the same role."""
    role = (request.GET.get("role") or "").strip().lower()
    if role in {"tenant", "landlord", "agent", "agency"}:
        request.session["signup_role_hint"] = role
        return role
    return None


@login_required
def become_landlord(request):
    """A tenant account that wants to list a room. Landlords who skipped
    the role step at signup ended up here with no way to switch; this
    collects the same verification details landlord signup asks for."""
    profile = getattr(request.user, "profile", None)
    if profile is not None and profile.role == "landlord":
        return redirect("create_room")

    # ?as=agent / ?as=agency (from the For agents page) preselects the type.
    wanted = (request.GET.get("as") or "").strip().lower()
    initial = {"account_type": wanted} if wanted in {"landlord", "agent", "agency"} else None
    form = BecomeLandlordForm(request.POST or None, initial=initial)
    if request.method == "POST" and form.is_valid():
        form.apply_to(request.user)
        kind = {"agent": "an agent", "agency": "an agency"}.get(form.cleaned_data["account_type"], "a landlord")
        messages.success(request, f"Your account is now {kind} account. Let's advertise your first room.")
        return redirect("create_room")

    return render(request, "listings/become_landlord.html", {"form": form})

