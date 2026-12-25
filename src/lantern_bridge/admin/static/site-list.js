// SPDX-FileCopyrightText: 2026 JigSawFr
// SPDX-License-Identifier: MIT
// The page that keeps the list a person made on a web site (docs/site-lists.md). Once the button is pressed, and not
// before, it gives the site what is kept here, takes the two lists joined by the site, and keeps that. It hears the
// window that opened it alone, from the site it names alone; the server checks what is kept.
(() => {
  "use strict";
  const WAIT = 30000, TRIES = 4;
  const page = document.querySelector("[data-site-list]"), site = window.opener;
  const say = (what) => {
    page.querySelector("[data-asking]").hidden = true;
    const said = page.querySelector(`[data-${what}]`);
    said.hidden = false;
    said.focus();
  };
  const lost = () => !site || site.closed;
  if (lost()) return say("lost");
  const { siteList: origin, state, csrf } = page.dataset;
  const tell = (step, more) => site.postMessage({ schema: 1, lantern: "site-list", state, step, ...more }, origin); // to it alone
  // The site's answer to the version `token`: null when it stops, or says nothing in time.
  const answer = (token) => new Promise((done) => {
    const end = (list) => { clearTimeout(late); window.removeEventListener("message", heard); done(list); };
    const heard = ({ origin: from, source, data: m }) => {
      if (from !== origin || source !== site || !m || m.schema !== 1 || m.lantern !== "site-list" || m.state !== state) return;
      if (m.step === "stop") end(null);
      else if (m.step === "keep" && m.token === token && m.list && typeof m.list === "object") end(m.list);
    };
    const late = setTimeout(() => end(null), WAIT);
    window.addEventListener("message", heard);
  });
  const asked = async (url, how) => {
    const got = await fetch(url, how);
    if (got.status === 409) return null; // another device wrote it meanwhile
    if (!got.ok || got.redirected) throw new Error(String(got.status));
    return got.json();
  };
  page.querySelector("[data-leave]").addEventListener("click", () => { window.close(); location.assign("/account"); });
  const button = page.querySelector("[data-send]");
  button.addEventListener("click", async () => {
    button.disabled = true;
    button.setAttribute("aria-busy", "true");
    try {
      for (let n = 0; n < TRIES; n++) {
        const kept = await asked("/account/site-list/read", { method: "POST", body: new URLSearchParams({ csrf, origin, state }) });
        if (lost()) return say("lost");
        const waited = answer(kept.token);
        tell("kept", kept);
        const list = await waited;
        if (!list) return say(lost() ? "lost" : "failed");
        const done = await asked(`/account/site-list?${new URLSearchParams({ origin, state })}`, {
          method: "PUT",
          headers: { "Content-Type": "application/json", "X-CSRF": csrf, ...(kept.token ? { "If-Match": `"${kept.token}"` } : {}) },
          body: JSON.stringify(list),
        });
        if (!done) continue;
        if (lost()) return say("lost"); // it takes them the next time
        tell("done", { token: done.token });
        say("sent");
        window.close();
        return;
      }
      say("failed");
    } catch {
      say("failed");
    }
  });
})();
