// The guide's contents: folded on a phone, where they would push the text away, and closed again once a chapter is chosen.
'use strict';

(function () {
  const fold = document.querySelector('.toc details');
  if (!fold) return;
  const wide = window.matchMedia('(min-width: 62.5em)');
  const set = () => { fold.open = wide.matches; };
  set();
  wide.addEventListener('change', set);
  fold.addEventListener('click', (event) => { if (event.target.closest('a') && !wide.matches) fold.open = false; });
})();
