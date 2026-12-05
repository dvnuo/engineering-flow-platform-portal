/*
 * Shared submit handling for the sign-in and registration forms.
 *
 * Both pages previously awaited a bare fetch() with no try/catch and no
 * pending state: a network failure (server down, VPN dropped) rejected into
 * nothing, so the page just sat there with no message, and nothing stopped a
 * user from firing the request repeatedly on a slow connection.
 */
function initAuthForm(options) {
  var form = document.getElementById(options.formId);
  var errorNode = document.getElementById(options.errorId);
  if (!form || !errorNode) return;

  var submitButton = form.querySelector('button[type="submit"]');

  function showError(message) {
    errorNode.textContent = message || "";
  }

  function setPending(pending) {
    if (!submitButton) return;
    submitButton.disabled = pending;
    submitButton.textContent = pending ? options.pendingText : options.submitText;
  }

  form.addEventListener("submit", async function (event) {
    event.preventDefault();
    showError("");

    var data = Object.fromEntries(new FormData(form).entries());
    var validationError = options.validate ? options.validate(data) : null;
    if (validationError) {
      showError(validationError);
      return;
    }

    setPending(true);
    var response;
    try {
      response = await fetch(options.endpoint, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(options.buildPayload(data)),
      });
    } catch (networkError) {
      // The case that used to fail completely silently.
      showError(t("Could not reach the server. Check your connection and try again."));
      setPending(false);
      return;
    }

    if (!response.ok) {
      var message = options.fallbackError;
      try {
        var payload = await response.json();
        if (typeof payload.detail === "string" && payload.detail.trim()) {
          // "Invalid credentials" and friends: English keys, shown translated.
          message = tv(payload.detail);
        } else if (Array.isArray(payload.detail)) {
          message = payload.detail.map(function (item) { return item.msg; }).filter(Boolean).join("; ") || message;
        }
      } catch (parseError) { /* keep the fallback */ }
      showError(message);
      setPending(false);
      return;
    }

    // Leave the button disabled through the navigation so a double submit
    // can't race the redirect.
    window.location.href = postLoginDestination(options.nextPath);
  });
}

// A member sent to sign in by a shared session link goes back to that
// session afterwards, and one sent by an app's launch page goes back to that
// page; everyone else lands in the app. Only a relative /share/... path or
// /apps/launch/{slug} (with an optional ?next= that is one percent-encoded
// path under that same app) or /apps/launch itself (the app center) is
// honoured, so the login page can never bounce someone to another site. The
// same rule as _SAFE_NEXT_PATH in app/web.py.
var APP_LAUNCH_NEXT_PATH = /^\/apps\/launch(?:\/([a-z0-9][a-z0-9-]{1,38}[a-z0-9])(?:\?next=%2[Ff]\1%2[Ff](?:[A-Za-z0-9._~-]|%[0-9A-Fa-f]{2})*)?)?$/;

function postLoginDestination(nextPath) {
  var candidate = typeof nextPath === "string" ? nextPath : "";
  if (!candidate) {
    try {
      candidate = new URLSearchParams(window.location.search).get("next") || "";
    } catch (e) {
      candidate = "";
    }
  }
  if (/^\/share\/[A-Za-z0-9_-]+\/?$/.test(candidate)) return candidate;
  // The desktop app's sign-in, the list of computers it is signed in on and
  // the administrator's releases (app/desktop_pages.py): fixed paths,
  // nothing in the address.
  if (candidate === "/desktop/authorize" || candidate === "/desktop/devices" || candidate === "/desktop/releases") return candidate;
  if (candidate.length <= 2048 && APP_LAUNCH_NEXT_PATH.test(candidate)) return candidate;
  return "/app";
}

// Password reveal, so people can check what they typed before submitting.
document.addEventListener("click", function (event) {
  var toggle = event.target.closest("[data-toggle-password]");
  if (!toggle) return;
  var field = toggle.parentElement && toggle.parentElement.querySelector("input");
  if (!field) return;
  var reveal = field.type === "password";
  field.type = reveal ? "text" : "password";
  toggle.textContent = reveal ? t("Hide") : t("Show");
  toggle.setAttribute("aria-pressed", reveal ? "true" : "false");
  toggle.setAttribute("aria-label", reveal ? t("Hide password") : t("Show password"));
});
