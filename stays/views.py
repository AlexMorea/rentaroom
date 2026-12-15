import logging

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Exists, OuterRef, Prefetch
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone

from listings.photo_watermark import prepare_room_photo
from listings.views.room_image_views import is_valid_room_image, skipped_images_message

from .availability import confirm_booking, get_unavailable_ranges
from .forms import BookingForm, GuestHouseForm
from .models import Booking, GuestHouse, GuestHouseImage

logger = logging.getLogger(__name__)

MAX_GUESTHOUSE_PHOTOS = 15  # GuestHouseImage.clean enforces the same limit


def _photos(n):
    return f"{n} photo{'s' if n != 1 else ''}"


def guesthouse_list(request):
    q = (request.GET.get("q") or "").strip()
    location = (request.GET.get("location") or "").strip()

    # Guest houses without photos go last, like rooms on Browse.
    guesthouses = GuestHouse.objects.filter(is_active=True).prefetch_related(
        Prefetch("images", queryset=GuestHouseImage.objects.only("id", "image", "guesthouse_id"))
    ).annotate(
        has_photo=Exists(GuestHouseImage.objects.filter(guesthouse=OuterRef("pk")))
    ).order_by("-has_photo", "-created_at")

    if q:
        guesthouses = guesthouses.filter(name__icontains=q)
    if location:
        guesthouses = guesthouses.filter(location__icontains=location)

    paginator = Paginator(guesthouses, 12)
    page_obj = paginator.get_page(request.GET.get("page") or 1)

    return render(request, "stays/guesthouse_list.html", {
        "page_obj": page_obj,
        "q": q,
        "location": location,
    })


def guesthouse_detail(request, pk):
    guesthouse = get_object_or_404(
        GuestHouse.objects.select_related("host").prefetch_related(
            Prefetch("images", queryset=GuestHouseImage.objects.only("id", "image", "guesthouse_id"))
        ),
        pk=pk, is_active=True,
    )

    unavailable_ranges = get_unavailable_ranges(guesthouse) 

    form = None
    if request.user.is_authenticated and request.user != guesthouse.host:
        form = BookingForm(guesthouse=guesthouse)

    return render(request, "stays/guesthouse_detail.html", {
        "guesthouse": guesthouse,
        "unavailable_ranges": unavailable_ranges,
        "form": form,
        "is_host": request.user == guesthouse.host,
    })


@login_required
def create_guesthouse(request):
    if request.method == "POST":
        form = GuestHouseForm(request.POST)
        if form.is_valid():
            guesthouse = form.save(commit=False)
            guesthouse.host = request.user
            guesthouse.save()
            if guesthouse.is_active:
                messages.success(request, "Your listing is live. Add photos so guests can picture the place.")
            else:
                messages.success(request, "Listing saved but hidden. Add photos, then make it visible when you're ready.")
            return redirect("stays:upload_guesthouse_images", pk=guesthouse.id)
    else:
        form = GuestHouseForm()

    return render(request, "stays/create_guesthouse.html", {"form": form})


@login_required
def edit_guesthouse(request, pk):
    guesthouse = get_object_or_404(GuestHouse, pk=pk, host=request.user)

    if request.method == "POST":
        form = GuestHouseForm(request.POST, instance=guesthouse)
        if form.is_valid():
            form.save()
            messages.success(request, "Listing updated.")
            return redirect("stays:my_guesthouses")
    else:
        form = GuestHouseForm(instance=guesthouse)

    return render(request, "stays/edit_guesthouse.html", {"form": form, "guesthouse": guesthouse})


@login_required
def my_guesthouses(request):
    guesthouses = GuestHouse.objects.filter(host=request.user).prefetch_related(
        Prefetch("images", queryset=GuestHouseImage.objects.only("id", "image", "guesthouse_id"))
    ).order_by("-created_at")

    pending_count = Booking.objects.filter(
        guesthouse__host=request.user, status=Booking.STATUS_REQUESTED
    ).count()

    return render(request, "stays/my_guesthouses.html", {
        "guesthouses": guesthouses,
        "pending_count": pending_count,
    })


