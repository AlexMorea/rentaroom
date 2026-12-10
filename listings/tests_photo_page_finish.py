"""The room photos page has a way out. A landlord who had just uploaded
photos asked "How do I go back to the Home Screen?": there was no Done
button or link back to their listings, only the logo."""

import re
from unittest.mock import patch

import cloudinary
from django.test import TestCase
from django.urls import reverse

from listings.models import RoomImage
from listings.tests_onboarding_fixes import make_landlord, make_room, png_upload


class PhotoPageFinishTests(TestCase):
    def setUp(self):
        # Rendering photo URLs needs a Cloudinary cloud name; CI has none.
        previous = cloudinary.config().cloud_name
        cloudinary.config(cloud_name="test-cloud")
        self.addCleanup(cloudinary.config, cloud_name=previous)

        self.landlord = make_landlord()
        self.room = make_room(self.landlord)
        self.client.force_login(self.landlord)
        self.url = reverse("edit_room_images", args=[self.room.pk])

    def page(self):
        resp = self.client.get(self.url)
        self.assertEqual(resp.status_code, 200)
        return resp.content.decode()

    @staticmethod
    def tag(html, marker):
        """The opening tag of the element carrying `marker`."""
        match = re.search(r"<(?:a|button)\b[^>]*\b" + marker + r"\b[^>]*>", html)
        assert match, f"no element with {marker}"
        return match.group(0)

    def test_with_photos_done_is_the_main_button_and_goes_to_the_listing(self):
        RoomImage.objects.create(room=self.room, image="photo_a", order=0)
        html = self.page()

        done = self.tag(html, "data-done")
        self.assertIn(f'href="{reverse("room_detail", args=[self.room.pk])}"', done)
        self.assertIn("btn-primary", done)
        self.assertIn("Done, view my listing", html)
        self.assertIn(f'href="{reverse("landlord_rooms")}" class="im-back-link"', html)
        # Upload steps back so it's obvious which button finishes.
        self.assertIn("btn-secondary", self.tag(html, "data-upload"))
        # Shown at the top (where an upload lands you) and after the photos.
        self.assertEqual(html.count("data-done"), 2)

    def test_before_any_photos_upload_stays_the_main_button(self):
        html = self.page()

        self.assertIn("btn-primary", self.tag(html, "data-upload"))
        done = self.tag(html, "data-done")
        self.assertIn("btn-secondary", done)
        # Only the one after the upload box: nothing to finish yet at the top.
        self.assertEqual(html.count("data-done"), 1)

    def test_held_listing_finishes_on_my_listings_not_a_missing_page(self):
        # The room page only shows live listings, so linking a held room
        # there would be a "page not found".
        self.room.held_for_review = True
        self.room.save()
        RoomImage.objects.create(room=self.room, image="photo_a", order=0)
        html = self.page()

        done = self.tag(html, "data-done")
        self.assertIn(f'href="{reverse("landlord_rooms")}"', done)
        self.assertIn("Done, back to my listings", html)
        self.assertNotIn(reverse("room_detail", args=[self.room.pk]) + '"', html)
        self.assertNotIn("im-back-link", html)

    def test_every_photo_post_redirects_so_a_refresh_never_resubmits(self):
        # Store photos without calling Cloudinary (CI has no credentials).
        real_create = RoomImage.objects.create

        def create(**kwargs):
            return real_create(room=kwargs["room"], image="rooms/new", order=kwargs.get("order", 0))

        patcher = patch.object(RoomImage.objects, "create", side_effect=create)
        patcher.start()
        self.addCleanup(patcher.stop)

        upload = self.client.post(self.url, {"images": [png_upload()]})
        self.assertRedirects(upload, self.url, fetch_redirect_response=False)

        nothing_chosen = self.client.post(self.url, {})
        self.assertRedirects(nothing_chosen, self.url, fetch_redirect_response=False)

        image = self.room.images.get()
        delete = self.client.post(self.url, {"delete": [image.pk]})
        self.assertRedirects(delete, self.url, fetch_redirect_response=False)
        self.assertEqual(self.room.images.count(), 0)

        first_upload = self.client.post(
            reverse("upload_room_images", args=[self.room.pk]), {"images": [png_upload()]}
        )
        self.assertRedirects(first_upload, self.url, fetch_redirect_response=False)
