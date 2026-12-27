// Public API origin for this static HTML/JS UI (no secrets ever belong here).
// Plain static hosting on Vercel has no build step, so Vite/Next env vars are not injected.
(function () {
  if (typeof window.TWIGGY_API_BASE === "string" && window.TWIGGY_API_BASE.trim() !== "") {
    return;
  }
  const host = window.location.hostname;
  const port = window.location.port;
  const isLocal = host === "localhost" || host === "127.0.0.1";
  if (isLocal) {
    // Same origin when FastAPI serves frontend/ on port 8000; local backend when using a static server.
    window.TWIGGY_API_BASE = port === "8000" ? "" : "http://127.0.0.1:8000";
  } else {
    window.TWIGGY_API_BASE =
      "https://twiggy-genie-backend-grfcgxatbcfsacda.indiasouthcentral-01.azurewebsites.net";
  }
})();