@login_required
def upload_guesthouse_images(request, pk):
    guesthouse = get_object_or_404(GuestHouse, pk=pk, host=request.user)

    if request.method == "POST":
        uploads = request.FILES.getlist("images")
        if not uploads:
            messages.error(request, "Please choose at least one photo.")
            return redirect("stays:upload_guesthouse_images", pk=guesthouse.id)

        existing_count = guesthouse.images.count()
        remaining = max(0, MAX_GUESTHOUSE_PHOTOS - existing_count)
        if not remaining:
            messages.error(request, f"This listing already has {MAX_GUESTHOUSE_PHOTOS} photos, the most it can have.")
            return redirect("stays:my_guesthouses")

        # The same checks and processing as room photos: real JPG/PNG/WebP
        # under 10 MB, watermarked, upright, without location data. A bad
        # file or a storage hiccup skips that photo instead of ending in
        # an error page that loses the rest.
        uploaded_count = skipped = 0
        for f in uploads[:remaining]:
            if not is_valid_room_image(f):
                skipped += 1
                continue
            photo, _watermarked = prepare_room_photo(f)
            try:
                # Own savepoint, so a failed upload can't spoil an
                # enclosing transaction for the photos after it.
                with transaction.atomic():
                    GuestHouseImage.objects.create(guesthouse=guesthouse, image=photo)
            except Exception:  # noqa: BLE001 - e.g. a Cloudinary timeout
                logger.exception("Could not store photo %s for guest house %s", f.name, guesthouse.pk)
                skipped += 1
                continue
            uploaded_count += 1

        if skipped:
            messages.warning(request, skipped_images_message(skipped))
        if uploaded_count:
            messages.success(request, f"{_photos(uploaded_count)} added.")
        if len(uploads) > remaining:
            messages.warning(
                request,
                f"A listing can have up to {MAX_GUESTHOUSE_PHOTOS} photos, so only {_photos(remaining)} could be added.",
            )

        return redirect("stays:my_guesthouses")

    return render(request, "stays/upload_guesthouse_images.html", {"guesthouse": guesthouse})


@login_required
def request_booking(request, pk):
    guesthouse = get_object_or_404(GuestHouse, pk=pk, is_active=True)

    if request.user == guesthouse.host:
        messages.error(request, "You can't book your own listing.")
        return redirect("stays:guesthouse_detail", pk=pk)

    if request.method != "POST":
        return redirect("stays:guesthouse_detail", pk=pk)

    form = BookingForm(request.POST, guesthouse=guesthouse)
    if form.is_valid():
        booking = form.save(commit=False)
        booking.guesthouse = guesthouse
        booking.guest = request.user
        booking.save()
        messages.success(
            request,
            "Request sent. The host's reply will show here in My bookings."
        )
        return redirect("stays:my_bookings")

    for errors in form.errors.values():
        for error in errors:
            messages.error(request, str(error))
    return redirect("stays:guesthouse_detail", pk=pk)


@login_required
def my_bookings(request):
    bookings = Booking.objects.filter(guest=request.user).select_related(
        "guesthouse"
    ).order_by("-created_at")

    return render(request, "stays/my_bookings.html", {"bookings": bookings})


@login_required
def host_bookings(request):
    bookings = Booking.objects.filter(guesthouse__host=request.user).select_related(
        "guesthouse", "guest"
    ).order_by("-created_at")

    return render(request, "stays/host_bookings.html", {"bookings": bookings})


@login_required
def booking_detail(request, pk):
    booking = get_object_or_404(
        Booking.objects.select_related("guesthouse", "guest", "guesthouse__host"),
        pk=pk,
    )

    if request.user != booking.guest and request.user != booking.guesthouse.host:
        messages.error(request, "You don't have access to that booking.")
        return redirect("stays:guesthouse_list")

    is_host = request.user == booking.guesthouse.host

    return render(request, "stays/booking_detail.html", {
        "booking": booking,
        "is_host": is_host,
        "show_contact": booking.status == Booking.STATUS_CONFIRMED,
    })


@login_required
def accept_booking(request, pk):
    booking = get_object_or_404(Booking, pk=pk, guesthouse__host=request.user)

    if request.method != "POST":
        return redirect("stays:booking_detail", pk=pk)

    success, error = confirm_booking(booking)
    if success:
        messages.success(request, "Booking confirmed. Contact details are now visible to both of you.")
    else:
        assert error is not None  # confirm_booking() only omits error when success is True
        messages.error(request, error)

    return redirect("stays:booking_detail", pk=pk)


@login_required
def decline_booking(request, pk):
    booking = get_object_or_404(
        Booking, pk=pk, guesthouse__host=request.user, status=Booking.STATUS_REQUESTED
    )

    if request.method != "POST":
        return redirect("stays:booking_detail", pk=pk)

    booking.status = Booking.STATUS_DECLINED
    booking.decline_reason = request.POST.get("reason", "").strip()
    booking.decided_at = timezone.now()
    booking.save(update_fields=["status", "decline_reason", "decided_at"])

    messages.success(request, "Request declined.")
    return redirect("stays:host_bookings")


@login_required
def cancel_booking(request, pk):
    booking = get_object_or_404(Booking, pk=pk)

    if request.user != booking.guest and request.user != booking.guesthouse.host:
        messages.error(request, "You don't have access to that booking.")
        return redirect("stays:guesthouse_list")

    if request.method != "POST":
        return redirect("stays:booking_detail", pk=pk)

    if booking.status not in (Booking.STATUS_REQUESTED, Booking.STATUS_CONFIRMED):
        messages.error(request, "This booking can no longer be cancelled.")
        return redirect("stays:booking_detail", pk=pk)

    booking.status = Booking.STATUS_CANCELLED
    booking.save(update_fields=["status"])

    messages.success(request, "Booking cancelled.")
    if request.user == booking.guest:
        return redirect("stays:my_bookings")
    return redirect("stays:host_bookings")
