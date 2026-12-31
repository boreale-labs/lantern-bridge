// SPDX-FileCopyrightText: 2026 JigSawFr
// SPDX-License-Identifier: MIT
// The living landscape behind the pages: flat drawn layers, of which only the sky and the water move. The picture of
// app.css stays for a browser without script; this draws over its place (.sky), by night or at dawn with the theme.
// A page with a scene of its own (the bridge and its houses) says where its lake starts with --horizon, and the
// drawing puts its horizon there; any other page gets the landscape on the whole window, behind what one reads.
// It is made for a TV or an old computer too: a canvas no wider than 1600 px, 25 pictures a second at most, fewer and
// coarser, then none, when the machine does not follow, nothing while the tab is hidden, one still picture for who
// asked for less motion.
(() => {
  const sky = document.querySelector(".sky");
  const canvas = document.createElement("canvas");
  const cx = canvas.getContext && canvas.getContext("2d");
  if (!sky || !cx) return;
  const root = document.documentElement;
  const still = window.matchMedia("(prefers-reduced-motion: reduce)");
  const scene = Boolean(sky.closest(".rise") || document.querySelector(".opening, main .ashore"));
  const mark = document.createElement("i"); // where --horizon is, read back from the layout
  mark.className = "horizon";
  sky.classList.add("live");
  if (scene) sky.classList.add("scene");
  sky.append(mark, canvas);

  const NIGHT = {
    sky: ["#060b19", "#0b1a38", "#163a5e"],
    ridges: ["#1b3760", "#12274a", "#0a1833"], snow: ["190 220 255 / .16", "190 220 255 / .09"],
    trees: "#050e22", house: "#030a1a", water: "#08142c", shade: "5 10 24", glint: "190 225 255",
  };
  const DAWN = {
    sky: ["#bcd5f2", "#e6dcef", "#ffe6d3"],
    ridges: ["#d0cbe6", "#c2c6e2", "#b0bddd"], snow: ["255 255 255 / .55", "255 255 255 / .32"],
    trees: "#9aabd0", house: "#566d99", water: "#cfd3e8", shade: "232 236 246", glint: "255 255 255",
  };
  const AURORA = [92, 235, 198];
  // The library tints the sky with the game under the pointer (library.js); the colour drifts to it and back.
  let tone = AURORA, aim = AURORA;

  let width = 0, height = 0, scale = 1, horizon = 0, land = null, stars = [], colours = NIGHT, day = false;
  const mirror = document.createElement("canvas"); // the far shore upside down, what the lake shows
  let level = 0; // how much the machine struggles (below)
  const veil = document.createElement("canvas"); // the aurora, small: drawn coarse and stretched, which softens it
  const vx = veil.getContext("2d");

  const random = (seed) => () => (seed = (seed * 16807) % 2147483647) / 2147483647;

  function ridge(c, r, base, amp, step, colour, snow) {
    const points = [];
    let x = -step, y = base - amp * 0.4;
    while (x < width + step) {
      points.push([x, y]);
      x += step * (0.5 + r());
      y = base - amp * r() * (points.length % 2 ? 1 : 0.35);
    }
    points.push([x, y]);
    c.fillStyle = colour;
    c.beginPath();
    c.moveTo(-step, horizon);
    for (const [px, py] of points) c.lineTo(px, py);
    c.lineTo(x, horizon);
    c.fill();
    if (!snow) return;
    c.fillStyle = `rgb(${snow})`;
    for (let i = 1; i < points.length - 1; i++) {
      const [a, p, b] = [points[i - 1], points[i], points[i + 1]];
      if (p[1] >= a[1] || p[1] >= b[1]) continue;
      const k = 0.34;
      c.beginPath();
      c.moveTo(p[0], p[1]);
      c.lineTo(p[0] + (b[0] - p[0]) * k, p[1] + (b[1] - p[1]) * k);
      c.lineTo(p[0] + (b[0] - p[0]) * 0.08, p[1] + (b[1] - p[1]) * 0.2);
      c.lineTo(p[0] - (p[0] - a[0]) * 0.1, p[1] + (a[1] - p[1]) * 0.3);
      c.lineTo(p[0] - (p[0] - a[0]) * k, p[1] + (a[1] - p[1]) * k);
      c.fill();
    }
  }

  const unit = () => Math.min(scene ? horizon * 1.1 : height, width * 0.9);
  const house = () => ({ x: width * 0.86, k: Math.max(0.7, unit() / 900) });

  // What the lake shows of the shore, drawn once too: reading back the moving picture each time costs too much on a
  // machine without a graphics card.
  function paintMirror() {
    mirror.width = canvas.width;
    mirror.height = Math.max(1, Math.round(Math.min(height - horizon, 260) * scale));
    const c = mirror.getContext("2d");
    c.setTransform(scale, 0, 0, -scale / 1.25, 0, (scale * horizon) / 1.25);
    const g = c.createLinearGradient(0, 0, 0, horizon);
    colours.sky.forEach((colour, i) => g.addColorStop([0, 0.55, 1][i], colour));
    c.fillStyle = g;
    c.fillRect(0, 0, width, horizon);
    c.drawImage(land, 0, 0, width, height);
  }

  // The mountains, the trees and the house: they do not move, so they are drawn once for a size and a theme.
  function paintLand() {
    land = document.createElement("canvas");
    land.width = canvas.width;
    land.height = canvas.height;
    const c = land.getContext("2d");
    c.setTransform(scale, 0, 0, scale, 0, 0);
    const u = unit();
    ridge(c, random(11), horizon - u * 0.035, u * 0.2, u * 0.11, colours.ridges[0], colours.snow[0]);
    ridge(c, random(23), horizon - u * 0.012, u * 0.12, u * 0.09, colours.ridges[1], colours.snow[1]);
    ridge(c, random(5), horizon, u * 0.055, u * 0.12, colours.ridges[2]);
    const tree = random(31);
    c.fillStyle = colours.trees;
    for (let x = 0; x < width; x += 5 + tree() * 9) {
      const clump = Math.sin(x / 170) + Math.sin(x / 61);
      const h = clump > -0.3 ? 12 + tree() * u * 0.035 : 4 + tree() * 7;
      c.beginPath();
      c.moveTo(x - h * 0.22, horizon + 1);
      c.lineTo(x, horizon - h);
      c.lineTo(x + h * 0.22, horizon + 1);
      c.fill();
    }
    if (scene) return; // the page draws its own houses on the shore
    const { x, k } = house();
    c.fillStyle = colours.house;
    c.beginPath();
    for (const [dx, dy] of [[-34, 0], [-34, -24], [-4, -48], [26, -24], [52, -24], [52, 0]]) c.lineTo(x + dx * k, horizon + dy * k);
    c.fill();
    c.shadowColor = "#ffc46b";
    c.shadowBlur = 22 * k;
    c.fillStyle = "#ffd089";
    c.fillRect(x - 14 * k, horizon - 22 * k, 9 * k, 13 * k);
    c.fillRect(x - 2 * k, horizon - 22 * k, 9 * k, 13 * k);
    c.fillRect(x + 32 * k, horizon - 18 * k, 9 * k, 8 * k);
  }

  function disc(x, y, r, fill) {
    cx.fillStyle = fill;
    cx.beginPath();
    cx.arc(x, y, r, 0, 2 * Math.PI);
    cx.fill();
  }

  function glow(x, y, inner, outer, rgb, alpha) {
    const halo = cx.createRadialGradient(x, y, inner, x, y, outer);
    halo.addColorStop(0, `rgb(${rgb} / ${alpha})`);
    halo.addColorStop(1, `rgb(${rgb} / 0)`);
    cx.fillStyle = halo;
    cx.fillRect(x - outer, y - outer, 2 * outer, 2 * outer);
  }

  function night(s) {
    tone = tone.map((v, i) => v + (aim[i] - v) * 0.08);
    const lights = tone.map(Math.round);
    for (const star of stars) {
      cx.globalAlpha = 0.25 + 0.6 * (0.5 + 0.5 * Math.sin(s * star.v + star.p));
      cx.fillStyle = "#dbe8ff";
      cx.fillRect(star.x, star.y, star.s, star.s);
    }
    cx.globalAlpha = 1;
    // on a phone, under the bar of the top and its buttons
    const x = width * (width > 700 ? 0.64 : 0.9), y = width > 700 ? height * (scene ? 0.05 : 0.075) : 110;
    const r = Math.max(14, Math.min(width, height) * 0.026);
    glow(x, y, r * 0.8, r * 6, "200 222 255", 0.2);
    disc(x, y, r, "#e8f1ff");
    for (const [dx, dy, d] of [[-0.3, -0.2, 0.22], [0.25, 0.1, 0.16], [-0.05, 0.42, 0.12]]) disc(x + dx * r, y + dy * r, d * r, "rgb(150 178 225 / .35)");

    // a shooting star every seven seconds
    const n = Math.floor(s / 7), phase = (s % 7) / 1.1;
    if (phase < 1 && s > 2) {
      const at = random(100 + n * 13);
      at();
      at();
      const length = Math.max(90, width * 0.09);
      const tx = width * (0.25 + 0.6 * at()) - phase * length * 2.4, ty = horizon * (0.05 + 0.24 * at()) + phase * length * 1.1;
      const tail = cx.createLinearGradient(tx, ty, tx + length, ty - length * 0.46);
      tail.addColorStop(0, `rgb(235 244 255 / ${0.9 * Math.sin(phase * Math.PI)})`);
      tail.addColorStop(1, "rgb(235 244 255 / 0)");
      cx.strokeStyle = tail;
      cx.lineWidth = 1.6;
      cx.beginPath();
      cx.moveTo(tx, ty);
      cx.lineTo(tx + length, ty - length * 0.46);
      cx.stroke();
    }

    const w = veil.width, base = horizon / height * veil.height;
    vx.clearRect(0, 0, w, veil.height);
    vx.globalCompositeOperation = "lighter";
    const curtains = [[0.52, 0.34, 0.11, lights, 0.34], [0.4, 0.3, -0.08, [108, 132, 255], 0.22], [0.64, 0.22, 0.15, lights, 0.2]];
    const step = 2;
    curtains.forEach(([level, tall, speed, c, alpha], i) => {
      for (let x = 0; x < w; x += step) {
        const p = (x / w) * 2 * Math.PI;
        const y = base * (level + 0.09 * Math.sin(p * 1.3 + s * speed + i * 2) + 0.05 * Math.sin(p * 3.1 - s * speed * 1.7));
        const length = base * tall * (0.55 + 0.45 * Math.sin(p * 2.2 + s * speed * 2 + i));
        const a = alpha * Math.max(0, 0.55 + 0.3 * Math.sin(p * 9 + s * 0.5 + i * 4) + 0.25 * Math.sin(p * 23 - s * 0.8));
        const fall = vx.createLinearGradient(0, y - length, 0, y + length * 0.16);
        fall.addColorStop(0, `rgb(${c.join(" ")} / 0)`);
        fall.addColorStop(0.82, `rgb(${c.join(" ")} / ${a})`);
        fall.addColorStop(1, `rgb(${c.join(" ")} / 0)`);
        vx.fillStyle = fall;
        vx.fillRect(x, y - length, step, length * 1.16);
      }
    });
    cx.drawImage(veil, 0, 0, width, height);
  }

  function dawn(s) {
    const x = width * (width > 700 ? 0.7 : 0.84), y = horizon * 0.3;
    const r = Math.max(18, Math.min(width, height) * 0.034);
    tone = tone.map((v, i) => v + (aim[i] - v) * 0.08);
    const tinted = Math.min(1, tone.reduce((sum, v, i) => sum + Math.abs(v - AURORA[i]), 0) / 60);
    if (tinted > 0.02) glow(width * 0.45, horizon * 0.35, 0, width * 0.55, tone.map(Math.round).join(" "), 0.3 * tinted);
    glow(x, y, r, r * 9, "255 214 170", 0.75);
    disc(x, y, r, "#fff6e4");
    // thin clouds that drift, and three birds far off
    const cloud = random(41);
    for (let i = 0; i < 7; i++) {
      const size = width * (0.08 + cloud() * 0.14), top = horizon * (0.08 + cloud() * 0.55), pace = 3 + cloud() * 6;
      const at = ((cloud() * (width + 2 * size) + s * pace) % (width + 2 * size)) - size;
      cx.fillStyle = "rgb(255 255 255 / .34)";
      for (const [dx, dy, wide, high] of [[0, 0, 1, 0.075], [0.22, -0.045, 0.55, 0.08], [-0.2, 0.035, 0.6, 0.05]]) {
        cx.beginPath();
        cx.ellipse(at + dx * size, top + dy * size, (wide * size) / 2, (high * size) / 2, 0, 0, 2 * Math.PI);
        cx.fill();
      }
    }
    cx.strokeStyle = "rgb(61 77 106 / .55)";
    cx.lineWidth = 1.3;
    for (let i = 0; i < 3; i++) {
      const bx = width * 0.5 + ((s * 14 + i * 34) % (width * 0.5 + 100)), by = horizon * 0.46 + i * 11 + Math.sin(s * 0.6 + i) * 6;
      const flap = 3 + Math.sin(s * 5 + i * 2) * 2;
      cx.beginPath();
      cx.moveTo(bx - 7, by - flap);
      cx.quadraticCurveTo(bx - 3, by - 1, bx, by);
      cx.quadraticCurveTo(bx + 3, by - 1, bx + 7, by - flap);
      cx.stroke();
    }
  }

  function water(s) {
    const lake = height - horizon;
    if (lake <= 0) return;
    cx.fillStyle = colours.water;
    cx.fillRect(0, horizon, width, lake);
    const step = 3;
    // the far shore and its sky, upside down, a line at a time
    const deep = Math.min(lake, 260);
    for (let y = 0; y + step <= deep; y += step) {
      const shift = Math.sin(y * 0.19 - s * 1.3) * (1 + y * 0.045);
      cx.globalAlpha = (day ? 0.4 : 0.5) * (1 - y / deep);
      cx.drawImage(mirror, 0, y * scale, mirror.width, step * scale, shift, horizon + y, width, step);
    }
    cx.globalAlpha = 1;
    for (let i = 0; i < 26; i++) {
      const y = horizon + 6 + ((i * 37) % Math.max(1, lake - 10));
      const x = ((i * 211 + s * (6 + (i % 5) * 3)) % (width + 200)) - 100;
      cx.fillStyle = `rgb(${colours.glint} / ${(day ? 0.35 : 0.05) + 0.05 * Math.sin(s + i)})`;
      cx.fillRect(x, y, 30 + (i % 7) * 14, 1);
    }
    const shade = cx.createLinearGradient(0, horizon, 0, height);
    shade.addColorStop(0, `rgb(${colours.shade} / 0)`);
    shade.addColorStop(1, `rgb(${colours.shade} / .85)`);
    cx.fillStyle = shade;
    cx.fillRect(0, horizon, width, lake);
  }

  function hearth(s) {
    const { x, k } = house();
    for (let i = 0; i < 7; i++) {
      const a = (s * 0.11 + i / 7) % 1;
      disc(x + 14 * k + Math.sin(a * 5 + i) * 5 * k + a * 26 * k, horizon - 44 * k - a * 70 * k, (3 + a * 11) * k,
        `rgb(${day ? "255 255 255" : "170 195 235"} / ${(day ? 0.5 : 0.2) * Math.sin(a * Math.PI)})`);
    }
    glow(x, horizon - 14 * k, 0, 90 * k, "255 190 100", 0.2 + 0.04 * Math.sin(s * 7) * Math.sin(s * 2.3));
  }

  function draw(t) {
    if (!width || !land) return;
    const s = t / 1000;
    const g = cx.createLinearGradient(0, 0, 0, horizon);
    g.addColorStop(0, colours.sky[0]);
    g.addColorStop(0.55, colours.sky[1]);
    g.addColorStop(1, colours.sky[2]);
    cx.fillStyle = g;
    cx.fillRect(0, 0, width, height);
    (day ? dawn : night)(s);
    cx.drawImage(land, 0, 0, width, height);
    if (!scene) hearth(s);
    water(s);
    if (scene) return;
    const { x, k } = house();
    for (let i = 0; i < 9; i++) {
      const y = horizon + 4 + i * i * 1.3, wide = (26 - i * 1.6) * k;
      if (y > height) break;
      cx.fillStyle = `rgb(255 196 112 / ${0.34 * (1 - i / 9)})`;
      cx.fillRect(x - wide / 2 + Math.sin(s * 1.7 + i * 1.9) * 4 * k, y, wide, 1.4);
    }
  }

  function measure() {
    width = sky.clientWidth;
    height = sky.clientHeight;
    day = root.dataset.theme === "light";
    colours = day ? DAWN : NIGHT;
    if (!width || !height) return; // hidden: more contrast asked for, a page printed, the activity on a TV
    horizon = Math.round(scene ? mark.offsetTop : height * 0.83);
    scale = Math.min(window.devicePixelRatio || 1, 1.25, 1600 / width) * (level ? 0.6 : 1);
    canvas.width = Math.round(width * scale);
    canvas.height = Math.round(height * scale);
    cx.setTransform(scale, 0, 0, scale, 0, 0);
    veil.width = Math.ceil(Math.min(width, 2100) / 6);
    veil.height = Math.ceil(height / 6);
    const r = random(7);
    stars = Array.from({ length: Math.min(420, Math.round((width * horizon) / 6000)) }, () => ({ x: r() * width, y: r() * horizon * 0.82, s: 0.5 + r() * r() * 1.6, p: r() * 7, v: 0.4 + r() }));
    paintLand();
    paintMirror();
  }

  // -- the pace: 25 a second; on a machine that does not follow, 6 coarser ones, then the picture holds still ----------
  // The sign that it does not follow is the browser's own frames coming late: what it takes to put a canvas on the
  // screen is not seen from here.
  let frame = 0, drawn = 0, seen = 0, clock = 0, gap = 16, since = 0;
  function slower() {
    level += 1;
    gap = 16;
    since = 0;
    root.classList.add("calm"); // the frosted glass of the menu goes
    if (level === 1) measure();
    else stop(); // the last picture stays
  }
  function run(now) {
    frame = requestAnimationFrame(run);
    if (seen) {
      gap += (Math.min(now - seen, 250) - gap) * 0.05;
      since += now - seen;
    }
    seen = now;
    if (since > 2000 && gap > 45) return slower(); // not the first moments, while a page still loads
    if (now - drawn < (level ? 160 : 40)) return;
    clock += Math.min(now - (drawn || now), 250); // the time of the picture stops when the drawing does
    drawn = now;
    draw(clock);
  }
  function stop() {
    cancelAnimationFrame(frame);
    frame = 0;
    drawn = seen = since = 0;
  }
  function go() {
    stop();
    draw(clock);
    if (!still.matches && !document.hidden && level < 2) frame = requestAnimationFrame(run);
  }
  const redraw = () => {
    measure();
    go();
  };
  window.addEventListener("lb-tone", (e) => {
    aim = e.detail || AURORA;
    if (frame) return; // the next pictures drift to it
    tone = aim;
    draw(clock);
  });
  document.addEventListener("visibilitychange", go);
  still.addEventListener("change", go);
  new MutationObserver(redraw).observe(root, { attributes: true, attributeFilter: ["data-theme"] });
  let size = "";
  new ResizeObserver(() => {
    const now = `${sky.clientWidth}x${sky.clientHeight}x${mark.offsetTop}`;
    if (now === size) return;
    size = now;
    redraw();
  }).observe(sky);
})();
