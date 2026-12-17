// Only polish: the colours change in place instead of loading the page again, and a settings form
// says when something is not saved yet. On the Waiting page: All / None, and a look now and then whether the
// AI is done. Everything also works without this file.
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
let touched = false; // never throw away what someone is choosing
for (const both of document.querySelectorAll("[data-all]")) {
  both.hidden = false;
  both.addEventListener("click", (event) => {
    if (!event.target.matches("button")) return;
    for (const box of both.parentElement.querySelectorAll("[type=checkbox]")) box.checked = event.target.value === "on";
    touched = true;
  });
}
const busy = document.querySelector("[data-busy]");
if (busy) {
  document.addEventListener("input", () => { touched = true; });
  const look = async () => {
    try {
      const text = await (await fetch(location.href)).text();
      if (!text.includes("data-busy")) {
        if (touched) busy.textContent = "The AI is done. Reload the page to see what it says.";
        else location.reload();
        return;
      }
    } catch { /* Companion is away for a moment: try again */ }
    setTimeout(look, 4000);
  };
  setTimeout(look, 4000);
}
