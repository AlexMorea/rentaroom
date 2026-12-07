"""
Enrols every landlord the Founding Landlord programme missed.

Founding status is applied when a membership is first created (see
Membership.save). Landlords who signed up before the programme existed
and whose 30-day trial had already run out were left on Free by 0005 and
0007, to be enrolled one by one with the admin action - and some weren't.
They saw "Go Pro: R99/month" instead of "Pro is free until 30 April 2027".

This does what the admin action does (Membership.apply_founding, inlined:
migrations get the historical model without its methods) for every
active landlord account that isn't founding yet. Suspended accounts are
left alone, and anyone already paying for Pro keeps their paid period
and only gets the badge and price lock. Runs only while the programme is
open for sign-ups.
"""
from django.db import migrations
from django.db.models import Q
from django.utils import timezone

FOUNDING_DISCOUNT_PERCENT = 50  # billing.pricing.FOUNDING_DISCOUNT_PERCENT when this shipped


def enrol_missed_landlords(apps, schema_editor):
    from accounts import founding

    if not founding.programme_open():
        return

    Membership = apps.get_model("accounts", "Membership")
    now = timezone.now()
    free_until = founding.free_until()

    missed = (
        Membership.objects.filter(is_founding=False, user__is_active=True)
        .filter(Q(user__profile__role="landlord") | Q(user__rooms__isnull=False))
        .distinct()
    )
    for membership in missed:
        membership.is_founding = True
        membership.founding_since = membership.founding_since or now
        membership.founding_discount_percent = FOUNDING_DISCOUNT_PERCENT
        on_paid_pro = membership.tier == "pro" and membership.paid_until and membership.paid_until > now
        if not on_paid_pro:
            membership.tier = "pro"
            membership.is_trial = True
            if membership.trial_end is None or membership.trial_end < free_until:
                membership.trial_end = free_until
            membership.is_active = True
            membership.status = "active"
        membership.save()


class Migration(migrations.Migration):

    dependencies = [
        ("accounts", "0007_move_to_free_and_pro"),
        ("listings", "0037_room_held_for_review"),
    ]

    operations = [
        migrations.RunPython(enrol_missed_landlords, migrations.RunPython.noop),
    ]
