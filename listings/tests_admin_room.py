"""
Adding an advert for a landlord in the admin (Rooms > Add room).

Saving a new room with a photo crashed with a 500: each photo's
"maximum 10 photos" check asked the room for its photos before the room
had been saved. The room and its photo now save, and the limit still
applies once the room exists.
"""
import io
from unittest.mock import patch

from cloudinary import CloudinaryResource
from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.forms import SplitDateTimeField
from django.test import TestCase
from django.utils import timezone
from PIL import Image

from listings.models import Room, RoomImage
from listings.tests_onboarding_fixes import make_landlord, make_room


def jpeg():
    buf = io.BytesIO()
    Image.new("RGB", (40, 30), "white").save(buf, "JPEG")
    return buf.getvalue()


class AdminAddRoomTests(TestCase):
    def setUp(self):
        self.landlord = make_landlord()
        admin = User.objects.create_superuser("staff_admin", "staff_admin@example.com", "Correct-Horse-42!")
        self.client.force_login(admin)

    def post_new_room(self, photo=None):
        add_form = self.client.get("/admin/listings/room/add/").context["adminform"].form
        data = {
            "owner": self.landlord.pk, "title": "Neat room in Mamelodi", "description": "Clean room near the taxi rank.",
            "price": "1500", "location": "Mamelodi East, Pretoria", "suburb": "Mamelodi East", "town": "Mamelodi",
            "city": "Pretoria", "province": "Gauteng", "full_address": "12 Example Street", "postal_code": "0122",
            "room_type": "Single Room", "contact_phone": "+27821234567",
            # The photo row, as the admin page posts it.
            "images-TOTAL_FORMS": "1", "images-INITIAL_FORMS": "0",
            "images-MIN_NUM_FORMS": "0", "images-MAX_NUM_FORMS": "1000",
            "images-0-order": "0",
        }
        if photo is not None:
            data["images-0-image"] = photo
        # Every other field keeps the value the add page starts with.
        for name, field in add_form.fields.items():
            if name not in data and field.required:
                value = add_form.initial.get(name, field.initial)
                value = value() if callable(value) else ("" if value is None else value)
                if isinstance(field, SplitDateTimeField):  # date and time boxes, filled with now
                    now = timezone.localtime()
                    data[f"{name}_0"], data[f"{name}_1"] = now.date().isoformat(), now.strftime("%H:%M:%S")
                else:
                    data[name] = value
        return self.client.post("/admin/listings/room/add/", data)

    @patch("cloudinary.uploader.upload_resource")
    def test_saving_a_new_room_with_a_photo_works(self, upload_resource):
        upload_resource.return_value = CloudinaryResource(
            "rooms/new", format="jpg", type="upload", resource_type="image", version="1",
        )

        resp = self.post_new_room(SimpleUploadedFile("room.jpg", jpeg(), content_type="image/jpeg"))

        self.assertEqual(resp.status_code, 302)
        room = Room.objects.get(title="Neat room in Mamelodi")
        self.assertEqual(room.owner, self.landlord)
        self.assertEqual(room.images.count(), 1)

    def test_saving_a_new_room_without_photos_works(self):
        resp = self.post_new_room()

        self.assertEqual(resp.status_code, 302)
        self.assertTrue(Room.objects.filter(title="Neat room in Mamelodi").exists())

    def test_the_ten_photo_limit_still_applies(self):
        room = make_room(self.landlord)
        for i in range(10):
            RoomImage.objects.create(room=room, image="rooms/existing", order=i)

        with self.assertRaises(ValidationError):
            RoomImage.objects.create(room=room, image="rooms/eleventh", order=10)
        self.assertEqual(room.images.count(), 10)
