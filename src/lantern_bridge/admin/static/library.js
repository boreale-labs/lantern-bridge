// SPDX-FileCopyrightText: 2026 JigSawFr
// SPDX-License-Identifier: MIT
// The library's shelf: the game under the pointer (or the keys) tints the sky with the colour of its cover, and on a
// wide screen is told beside the shelf. Without script the page is the same shelf, without either.
(() => {
  const wide = window.matchMedia("(min-width: 118.75em)"); // where app.css gives the panel its column
  const known = new Map(); // a panel already fetched
  let shown = "", timer = 0;

  const colourOf = window.lbColour; // covers.js
  const tint = (colour) => window.dispatchEvent(new CustomEvent("lb-tone", { detail: colour }));

  const panel = () => document.querySelector(".glance");
  const show = (url) => {
    const aside = panel();
    if (!aside || !url || !wide.matches) return;
    shown = url;
    const put = (node) => {
      if (shown !== url) return; // the pointer went on
      aside.replaceChildren(document.importNode(node, true));
      aside.hidden = false;
      const img = aside.querySelector(".cover img:not(.back)");
      const paint = () => { const colour = colourOf(img); if (colour) aside.style.setProperty("--c", colour.join(" ")); };
      aside.style.removeProperty("--c");
      if (img && !img.complete) img.addEventListener("load", paint, { once: true }); else paint();
    };
    if (known.has(url)) return put(known.get(url));
    fetch(url, { credentials: "same-origin" }).then((r) => (r.ok && !r.redirected ? r.text() : Promise.reject(r.status))).then((html) => {
      const node = new DOMParser().parseFromString(html, "text/html").querySelector(".seen");
      if (!node) return;
      known.set(url, node);
      put(node);
    }).catch(() => {}); // the shelf says enough by itself
  };

  const over = (e) => {
    const card = e.target.closest && e.target.closest("#results [data-glance]");
    if (!card) return;
    const colour = colourOf(card.querySelector(".cover img:not(.back)"));
    tint(colour);
    if (colour) card.style.setProperty("--c", colour.join(" "));
    clearTimeout(timer);
    timer = setTimeout(show, 120, card.dataset.glance); // a pointer that only crosses asks for nothing
  };
  const out = (e) => {
    const card = e.target.closest && e.target.closest("#results [data-glance]");
    if (card && !card.contains(e.relatedTarget)) tint(null);
  };
  document.addEventListener("pointerover", over);
  document.addEventListener("focusin", over);
  document.addEventListener("pointerout", out);
  document.addEventListener("focusout", out);

  // the first game of the list, and again when the filters redraw it
  const first = () => {
    const card = document.querySelector("#results [data-glance]");
    if (card) show(card.dataset.glance);
    else if (panel()) panel().hidden = true;
  };
  const results = document.getElementById("results");
  // what the page of a game needs to go back to this shelf and to walk it (title.js)
  const remember = () => {
    const games = [...document.querySelectorAll("#results [data-glance]")].map((card) => {
      const link = card.matches("a") ? card : card.querySelector(".lead a");
      const name = link && (link.querySelector("strong") || link);
      return link ? [link.pathname.split("/").pop(), name.textContent.trim()] : null;
    }).filter(Boolean);
    try { sessionStorage.setItem("lb-shelf", JSON.stringify({ from: location.pathname + location.search, games })); } catch { /* private browsing */ }
  };
  window.addEventListener("pagehide", remember);
  if (results) new MutationObserver(first).observe(results, { childList: true });
  wide.addEventListener("change", first);
  // the cards come in one after the other when the page opens, not while one types
  const wall = document.querySelector(".shelf.wall");
  if (wall) wall.classList.add("arrive");
  first();
})();
