// SPDX-FileCopyrightText: 2026 JigSawFr
// SPDX-License-Identifier: MIT
// The cover slides from the shelf to the page of its game, and back (title.css turns the page transitions on). This
// names the card on the shelf that the cover leaves or comes back to. Loaded in the head, without defer: the page one
// arrives on has to be listening before it is first drawn. A browser without page transitions just changes page.
(() => {
  // the pages that take part: the library, and the page of a game
  const part = (address) => address && new URL(address).pathname.match(/^\/admin\/library(?:\/([0-9A-F]{16}))?$/i);
  const name = (address) => {
    const id = part(address) && part(address)[1];
    const link = id && document.querySelector(`#results a[href="/admin/library/${id}"]`);
    const card = link && link.closest("li, tr");
    const cover = card && card.querySelector(".cover");
    if (cover) cover.style.viewTransitionName = "lb-cover";
    return cover;
  };
  const during = (transition, address) => {
    const cover = name(address);
    const done = () => { if (cover) cover.style.viewTransitionName = ""; };
    for (const said of [transition.ready, transition.updateCallbackDone]) if (said) said.catch(() => {});
    transition.finished.then(done, done);
  };
  window.addEventListener("pageswap", (e) => {
    if (!e.viewTransition || !e.activation) return;
    // leaving for a page that does not take part: dropped here, or the browser reports it as an error
    if (!part(e.activation.entry.url)) e.viewTransition.skipTransition();
    else during(e.viewTransition, e.activation.entry.url);
  });
  window.addEventListener("pagereveal", (e) => {
    const from = window.navigation && window.navigation.activation && window.navigation.activation.from;
    if (e.viewTransition && from) during(e.viewTransition, from.url);
  });
})();
