"""
Room photos get a small "Rooms4You.co.za" mark, lose their hidden data
(EXIF, including the GPS position a phone records) and are turned the
right way up before they're stored. Older photos are marked by an hourly
job. See listings/photo_watermark.py.
"""
import io
from io import StringIO
from typing import cast
from unittest.mock import MagicMock, patch

from cloudinary import CloudinaryResource
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import TestCase, override_settings
from PIL import Image

from listings.models import RoomImage
from listings.photo_watermark import MAX_SIDE, prepare_room_photo, watermark_photo
from listings.views.room_image_views import store_room_images

from .tests_onboarding_fixes import make_landlord, make_room

CLOUDINARY_ON = {"CLOUD_NAME": "demo", "API_KEY": "k", "API_SECRET": "s"}


def photo_bytes(size=(1600, 1200), colour=(60, 60, 60), fmt="JPEG", mode="RGB", exif=None):
    buf = io.BytesIO()
    img = Image.new(mode, size, colour)
    kwargs = {"exif": exif} if exif is not None else {}
    img.save(buf, fmt, **kwargs)
    return buf.getvalue()


def open_result(data):
    return Image.open(io.BytesIO(data))


def brightest_in(img, box):
    _darkest, brightest = cast(tuple[int, int], img.convert("L").crop(box).getextrema())
    return brightest


