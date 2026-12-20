"""Room page photo gallery and fullscreen viewer, and the slim
"how it works" strip on Browse."""
import cloudinary
from django.contrib.auth.models import User
from django.core.cache import cache
from django.test import TestCase
from django.urls import reverse

from unittest.mock import patch

from listings.models import Profile, RoomImage
from listings.tests_onboarding_fixes import STRONG_PASSWORD, make_room, png_upload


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

    def test_many_photos_all_open_in_the_viewer(self):
        room = room_with_photos(7)

        resp = self.client.get(reverse("room_detail", args=[room.pk]))

        self.assertContains(resp, 'data-count="5"')
        self.assertContains(resp, 'class="rgv-slide"', count=7)

    def test_no_photos(self):
        room = room_with_photos(0)

        resp = self.client.get(reverse("room_detail", args=[room.pk]))

        self.assertContains(resp, "No photos yet")
        self.assertNotContains(resp, 'class="rgv"')

    def test_photo_descriptions_hide_phone_numbers(self):
        room = room_with_photos(1)
        room.title = "Big room call 0821234567"
        room.save()

        resp = self.client.get(reverse("room_detail", args=[room.pk]))

        self.assertNotContains(resp, "0821234567, photo 1")
        self.assertNotContains(resp, "Photos of Big room call 0821234567")


