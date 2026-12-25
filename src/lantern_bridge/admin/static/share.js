// SPDX-FileCopyrightText: 2026 JigSawFr
// SPDX-License-Identifier: MIT
// The page that sends a web site the list of a person's games (spec § 24.2): one message, to that site alone, once the
// button is pressed. It listens to no message.
(() => {
  "use strict";
  const page = document.querySelector("[data-share]"), site = window.opener;
  const say = (what) => {
    page.querySelector("[data-asking]").hidden = true;
    const said = page.querySelector(`[data-${what}]`);
    said.hidden = false;
    said.focus();
  };
  // The site's page was closed, or a sign-in elsewhere cut the link to it: there is nobody to send it to.
  const lost = () => !site || site.closed;
  if (lost()) return say("lost");
  page.querySelector("[data-leave]").addEventListener("click", () => { window.close(); location.assign("/account"); });
  const button = page.querySelector("[data-send]");
  button.addEventListener("click", async () => {
    button.disabled = true;
    button.setAttribute("aria-busy", "true");
    const { share: origin, state, platform, csrf } = page.dataset;
    try {
      const answer = await fetch("/account/share", { method: "POST", body: new URLSearchParams({ csrf, platform, origin, state }) });
      if (!answer.ok || answer.redirected) throw new Error(String(answer.status));
      const list = await answer.json();
      if (lost()) return say("lost");
      site.postMessage(list, origin); // the exact target: the browser gives it to no other site
      say("sent");
      window.close();
    } catch {
      say("failed");
    }
  });
})();
