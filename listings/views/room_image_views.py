import logging

from django.contrib import messages
from django.contrib.auth.decorators import login_required, user_passes_test
from django.db import transaction
from django.db.models import Max
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_POST
from PIL import Image, UnidentifiedImageError

from accounts.utils import require_active_membership

from ..models import Room, RoomImage
from ..photo_watermark import prepare_room_photo

logger = logging.getLogger(__name__)

# .jfif is plain JPEG - it's what Windows/Chrome save many web photos as.
ALLOWED_IMAGE_EXTENSIONS = (".jpg", ".jpeg", ".jfif", ".png", ".webp")
MAX_IMAGE_BYTES = 10 * 1024 * 1024


def is_valid_room_image(img) -> bool:
    """A real JPG/PNG/WebP photo under 10 MB. Shared by every photo upload
    (the Add Room form, the photo page and Manage Images), so a bad file
    is skipped rather than breaking the upload after the room is saved."""
    if not (img.name or "").lower().endswith(ALLOWED_IMAGE_EXTENSIONS):
        return False
    if img.size > MAX_IMAGE_BYTES:
        return False
    try:
        Image.open(img).verify()
    except (UnidentifiedImageError, OSError) as exc:
        logger.warning("Invalid image upload %s: %s", img.name, exc)
        return False
    except Exception as exc:  # noqa: BLE001 - Pillow also raises SyntaxError, DecompressionBombError, ...
        logger.warning("Unreadable image upload %s: %r", img.name, exc)
        return False
    finally:
        img.seek(0)
    return True


def photo_count(n: int) -> str:
    return f"{n} photo{'s' if n != 1 else ''}"


FULL_LISTING_MESSAGE = "This listing already has 10 photos. Delete one to add another."


def skipped_images_message(skipped: int) -> str:
    return (
        f"{skipped} file{'s' if skipped != 1 else ''} couldn't be added. "
        "Please use JPG, PNG or WebP photos smaller than 10 MB."
    )


def store_room_images(room, uploads) -> tuple[int, int]:
    """
    Saves each valid photo on its own, returning (added, skipped). One bad
    file or one storage hiccup skips that photo only - previously a single
    failed upload on the photo pages raised, showed the landlord an error
    page and threw away every other photo in the batch.
    """
    added = skipped = 0
    # New photos go after the existing ones. They used to all get order 0,
    # which put a new upload second in line, ahead of photos the landlord
    # had already arranged.
    last = room.images.aggregate(m=Max("order"))["m"]
    next_order = 0 if last is None else last + 1
    for img in uploads:
        if not is_valid_room_image(img):
            skipped += 1
            continue
        # Watermarked, turned upright and stripped of location data
        # first - see photo_watermark.
        photo, watermarked = prepare_room_photo(img)
        try:
            # Own savepoint, so a failed upload can't spoil an enclosing
            # transaction for the photos after it.
            with transaction.atomic():
                RoomImage.objects.create(room=room, image=photo, order=next_order, watermarked=watermarked)
            next_order += 1
        except Exception:  # noqa: BLE001 - e.g. Cloudinary timeout or the 10-photo limit
            logger.exception("Could not store photo %s for room %s", img.name, room.id)
            skipped += 1
            continue
        added += 1
    return added, skipped



from .helpers import is_landlord

MAX_IMAGES_PER_ROOM = 10

@login_required
@user_passes_test(is_landlord)
def upload_room_images(request, room_id):

    if not require_active_membership(request.user):
        return redirect("membership")

    room = get_object_or_404(
        Room,
        id=room_id,
        owner=request.user
    )

    if request.method == "POST":

        uploads = request.FILES.getlist("images")

        if not uploads:
            messages.error(request, "Please choose at least one photo.")
            return redirect("upload_room_images", room.id)

        existing_count = room.images.count()

        remaining = max(0, 10 - existing_count)

        if remaining <= 0:
            messages.error(request, FULL_LISTING_MESSAGE)
            return redirect("edit_room_images", pk=room.id)

        uploads = uploads[:remaining]

        uploaded_count, skipped = store_room_images(room, uploads)

        if skipped:
            messages.warning(request, skipped_images_message(skipped))

        if uploaded_count:
            messages.success(
                request,
                f"{photo_count(uploaded_count)} added."
            )

        else:
            messages.error(
                request,
                "No photos were added."
            )

        if len(request.FILES.getlist("images")) > remaining:
            messages.warning(
                request,
                f"A listing can have up to 10 photos, so only {remaining} more could be added."
            )

        return redirect("edit_room_images", pk=room.id)

    return render(
        request,
        "listings/upload_images.html",
        {"room": room}
    )


