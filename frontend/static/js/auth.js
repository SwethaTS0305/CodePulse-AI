"use strict";
let authSessionPromise = null;
async function dashboardSession() {
  if (!authSessionPromise) {
    authSessionPromise = (async () => {
      const response = await fetch("/api/auth/session", {credentials: "same-origin", cache: "no-store"});
      const data = await response.json();
      if (!response.ok) throw new Error(typeof data.detail === "string" ? data.detail : "Authentication is unavailable.");
      if (!data.authenticated) {
        window.location.replace("/login");
        throw new Error("Sign in to continue.");
      }
      return data;
    })();
    authSessionPromise.catch(() => { authSessionPromise = null; });
  }
  return authSessionPromise;
}
async function codepulseFetch(url, options = {}) {
  const session = await dashboardSession();
  const headers = new Headers(options.headers || {});
  if (!["GET", "HEAD", "OPTIONS"].includes((options.method || "GET").toUpperCase())) headers.set("X-CSRF-Token", session.csrf_token);
  const response = await fetch(url, {...options, credentials: "same-origin", headers});
  if (response.status === 401) {
    window.location.replace("/login");
    throw new Error("Your session expired. Sign in again; saved scans are retained.");
  }
  return response;
}
document.querySelector("#logout-button").addEventListener("click", async (event) => {
  const button = event.currentTarget;
  const status = document.querySelector("#logout-message");
  button.disabled = true;
  status.textContent = "Signing out...";
  try {
    const response = await codepulseFetch("/api/auth/logout", {method: "POST"});
    const data = await response.json();
    if (!response.ok) throw new Error(typeof data.detail === "string" ? data.detail : "Unable to sign out. Try again.");
    authSessionPromise = null;
    window.location.replace("/login");
  } catch (error) { status.textContent = error.message; }
  finally { button.disabled = false; }
});
