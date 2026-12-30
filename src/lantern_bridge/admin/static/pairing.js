// SPDX-FileCopyrightText: 2026 JigSawFr
// SPDX-License-Identifier: MIT
// A pairing followed live (_pairing_stage.html): the dial and the clock count down by this page's own clock from what
// the server last said, and the state is asked again every two seconds until the pairing is over. The cards of the
// list (_pairing.html) only count down.
(() => {
  "use strict";
  const ORDER = ["waiting", "seen", "approved", "taken"];
  const OVER = ["taken", "refused", "expired", "ended"];
  const clock = (seconds) => `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, "0")}`;

  for (const stage of document.querySelectorAll("[data-pairing]")) {
    const total = Number(stage.dataset.total) || 600;
    let state = stage.dataset.state, left = Number(stage.dataset.left) || 0, at = performance.now(), asking = false;
    const now = () => Math.max(0, Math.ceil(left - (performance.now() - at) / 1000));
    const draw = () => {
      const seconds = OVER.includes(state) || state === "refused" ? 0 : now();
      stage.dataset.state = state;
      stage.style.setProperty("--part", String(Math.min(100, (seconds / total) * 100)));
      for (const span of stage.querySelectorAll("[data-clock]")) span.textContent = clock(seconds);
      for (const words of stage.querySelectorAll("[data-for]")) words.hidden = words.dataset.for !== state;
      const counted = stage.querySelector("[data-left-words]");
      if (counted) counted.hidden = OVER.includes(state) || state === "refused";
      const reached = state === "ended" ? -1 : ORDER.indexOf(state);
      stage.querySelectorAll("[data-step]").forEach((step, i) => {
        step.classList.toggle("done", reached >= 0 && i <= reached);
        step.classList.toggle("now", i === reached && !OVER.includes(state));
      });
      // what could still be decided no longer can: the form beside the stage says so by itself
      const card = document.querySelector("[data-pairing-form]");
      if (card && state !== "waiting" && state !== "seen") {
        for (const control of card.querySelectorAll("button,input,select")) control.disabled = true;
        card.classList.add("over");
      }
    };
    const ask = async () => {
      if (asking || OVER.includes(state)) return;
      asking = true;
      try {
        const answer = await fetch(stage.dataset.follow, { credentials: "same-origin", headers: { Accept: "application/json" } });
        if (answer.ok && !answer.redirected) {
          const said = await answer.json();
          state = said.state; left = Number(said.left) || 0; at = performance.now();
        } else if (answer.status === 404) state = "ended";
      } catch { /* the next one may answer */ }
      asking = false;
      draw();
    };
    draw();
    const beat = setInterval(() => {
      if (OVER.includes(state)) { clearInterval(beat); clearInterval(asked); return; }
      if (now() === 0 && state !== "approved" && state !== "refused") ask();
      draw();
    }, 250);
    const asked = setInterval(ask, 2000);
  }

  // -- the cards of the list: the time left to each code ------------------------------------------------
  const came = performance.now();
  const cards = [...document.querySelectorAll("[data-code-left]")];
  if (cards.length) {
    const tick = () => {
      for (const card of cards) {
        const seconds = Math.max(0, Math.ceil(Number(card.dataset.codeLeft) - (performance.now() - came) / 1000));
        card.querySelector("[data-clock]").textContent = clock(seconds);
        card.style.setProperty("--part", String(Math.min(100, (seconds / (Number(card.dataset.total) || 600)) * 100)));
        if (seconds === 0 && !card.classList.contains("over")) {
          card.classList.add("over");
          for (const control of card.querySelectorAll("button,input,select")) control.disabled = true;
          const said = card.querySelector("[data-expired]");
          if (said) said.hidden = false;
        }
      }
    };
    tick();
    setInterval(tick, 500);
  }
})();