@login_required
@require_POST
@user_passes_test(is_landlord)
def delete_room_image(request, image_id):

    image = get_object_or_404(
        RoomImage,
        id=image_id,
        room__owner=request.user
    )

    room_id = image.room.id

    with transaction.atomic():
        image.delete()

    messages.success(request, "Photo deleted.")

    return redirect("edit_room_images", pk=room_id)


@login_required
@user_passes_test(is_landlord)
def edit_room_images(request, pk):
    room = get_object_or_404(Room, pk=pk, owner=request.user)

    if request.method == "POST":
        # --- Delete first (frees up slots) ---
        delete_ids = request.POST.getlist("delete")
        deleted_count = 0
        if delete_ids:
            qs = RoomImage.objects.filter(room=room, id__in=delete_ids)
            deleted_count = qs.count()
            qs.delete()
            if deleted_count:
                messages.success(request, f"{photo_count(deleted_count)} deleted.")

        # --- Upload next (respect total max) ---
        current_count = RoomImage.objects.filter(room=room).count()
        remaining_slots = max(0, MAX_IMAGES_PER_ROOM - current_count)

        uploads = request.FILES.getlist("images")
        if uploads:
            if remaining_slots <= 0:
                messages.error(
                    request,
                    FULL_LISTING_MESSAGE,
                )
            else:
                to_add = uploads[:remaining_slots]
                added, skipped = store_room_images(room, to_add)

                if added:
                    messages.success(
                        request,
                        f"{photo_count(added)} added. This listing now has "
                        f"{RoomImage.objects.filter(room=room).count()} of {MAX_IMAGES_PER_ROOM}.",
                    )
                if skipped:
                    messages.warning(request, skipped_images_message(skipped))

                if len(uploads) > remaining_slots:
                    messages.warning(
                        request,
                        f"A listing can have up to {MAX_IMAGES_PER_ROOM} photos, so only "
                        f"{photo_count(remaining_slots)} could be added.",
                    )

        return redirect("edit_room_images", pk=pk)

    # A way out once the photos are in. The room page only shows listings
    # that are live, so a held or hidden room finishes on My listings
    # (which explains its status) instead of a "page not found".
    if room.is_available:
        done_url, done_label = reverse("room_detail", args=[room.pk]), "Done, view my listing"
    else:
        done_url, done_label = reverse("landlord_rooms"), "Done, back to my listings"

    return render(
        request,
        "listings/edit_room_images.html",
        {
            "room": room,
            "img_count": room.images.count(),
            "max_images": MAX_IMAGES_PER_ROOM,
            "done_url": done_url,
            "done_label": done_label,
        },
    )


@login_required
@user_passes_test(is_landlord)
@require_POST
def reorder_room_image(request, image_id, direction):
    img = get_object_or_404(RoomImage, id=image_id, room__owner=request.user)
    room = img.room
    images = list(room.images.all())

    idx = images.index(img)

    if direction == "up" and idx > 0:
        images[idx], images[idx - 1] = images[idx - 1], images[idx]
    elif direction == "down" and idx < len(images) - 1:
        images[idx], images[idx + 1] = images[idx + 1], images[idx]

    for position, image_obj in enumerate(images):
        if image_obj.order != position:
            image_obj.order = position
            image_obj.save(update_fields=["order"])

    return redirect("edit_room_images", pk=room.id)


@login_required
@user_passes_test(is_landlord)
@require_POST
def save_room_image_order(request, pk):
    """Saves the whole photo order at once (drag and drop, "Make cover"
    and the arrows on the photos page). `order` is the room's image ids,
    comma-separated, first = cover photo. Ids that aren't this room's are
    ignored; photos missing from the list keep their place at the end."""
    room = get_object_or_404(Room, pk=pk, owner=request.user)
    wanted = []
    for part in (request.POST.get("order") or "").split(","):
        part = part.strip()
        if part.isdigit() and int(part) not in wanted:
            wanted.append(int(part))

    current = list(room.images.all())
    by_id = {img.id: img for img in current}
    ordered = [by_id[i] for i in wanted if i in by_id]
    ordered += [img for img in current if img.id not in wanted]
    for position, img in enumerate(ordered):
        if img.order != position:
            img.order = position
            img.save(update_fields=["order"])

    if request.headers.get("X-Requested-With") == "XMLHttpRequest":
        return JsonResponse({"ok": True, "order": [img.id for img in ordered]})
    messages.success(request, "Photo order saved.")
    return redirect("edit_room_images", pk=room.id)
