from unittest.mock import call, patch

from cloudinary import exceptions as cloudinary_exceptions
from django.contrib.auth.models import User
from django.test import TestCase

from stays.models import GuestHouse, GuestHouseImage


def destroy_call(public_id):
    return call(public_id, invalidate=True, resource_type="image")


@patch("cloudinary.uploader.destroy")
class GuestHouseImageDeleteTests(TestCase):
    """Deleted guest-house photos must not stay in Cloudinary, where they
    keep using storage credits."""

    def setUp(self):
        host = User.objects.create_user("host@example.com", "host@example.com", "pw-123456")
        self.house = GuestHouse.objects.create(
            host=host, name="Jacaranda BnB", description="Quiet", location="Hatfield", suburb="Hatfield",
            town="Pretoria", city="Pretoria", full_address="1 Burnett St", postal_code="0083",
            price_per_night=600, contact_phone="0820000000",
        )

    def add_photo(self, public_id):
        # Stored the way CloudinaryField saves an upload.
        return GuestHouseImage.objects.create(guesthouse=self.house, image=f"image/upload/v1/{public_id}.jpg")

    def test_deleting_a_photo_removes_its_file(self, destroy):
        photo = GuestHouseImage.objects.get(pk=self.add_photo("stays/front").pk)

        photo.delete()

        destroy.assert_called_once_with("stays/front", invalidate=True, resource_type="image")
        self.assertFalse(GuestHouseImage.objects.exists())

    def test_deleting_a_photo_not_reread_from_the_database_removes_its_file(self, destroy):
        # The field's value is still the stored string here, not a CloudinaryResource.
        self.add_photo("stays/front").delete()

        destroy.assert_called_once_with("stays/front", invalidate=True, resource_type="image")

    def test_deleting_a_guest_house_removes_all_its_photos(self, destroy):
        for name in ("stays/front", "stays/pool", "stays/room"):
            self.add_photo(name)

        self.house.delete()

        self.assertCountEqual(
            destroy.call_args_list,
            [destroy_call("stays/front"), destroy_call("stays/pool"), destroy_call("stays/room")],
        )
        self.assertFalse(GuestHouseImage.objects.exists())

    def test_a_cloudinary_error_does_not_break_deleting_a_photo(self, destroy):
        errors = [
            cloudinary_exceptions.RateLimited("Rate limit exceeded"),
            cloudinary_exceptions.Error("Socket error: timed out"),
            ValueError("Must supply api_key"),
        ]
        for error in errors:
            with self.subTest(error=repr(error)):
                destroy.reset_mock()
                destroy.side_effect = error
                photo = GuestHouseImage.objects.get(pk=self.add_photo("stays/front").pk)

                with self.assertLogs("utils.cloudinary_files", "WARNING") as logs:
                    photo.delete()

                destroy.assert_called_once()
                self.assertFalse(GuestHouseImage.objects.exists())
                self.assertIn("stays/front", logs.output[0])

    def test_a_cloudinary_error_does_not_break_deleting_a_guest_house(self, destroy):
        for name in ("stays/front", "stays/pool"):
            self.add_photo(name)
        # The first photo fails; the second is still attempted.
        destroy.side_effect = [cloudinary_exceptions.GeneralError("Server error"), {"result": "ok"}]

        with self.assertLogs("utils.cloudinary_files", "WARNING"):
            self.house.delete()

        self.assertEqual(destroy.call_count, 2)
        self.assertFalse(GuestHouse.objects.exists())
        self.assertFalse(GuestHouseImage.objects.exists())