class WatermarkPhotoTests(TestCase):
    def test_the_mark_goes_in_the_bottom_right_corner_only(self):
        out = open_result(watermark_photo(io.BytesIO(photo_bytes())))

        w, h = out.size
        self.assertGreater(brightest_in(out, (w * 2 // 3, h * 9 // 10, w, h)), 150)
        self.assertLess(brightest_in(out, (0, 0, w // 2, h // 2)), 80)
        self.assertLess(brightest_in(out, (0, h * 9 // 10, w // 3, h)), 80)

    def test_hidden_photo_data_is_removed(self):
        exif = Image.Exif()
        exif[0x010F] = "PhoneMaker"   # Make
        exif[0x0110] = "PhoneModel"   # Model
        exif.get_ifd(0x8825)[1] = "S"  # GPS latitude ref - any GPS block at all

        out = open_result(watermark_photo(io.BytesIO(photo_bytes(exif=exif.tobytes()))))

        self.assertEqual(dict(out.getexif()), {})
        self.assertNotIn("exif", out.info)

    def test_a_sideways_phone_photo_is_turned_upright(self):
        exif = Image.Exif()
        exif[0x0112] = 6  # "rotate 90° to display" - how phones save portrait shots

        out = open_result(watermark_photo(io.BytesIO(photo_bytes(size=(1600, 1200), exif=exif.tobytes()))))

        self.assertEqual(out.size, (1200, 1600))

    def test_big_photos_are_made_no_larger_than_the_site_shows(self):
        out = open_result(watermark_photo(io.BytesIO(photo_bytes(size=(4000, 3000)))))

        self.assertEqual(out.format, "JPEG")
        self.assertEqual(max(out.size), MAX_SIDE)

    def test_small_photos_are_not_enlarged(self):
        out = open_result(watermark_photo(io.BytesIO(photo_bytes(size=(640, 480)))))

        self.assertEqual(out.size, (640, 480))

    def test_a_transparent_png_comes_out_on_white(self):
        data = photo_bytes(size=(400, 300), colour=(0, 0, 0, 0), fmt="PNG", mode="RGBA")

        out = open_result(watermark_photo(io.BytesIO(data)))

        self.assertEqual(out.format, "JPEG")
        self.assertGreater(cast(int, out.convert("L").getpixel((10, 10))), 245)

    def test_webp_is_accepted(self):
        out = open_result(watermark_photo(io.BytesIO(photo_bytes(fmt="WEBP"))))

        self.assertEqual(out.format, "JPEG")

    @patch("listings.photo_watermark.MAX_OTHER_PIXELS", 1000)
    def test_an_image_with_too_many_pixels_is_refused_before_decoding(self):
        with self.assertRaises(ValueError):
            watermark_photo(io.BytesIO(photo_bytes(size=(100, 100), fmt="PNG")))


class PrepareRoomPhotoTests(TestCase):
    def test_returns_a_jpeg_upload_named_after_the_original(self):
        upload = SimpleUploadedFile("my room.png", photo_bytes(fmt="PNG"), content_type="image/png")

        photo, watermarked = prepare_room_photo(upload)

        self.assertTrue(watermarked)
        self.assertEqual(photo.name, "my room.jpg")
        self.assertEqual(photo.content_type, "image/jpeg")

    @patch("listings.photo_watermark.watermark_photo", side_effect=OSError("broken"))
    def test_if_processing_fails_the_original_is_kept(self, _mock):
        upload = SimpleUploadedFile("room.jpg", photo_bytes(), content_type="image/jpeg")
        upload.read()

        photo, watermarked = prepare_room_photo(upload)

        self.assertIs(photo, upload)
        self.assertFalse(watermarked)
        self.assertEqual(upload.tell(), 0)


def fake_upload(public_id="rooms/new"):
    return CloudinaryResource(public_id, format="jpg", type="upload", resource_type="image", version="2")


class NewUploadsAreWatermarkedTests(TestCase):
    def setUp(self):
        self.room = make_room(make_landlord())

    @patch("cloudinary.uploader.upload_resource")
    def test_the_stored_photo_is_the_watermarked_jpeg(self, upload_resource):
        upload_resource.return_value = fake_upload()
        upload = SimpleUploadedFile("room.png", photo_bytes(fmt="PNG"), content_type="image/png")

        added, skipped = store_room_images(self.room, [upload])

        self.assertEqual((added, skipped), (1, 0))
        sent = upload_resource.call_args.args[0]
        self.assertEqual(sent.name, "room.jpg")
        stored = open_result(sent.read())
        self.assertEqual(stored.format, "JPEG")
        self.assertTrue(RoomImage.objects.get(room=self.room).watermarked)

    @patch("cloudinary.uploader.upload_resource")
    @patch("listings.photo_watermark.watermark_photo", side_effect=OSError("broken"))
    def test_a_photo_that_cannot_be_processed_is_still_added(self, _wm, upload_resource):
        upload_resource.return_value = fake_upload()
        upload = SimpleUploadedFile("room.jpg", photo_bytes(), content_type="image/jpeg")

        added, _ = store_room_images(self.room, [upload])

        self.assertEqual(added, 1)
        self.assertIs(upload_resource.call_args.args[0], upload)
        self.assertFalse(RoomImage.objects.get(room=self.room).watermarked)


def download_of(data, status=200):
    resp = MagicMock(status_code=status, content=data)
    resp.raise_for_status.side_effect = None if status == 200 else Exception(f"HTTP {status}")
    return resp


@override_settings(CLOUDINARY_STORAGE=CLOUDINARY_ON)
@patch("cloudinary.CloudinaryResource.build_url", return_value="https://res.cloudinary.com/demo/image/upload/rooms/old.jpg")
class WatermarkOlderPhotosJobTests(TestCase):
    def setUp(self):
        self.room = make_room(make_landlord())
        self.old = RoomImage.objects.create(room=self.room, image="image/upload/v1/rooms/old.jpg", order=0)
        self.done = RoomImage.objects.create(
            room=self.room, image="image/upload/v1/rooms/done.jpg", order=1, watermarked=True,
        )

    def run_job(self, *args):
        out = StringIO()
        call_command("watermark_room_photos", *args, stdout=out)
        return out.getvalue()

    @patch("cloudinary.uploader.upload_resource")
    @patch("listings.management.commands.watermark_room_photos.requests.get")
    def test_older_photos_are_replaced_with_watermarked_ones(self, get, upload_resource, _url):
        get.return_value = download_of(photo_bytes())
        upload_resource.return_value = fake_upload("rooms/old_marked")

        output = self.run_job("--force")

        self.old.refresh_from_db()
        self.assertTrue(self.old.watermarked)
        self.assertIn("rooms/old_marked", str(self.old.image))
        self.assertEqual(upload_resource.call_count, 1)  # the already-marked one is left alone
        self.assertEqual(open_result(upload_resource.call_args.args[0].read()).format, "JPEG")
        self.assertIn("Watermarked 1 of 1", output)

    @patch("cloudinary.uploader.upload_resource")
    @patch("listings.management.commands.watermark_room_photos.requests.get")
    def test_a_photo_that_cannot_be_downloaded_is_left_for_next_time(self, get, upload_resource, _url):
        get.return_value = download_of(b"", status=404)

        self.run_job("--force")

        self.old.refresh_from_db()
        self.assertFalse(self.old.watermarked)
        self.assertIn("rooms/old", str(self.old.image))
        upload_resource.assert_not_called()

    @patch("listings.management.commands.watermark_room_photos.requests.get")
    def test_without_force_it_only_reports(self, get, _url):
        output = self.run_job()

        self.assertIn("1 photo(s) without the watermark", output)
        get.assert_not_called()

    @override_settings(CLOUDINARY_STORAGE={"CLOUD_NAME": ""})
    @patch("listings.management.commands.watermark_room_photos.requests.get")
    def test_nothing_happens_where_cloudinary_is_not_set_up(self, get, _url):
        self.run_job("--force")

        get.assert_not_called()
