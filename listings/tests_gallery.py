"""Room page photo gallery and fullscreen viewer, and the slim
"how it works" strip on Browse."""
import cloudinary
from django.contrib.auth.models import User
from django.core.cache import cache
from django.test import TestCase
from django.urls import reverse

from listings.models import Profile
from listings.tests_onboarding_fixes import STRONG_PASSWORD, make_room


def owner():
    user = User.objects.create_user("l@example.com", "l@example.com", STRONG_PASSWORD, first_name="Sipho")
    Profile.objects.filter(user=user).update(role="landlord", phone_number="+27821234567")
    return user


def room_with_photos(n):
    room = make_room(owner())
    for i in range(n):
        room.images.create(image=f"rooms/photo{i}")
    return room


class GalleryTests(TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        # Photo URLs need a Cloudinary cloud name; production has one.
        cls._cloud_name = cloudinary.config().cloud_name
        cloudinary.config(cloud_name="r4y-test")

    @classmethod
    def tearDownClass(cls):
        cloudinary.config(cloud_name=cls._cloud_name)
        super().tearDownClass()

    def test_photos_open_in_a_fullscreen_viewer(self):
        room = room_with_photos(3)

        resp = self.client.get(reverse("room_detail", args=[room.pk]))

        self.assertContains(resp, 'data-gallery data-count="3"')
        self.assertContains(resp, "Show all 3 photos")
        self.assertContains(resp, 'class="rgv-slide"', count=3)
        self.assertContains(resp, 'class="rgv-thumb"', count=3)
        self.assertContains(resp, "photo 1 of 3")

    def test_viewer_images_wait_until_opened(self):
        room = room_with_photos(2)

        resp = self.client.get(reverse("room_detail", args=[room.pk]))

        # Full-size photos load only when the viewer opens.
        self.assertContains(resp, 'class="rgv-img" data-src=')
        self.assertNotContains(resp, 'class="rgv-img" src=')

    def test_many_photos_show_five_in_the_grid(self):
        room = room_with_photos(7)

        resp = self.client.get(reverse("room_detail", args=[room.pk]))

        self.assertContains(resp, 'data-count="5"')
        self.assertContains(resp, 'class="rgv-slide"', count=7)

    def test_no_photos(self):
        room = room_with_photos(0)

        resp = self.client.get(reverse("room_detail", args=[room.pk]))

        self.assertContains(resp, "No photos yet")
        self.assertNotContains(resp, 'class="rgv"')


class HowItWorksStripTests(TestCase):
    def setUp(self):
        cache.clear()
        make_room(owner())

    def test_visitors_see_the_steps(self):
        resp = self.client.get(reverse("room_list"))

        self.assertContains(resp, 'id="rlHowto"')
        self.assertContains(resp, "Sign up to contact")

    def test_members_dont(self):
        tenant = User.objects.create_user("t@example.com", "t@example.com", STRONG_PASSWORD)
        self.client.force_login(tenant)

        resp = self.client.get(reverse("room_list"))

        self.assertNotContains(resp, 'id="rlHowto"')
