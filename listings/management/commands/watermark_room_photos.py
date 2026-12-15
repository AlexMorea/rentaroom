import io
import logging

import requests
from django.conf import settings
from django.core.management.base import BaseCommand
from django.db import transaction

from listings.models import RoomImage
from listings.photo_watermark import prepare_room_photo
from listings.views.room_image_views import MAX_IMAGE_BYTES

logger = logging.getLogger(__name__)

BATCH_SIZE = 40


class NamedBytesIO(io.BytesIO):
    name = "photo.jpg"


class Command(BaseCommand):
    """Adds the "Rooms4You.co.za" mark to photos stored without it: every
    photo uploaded before the mark existed, and any that couldn't be
    processed when uploaded. Hourly (listings/scheduler.py), a batch at a
    time, until none are left. Without --force it only reports.

    Each photo is re-uploaded as a new Cloudinary image and the listing
    switches to it. The old image is left in place, so a page or app that
    still has its address keeps showing it rather than a broken picture.
    """

    help = "Add the Rooms4You watermark to room photos uploaded before it existed."

    def add_arguments(self, parser):
        parser.add_argument("--force", action="store_true", help="Actually re-upload the photos.")
        parser.add_argument("--limit", type=int, default=BATCH_SIZE, help="Photos per run.")

    def handle(self, *args, **options):
        waiting = RoomImage.objects.filter(watermarked=False)
        total = waiting.count()
        if not options["force"]:
            self.stdout.write(f"{total} photo(s) without the watermark.")
            return
        if not total:
            return
        if not settings.CLOUDINARY_STORAGE.get("CLOUD_NAME"):
            self.stdout.write("Cloudinary isn't configured here; nothing to do.")
            return

        # Random order, so a photo that keeps failing (e.g. deleted from
        # Cloudinary by hand) can't hold up the rest of the queue.
        batch = list(waiting.select_related("room").order_by("?")[: options["limit"]])
        done = 0
        for photo in batch:
            if self._watermark(photo):
                done += 1
        self.stdout.write(f"Watermarked {done} of {len(batch)} photo(s); {total - done} left.")

    def _watermark(self, photo: RoomImage) -> bool:
        try:
            url = photo.image.build_url(secure=True)
            resp = requests.get(url, timeout=(5, 30))
            resp.raise_for_status()
            if len(resp.content) > MAX_IMAGE_BYTES:
                raise ValueError(f"{len(resp.content)} bytes")
        except Exception as exc:  # noqa: BLE001 - network, 404, or a missing image
            logger.warning("Watermark: couldn't download photo %s: %s", photo.pk, exc)
            return False

        source = NamedBytesIO(resp.content)
        source.name = f"room-{photo.room_id}-photo-{photo.pk}.jpg"
        upload, watermarked = prepare_room_photo(source)
        if not watermarked:
            return False

        photo.image = upload
        photo.watermarked = True
        try:
            with transaction.atomic():
                photo.save(update_fields=["image", "watermarked"])
        except Exception:  # noqa: BLE001 - e.g. a Cloudinary upload error
            logger.exception("Watermark: couldn't store the new version of photo %s", photo.pk)
            return False
        return True
