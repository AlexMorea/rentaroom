// Automatic sign-out after inactivity, with a "Still there?" warning.
//
// Activity is shared across tabs through localStorage: someone working in
// one tab is never signed out by another tab left idle in the background
// (each tab used to run its own 15-minute timer and sign everyone out).
// Everything is worked out from timestamps rather than trusting timers,
// which phones pause while the screen is off - waking the phone after an
// hour now signs out straight away instead of starting a stale countdown.
(function () {
  if (document.body.dataset.auth !== "1") return;

  const modal = document.getElementById("idleModal");
  const form = document.getElementById("idle-logout-form");
  if (!modal || !form) return;

  const IDLE_MS = (parseInt(modal.dataset.idleMinutes, 10) || 15) * 60 * 1000;
  const WARN_MS = (parseInt(modal.dataset.warnSeconds, 10) || 60) * 1000;
  const KEY = "r4y_last_activity";
  const countdown = document.getElementById("idleCountdown");
  const bar = document.getElementById("idleBar");
  const stayBtn = document.getElementById("stayLoggedInBtn");
  const signOutBtn = document.getElementById("idleSignOutBtn");

  let lastLocal = Date.now();
  let lastWrite = 0;
  let open = false;
  let signingOut = false;

  function readShared() {
    try { return parseInt(localStorage.getItem(KEY), 10) || 0; } catch (e) { return 0; }
  }

  function lastActivity() {
    return Math.max(lastLocal, readShared());
  }

  function markActive() {
    lastLocal = Date.now();
    // At most every few seconds - mousemove fires constantly.
    if (lastLocal - lastWrite > 5000) {
      lastWrite = lastLocal;
      try { localStorage.setItem(KEY, String(lastLocal)); } catch (e) { /* private mode */ }
    }
  }

  function format(ms) {
    const s = Math.max(0, Math.ceil(ms / 1000));
    return Math.floor(s / 60) + ":" + String(s % 60).padStart(2, "0");
  }

  function show() {
    open = true;
    modal.hidden = false;
    stayBtn && stayBtn.focus();
  }

  function hide() {
    open = false;
    modal.hidden = true;
  }

  function signOut() {
    if (signingOut) return;
    signingOut = true;
    form.submit();
  }

  function stay() {
    lastWrite = 0;
    markActive();
    hide();
  }

  function tick() {
    if (signingOut) return;
    const idleFor = Date.now() - lastActivity();
    const left = IDLE_MS + WARN_MS - idleFor;

    if (left <= 0) {
      signOut();
      return;
    }
    if (idleFor >= IDLE_MS) {
      if (!open) show();
      if (countdown) countdown.textContent = format(left);
      const urgent = left <= 15000;
      countdown && countdown.parentElement.classList.toggle("is-urgent", urgent);
      if (bar) {
        bar.style.width = Math.max(0, (left / WARN_MS) * 100) + "%";
        bar.classList.toggle("is-urgent", urgent);
      }
    } else if (open) {
      // Activity in another tab.
      hide();
    }
  }

  // While the warning is up, only an explicit choice closes it, so a
  // stray mouse movement can't dismiss it unread.
  ["mousemove", "mousedown", "keydown", "scroll", "touchstart"].forEach(function (name) {
    window.addEventListener(name, function () { if (!open) markActive(); }, { passive: true });
  });
  document.addEventListener("visibilitychange", function () { if (!document.hidden) tick(); });
  window.addEventListener("storage", function (e) { if (e.key === KEY) tick(); });

  stayBtn && stayBtn.addEventListener("click", stay);
  signOutBtn && signOutBtn.addEventListener("click", signOut);
  modal.addEventListener("keydown", function (e) { if (e.key === "Escape") stay(); });

  // Lets automated browser checks open the warning without waiting 15 minutes.
  window.__r4yIdleOpen = function () { lastLocal = Date.now() - IDLE_MS; try { localStorage.removeItem(KEY); } catch (e) {} tick(); };

  markActive();
  setInterval(tick, 1000);
})();
