// SPDX-FileCopyrightText: 2026 JigSawFr
// SPDX-License-Identifier: MIT
// The page of one game: the sky and the shadow take the colour of its cover, the figures count up, and the previous and
// next games are those of the shelf one came from (library.js left its order), reached with the arrow keys too.
// Without script the page says the same, and walks the games by name.
(() => {
  const hero = document.querySelector("main .hero");
  const img = hero && hero.querySelector(".cover img:not(.back)");
  const paint = () => {
    const colour = window.lbColour(img);
    if (!colour) return;
    hero.style.setProperty("--c", colour.join(" "));
    window.dispatchEvent(new CustomEvent("lb-tone", { detail: colour }));
  };
  if (img && !img.complete) img.addEventListener("load", paint, { once: true }); else paint();

  if (window.matchMedia("(prefers-reduced-motion: no-preference)").matches) {
    for (const figure of document.querySelectorAll("[data-count]")) {
      const said = figure.textContent;
      if (!/^\d+$/.test(said) || said === "0") continue; // written with a separator: left as it is
      let start;
      const step = (now) => {
        start ??= now;
        const done = Math.min(1, (now - start) / 600);
        figure.textContent = done < 1 ? String(Math.round(Number(said) * (1 - (1 - done) ** 3))) : said;
        if (done < 1) requestAnimationFrame(step);
      };
      figure.textContent = "0";
      requestAnimationFrame(step);
    }
  }

  const steps = document.querySelector("[data-steps]");
  let shelf = null;
  try { shelf = JSON.parse(sessionStorage.getItem("lb-shelf")); } catch { /* nothing kept */ }
  const at = shelf && steps ? shelf.games.findIndex(([id]) => id === steps.dataset.steps) : -1;
  if (at >= 0) {
    for (const [rel, other] of [["prev", shelf.games[at - 1]], ["next", shelf.games[at + 1]]]) {
      const link = steps.querySelector(`[rel=${rel}]`);
      link.hidden = !other;
      if (!other) continue;
      link.href = `/admin/library/${other[0]}`;
      link.title = `${link.dataset.label}: ${other[1]}`;
      link.querySelector("span").textContent = other[1];
    }
  }
  const back = document.querySelector("[data-back]");
  if (back && shelf && /^\/admin\/library(\?|$)/.test(shelf.from)) back.setAttribute("href", shelf.from);

  document.addEventListener("keydown", (e) => {
    if (e.key !== "ArrowLeft" && e.key !== "ArrowRight") return;
    // only where the arrows have nothing else to move
    if (e.ctrlKey || e.metaKey || e.altKey || e.shiftKey || document.querySelector("dialog[open]")) return;
    if (document.activeElement && document.activeElement !== document.body && !document.activeElement.closest("[data-steps]")) return;
    const link = steps && steps.querySelector(e.key === "ArrowLeft" ? "[rel=prev]" : "[rel=next]");
    if (link && !link.hidden) { e.preventDefault(); link.click(); }
  });
})();
