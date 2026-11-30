from django.db import IntegrityError, OperationalError

from .models import Membership

try:
    # import lazily to avoid circular imports during project setup
    from listings.models import Profile
except ImportError:
    Profile = None


class MembershipMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):

        user = request.user
        if user.is_authenticated:
            profile = self._profile_for(user)

            # An expired Pro trial or paid period drops back to Free. It
            # never deactivates the account - listing is free forever.
            if profile is not None and profile.role == "landlord":
                membership = Membership.objects.filter(user=user).first()
                if membership:
                    membership.lapse_if_expired()

        return self.get_response(request)

    @staticmethod
    def _profile_for(user):
        """The user's Profile, created if missing (so templates and views
        can rely on `user.profile`). One query - and the profile stays
        cached on request.user for the rest of the request. The old
        get_or_create() + `request.user.profile` ran two identical
        SELECTs on every signed-in request, including every 30-second
        unread-messages poll."""
        if Profile is None:
            return None
        try:
            return user.profile
        except Profile.DoesNotExist:
            pass
        except OperationalError:
            # best-effort only; don't block request on DB errors
            return None
        try:
            profile, _ = Profile.objects.get_or_create(user=user)
        except (IntegrityError, OperationalError):
            return None
        user.profile = profile
        return profile
