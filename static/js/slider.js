(function () {
  function initSlider(slider) {
    // Safe to call again on a page that gained cards ("Browse More").
    if (slider.dataset.sliderReady) return;
    slider.dataset.sliderReady = "1";

    const track = slider.querySelector("[data-slider-track]");
    // Each photo is one slide (the blurred .rc-fill behind it isn't).
    const images = track?.querySelectorAll("img:not(.rc-fill)") || [];
    const prev = slider.querySelector("[data-slider-prev]");
    const next = slider.querySelector("[data-slider-next]");

    // Tapping the photo opens the room, like the text under it. (It used
    // to do nothing, though it's the biggest thing on the card and the
    // first thing people tap.) A swipe scrolls the photos and never
    // fires a click, and the arrows sit outside the track.
    const roomUrl = slider.dataset.roomUrl;
    if (track && roomUrl) {
      track.addEventListener("click", function (e) {
        if (e.target.closest("button, a")) return;
        if (e.ctrlKey || e.metaKey || e.shiftKey) {
          window.open(roomUrl, "_blank", "noopener");
          return;
        }
        window.location.href = roomUrl;
      });
    }

    // "5 photos" on the photo becomes "2/5" as people swipe.
    const clip = slider.closest(".rc-media-clip") || slider.parentElement;
    const counter = clip && clip.querySelector("[data-photo-count]");
    if (track && counter && images.length > 1) {
      let ticking = false;
      track.addEventListener("scroll", function () {
        if (ticking) return;
        ticking = true;
        requestAnimationFrame(function () {
          ticking = false;
          const width = track.clientWidth || 1;
          const index = Math.min(images.length, Math.round(track.scrollLeft / width) + 1);
          counter.textContent = index + "/" + images.length;
        });
      }, { passive: true });
    }

    if (!track || images.length <= 1) {
      if (prev) prev.style.display = "none";
      if (next) next.style.display = "none";
      return;
    }

    function getSlideWidth() {
      return slider.clientWidth;
    }

    next?.addEventListener("click", function (e) {
      e.preventDefault();
      e.stopPropagation();

      track.scrollBy({
        left: getSlideWidth(),
        behavior: "smooth",
      });
    });

    prev?.addEventListener("click", function (e) {
      e.preventDefault();
      e.stopPropagation();

      track.scrollBy({
        left: -getSlideWidth(),
        behavior: "smooth",
      });
    });

    // IMPORTANT FIX (this is often what breaks after refactors)
    track.style.scrollBehavior = "smooth";
    track.style.overflowX = "auto";
    track.style.display = "flex";
    track.style.scrollSnapType = "x mandatory";

    images.forEach((img) => {
      img.style.flex = "0 0 100%";
      img.style.scrollSnapAlign = "center";
      img.style.objectFit = "cover";
    });

    // Allow both axes so the browser can tell per-gesture whether a
    // touch starting on the image is a horizontal swipe (advance the
    // carousel) or a vertical one (scroll the page). `pan-x` alone
    // told the browser to only ever handle horizontal touches here,
    // which silently ate every attempt to scroll the page from a
    // touch that started on a card image.
    track.style.touchAction = "pan-x pan-y";
  }

  window.initRoomSliders = function (root) {
    (root || document).querySelectorAll("[data-slider]").forEach(initSlider);
  };

  document.addEventListener("DOMContentLoaded", function () {
    window.initRoomSliders(document);
  });
})();