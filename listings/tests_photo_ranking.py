"""
Listings without a single photo always rank last: on Browse whatever the
sort (below fully occupied rooms that have photos), on a landlord's
profile, and on the guest house list. They can't be boosted, and a
boosted room that loses all its photos stops being pinned as Featured.
"""
from django.contrib.auth.models import User
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from billing.boosts import boost_blocker, featured_room_ids
from billing.models import Boost
from listings.models import Profile, Room, RoomImage
from stays.models import GuestHouse, GuestHouseImage


def make_room(owner, title, photos=1, **extra):
    data = {
        "owner": owner, "title": title, "description": "A tidy room", "location": "Mamelodi East",
        "suburb": "Mamelodi East", "town": "Pretoria", "city": "Pretoria", "full_address": "1 Main Rd",
        "postal_code": "0122", "room_type": Room.ROOM_TYPES[0][0], "contact_phone": "0821234567",
        "price": 1500, "total_units": 1, "available_units": 1, "is_available": True,
    }
    data.update(extra)
    room = Room.objects.create(**data)
    for i in range(photos):
        RoomImage.objects.create(room=room, image=f"rooms/{room.pk}_{i}.jpg", order=i)
    return room


def browse_titles(client, **params):
    cache.clear()
    resp = client.get(reverse("room_list"), params)
    return [r.title for r in resp.context["rooms"]]


class BrowsePhotoRankingTests(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user("landlord@example.com", "landlord@example.com", "pw-123456")
        Profile.objects.filter(user=self.owner).update(role="landlord")

    def test_photo_less_room_ranks_below_every_room_with_photos(self):
        # Highest score, newest and cheapest - and still last.
        make_room(self.owner, "No photos", photos=0, price=500)
        make_room(self.owner, "With photos", price=2000)
        make_room(self.owner, "Full, with photos", available_units=0, price=1800)
        Room.objects.filter(title="No photos").update(score=999)

        for sort in ("", "new", "oldest", "price_low", "price_high"):
            with self.subTest(sort=sort or "best match"):
                titles = browse_titles(self.client, sort=sort) if sort else browse_titles(self.client)
                self.assertEqual(titles[-1], "No photos")
                self.assertEqual(set(titles[:2]), {"With photos", "Full, with photos"})

    def test_photo_less_rooms_keep_their_own_order_among_themselves(self):
        make_room(self.owner, "With photos")
        make_room(self.owner, "Bare, popular", photos=0)
        make_room(self.owner, "Bare, quiet", photos=0)
        Room.objects.filter(title="Bare, popular").update(score=50)
        self.assertEqual(browse_titles(self.client), ["With photos", "Bare, popular", "Bare, quiet"])

    def test_adding_a_first_photo_moves_the_room_up_straight_away(self):
        bare = make_room(self.owner, "Was bare", photos=0)
        make_room(self.owner, "With photos")
        Room.objects.filter(pk=bare.pk).update(score=999)
        self.assertEqual(self.client.get(reverse("room_list")).context["rooms"][-1].title, "Was bare")

        # No cache.clear() here: adding the photo itself refreshes Browse.
        with self.captureOnCommitCallbacks(execute=True):
            RoomImage.objects.create(room=bare, image="rooms/new.jpg")
        self.assertEqual(self.client.get(reverse("room_list")).context["rooms"][0].title, "Was bare")


class LandlordProfilePhotoRankingTests(TestCase):
    def test_profile_lists_rooms_with_photos_first(self):
        owner = User.objects.create_user("l2@example.com", "l2@example.com", "pw-123456")
        Profile.objects.filter(user=owner).update(role="landlord")
        make_room(owner, "Newest but bare", photos=0)
        make_room(owner, "Older with photos")
        Room.objects.filter(title="Older with photos").update(created_at=timezone.now() - timezone.timedelta(days=5))
        resp = self.client.get(reverse("landlord_profile", args=[owner.pk]))
        self.assertEqual([r.title for r in resp.context["rooms"]], ["Older with photos", "Newest but bare"])


class GuestHousePhotoRankingTests(TestCase):
    def test_guest_houses_without_photos_go_last(self):
        host = User.objects.create_user("host@example.com", "host@example.com", "pw-123456")
        base = {"host": host, "description": "Quiet", "location": "Hatfield", "suburb": "Hatfield", "town": "Pretoria",
                "city": "Pretoria", "full_address": "1 Burnett St", "postal_code": "0083", "price_per_night": 600,
                "contact_phone": "0820000000"}
        with_photo = GuestHouse.objects.create(name="With photo", **base)
        GuestHouseImage.objects.create(guesthouse=with_photo, image="stays/a.jpg")
        GuestHouse.objects.create(name="Newer, no photo", **base)
        resp = self.client.get(reverse("stays:guesthouse_list"))
        names = [g.name for g in resp.context["page_obj"]]
        self.assertEqual(names, ["With photo", "Newer, no photo"])


@override_settings(BOOSTS_ENABLED=True)
class BoostNeedsPhotosTests(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user("l3@example.com", "l3@example.com", "pw-123456")
        Profile.objects.filter(user=self.owner).update(role="landlord", is_verified_landlord=True)

    def test_room_without_photos_cannot_be_boosted(self):
        # Reload so room.owner.profile reflects the verified flag set above.
        bare = Room.objects.get(pk=make_room(self.owner, "Bare", photos=0).pk)
        with_photos = Room.objects.get(pk=make_room(self.owner, "Has photos").pk)
        self.assertEqual(boost_blocker(bare), "Add at least one photo before boosting this room.")
        self.assertIsNone(boost_blocker(with_photos))

    def test_boosted_room_that_loses_its_photos_is_not_pinned(self):
        room = make_room(self.owner, "Boosted")
        now = timezone.now()
        Boost.objects.create(room=room, landlord=self.owner, source=Boost.SOURCE_STAFF,
                             starts_at=now - timezone.timedelta(hours=1), ends_at=now + timezone.timedelta(days=1))
        self.assertEqual(featured_room_ids([room.pk]), [room.pk])
        room.images.all().delete()
        self.assertEqual(featured_room_ids([room.pk]), [])
