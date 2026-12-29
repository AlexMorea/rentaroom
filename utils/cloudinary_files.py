"""Removes a deleted photo's file from Cloudinary.

Deleting a RoomImage or GuestHouseImage row leaves the file it points
at in Cloudinary, where it keeps using the plan's storage credits. The
post_delete receivers for both models call delete_stored_image() so the
file goes with the row - whether the photo was deleted on its own or
along with its room, guest house or owner.

It's best-effort: post_delete runs after the row is gone, so a failure
here (Cloudinary down, rate limited, wrong credentials) is logged as a
warning and never raised. A leftover file costs a little storage; a
raised error would turn the host's delete into an error page.
"""

import logging

from cloudinary import uploader
from cloudinary.models import CloudinaryField
from django.db import models

logger = logging.getLogger(__name__)


def delete_stored_image(instance: models.Model, field_name: str = "image") -> None:
    """Deletes the file behind `instance.<field_name>`. Never raises."""
    value = getattr(instance, field_name, None)
    if not value:
        return
    label = instance._meta.label

    # A file field's value (FieldFile) can delete its own file.
    if hasattr(value, "delete"):
        try:
            value.delete(save=False)
            return
        except Exception as exc:
            logger.warning("Unable to delete %s %s through its field: %s", label, instance.pk, exc)

    public_id = _public_id(instance, field_name, value)
    if not public_id:
        return
    try:
        uploader.destroy(public_id, invalidate=True, resource_type="image")
    except Exception as exc:
        logger.warning("Unable to delete %s %s (%s) from Cloudinary: %s", label, instance.pk, public_id, exc)


def _public_id(instance: models.Model, field_name: str, value) -> str | None:
    # Read from the database, a CloudinaryField's value is a
    # CloudinaryResource. Set in code and not saved through full_clean()
    # (GuestHouseImage.objects.create(image="stays/a.jpg")), it is still
    # the stored string ("image/upload/v1/stays/a.jpg"), which the field
    # parses the same way it does when reading the database.
    if isinstance(value, str):
        field = instance._meta.get_field(field_name)
        if not isinstance(field, CloudinaryField):
            return value
        value = field.to_python(value)
    return getattr(value, "public_id", None) or getattr(value, "name", None)
