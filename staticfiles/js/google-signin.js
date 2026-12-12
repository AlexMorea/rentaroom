// "Continue with Google" on the login and sign-up pages.
//
// The old version posted Google's answer as a plain form and showed
// nothing while our server checked it with Google and the next page
// loaded. On a slow connection the page looked frozen; people pressed
// Back and found they were already signed in. This version:
//   - says what's happening at every step ("Signing you in…"),
//   - retries once by itself if the connection drops, then offers
//     "Try again" (Google's answer stays valid for about an hour),
//   - explains when Google's button can't load, and loads it again when
//     the connection comes back,
//   - ignores a second tap while a sign-in is already on its way.
//
// Markup: listings/templates/listings/partials/_google_signin.html
(function () {
  "use strict";

  var root = document.querySelector("[data-google-signin]");
  if (!root) return;

  var form = root.querySelector("form");
  var buttonWrap = root.querySelector("[data-google-button]");
  var status = root.querySelector("[data-google-status]");
  var statusText = root.querySelector("[data-google-status-text]");
  var retryBtn = root.querySelector("[data-google-retry]");
  var clientId = root.getAttribute("data-client-id");
  var buttonText = root.getAttribute("data-button-text") || "continue_with";

  var SCRIPT_URL = "https://accounts.google.com/gsi/client";
  var LOAD_TIMEOUT_MS = 12000;
  var SLOW_LOAD_HINT_MS = 3000;
  var REQUEST_TIMEOUT_MS = 25000;
  var SLOW_PAGE_MS = 12000;
  var CREDENTIAL_MAX_AGE_MS = 50 * 60 * 1000;

  var initialised = false;
  var loadFailed = false;
  var busy = false;
  var credential = null;
  var retryAction = null;

  function setStatus(state, text, retryLabel, action) {
    root.setAttribute("data-state", state || "");
    statusText.textContent = text || "";
    status.hidden = !text;
    retryAction = action || null;
    retryBtn.hidden = !action;
    if (action) retryBtn.textContent = retryLabel;
  }

  retryBtn.addEventListener("click", function () {
    if (retryAction) retryAction();
  });

  function offline() {
    return navigator.onLine === false;
  }

  // ---- Loading Google's button -------------------------------------

  function googleReady() {
    return !!(window.google && window.google.accounts && window.google.accounts.id);
  }

  function loadFailedMessage() {
    loadFailed = true;
    setStatus(
      "error",
      offline()
        ? "You're offline, so Google sign-in can't load. You can still log in with your email and password once you're back online."
        : "Google sign-in didn't load. Check your connection, or use your email and password instead.",
      "Try again",
      loadGoogle
    );
  }

  function loadGoogle() {
    if (googleReady()) {
      init();
      return;
    }
    loadFailed = false;
    setStatus("", "");
    var settled = false;
    var hint = setTimeout(function () {
      if (!settled) setStatus("loading", "Loading Google sign-in…");
    }, SLOW_LOAD_HINT_MS);
    var giveUp = setTimeout(function () {
      if (settled) return;
      settled = true;
      loadFailedMessage();
    }, LOAD_TIMEOUT_MS);

    var script = document.createElement("script");
    script.src = SCRIPT_URL;
    script.async = true;
    script.onload = function () {
      // Also runs when it arrives after we gave up: show the button then.
      settled = true;
      clearTimeout(hint);
      clearTimeout(giveUp);
      init();
    };
    script.onerror = function () {
      clearTimeout(hint);
      clearTimeout(giveUp);
      script.remove();
      if (settled) return;
      settled = true;
      loadFailedMessage();
    };
    document.head.appendChild(script);
  }

  function init() {
    if (!googleReady()) {
      loadFailedMessage();
      return;
    }
    if (!initialised) {
      window.google.accounts.id.initialize({
        client_id: clientId,
        callback: onCredential,
        ux_mode: "popup",
      });
      initialised = true;
    }
    loadFailed = false;
    buttonWrap.innerHTML = "";
    // Google draws a fixed-width button; keep it inside small phones.
    var width = Math.floor(buttonWrap.clientWidth || 320);
    window.google.accounts.id.renderButton(buttonWrap, {
      theme: "outline",
      size: "large",
      width: Math.max(200, Math.min(320, width)),
      text: buttonText,
    });
    if (!busy) setStatus("", "");
  }

  // Back online after Google's button failed to load: try again quietly.
  window.addEventListener("online", function () {
    if (loadFailed) loadGoogle();
  });

  // ---- Signing in ---------------------------------------------------

  function onCredential(response) {
    if (!response || !response.credential || busy) return;
    credential = { value: response.credential, at: Date.now() };
    send(0);
  }

  function send(attempt) {
    if (!credential || Date.now() - credential.at > CREDENTIAL_MAX_AGE_MS) {
      busy = false;
      setStatus("error", "That Google sign-in has expired. Tap Continue with Google again.");
      return;
    }
    busy = true;
    setStatus("working", attempt ? "Still trying to sign you in…" : "Signing you in with Google…");

    // Very old browsers: fall back to posting the form normally.
    if (!window.fetch || !window.FormData) {
      form.querySelector("[name=credential]").value = credential.value;
      form.submit();
      return;
    }

    var body = new FormData(form);
    body.set("credential", credential.value);
    var controller = window.AbortController ? new AbortController() : null;
    var timer = setTimeout(function () {
      if (controller) controller.abort();
    }, REQUEST_TIMEOUT_MS);

    fetch(form.action, {
      method: "POST",
      body: body,
      credentials: "same-origin",
      headers: { "X-Requested-With": "XMLHttpRequest", Accept: "application/json" },
      signal: controller ? controller.signal : undefined,
    })
      .then(function (r) {
        clearTimeout(timer);
        var type = r.headers.get("content-type") || "";
        if (type.indexOf("application/json") === -1) {
          // An error page (expired form, server trouble), not our answer.
          throw { status: r.status };
        }
        return r.json();
      })
      .then(function (data) {
        if (data && data.redirect) {
          goTo(data.redirect);
          return;
        }
        busy = false;
        setStatus("error", (data && data.error) || "Google sign-in didn't work. Please try again.");
      })
      .catch(function (err) {
        clearTimeout(timer);
        if (err && err.status) {
          busy = false;
          if (err.status === 403) {
            setStatus(
              "error",
              "This page has been open for a while. Refresh it, then tap Continue with Google again.",
              "Refresh page",
              function () { window.location.reload(); }
            );
          } else {
            setStatus("error", "Something went wrong on our side. Please try again in a moment.", "Try again", function () { send(0); });
          }
          return;
        }
        var timedOut = err && err.name === "AbortError";
        // A dropped connection: one quiet retry before asking.
        if (attempt === 0 && !timedOut && !offline()) {
          setTimeout(function () { send(1); }, 1500);
          return;
        }
        busy = false;
        setStatus(
          "error",
          offline()
            ? "You're offline. Reconnect, then tap Try again."
            : timedOut
              ? "This is taking too long. Check your connection, then tap Try again."
              : "We couldn't reach Rooms4You. Check your connection, then tap Try again.",
          "Try again",
          function () { send(0); }
        );
      });
  }

  function goTo(url) {
    setStatus("done", "Google confirmed it's you. Opening your page…");
    // If the next page is slow, say so instead of looking stuck.
    setTimeout(function () {
      setStatus("done", "You're signed in. The next page is taking a while to open.", "Open it now", function () {
        window.location.assign(url);
      });
    }, SLOW_PAGE_MS);
    // Replace, so Back doesn't return to a login page you've finished with.
    window.location.replace(url);
  }

  // Back button restored this page from memory mid-sign-in: reset it.
  window.addEventListener("pageshow", function (e) {
    if (e.persisted) {
      busy = false;
      setStatus("", "");
    }
  });

  if (!clientId) return;
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", loadGoogle);
  } else {
    loadGoogle();
  }
})();
