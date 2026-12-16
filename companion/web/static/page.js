// Only polish: the menu and the colours change in place instead of loading the page again.
// Everything also works without this file.
"use strict";
document.addEventListener("submit", async (event) => {
  const form = event.target, button = event.submitter;
  if (!form.matches("[data-view]") || !button) return;
  event.preventDefault();
  const data = new FormData(form, button);
  if (button.name === "menu") {
    const slim = button.value === "slim", text = (slim ? "Show" : "Hide") + " menu names";
    document.body.classList.toggle("slim", slim);
    button.value = slim ? "full" : "slim";
    button.title = text;
    button.setAttribute("aria-label", text);
    button.setAttribute("aria-expanded", String(!slim));
  } else {
    const root = document.documentElement;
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
  }
  try { // the answer is a redirect: the cookie is kept, the page itself is not needed
    const answer = await fetch(form.action, {method: "POST", body: new URLSearchParams(data), redirect: "manual"});
    if (answer.type !== "opaqueredirect") location.reload();
  } catch { location.reload(); }
});
