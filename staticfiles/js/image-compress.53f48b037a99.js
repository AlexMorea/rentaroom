// Shrinks room photos in the browser before they're uploaded.
//
// A phone photo is typically 3-8 MB and 4000px wide; nothing on the site
// ever shows one bigger than ~1200px. Uploading ten of those over a South
// African mobile connection costs the landlord real data, takes minutes,
// and kept a server worker busy (and sometimes timed out) the whole time.
// Resized to at most 1600px as a JPEG, the same photo is ~200-400 KB.
//
// Progressive enhancement only: applies to any multipart form with an
// <input type="file" name="images">. If anything is unsupported or fails,
// the original files are uploaded exactly as before. HEIC photos the
// browser can decode come out as JPEG, which the server accepts.
(function () {
  "use strict";

  const MAX_SIDE = 1600;
  const QUALITY = 0.8;
  const SKIP_BELOW_BYTES = 350 * 1024;

  if (!window.HTMLFormElement || !HTMLFormElement.prototype.requestSubmit || !window.DataTransfer) return;

  // Files this script produced: never re-encode them (each JPEG pass
  // loses a little quality) if the form is submitted again.
  const produced = new WeakSet();

  function loadImage(file) {
    return new Promise(function (resolve, reject) {
      const url = URL.createObjectURL(file);
      const img = new Image();
      img.onload = function () { URL.revokeObjectURL(url); resolve(img); };
      img.onerror = function () { URL.revokeObjectURL(url); reject(new Error("decode failed")); };
      img.src = url;
    });
  }

  async function shrink(file) {
    if (produced.has(file)) return file;
    if (!file.type || !file.type.startsWith("image/") || file.type === "image/gif") return file;
    const img = await loadImage(file);
    const w = img.naturalWidth;
    const h = img.naturalHeight;
    if (!w || !h) return file;
    const scale = Math.min(1, MAX_SIDE / Math.max(w, h));
    if (scale === 1 && file.size <= SKIP_BELOW_BYTES) return file;

    const canvas = document.createElement("canvas");
    canvas.width = Math.round(w * scale);
    canvas.height = Math.round(h * scale);
    const ctx = canvas.getContext("2d");
    if (!ctx) return file;
    ctx.fillStyle = "#fff"; // transparent PNGs would otherwise turn black
    ctx.fillRect(0, 0, canvas.width, canvas.height);
    ctx.drawImage(img, 0, 0, canvas.width, canvas.height);

    const blob = await new Promise(function (resolve) { canvas.toBlob(resolve, "image/jpeg", QUALITY); });
    if (!blob || blob.size >= file.size) return file;
    const name = (file.name || "photo").replace(/\.[^.]+$/, "") + ".jpg";
    const out = new File([blob], name, { type: "image/jpeg", lastModified: Date.now() });
    produced.add(out);
    return out;
  }

  function imageInputs(form) {
    return Array.prototype.filter.call(
      form.querySelectorAll('input[type="file"][name="images"]'),
      function (input) { return input.files && input.files.length; }
    );
  }

  // Capture phase on document: runs before the page's own submit handlers
  // (validation, button loading states), which then run normally on the
  // re-submit once the photos are ready.
  document.addEventListener("submit", function (event) {
    const form = event.target;
    if (!(form instanceof HTMLFormElement) || form.dataset.imagesReady === "1") return;
    const inputs = imageInputs(form);
    if (!inputs.length) return;

    event.preventDefault();
    event.stopImmediatePropagation();
    const submitter = event.submitter && event.submitter.form === form ? event.submitter : null;
    const label = submitter ? submitter.textContent : "";
    if (submitter) submitter.textContent = "Preparing photos…";

    Promise.all(inputs.map(async function (input) {
      const files = Array.from(input.files);
      const shrunk = await Promise.all(files.map(function (f) { return shrink(f).catch(function () { return f; }); }));
      const dt = new DataTransfer();
      shrunk.forEach(function (f) { dt.items.add(f); });
      input.files = dt.files;
    })).catch(function () {
      /* keep whatever files the input already has */
    }).then(function () {
      if (submitter) submitter.textContent = label;
      form.dataset.imagesReady = "1";
      form.requestSubmit(submitter || undefined);
      // If something (e.g. validation) stops this submit, compress again next time.
      setTimeout(function () { delete form.dataset.imagesReady; }, 0);
    });
  }, true);
})();
