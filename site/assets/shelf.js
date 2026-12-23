// The home page's shelf: turn a source on or off, and see the library its consoles would get. The games are made up
// and already in the page; nothing is sent. Without script, the switches stay off limits and the first shelf shows.
'use strict';

(function () {
  const switches = [...document.querySelectorAll('.switches [data-source]')];
  const shelf = document.querySelector('.shelf');
  if (!shelf || !switches.length) return;
  const games = [...shelf.children].sort((a, b) => a.textContent.localeCompare(b.textContent, 'en'));
  const found = document.getElementById('found');
  const kept = document.getElementById('kept');

  function render() {
    const on = new Set(switches.filter((s) => s.getAttribute('aria-checked') === 'true').map((s) => s.dataset.source));
    let copies = 0;
    const seen = new Map(games.map((game) => {
      const count = game.dataset.in.split(' ').filter((source) => on.has(source)).length;
      copies += count;
      return [game, count];
    }));
    for (const [game, count] of seen) game.dataset.seen = String(count);
    // The library in its order, then the places left.
    shelf.append(...games.filter((g) => seen.get(g)), ...games.filter((g) => !seen.get(g)));
    found.textContent = String(copies);
    kept.textContent = String(games.filter((g) => seen.get(g)).length);
  }

  for (const one of switches) {
    one.disabled = false;
    one.addEventListener('click', () => {
      if (window.countEvent) window.countEvent('simulator');
      one.setAttribute('aria-checked', String(one.getAttribute('aria-checked') !== 'true'));
      render();
    });
  }
})();
