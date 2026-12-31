// SPDX-FileCopyrightText: 2026 JigSawFr
// SPDX-License-Identifier: MIT
// The colour of a cover, for the sky and the shadow under it: its average, lifted to where it lights a night sky.
(() => {
  const colours = new WeakMap(); // an image and the colour read from it
  window.lbColour = (img) => {
    if (!img || !img.complete || !img.naturalWidth) return null;
    if (colours.has(img)) return colours.get(img);
    const dot = document.createElement("canvas");
    dot.width = dot.height = 1;
    const c = dot.getContext("2d", { willReadFrequently: true });
    c.drawImage(img, 0, 0, 1, 1);
    const [r, g, b] = c.getImageData(0, 0, 1, 1).data;
    const peak = Math.max(r, g, b, 1);
    const colour = [r, g, b].map((v) => Math.min(255, Math.round((v * 235) / peak)));
    colours.set(img, colour);
    return colour;
  };
})();
