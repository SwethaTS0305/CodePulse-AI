"use strict";
const loginForm = document.querySelector("#login-form");
const loginButton = document.querySelector("#login-submit");
const loginMessage = document.querySelector("#login-message");
const passwordInput = document.querySelector("#login-password");
let loginCSRF = null;
function loginNotice(text, error = false) {
  loginMessage.textContent = text;
  loginMessage.dataset.error = String(error);
}
document.querySelector("#toggle-password").addEventListener("click", (event) => {
  const shown = passwordInput.type === "password";
  passwordInput.type = shown ? "text" : "password";
  event.currentTarget.textContent = shown ? "Hide" : "Show";
  event.currentTarget.setAttribute("aria-label", shown ? "Hide password" : "Show password");
  event.currentTarget.setAttribute("aria-pressed", String(shown));
});
async function prepareLogin() {
  loginButton.disabled = true;
  try {
    const response = await fetch("/api/auth/session", {credentials: "same-origin", cache: "no-store"});
    const data = await response.json();
    if (!response.ok) throw new Error(typeof data.detail === "string" ? data.detail : "Unable to check local account setup.");
    if (data.authenticated) { window.location.replace("/"); return; }
    if (data.setup_required) { loginNotice(data.message); return; }
    loginCSRF = data.csrf_token;
    loginButton.disabled = false;
    loginNotice("Enter your local account credentials.");
  } catch (error) {
    loginNotice(`${error.message} Reload this page to try again.`, true);
  }
}
loginForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  if (loginButton.disabled || !loginForm.reportValidity()) return;
  const identifier = document.querySelector("#login-identifier").value.trim();
  if (!identifier) { loginNotice("Enter your username or email.", true); return; }
  loginButton.disabled = true;
  loginForm.setAttribute("aria-busy", "true");
  loginNotice("Signing in...");
  try {
    const response = await fetch("/api/auth/login", {
      method: "POST", credentials: "same-origin",
      headers: {"Content-Type": "application/json", "X-CSRF-Token": loginCSRF},
      body: JSON.stringify({identifier, password: passwordInput.value})
    });
    const data = await response.json();
    if (!response.ok) throw new Error(typeof data.detail === "string" ? data.detail : "Unable to sign in. Check your credentials and try again.");
    passwordInput.value = "";
    window.location.replace("/");
  } catch (error) {
    loginNotice(error.message, true);
    passwordInput.value = "";
    passwordInput.focus();
  } finally {
    loginButton.disabled = false;
    loginForm.removeAttribute("aria-busy");
  }
});
prepareLogin();
