// Only polish: the colours change in place instead of loading the page again, and a settings form
// says when something is not saved yet. Everything also works without this file.
"use strict";
document.addEventListener("submit", async (event) => {
  const form = event.target, button = event.submitter;
  if (!form.matches("[data-view]") || !button) return;
  event.preventDefault();
  const data = new FormData(form, button), root = document.documentElement;
  const change = () => {
    root.classList.add("still"); // all colours at once, not each part at its own speed
    if (button.value === "auto") delete root.dataset.theme;
    else root.dataset.theme = button.value;
    for (const b of form.querySelectorAll("[name=theme]")) b.setAttribute("aria-pressed", String(b === button));
    root.offsetWidth; // use the new colours before movement is allowed again
    root.classList.remove("still");
  };
  if (document.startViewTransition && matchMedia("(prefers-reduced-motion:no-preference)").matches)
    document.startViewTransition(change).ready.catch(() => {}); // no fade possible: still changed
  else change();
  try { // the answer is a redirect: the cookie is kept, the page itself is not needed
    const answer = await fetch(form.action, {method: "POST", body: new URLSearchParams(data), redirect: "manual"});
    if (answer.type !== "opaqueredirect") location.reload();
  } catch { location.reload(); }
});
document.addEventListener("input", (event) => {
  const note = event.target.closest("[data-settings]")?.querySelector("[data-unsaved]");
  if (note && !note.textContent) note.textContent = "Changed, not saved yet";
});
