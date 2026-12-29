// Only polish: the colours change in place instead of loading the page again, and a settings form
// says when something is not saved yet. On the Waiting page: All / None, and a look now and then whether the
// AI is done. On Settings, AI: the list of models. On Home: what Companion is doing. Everything also works without this file.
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
// Settings, AI: the list of models, and how a test of the helper went, come into the page, so what is typed stays (a new AI key too).
document.addEventListener("submit", async (event) => {
  const form = event.target, button = event.submitter, box = button?.closest("[data-models], [data-helper]");
  if (!box) return;
  event.preventDefault();
  const data = new URLSearchParams(new FormData(form, button));
  button.disabled = true;
  button.textContent = button.value === "helper" ? "Sending…" : "Looking…";
  try {
    const answer = await fetch(form.action, {method: "POST", body: data});
    const next = new DOMParser().parseFromString(await answer.text(), "text/html").querySelector(button.value === "helper" ? "[data-helper]" : "[data-models]");
    if (!next) return location.reload(); // signed out
    box.replaceWith(next);
    next.querySelector("select, button").focus();
  } catch {
    button.disabled = false;
    button.textContent = "Companion does not answer. Try again";
  }
});
document.addEventListener("change", (event) => {
  if (event.target.id !== "pick_model" || !event.target.value) return;
  document.getElementById("i-AI_MODEL").value = event.target.value; // shown as typed, and can still be changed
  event.target.value = "";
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
const live = () => document.querySelector("[data-live]");
if (live()) {
  const get = async (url) => {
    const answer = await fetch(url);
    if (!answer.ok) throw new Error(); // away for a moment
    return new DOMParser().parseFromString(await answer.text(), "text/html").querySelector("[data-live]");
  };
  const swap = (old, next) => { // a fold stays open, and the focus on the same thing
    const at = old.contains(document.activeElement) ? document.activeElement : null;
    const fold = next.querySelector("details");
    if (fold) fold.open = Boolean(old.querySelector("details")?.open);
    old.replaceWith(next);
    if (at) (next.querySelector(at.matches("button") ? `button[value="${at.value}"]` : at.localName) || next).focus({preventScroll: true});
  };
  const look = async () => {
    try {
      if (!document.hidden) {
        const next = await get(live().dataset.live);
        if (!next) return; // signed out
        if (next.dataset.state === live().dataset.state)
          for (const part of live().querySelectorAll("[data-part]")) {
            const now = next.querySelector(`[data-part="${part.dataset.part}"]`);
            if (now && now.innerHTML !== part.innerHTML) part.innerHTML = now.innerHTML;
          }
        else {
          const whole = await get(location.pathname); // with the top box
          if (whole) swap(live(), whole);
        }
      }
    } catch { /* try again */ }
    const state = live().dataset.state;
    setTimeout(look, state.includes("working") ? 3000 : state === "waits" ? 10000 : 30000);
  };
  setTimeout(look, 3000); // after Continue it starts in a moment
}

document.addEventListener("change", (e) => { // Fill in the blanks: who chooses a label wants it filled in
  if (!e.target.matches("select[data-ticks]")) return;
  const box = e.target.closest("div").previousElementSibling?.querySelector('input[type="checkbox"]');
  if (box) box.checked = Boolean(e.target.value);
});
document.addEventListener("submit", (event) => { // Import files: say it before a long upload that would be refused
  const form = event.target;
  if (!form.matches("[data-files]")) return;
  const files = [...form.querySelector("[type=file]").files], note = form.querySelector("[data-too-much]"), {one, allFiles} = form.dataset;
  const big = files.find((f) => f.size > Number(one)), all = files.reduce((sum, f) => sum + f.size, 0);
  const why = files.length > Number(form.dataset.files) ? "These are too many files." : big ? `${big.name} is too big.` : all > Number(allFiles) ? "These files are too big together." : "";
  note.hidden = !why;
  note.textContent = why;
  if (why) event.preventDefault();
  else event.submitter.textContent = "Sending the files…";
});
