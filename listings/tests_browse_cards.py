"""Room cards on Browse: easier to scan, more transparent, faster first
photos. (Loading more rooms and Back are in tests_browse_pagination.)"""

import re
from datetime import timedelta

import cloudinary
from django.core.cache import cache
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from listings.models import Room, RoomImage
from listings.tests_onboarding_fixes import make_landlord, make_room


class RoomCardTests(TestCase):
    def setUp(self):
        cache.clear()
        previous = cloudinary.config().cloud_name
        cloudinary.config(cloud_name="test-cloud")
        self.addCleanup(cloudinary.config, cloud_name=previous)
        self.landlord = make_landlord()

    def browse(self, **params):
        cache.clear()
        resp = self.client.get(reverse("room_list"), params)
        self.assertEqual(resp.status_code, 200)
        return resp.content.decode()

    def card(self, html, title):
        start = html.index(f">{title}<")
        card = html[html.rfind("<article", 0, start):html.index("</article>", start)]
        return card.replace("\xa0", " ")  # "3 days ago" uses a non-breaking space

    def test_card_says_what_the_room_is_and_the_deposit_beside_the_price(self):
        make_room(self.landlord, title="Garden cottage", room_type="Cottage", deposit_amount=2500)
        card = self.card(self.browse(), "Garden cottage")
        self.assertIn('<span class="rc-type">Cottage</span>', card)
        # The deposit sits in the price row, before the title.
        top_row = card[card.index('class="rc-price-group"'):card.index('class="room-title')]
        self.assertIn("R2,500 deposit", top_row)

    def test_fresh_listing_says_posted(self):
        make_room(self.landlord, title="Fresh room")
        card = self.card(self.browse(), "Fresh room")
        self.assertIn("Posted ", card)
        self.assertNotIn("Availability confirmed", card)

    def test_old_listing_confirmed_this_week_says_so(self):
        room = make_room(self.landlord, title="Old but current")
        Room.objects.filter(pk=room.pk).update(
            created_at=timezone.now() - timedelta(days=60),
            last_confirmed_at=timezone.now() - timedelta(days=3),
        )
        card = self.card(self.browse(), "Old but current")
        self.assertIn("Availability confirmed 3 days ago", card)
        self.assertNotIn("Posted ", card)

    def test_confirmation_older_than_a_month_falls_back_to_posted(self):
        room = make_room(self.landlord, title="Gone quiet")
        Room.objects.filter(pk=room.pk).update(
            created_at=timezone.now() - timedelta(days=90),
            last_confirmed_at=timezone.now() - timedelta(days=45),
        )
        card = self.card(self.browse(), "Gone quiet")
        self.assertIn("Posted ", card)
        self.assertNotIn("Availability confirmed", card)

    def test_photo_count_shows_when_there_is_more_than_one_photo(self):
        many = make_room(self.landlord, title="Many photos")
        for i in range(3):
            RoomImage.objects.create(room=many, image=f"image/upload/v1/rooms/m{i}.jpg", order=i)
        one = make_room(self.landlord, title="One photo")
        RoomImage.objects.create(room=one, image="image/upload/v1/rooms/o.jpg", order=0)
        html = self.browse()
        self.assertIn(">3 photos<", self.card(html, "Many photos"))
        self.assertNotIn("data-photo-count", self.card(html, "One photo"))

    def test_tapping_the_photo_knows_where_to_go(self):
        room = make_room(self.landlord, title="Tap me")
        card = self.card(self.browse(), "Tap me")
        self.assertIn(f'data-room-url="{reverse("room_detail", args=[room.pk])}"', card)

    def test_first_two_cards_load_their_first_photo_straight_away(self):
        for i in range(3):
            room = make_room(self.landlord, title=f"Room {i}")
            for k in range(2):
                RoomImage.objects.create(room=room, image=f"image/upload/v1/rooms/r{i}_{k}.jpg", order=k)
        html = self.browse(sort="oldest")
        imgs = [
            [tag for tag in re.findall(r"<img\b[^>]*>", self.card(html, f"Room {i}"), re.S) if "rc-fill" not in tag]
            for i in range(3)
        ]

        self.assertIn('fetchpriority="high"', imgs[0][0])
        self.assertIn('loading="eager"', imgs[0][0])
        self.assertIn('loading="eager"', imgs[1][0])
        self.assertNotIn("fetchpriority", imgs[1][0])
        self.assertIn('loading="lazy"', imgs[2][0])
        # Only the first photo of each; the rest wait.
        self.assertIn('loading="lazy"', imgs[0][1])
        self.assertEqual(html.count('fetchpriority="high"'), 1)

    def test_later_batches_never_load_photos_eagerly(self):
        for i in range(14):
            room = make_room(self.landlord, title=f"Room {i}")
            RoomImage.objects.create(room=room, image=f"image/upload/v1/rooms/b{i}.jpg", order=0)
        cache.clear()
        resp = self.client.get(reverse("room_list") + "?page=2&ajax=1", HTTP_X_REQUESTED_WITH="XMLHttpRequest")
        html = resp.json()["html"]
        self.assertIn("rc-img", html)
        self.assertNotIn('loading="eager"', html)


class BrowsePageTests(TestCase):
    def setUp(self):
        cache.clear()
        self.landlord = make_landlord()
        make_room(self.landlord, title="A room")

    def test_logged_out_visitors_see_the_contact_note_once(self):
        make_room(self.landlord, title="Another room")
        resp = self.client.get(reverse("room_list"))
        self.assertContains(resp, "free to see once you create an account", count=1)

    def test_pager_knows_the_total_for_showing_x_of_y(self):
        for i in range(14):
            make_room(self.landlord, title=f"Room {i}")
        html = self.client.get(reverse("room_list")).content.decode()
        self.assertIn('data-first-page="1"', html)
        self.assertIn('data-total="15"', html)
        self.assertIn("Showing 12 of 15 rooms", html)