class GuestHouseGalleryTests(TestCase):
    """Guest-house pages use the same gallery and viewer as rooms."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._cloud_name = cloudinary.config().cloud_name
        cloudinary.config(cloud_name="r4y-test")

    @classmethod
    def tearDownClass(cls):
        cloudinary.config(cloud_name=cls._cloud_name)
        super().tearDownClass()

    def house_with_photos(self, n):
        from stays.tests_copy import make_house, make_user

        house = make_house(make_user("host@example.com", "landlord"), is_active=True)
        for i in range(n):
            house.images.create(image=f"stays/photo{i}")
        return house

    def test_photos_open_in_the_fullscreen_viewer(self):
        house = self.house_with_photos(4)

        resp = self.client.get(reverse("stays:guesthouse_detail", args=[house.pk]))

        self.assertContains(resp, "css/components/room-gallery")
        self.assertContains(resp, 'data-gallery data-count="4"')
        self.assertContains(resp, "Show all 4 photos")
        self.assertContains(resp, 'class="rgv-slide"', count=4)
        self.assertContains(resp, "Photos of Sunrise B&amp;B")
        self.assertContains(resp, "Sunrise B&amp;B, photo 1 of 4")
        self.assertContains(resp, "stays/photo3")

    def test_host_photos_page_shows_whole_photos_that_open_full_size(self):
        house = self.house_with_photos(2)
        self.client.force_login(house.host)

        resp = self.client.get(reverse("stays:upload_guesthouse_images", args=[house.pk]))

        self.assertContains(resp, 'class="pf ui-existing-photo"', count=2)
        self.assertContains(resp, 'class="rgv-slide"', count=2)
        self.assertContains(resp, "Photos of Sunrise B&amp;B")

    def test_no_photos(self):
        house = self.house_with_photos(0)

        resp = self.client.get(reverse("stays:guesthouse_detail", args=[house.pk]))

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


class PhotoOrderTests(TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._cloud_name = cloudinary.config().cloud_name
        cloudinary.config(cloud_name="r4y-test")

    @classmethod
    def tearDownClass(cls):
        cloudinary.config(cloud_name=cls._cloud_name)
        super().tearDownClass()

    def setUp(self):
        cache.clear()
        self.landlord = owner()
        Profile.objects.filter(user=self.landlord).update(is_email_verified=True, is_phone_verified=True)
        self.room = make_room(self.landlord)
        self.a = self.room.images.create(image="rooms/a", order=0)
        self.b = self.room.images.create(image="rooms/b", order=1)
        self.c = self.room.images.create(image="rooms/c", order=2)
        self.client.force_login(self.landlord)

    def order(self):
        return list(self.room.images.values_list("id", flat=True))

    def test_saving_a_new_order(self):
        resp = self.client.post(
            reverse("save_room_image_order", args=[self.room.pk]),
            {"order": f"{self.c.id},{self.a.id},{self.b.id}"},
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )

        self.assertEqual(resp.json()["ok"], True)
        self.assertEqual(self.order(), [self.c.id, self.a.id, self.b.id])

    def test_make_cover_works_without_javascript(self):
        resp = self.client.post(reverse("save_room_image_order", args=[self.room.pk]), {"order": str(self.c.id)})

        self.assertRedirects(resp, reverse("edit_room_images", args=[self.room.pk]), fetch_redirect_response=False)
        self.assertEqual(self.order(), [self.c.id, self.a.id, self.b.id])

    def test_other_rooms_photos_are_ignored(self):
        other = make_room(self.landlord, title="Other room")
        stranger = other.images.create(image="rooms/x")

        self.client.post(reverse("save_room_image_order", args=[self.room.pk]), {"order": f"{stranger.id},{self.b.id}"})

        self.assertEqual(self.order(), [self.b.id, self.a.id, self.c.id])
        self.assertEqual(RoomImage.objects.get(pk=stranger.pk).room_id, other.pk)

    def test_another_landlord_cannot_reorder(self):
        intruder = User.objects.create_user("x@example.com", "x@example.com", STRONG_PASSWORD)
        Profile.objects.filter(user=intruder).update(role="landlord")
        self.client.force_login(intruder)

        resp = self.client.post(reverse("save_room_image_order", args=[self.room.pk]), {"order": str(self.c.id)})

        self.assertEqual(resp.status_code, 404)
        self.assertEqual(self.order(), [self.a.id, self.b.id, self.c.id])

    def test_new_photos_go_last(self):
        self.client.post(reverse("save_room_image_order", args=[self.room.pk]), {"order": f"{self.c.id},{self.b.id},{self.a.id}"})
        real_create = RoomImage.objects.create

        def create(**kwargs):
            return real_create(room=kwargs["room"], image="rooms/new", order=kwargs.get("order", 0))

        with patch.object(RoomImage.objects, "create", side_effect=create):
            self.client.post(reverse("edit_room_images", args=[self.room.pk]), {"images": [png_upload()]})

        self.assertEqual(self.order()[:3], [self.c.id, self.b.id, self.a.id])
        self.assertEqual(RoomImage.objects.get(pk=self.order()[-1]).image.public_id, "rooms/new")

    def test_room_page_shows_the_cover_first(self):
        self.client.post(reverse("save_room_image_order", args=[self.room.pk]), {"order": str(self.c.id)})

        page = self.client.get(reverse("room_detail", args=[self.room.pk])).content.decode()

        first_item = page[page.index('class="rg-item"'):]
        first_img = first_item[:first_item.index(">", first_item.index("<img"))]
        self.assertIn("rooms/c", first_img)

    def test_photos_page_has_drag_and_cover_controls(self):
        resp = self.client.get(reverse("edit_room_images", args=[self.room.pk]))

        self.assertContains(resp, 'class="im-handle"', count=3)
        self.assertContains(resp, 'class="im-cover-btn"', count=3)  # hidden on the current cover
        self.assertContains(resp, reverse("save_room_image_order", args=[self.room.pk]))

    def test_room_page_photos_open_the_viewer_by_photo(self):
        resp = self.client.get(reverse("room_detail", args=[self.room.pk]))

        self.assertContains(resp, f'class="rg-item" data-viewer-open="{self.a.id}"')
        self.assertContains(resp, f'class="rgv-slide" data-photo="{self.c.id}"')

    def test_photos_page_shows_whole_photos_that_open_full_size(self):
        resp = self.client.get(reverse("edit_room_images", args=[self.room.pk]))

        for img in (self.a, self.b, self.c):
            self.assertContains(resp, f'data-viewer-open="{img.id}"', count=1)
            self.assertContains(resp, f'class="rgv-slide" data-photo="{img.id}"', count=1)
        self.assertContains(resp, "w_480")  # the whole-photo preview, not the cropped thumbnail
        self.assertContains(resp, "Tap a photo to see it full size")

    def test_add_photos_page_shows_whole_photos_that_open_full_size(self):
        resp = self.client.get(reverse("upload_room_images", args=[self.room.pk]))

        self.assertContains(resp, 'class="pf ui-existing-photo"', count=3)
        self.assertContains(resp, 'class="rgv-slide"', count=3)

    def test_all_photos_page_shows_whole_photos(self):
        resp = self.client.get(reverse("landlord_images_hub"))

        self.assertContains(resp, 'class="pf li-thumb-link"', count=3)
        self.assertContains(resp, "w_480")
