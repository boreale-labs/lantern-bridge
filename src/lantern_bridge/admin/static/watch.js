// SPDX-FileCopyrightText: 2026 JigSawFr
// SPDX-License-Identifier: MIT
// The overview, the pages that watch the bridge and those of people and consoles, the content and the bridge, and a person's own: once, as the page opens, the panes rise one after the other, the
// bars grow from their ground and the large figures count up. What the server sends later changes in place (app.js).
// Without script, or for who asked for less motion, everything is simply there.
(() => {
  if (!window.matchMedia("(prefers-reduced-motion: no-preference)").matches || !Element.prototype.animate) return;
  if (document.hidden) return;
  const ease = "cubic-bezier(.23,1,.32,1)";
  const all = (selector) => [...document.querySelectorAll(selector)];
  const seen = (el) => el.getBoundingClientRect().top < window.innerHeight;

  all(".home>section,.home .first,.home .beside>section,main .slab,table.roster tbody tr,.folk .asks>li,.folk main>.card,.folk .sheets>*,.deck ol.sources>.card,.deck #live>.card,.deck div.services>section,.deck .subjects>section,.deck .settings .pane>.card,.cards.rates>.tile,.overtime,.questions>.card,.mine main>.card,.mine .sheets>*,.mine .kit>*,.mine .fiche .pane,.mine ul.sends>li,.mine ul.topics.mine>li,.mine .services>section").filter(seen).forEach((el, i) => {
    el.animate([{ opacity: 0, transform: "translateY(10px)" }, { opacity: 1, transform: "none" }],
      { duration: 360, delay: Math.min(i, 7) * 45, easing: ease, fill: "backwards" });
  });

  for (const bar of all(".daychart rect:not(.off),.overtime rect.same,.weeks rect").filter((r) => seen(r.ownerSVGElement))) {
    bar.style.transformBox = "view-box";
    bar.style.transformOrigin = `0 ${Number(bar.getAttribute("y")) + Number(bar.getAttribute("height"))}px`;
    bar.animate([{ transform: "scaleY(0)" }, { transform: "scaleY(1)" }], { duration: 500, delay: 120, easing: ease, fill: "backwards" });
  }

  // a figure as it is written: what is before, the number, its decimals, what follows ("50,7 MiB/s"). One written with
  // a space between its thousands is left alone.
  for (const figure of all(".cards>.tile .n,.answer>:first-child").filter(seen)) {
    const said = figure.textContent.trim();
    const parts = /^(\D*)(\d+)(?:([.,])(\d+))?(\D*)$/.exec(said);
    if (figure.children.length || !parts || !Number(`${parts[2]}.${parts[4] || 0}`)) continue;
    const [, before, whole, mark = "", decimals = "", after] = parts;
    const to = Number(`${whole}.${decimals || 0}`);
    let start, shown;
    const step = (now) => {
      if (figure.textContent !== shown) return; // the server said something newer
      start ??= now;
      const done = Math.min(1, (now - start) / 600);
      shown = done < 1 ? before + (to * (1 - (1 - done) ** 3)).toFixed(decimals.length).replace(".", mark) + after : said;
      figure.textContent = shown;
      if (done < 1) requestAnimationFrame(step);
    };
    shown = before + (0).toFixed(decimals.length).replace(".", mark) + after;
    figure.textContent = shown;
    requestAnimationFrame(step);
  }
})();

// The page Services: what it opens by itself where the window has room for it (a phone shows the titles first)
if (window.matchMedia("(min-width: 60rem)").matches) for (const card of document.querySelectorAll("details[data-wide-open]")) card.open = true;
