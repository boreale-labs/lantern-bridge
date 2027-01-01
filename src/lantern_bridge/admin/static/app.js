// The pages' behaviour, all of it optional: without this script every form still works.
// Logs: follow the stream, pause, search. Pairings: the tab shows how
// many wait. Everywhere: a confirmation dialog, a toast for what was saved, copy buttons, a password reveal.
(() => {
  const say = (name) => document.body.dataset[name] || "";
  let toast = () => {};
  let ask = () => Promise.resolve(true);
  const get = () => fetch("/admin/api/state", { credentials: "same-origin" }).then((r) => (r.ok ? r.json() : Promise.reject(r.status)));

  // Import: a chosen file fills the text box beside it (the file never leaves the browser until it is sent).
  document.addEventListener("change", (e) => {
    const input = e.target;
    if (!input.matches || !input.matches("input[type=file][data-fill]") || !input.files[0]) return;
    const box = document.getElementById(input.dataset.fill);
    input.files[0].text().then((text) => { if (box) box.value = text; }).catch(() => {});
  });

  // An icon that did not come leaves the letters behind it.
  const missing = (image) => { if (image.matches && image.matches(".cover img")) image.remove(); };
  document.addEventListener("error", (e) => missing(e.target), true);
  for (const image of document.querySelectorAll(".cover img")) if (image.complete && !image.naturalWidth && image.src && image.loading !== "lazy") missing(image);

  // The server's logo: drawn again as a square PNG of at most 512 pixels and 256 KiB, which drops what the file says of
  // its place and date, then put in the form as base64. The server checks it again.
  const logo = document.querySelector("input[data-logo]");
  if (logo) {
    const form = logo.closest("form");  // the file itself is never sent
    const pick = (name) => form.querySelector(`[data-logo-${name}]`);
    const square = (image, side) => {
      const canvas = document.createElement("canvas");
      canvas.width = canvas.height = side;
      const scale = side / Math.max(image.width, image.height);
      const [w, h] = [Math.max(1, image.width * scale), Math.max(1, image.height * scale)];
      const pen = canvas.getContext("2d");
      pen.imageSmoothingQuality = "high";
      pen.drawImage(image, (side - w) / 2, (side - h) / 2, w, h);
      return canvas;
    };
    const hold = (on) => { for (const b of form.querySelectorAll("button")) b.disabled = on; };  // no logo that is not ready
    const changed = () => logo.dispatchEvent(new Event("input", { bubbles: true }));
    const tile = pick("tile");
    const before = form.querySelector("[name=icon]:checked");
    let turn = 0;
    pick("field").hidden = false;
    logo.addEventListener("change", async () => {
      const mine = (turn += 1);
      const [fresh, data, problem] = [pick("new"), pick("data"), pick("error")];
      data.value = "";
      problem.hidden = true;
      tile.hidden = true;
      if (tile.querySelector("input").checked && before) before.checked = true;
      if (!logo.files[0]) { hold(false); changed(); return; }
      hold(true);
      try {
        const image = await createImageBitmap(logo.files[0]);
        const largest = Math.min(512, Math.max(64, image.width, image.height));
        let url = "";
        for (const side of [largest, 384, 256, 192].filter((n) => n <= largest)) {
          url = square(image, side).toDataURL("image/png").split(",")[1];
          if (url.length * 0.75 <= 256 * 1024) break;
        }
        if (mine !== turn) return;
        data.value = url;
        const pen = fresh.getContext("2d");
        pen.clearRect(0, 0, fresh.width, fresh.height);
        pen.drawImage(square(image, fresh.width), 0, 0);
        tile.hidden = false;
        tile.querySelector("input").checked = true;
      } catch {
        if (mine !== turn) return;
        problem.textContent = logo.dataset.failed;
        problem.hidden = false;
      }
      hold(false);
      changed();
    });
  }

  // An account that agreed says which messages it saw: those whose first and last lines were both on the screen.
  const told = document.querySelector("[data-views]");
  if (told && "IntersectionObserver" in window) {
    let ready = [], timer = 0;
    const tell = () => {
      const body = new URLSearchParams({ csrf: told.dataset.views, ids: ready.join(",") });
      ready = [];
      fetch("/account/messages/seen", { method: "POST", credentials: "same-origin", keepalive: true, body }).catch(() => {});
    };
    const left = new Map();
    const eye = new IntersectionObserver((entries) => {
      for (const { isIntersecting, target } of entries) {
        if (!isIntersecting) continue;
        eye.unobserve(target);
        const item = target.closest("[data-seen]"), rest = left.get(item) - 1;
        left.set(item, rest);
        if (rest) continue;
        ready.push(item.dataset.seen);
        clearTimeout(timer);
        timer = setTimeout(tell, 400);
      }
    });
    for (const item of told.querySelectorAll("[data-seen]")) {
      const text = item.querySelector(".body"), ends = [document.createElement("i"), document.createElement("i")];
      for (const end of ends) { end.className = "end"; end.setAttribute("aria-hidden", "true"); }
      text.before(ends[0]);
      text.after(ends[1]);
      left.set(item, 2);
      for (const end of ends) eye.observe(end);
    }
    addEventListener("pagehide", () => { if (ready.length) { clearTimeout(timer); tell(); } });
  }

  // A first-access link carries its code after the "#", which no browser sends: the page puts it in the form, and takes
  // it off the address, so that it stays neither in the history nor on the screen.
  const linked = document.querySelector("input[data-from-hash]");
  if (linked && location.hash.length > 1) {
    linked.value = location.hash.slice(1).replace(/[^0-9A-Za-z-]/g, "");
    history.replaceState(null, "", location.pathname);
  }

  // -- motion: numbers count, bars glide, a changed value lights up once; nothing moves for who asked for less ------
  const calm = !!(window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches);
  const tween = (el, from, to, step, ms = 650) => {
    const id = (el.lbTween || 0) + 1;
    el.lbTween = id;
    if (calm || from === to || !Number.isFinite(from)) return step(to, true);
    const start = performance.now();
    const frame = (now) => {
      if (el.lbTween !== id) return; // a newer value took over
      const t = Math.min(1, (now - start) / ms);
      step(from + (to - from) * (1 - (1 - t) ** 3), t === 1);
      if (t < 1) requestAnimationFrame(frame);
    };
    requestAnimationFrame(frame);
  };
  const flash = (el, name = "flash") => {
    if (calm) return;
    el.classList.remove(name);
    void el.offsetWidth; // the animation starts again
    el.classList.add(name);
  };
  const WHOLE = /^\d+$/;
  const count = (el, text) => {
    const old = el.textContent;
    if (old === text) return;
    if (WHOLE.test(old) && WHOLE.test(text)) tween(el, Number(old), Number(text), (v, end) => { el.textContent = end ? text : String(Math.round(v)); });
    else el.textContent = text;
    flash(el, "pop");
  };
  const glide = (bar, max, value) => {
    const from = Number(bar.value);
    bar.max = max;
    tween(bar, from, value, (v) => { bar.value = v; });
  };

  // -- the live state under the bridge's name: every stream says whether it is up; one down reads "reconnecting…" -------
  const status = (() => {
    const places = document.querySelectorAll("[data-livestate]");
    const down = new Set();
    let seen = false;
    const show = () => {
      if (!places.length || !seen) return;
      const up = down.size === 0;
      document.body.toggleAttribute("data-down", !up);
      for (const el of places) {
        const text = up ? el.dataset.on : el.dataset.off;
        el.hidden = false;
        el.classList.toggle("down", !up);
        el.title = text;
        el.setAttribute("aria-label", text);
        el.querySelector(".txt").textContent = text;
      }
    };
    window.addEventListener("offline", () => { down.add("network"); show(); });
    window.addEventListener("online", () => { down.delete("network"); show(); });
    return (key, up) => {
      seen = true;
      if (up) down.delete(key); else down.add(key);
      show();
    };
  })();
  // One server-sent stream per followed address: the server sends the body when it changes. Without
  // EventSource (or when the stream cannot open) the same address is asked again every two seconds, as a person's own is.
  // What it returns stops it.
  const follow = (url, apply, every = 2000) => {
    let timer = 0, source = null;
    const stop = () => { clearInterval(timer); if (source) source.close(); status(url, true); };
    const poll = () => {
      if (timer) return;
      timer = setInterval(() => {
        if (document.hidden) return;
        fetch(url, { credentials: "same-origin" })
          .then((r) => (r.ok && !r.redirected ? r.text() : Promise.reject(r.status))) // redirected: to the sign-in page
          .then((text) => { status(url, true); apply(text); })
          .catch(() => status(url, false));
      }, every);
    };
    if (!window.EventSource || !url.startsWith("/admin/")) { poll(); return stop; } // a person's own pages have no stream
    source = new EventSource(`/admin/live?u=${encodeURIComponent(url)}`);
    source.onopen = () => status(url, true);
    source.onmessage = (e) => { status(url, true); try { apply(JSON.parse(e.data)); } catch (_) { /* a broken line is skipped */ } };
    source.onerror = () => { status(url, false); if (source.readyState === EventSource.CLOSED) { source.close(); poll(); } };
    return stop;
  };

  // -- Convert…: the result's expected size follows the level and the mode ---------------------------------------
  for (const form of document.querySelectorAll("form[data-estimates]")) {
    let table = {};
    try { table = JSON.parse(form.dataset.estimates); } catch (_) { continue; }
    const text = form.querySelector("[data-estimate]"), note = form.querySelector("[data-estimate-note]");
    const refresh = () => {
      const level = form.elements.level ? form.elements.level.value : "", mode = form.elements.mode ? form.elements.mode.value : "";
      const found = table[level ? `${level}:${mode}` : "-"];
      if (!found || !text) return;
      text.textContent = found.text;
      if (note) note.textContent = found.measured ? note.parentElement.dataset.noteMeasured : note.parentElement.dataset.noteTypical;
    };
    form.addEventListener("change", refresh);
  }

  // -- the dots of the menu: where something needs a look, or is going on --------------------------------------
  const dots = (badges) => {
    for (const el of document.querySelectorAll("[data-badge]")) {
      const held = el.dataset.badge.split(" ").map((key) => badges[key]).filter(Boolean); // an entry sums its pages
      el.hidden = !held.length;
      if (!held.length) continue;
      const n = held.reduce((sum, b) => sum + b.n, 0);
      el.textContent = n > 99 ? "99+" : String(n);
      el.className = `dot ${["bad", "wait", "info"].find((level) => held.some((b) => b.level === level))}`;
    }
    tab(badges);
  };
  // The tab itself says so: "(2)" in front of the title when something needs a look, and a coloured dot on the
  // icon (red: broken, amber: worth a look, blue: going on), so that it shows from another tab too.
  const baseTitle = document.title;
  const icon = document.querySelector("link[rel=icon]");
  const plain = icon ? icon.href : "";
  let drawn = "";
  const tab = (badges) => {
    const list = Object.entries(badges);
    const look = list.filter(([, b]) => b.level !== "info").reduce((n, [, b]) => n + b.n, 0);
    document.title = look ? `(${look}) ${baseTitle}` : baseTitle;
    const level = list.some(([, b]) => b.level === "bad") ? "bad" : list.some(([, b]) => b.level === "wait") ? "wait" : list.length ? "info" : "";
    if (!icon || level === drawn) return;
    drawn = level;
    // Drawn by the server: the pages' policy takes images from here only, never a data: address
    icon.href = level ? `/admin/static/bridge-${level}.svg` : plain;
  };
  // What shows up while the page is open is said where the eyes are: a toast, once, when a count grows.
  const announce = (badges, was) => {
    for (const key of ["overview", "pairings", "messages", "sources", "tasks"]) {
      if (document.querySelector(`[data-tells="${key}"]`)) continue; // the page shows it itself, in the middle
      const now = badges[key], text = say(`t${key[0].toUpperCase()}${key.slice(1)}`);
      if (now && now.level !== "info" && text && (!was[key] || now.n > was[key].n || was[key].level === "info")) toast(text, now.level === "bad" ? "bad" : "wait", `/admin/${key === "overview" ? "" : key === "tasks" ? "tasks" : key}`);
    }
  };
  const store = (key, value) => { try { if (value === null) localStorage.removeItem(key); else if (value !== undefined) localStorage.setItem(key, value); return localStorage.getItem(key); } catch (_) { return null; } };
  // What the alerts of before "My notifications" kept in the browser. This line goes with the first release after 0.1.0.
  for (const key of ["lb-alerts", "lb-alert-texts"]) store(key, null);
  // The maintenance, at the top of the page: asked for again when it began, changed or ended somewhere else. On its own page
  // the form changed too: the page is loaded again, unless something was typed there.
  const works = document.querySelector("[data-bar]");
  const maintenance = (mark) => {
    if (!works || works.dataset.bar === mark) return;
    const form = document.querySelector("form[data-maintenance]");
    if (form && !form.classList.contains("dirty")) { go(); location.replace(location.pathname); return; }
    works.dataset.bar = mark;
    fetch(`/admin/maintenance/bar${form ? "?own" : ""}`, { credentials: "same-origin" })
      .then((r) => (r.ok && !r.redirected ? r.text() : Promise.reject(r.status)))
      .then((html) => {
        works.innerHTML = html;
        moments(works);
        for (const back of works.querySelectorAll("[data-here]")) back.value = location.pathname;
      })
      .catch(() => { works.dataset.bar = "?"; }); // asked again at the next word of the server
  };
  let before = null;
  const notify = (badges) => {
    if (before !== null) announce(badges, before);
    before = badges;
  };
  if ("serviceWorker" in navigator && location.pathname.startsWith("/admin")) navigator.serviceWorker.register("/admin/sw.js", { scope: "/admin/" }).catch(() => {});
  if (document.querySelector("[data-badge]")) {
    follow("/admin/api/badges", (text) => { try { const { bar = "", ...found } = typeof text === "string" ? JSON.parse(text) : text; dots(found); notify(found); maintenance(bar); } catch (_) { /* skipped */ } });
  }

  // -- tables: on a narrow screen each row becomes a card, so every cell carries its column's name; a `list` says by
  // itself which of its cells need theirs --------------------------------------------------------------------------
  const labelTables = (root) => {
    for (const table of root.querySelectorAll("table:not(.list)")) {
      const heads = [...table.querySelectorAll("thead tr:first-child > *")].map((th) => th.textContent.trim());
      for (const row of table.querySelectorAll("tbody tr")) {
        [...row.children].forEach((td, i) => { if (heads[i] && td.colSpan === 1) td.dataset.label = heads[i]; });
      }
    }
  };
  labelTables(document);

  // -- moments, in the reader's zone: "3 min ago" for a day, then "yesterday, 14:03", then the date and the time; the
  // whole of it, with the zone, stays in the tooltip. A time of the day, a day and a date are only written again ------
  const moments = (() => {
    const lang = document.documentElement.lang || "en";
    const write = (options) => { const f = new Intl.DateTimeFormat(lang, options); return (d) => f.format(d); };
    const relative = new Intl.RelativeTimeFormat(lang, { numeric: "auto", style: "short" });
    const whole = write({ dateStyle: "full", timeStyle: "long" });
    // Twelve hours are read "5:02 PM", twenty-four "05:02", one under the other in a list.
    const digits = new Intl.DateTimeFormat(lang, { hour: "numeric" }).resolvedOptions().hour12 ? "numeric" : "2-digit";
    const hour = write({ hour: digits, minute: "2-digit" });
    const clock = write({ hour: digits, minute: "2-digit", second: "2-digit" });
    const near = write({ day: "numeric", month: "short", hour: digits, minute: "2-digit" });
    const far = write({ day: "numeric", month: "short", year: "numeric", hour: digits, minute: "2-digit" });
    const date = write({ day: "numeric", month: "short", year: "numeric" });
    const brief = write({ day: "numeric", month: "short" });
    const long = write({ weekday: "long", day: "numeric", month: "long" });
    const longer = write({ weekday: "long", day: "numeric", month: "long", year: "numeric" });
    const midnight = (d) => new Date(d.getFullYear(), d.getMonth(), d.getDate());
    const days = (d) => Math.round((midnight(d) - midnight(new Date())) / 86400000);
    const thisYear = (d) => d.getFullYear() === new Date().getFullYear();
    const ago = (d) => {
      const seconds = (d - Date.now()) / 1000, far_ = Math.abs(seconds);
      if (far_ < 60) return relative.format(Math.trunc(seconds), "second");
      if (far_ < 3600) return relative.format(Math.trunc(seconds / 60), "minute");
      if (seconds >= 3600 && days(d) < 2) return `${relative.format(days(d), "day")}, ${hour(d)}`; // to come: the time itself
      if (far_ < 86400) return relative.format(Math.trunc(seconds / 3600), "hour");
      if (Math.abs(days(d)) === 1) return `${relative.format(days(d), "day")}, ${hour(d)}`;
      return thisYear(d) ? near(d) : far(d);
    };
    const due = (d) => (Math.abs(d - Date.now()) < 72000000 ? hour(d) : ago(d)); // words.due
    const day = (d) => {
      const text = Math.abs(days(d)) < 2 ? relative.format(days(d), "day") : thisYear(d) ? long(d) : longer(d);
      return text.charAt(0).toLocaleUpperCase(lang) + text.slice(1);
    };
    // A journal is cut in days: the days of the reader, which are not the server's.
    const cut = (list) => {
      for (const head of list.querySelectorAll(":scope > .day")) head.remove();
      let last = "";
      for (const row of [...list.children]) {
        const at = row.querySelector("time[datetime]");
        const d = at && new Date(at.getAttribute("datetime"));
        if (!d || Number.isNaN(+d) || midnight(d).toDateString() === last) continue;
        last = midnight(d).toDateString();
        const head = document.createElement("li"), title = document.createElement("h3");
        head.className = "day";
        title.textContent = day(d);
        head.append(title);
        row.before(head);
      }
    };
    return (root) => {
      for (const list of root.querySelectorAll(".timeline")) cut(list);
      for (const el of root.querySelectorAll("time[datetime]")) {
        const said = el.getAttribute("datetime");
        if (el.className === "date" || el.className === "tickday") { // a day of the calendar, the same one everywhere
          const [y, m, d] = said.split("-").map(Number);
          if (d) el.textContent = (el.className === "date" ? date : brief)(new Date(y, m - 1, d));
          continue;
        }
        const d = new Date(said);
        if (Number.isNaN(+d)) continue;
        const text = { ago, clock, hour, day, due }[el.className];
        if (!text) continue;
        const now = text(d);
        if (el.textContent !== now) el.textContent = now;
        if (!el.title && el.className !== "day") el.title = whole(d);
      }
      for (const el of root.querySelectorAll("text[data-day]")) { // a week under a bar of a drawing
        const [y, m, d] = el.dataset.day.split("-").map(Number);
        el.textContent = brief(new Date(y, m - 1, d));
      }
      for (const el of root.querySelectorAll("title[data-at]")) { // a bar of a chart: the hour it stands for comes first
        const at = new Date(el.dataset.at);
        el.textContent = ("dated" in el.dataset ? whole(at) : hour(at)) + el.textContent.slice(el.textContent.indexOf(" · "));
      }
    };
  })();
  moments(document);
  setInterval(() => { if (!document.hidden) moments(document); }, 30000);

  // -- blocks that follow the server: their HTML arrives when it changes ------------------------------------
  // The new HTML takes the block's place; what changed in it is shown: a cell or a figure lights up once, a
  // number counts to its new value, a bar glides, a row that was not there slides in.
  // The two rates of the activity page are drawn as they come: one sample each time the block changes, kept for
  // the last two minutes (and across pages of the tab), drawn as a line under the tile.
  const WINDOW = 120000;
  let samples = [];
  try { samples = JSON.parse(sessionStorage.getItem("lb-samples") || "[]"); } catch (_) { /* none */ }
  const sparks = (root) => {
    const holder = root.querySelector("[data-sample]");
    if (!holder) return;
    const now = Date.now();
    const [bytes, requests] = holder.dataset.sample.split(",").map(Number);
    if (!samples.length && holder.dataset.seed) {
      // the bridge remembers the last minute: the curve starts with it instead of empty
      samples = holder.dataset.seed.split(";").filter(Boolean).map((p) => { const [t, b, r] = p.split(":").map(Number); return [t * 1000, b, r]; });
    }
    samples = samples.filter((s) => now - s[0] <= WINDOW);
    if (!samples.length || now - samples[samples.length - 1][0] > 400) samples.push([now, bytes, requests]);
    try { sessionStorage.setItem("lb-samples", JSON.stringify(samples)); } catch (_) { /* skipped */ }
    for (const svg of root.querySelectorAll("svg[data-spark]")) {
      const k = Number(svg.dataset.spark) + 1;
      const top = Math.max(1, ...samples.map((s) => s[k]));
      const point = (s) => `${(((s[0] - (now - WINDOW)) / WINDOW) * 120).toFixed(1)},${(26 - (s[k] / top) * 24).toFixed(1)}`;
      const last = samples[samples.length - 1];
      const line = samples.map(point).join(" L") + ` L120,${(26 - (last[k] / top) * 24).toFixed(1)}`;
      svg.querySelector(".line").setAttribute("d", `M${line}`);
      svg.querySelector(".fill").setAttribute("d", `M${line} L120,28 L${point(samples[0]).split(",")[0]},28Z`);
    }
  };
  const PICK = "td, .tile .n, .pill, .state .value, progress";
  const swap = (live, html) => {
    const next = document.createElement("div");
    next.innerHTML = html;
    moments(next);
    const was = [...live.querySelectorAll(PICK)], now = [...next.querySelectorAll(PICK)];
    const ROWS = "tbody tr, .timeline .ev, .todo li";
    const rows = new Set([...live.querySelectorAll(ROWS)].map((tr) => tr.textContent.trim()));
    const changes = [];
    if (was.length === now.length && live.querySelectorAll(ROWS).length === next.querySelectorAll(ROWS).length) {
      now.forEach((el, i) => {
        const old = was[i];
        if (el.tagName === "PROGRESS") { if (old.tagName === "PROGRESS") changes.push(["bar", el, Number(old.value)]); return; }
        if (el.querySelector(PICK) || el.querySelector("time.ago")) return; // its parts speak for it; a moment ages by itself
        const before = old.textContent.trim(), after = el.textContent.trim();
        if (before !== after) changes.push([el.matches(".tile .n") ? "count" : "flash", el, before]);
      });
    }
    for (const open of live.querySelectorAll("details[open][id]")) { const same = next.querySelector(`#${CSS.escape(open.id)}`); if (same) same.open = true; }
    live.replaceChildren(...next.childNodes);
    sparks(live);
    for (const [kind, el, before] of changes) {
      if (kind === "bar") { const to = Number(el.value); el.value = before; glide(el, Number(el.max), to); }
      else if (kind === "count") { const text = el.textContent; el.textContent = before; count(el, text); }
      else flash(el);
    }
    if (!changes.length && rows.size) {
      for (const tr of live.querySelectorAll(ROWS)) if (!rows.has(tr.textContent.trim())) flash(tr, "enter");
    }
  };
  // A block in parts (the top of the home page): only those that changed are, and a cover on the bridge goes on from where
  // it was, at a steady pace, until the next word of the server. Nothing glides for who asked for less motion.
  const written = new WeakMap(); // a part, as the server wrote it: the moments in it are then read by the clock
  const parts = (live, html) => {
    const next = document.createElement("div");
    next.innerHTML = html;
    const fresh = [...next.querySelectorAll("[data-part]")];
    for (const el of fresh) written.set(el, el.outerHTML);
    moments(next);
    const old = new Map([...live.querySelectorAll("[data-part]")].map((el) => [el.dataset.part, el]));
    let last = null;
    for (const el of fresh) {
      const was = old.get(el.dataset.part);
      old.delete(el.dataset.part);
      if (el.dataset.part === "frame") { if (was.className !== el.className) was.className = el.className; continue; }
      if (!was) { last.after(el); last = el; continue; }
      last = was;
      if (written.get(was) === written.get(el)) continue;
      if (el.dataset.load === undefined) { was.replaceWith(el); last = el; continue; }
      const by = (Number(was.dataset.load) - Number(el.dataset.load)) * was.clientWidth / was.viewBox.baseVal.width;
      was.dataset.load = el.dataset.load;
      was.firstElementChild.setAttribute("transform", el.firstElementChild.getAttribute("transform"));
      const texts = [...was.querySelectorAll(".b-text")];
      el.querySelectorAll(".b-text").forEach((text, i) => { if (texts[i]) texts[i].replaceWith(text); });
      written.set(was, written.get(el));
      if (by && !calm) was.animate([{ translate: `${by}px` }, { translate: "0px" }], { duration: 1200, easing: "linear" });
    }
    for (const gone of old.values()) gone.remove();
  };
  // Every block under `root` that follows the server; what is returned lets go of them, before they leave the page.
  // A block is not changed under a click or a keyboard: what came meanwhile is shown when they leave. A heading or a line
  // the reader was taken to, or a button that only copies, holds nothing back; a box open in it does, or a form that was changed, wherever the keyboard is.
  const passive = (el) => el.matches("h2, li[id], [data-copy-text]");
  const typed = (el) => el.type === "checkbox" ? el.checked !== el.defaultChecked : el.value !== el.defaultValue;
  const boxed = (live) => live.querySelector(".askbox:popover-open") !== null || [...live.querySelectorAll("details[open] input:not([type=hidden])")].some(typed);
  const put = (live, html) => {
    if (document.querySelector("dialog[open]")) return; // nor while a question about one of its buttons is open
    const asked = live.querySelectorAll(".pairing").length;
    if (live.dataset.parts === undefined) swap(live, html); else parts(live, html);
    live.dataset.html = html;
    labelTables(live);
    const now = live.querySelector("[data-said]"), says = live.parentElement.querySelector("[data-says]");
    if (says && now && says.textContent !== now.textContent.trim()) says.textContent = now.textContent.trim();
    const asks = live.querySelectorAll(".pairing");
    if (asks.length > asked) asks[asks.length - 1].scrollIntoView({ block: "nearest" });
  };
  const listen = (root) => [...root.querySelectorAll("[data-live]")].filter((live) => live.dataset.live.startsWith("/")).map((live) => {
    let later = null;
    live.addEventListener("focusout", () => setTimeout(() => { // a click has its answer first
      if (later === null || live.contains(document.activeElement) || boxed(live)) return;
      const html = later;
      later = null;
      put(live, html);
    }, 300));
    return follow(live.dataset.live, (html) => {
      if (document.hidden || html === live.dataset.html) return;
      const at = live.contains(document.activeElement) ? document.activeElement : null;
      if ((at && !passive(at)) || boxed(live)) { later = html; return; }
      later = null;
      put(live, html);
      const next = at && (at.matches("li") ? document.getElementById(at.id) : live.querySelector("[data-copy-text], [aria-current] h2[tabindex]"));
      if (next) next.focus({ preventScroll: true });
    }, Number(live.dataset.every || 2) * 1000); // what is looked at every 30 seconds need not be asked for at every one
  });
  const followed = new Map([...document.querySelectorAll("#results")].map((el) => [el, listen(el)]));
  for (const live of document.querySelectorAll("[data-live]")) {
    if (!live.closest("#results") && live.dataset.live.startsWith("/")) listen({ querySelectorAll: () => [live] });
  }

  document.documentElement.classList.add("js");

  // -- a row of tabs scrolls sideways on a narrow screen: the current page is brought into view -------------
  for (const here of document.querySelectorAll(".tabs a[aria-current]")) {
    const row = here.parentElement;
    row.scrollLeft = here.offsetLeft - row.offsetLeft - (row.clientWidth - here.offsetWidth) / 2;
  }
  for (const row of document.querySelectorAll(".tabs")) {  // it fades on the side where there is more to see
    const fade = () => {
      row.toggleAttribute("data-more", row.scrollLeft + row.clientWidth < row.scrollWidth - 2);
      row.toggleAttribute("data-before", row.scrollLeft > 2);
    };
    row.addEventListener("scroll", fade, { passive: true });
    addEventListener("resize", fade);
    fade();
  }

  // -- between a phone and a wide window the menu keeps its icons only: the name shows on hover --------------------
  for (const link of document.querySelectorAll(".side li a")) {
    const name = link.querySelector("span:not(.dot)");
    if (name) link.title = name.textContent;
  }

  // -- the menu of a phone is a popover: on a wide screen it is always there, so a window that grows closes it ---
  const menu = document.getElementById("menu");
  if (menu && menu.hidePopover) {
    window.matchMedia("(min-width: 43.75rem)").addEventListener("change", (e) => { if (e.matches && menu.matches(":popover-open")) menu.hidePopover(); });
  }

  // -- a box that answers a game request is a popover, which works without this: the keyboard stays in it ------
  document.addEventListener("keydown", (e) => {
    const box = e.key === "Tab" && document.querySelector(".askbox:popover-open");
    if (!box) return;
    const stops = [...box.querySelectorAll("a[href], button, textarea")], here = stops.indexOf(document.activeElement);
    if (here > (e.shiftKey ? 0 : -1) && here < stops.length - (e.shiftKey ? 0 : 1)) return;
    e.preventDefault();
    stops[e.shiftKey ? stops.length - 1 : 0].focus();
  });

  // -- "Add a source": each kind has its own fields ------------------------------------------------------
  const kind = document.querySelector("select[data-kind]");
  if (kind) {
    const where = kind.form.elements.where;
    const adjust = () => {
      for (const el of kind.form.querySelectorAll("[data-only]")) {
        const off = !el.dataset.only.split(" ").includes(kind.value);
        el.hidden = off;
        for (const input of el.querySelectorAll("input")) input.disabled = off;
      }
      const ph = { folder: "phFolder", romm: "phRomm", lantern: "phLantern", s3: "phS3", webdav: "phWebdav", sftp: "phSftp" };
      where.placeholder = where.dataset[ph[kind.value] || "phShop"];
    };
    kind.addEventListener("change", adjust);
    adjust();
  }

  // -- filters apply as they change (the search waits for a pause in the typing) ------------------------------------
  // A form that names its results (`data-results`) changes them in place, and the address with them, so the typing goes
  // on; another one loads the page again and gives the search its focus back.
  let listed = location.search;
  const wait = (yes) => { for (const list of document.querySelectorAll(".shelf, main .scroll")) if (yes) list.setAttribute("aria-busy", "true"); else list.removeAttribute("aria-busy"); };
  const inPlace = (form, results) => {
    const said = document.createElement("p");
    let asked = null;
    said.className = "unseen";
    said.setAttribute("role", "status");
    results.after(said);
    form.addEventListener("submit", (e) => {
      e.preventDefault();
      const fields = [...new FormData(form)].filter(([name, value]) => value && !(name === "sort" && value === form.elements.sort.dataset.default));
      const query = new URLSearchParams(fields).toString();
      const url = new URL(form.action).pathname + (query ? `?${query}` : "");
      if (asked) asked.abort();
      asked = new AbortController();
      wait(true);
      fetch(url, { credentials: "same-origin", signal: asked.signal }).then((r) => (r.ok && !r.redirected ? r.text() : Promise.reject(r.status))).then((html) => {
        const next = new DOMParser().parseFromString(html, "text/html").getElementById(results.id);
        if (!next) throw new Error("no list");
        for (const stop of followed.get(results) || []) stop();
        moments(next);
        labelTables(next);
        results.replaceChildren(...next.childNodes);
        followed.set(results, listen(results));
        // the first search leaves the page as it was one step back; the next ones change that same step
        if (history.state && history.state.search) history.replaceState({ search: true }, "", url); else history.pushState({ search: true }, "", url);
        listed = location.search;
        const count = results.querySelector("[role=status]");
        said.textContent = count ? count.textContent.trim() : "";
      }).catch((error) => {
        if (error.name === "AbortError") return;
        if (error !== 503 && !(error instanceof TypeError)) { location.assign(url); return; } // signed out, or another page
        wait(false); // the server is away: the list stays, and so does what was typed
        toast(form.dataset.lost, "bad");
      });
    });
  };
  // back from a search: the list as it was, with its box and its figures; a step to a part of the page (`#main`) is not one
  addEventListener("popstate", () => { if (location.search !== listed) location.reload(); });
  for (const form of document.querySelectorAll("form[data-autosubmit]")) {
    let timer = 0;
    const box = form.querySelector("input[type=search]");
    const results = form.dataset.results && document.getElementById(form.dataset.results);
    if (results) inPlace(form, results);
    else {
      // the list under the filters is greyed and shimmers until the next page comes
      form.addEventListener("submit", () => {
        wait(true);
        try { if (document.activeElement === box) sessionStorage.setItem("lb-typing", location.pathname); } catch (_) { /* skipped */ }
      });
      try {
        if (box && sessionStorage.getItem("lb-typing") === location.pathname) { box.focus({ preventScroll: true }); box.setSelectionRange(box.value.length, box.value.length); }
        sessionStorage.removeItem("lb-typing");
      } catch (_) { /* skipped */ }
    }
    const send = () => { clearTimeout(timer); form.requestSubmit(); };
    form.addEventListener("change", (e) => { if (e.target !== box) send(); });
    form.addEventListener("input", (e) => {
      if (e.target !== box) return;
      clearTimeout(timer);
      timer = setTimeout(send, 350);
    });
  }

  // -- a list whose rows can be ticked: the bar says how many, and does something to them (`_list.html`, `group`) --------
  // The bar is looked for each time: a search changes the list in place, and the bar with it.
  {
    const bar = () => document.querySelector("[data-bulk]");
    const picks = () => [...document.querySelectorAll("input[data-pick]")];
    const sync = (every = false) => {
      const [bulk, all] = [bar(), document.querySelector("[data-pick-all]")];
      if (!bulk) return;
      const ids = picks().filter((b) => b.checked).map((b) => b.value);
      const [fields, more, take] = [bulk.elements, bulk.querySelector("[data-everything]"), bulk.querySelector("[data-export]")];
      const total = Number(bulk.dataset.total || 0);
      every = every && total > ids.length; // the rows of the other pages too: the server finds them again
      bulk.hidden = ids.length === 0;
      const n = new Intl.NumberFormat(document.documentElement.lang).format(every ? total : ids.length);
      bulk.querySelector("[data-n]").textContent = n;
      fields.ids.value = ids.join(",");
      if (fields.all) fields.all.value = every ? "1" : "";
      if (more) more.hidden = every || ids.length >= total;
      if (take) take.href = "/admin/library/export?format=csv&ids=" + encodeURIComponent(ids.join(","));
      for (const button of bulk.querySelectorAll("[data-asks]")) button.dataset.confirm = button.dataset.asks.replace("{n}", n);
      if (all) { all.checked = ids.length > 0 && ids.length === picks().length; all.indeterminate = ids.length > 0 && !all.checked; }
    };
    const tick = (yes) => { for (const b of picks()) b.checked = yes; };
    document.addEventListener("change", (e) => {
      if (!e.target.matches || !e.target.matches("input[data-pick], [data-pick-all]")) return;
      if (e.target.matches("[data-pick-all]")) tick(e.target.checked);
      sync();
    });
    document.addEventListener("click", (e) => {
      const button = e.target.closest && e.target.closest("[data-bulk] :is([data-everything], [data-clear])");
      if (!button) return;
      const every = button.hasAttribute("data-everything");
      tick(every);
      sync(every);
      const next = every ? bar().querySelector("button:not([hidden])") : picks()[0]; // the button pressed is gone
      if (next) next.focus({ preventScroll: true });
    });
    sync(); // a page the browser gives back keeps its ticks
  }

  // -- the language menu closes on a click elsewhere and on Escape ---------------------------------------------
  const langs = document.querySelector(".langmenu");
  if (langs) {
    document.addEventListener("click", (e) => { if (!langs.contains(e.target)) langs.open = false; });
    langs.addEventListener("keydown", (e) => { if (e.key === "Escape" && langs.open) { e.preventDefault(); langs.open = false; langs.querySelector("summary").focus(); } });
  }

  // -- the panels of the period and of the filters: one at a time, closed as the language menu is ---------------
  const drops = [...document.querySelectorAll(".oneline .drop")];
  if (drops.length) {
    const shut = (but) => { for (const drop of drops) if (drop !== but) drop.open = false; };
    document.addEventListener("click", (e) => shut(drops.find((drop) => drop.contains(e.target))));
    for (const drop of drops) drop.addEventListener("keydown", (e) => { if (e.key === "Escape" && drop.open) { e.preventDefault(); drop.open = false; drop.querySelector("summary").focus(); } });
  }

  // -- a form that was edited says so, and nothing it holds is lost without a word: neither by going elsewhere, nor by
  // saving a change that erases something (`data-loses`: what turning it off, or a smaller number, erases) ---------------
  const cards = [...document.querySelectorAll("form[data-dirty]")];
  const holds = (form) => new URLSearchParams([...new FormData(form)].filter(([, value]) => typeof value === "string")).toString();
  const edited = new Set();
  let leaving = false, again = 0;
  const go = () => { leaving = true; setTimeout(() => { leaving = false; }, 1000); }; // a download leaves the page where it is
  for (const form of cards) {
    const saved = holds(form);
    const [note, discard] = [form.querySelector("[data-dirty-note]"), form.querySelector("[data-discard]")];
    const look = () => {
      const now = form.hasAttribute("data-unsaved") || holds(form) !== saved; // `data-unsaved`: what was refused, given back
      const came = now && !edited.has(form);
      if (now) edited.add(form); else edited.delete(form);
      form.classList.toggle("dirty", now);
      if (note) note.hidden = !now;
      if (discard) discard.hidden = !now;
      if (came && form.contains(document.activeElement)) document.activeElement.scrollIntoView({ block: "nearest" }); // not under the bar
    };
    form.addEventListener("input", look);
    form.addEventListener("change", look);
    if (discard) discard.addEventListener("click", go);
    look();
  }
  // Typing a number of one's own chooses it (on the page: heard before the form looks at what it holds)
  for (const field of document.querySelectorAll("[data-picks]")) {
    field.addEventListener("input", () => { document.getElementById(field.dataset.picks).checked = true; });
  }
  addEventListener("beforeunload", (e) => { if (edited.size && !leaving) e.preventDefault(); });
  const erases = (form) => {
    if ([...form.querySelectorAll("fieldset[data-some]")].some((set) => set.offsetParent && !set.querySelector(":checked"))) return []; // it will be refused
    const span = (one, value) => (one.options && Number(value) === 0 ? Infinity : Number(value)); // of the choices, 0 has no end
    const texts = new Map(); // what is said -> of which (`data-name`)
    const after = new Set(); // what follows from several of them: said once, at the end
    for (const one of form.querySelectorAll("[data-loses], [data-opens], [data-moves]")) {
      const { loses, opens, moves, name } = one.dataset;
      let text = "";
      if (one.type === "checkbox") text = one.defaultChecked === one.checked ? "" : one.checked ? opens : loses;
      else if (one.type === "radio") text = one.checked && !one.defaultChecked ? loses : "";
      else if (moves) text = one.value.trim() === one.defaultValue ? "" : moves;
      else if (one.type === "text") text = one.defaultValue && !one.value.trim() ? loses : "";
      else {
        const was = one.options ? [...one.options].find((o) => o.defaultSelected) : { value: one.defaultValue };
        if (was && span(one, one.value) < span(one, was.value)) text = loses;
      }
      if (text) texts.set(text, [...(texts.get(text) || []), ...(name ? [name] : [])]);
      // the last of two switches something else needs (`data-last`) takes that with it (`data-then`)
      const { last, then } = one.dataset;
      if (last && one.defaultChecked && !one.checked && !document.getElementById(last).checked) after.add(then);
    }
    return [...texts].map(([text, names]) => (names.length ? `${text} ${names.join(", ")}.` : text)).concat([...after]);
  };
  if (cards.length) {
    document.addEventListener("click", (e) => {
      const link = e.target.closest && e.target.closest("a[href]");
      if (!link || leaving || !edited.size || e.defaultPrevented || e.button || e.ctrlKey || e.metaKey || e.shiftKey || e.altKey) return;
      if (link.target || link.hasAttribute("download") || link.getAttribute("href").startsWith("#")) return;
      e.preventDefault();
      ask(say("unsaved"), say("leave"), say("stay")).then((yes) => { if (yes) { go(); location.assign(link.href); } else link.focus({ preventScroll: true }); });
    });
    document.addEventListener("submit", (e) => {
      const form = e.target;
      if (form.method !== "post") return;
      if (form.dataset.sure) { delete form.dataset.sure; go(); return; }
      const lost = edited.has(form) ? erases(form) : [];
      const others = [...edited].some((one) => one !== form);
      if (!lost.length && !others) { go(); return; }
      e.preventDefault();
      e.stopImmediatePropagation();
      const by = e.submitter;
      (others ? ask(say("unsaved"), say("leave"), say("stay")) : ask(lost.join(" "), say("saveAnyway"))).then((yes) => {
        if (!yes) { if (by) { delete by.dataset.confirmed; by.focus({ preventScroll: true }); } return; }
        form.dataset.sure = "1";
        form.requestSubmit(by);
      });
    }, true);
    // A choice that only counts with a switch leaves the list with it, for the last of those that are left
    for (const one of document.querySelectorAll("option[data-needs]")) {
      const [list, on] = [one.closest("select"), document.getElementById(one.dataset.needs)];
      const fit = () => {
        one.hidden = one.disabled = !on.checked;
        if (one.disabled && one.selected) { list.value = [...list.options].findLast((x) => !x.disabled).value; list.dispatchEvent(new Event("change", { bubbles: true })); }
      };
      on.addEventListener("change", fit);
      fit();
    }
    // A number that a switch hides cannot be put right there: it goes back to what is saved, so that the form can be sent
    document.addEventListener("invalid", (e) => {
      if (e.target.closest(".depends") && !e.target.offsetParent) { e.preventDefault(); e.target.value = e.target.defaultValue; clearTimeout(again); again = setTimeout(() => e.target.form.requestSubmit(), 0); }
    }, true);
  }

  // -- a title with files waiting to be hashed refreshes itself until they are done ---------------------
  if (document.querySelector("[data-watch-pending]")) {
    setTimeout(() => { if (!document.querySelector("dialog[open]")) location.reload(); }, 3000);
  }

  // -- Ctrl/Cmd+K: one box to go to a page or a game, an account, a console, a setting, or to do something ----------
  const openers = document.querySelectorAll("[data-palette-open]");
  if (openers.length && typeof HTMLDialogElement === "function") {
    const mac = /Mac|iPhone|iPad/.test(navigator.platform || navigator.userAgent);
    for (const opener of openers) {
      const key = opener.querySelector("kbd");
      if (key) key.textContent = mac ? "⌘K" : "Ctrl K";
      opener.hidden = false;
    }
    const plain = (text) => text.normalize("NFKD").replace(/\p{M}/gu, "").toLowerCase();
    const known = (name) => JSON.parse(document.body.dataset[name] || "[]");
    const make = (tag, name, text) => { const el = document.createElement(tag); if (name) el.className = name; if (text) el.textContent = text; return el; };
    let box = null, input, list, status, options = [], at = 0, found = [], asked = 0, wait = 0;
    const build = () => {
      box = make("dialog", "palette");
      box.setAttribute("aria-label", say("search"));
      const head = make("div", "ask-for");
      input = make("input");
      for (const [name, value] of [["type", "search"], ["placeholder", say("find")], ["aria-label", say("find")], ["autocomplete", "off"], ["enterkeyhint", "go"], ["role", "combobox"], ["aria-expanded", "true"], ["aria-autocomplete", "list"], ["aria-controls", "finds"]]) input.setAttribute(name, value);
      const shut = make("button", "ghost", say("close"));
      shut.type = "button";
      shut.addEventListener("click", () => box.close());
      head.append(input, shut);
      list = make("div", "finds");
      list.id = "finds";
      list.setAttribute("role", "listbox");
      list.setAttribute("aria-label", say("search"));
      status = make("p", "nothing");
      status.setAttribute("role", "status");
      box.append(head, list, status);
      document.body.append(box);
      input.addEventListener("input", () => { render(); lookup(); });
      input.addEventListener("keydown", (e) => {
        if (e.key === "ArrowDown" || e.key === "ArrowUp") { e.preventDefault(); at = (at + (e.key === "ArrowDown" ? 1 : options.length - 1)) % Math.max(1, options.length); mark(true); }
        else if (e.key === "Enter" && !e.isComposing) { e.preventDefault(); if (options[at]) options[at].click(); }
      });
      box.addEventListener("click", (e) => { if (e.target === box) box.close(); });
    };
    // What the bridge finds comes once the typing pauses; it joins the pages when it arrives.
    const lookup = () => {
      clearTimeout(wait);
      const q = input.value.trim(), mine = ++asked;
      if (q.length < 2) { found = []; list.removeAttribute("aria-busy"); render(); return; }
      list.setAttribute("aria-busy", "true");
      wait = setTimeout(() => {
        fetch(`${document.body.dataset.finder}?q=${encodeURIComponent(q)}`, { credentials: "same-origin" })
          .then((r) => (r.ok ? r.json() : Promise.reject(r.status)))
          .then((groups) => { if (mine === asked) { found = groups; list.removeAttribute("aria-busy"); render(true); } })
          .catch(() => { if (mine === asked) { found = []; list.removeAttribute("aria-busy"); render(true); } });
      }, 140);
    };
    const mark = (scroll) => {
      options.forEach((one, i) => { one.setAttribute("aria-selected", String(i === at)); if (i === at && scroll) one.scrollIntoView({ block: "nearest" }); });
      if (options[at]) input.setAttribute("aria-activedescendant", options[at].id); else input.removeAttribute("aria-activedescendant");
    };
    const sign = (line, icon) => {
      if (line.initials) {
        const cover = make("span", `cover tone-${line.tone}`);
        cover.append(make("span", "", line.initials));
        if (line.image) { const image = make("img"); image.src = line.image; image.alt = ""; cover.append(image); }
        return cover;
      }
      if (line.avatar) return make("span", "avatar", line.avatar);
      const drawn = document.querySelector(`#finds-icons [data-icon="${line.icon || icon}"]`);
      const held = make("span", "sign");
      if (drawn) held.append(drawn.firstElementChild.cloneNode(true));
      return held;
    };
    const scan = (e) => {
      e.preventDefault();
      const form = make("form");
      form.method = "post"; form.action = "/admin/scan"; form.hidden = true;
      for (const [name, value] of [["csrf", document.body.dataset.csrf], ["action", "scan"]]) { const f = make("input"); f.name = name; f.value = value; form.append(f); }
      document.body.append(form); form.submit();
    };
    const render = (keep) => {
      const sought = plain(input.value).split(/\s+/).filter(Boolean);
      const fits = (line) => { const text = plain(`${line.label} ${line.hint || ""}`); return sought.every((word) => text.includes(word)); };
      // A page whose own name says it comes before one whose section does
      const first = (line) => (sought.length && plain(line.label).startsWith(sought[0]) ? 0 : 1);
      const deeds = known("deeds").concat(document.body.dataset.csrf && document.body.dataset.scan ? [{ label: say("scan"), icon: "redo", href: "#scan" }] : []);
      const groups = [
        { name: say("pagesName"), icon: "next", lines: known("pages").filter(fits).sort((a, b) => first(a) - first(b)).slice(0, sought.length ? 6 : 40) },
        { name: say("actions"), icon: "plus", lines: deeds.filter(fits) },
      ];
      if (!sought.length) groups.reverse();
      const now = options[at] && options[at].getAttribute("href");
      options = [];
      list.replaceChildren(...groups.concat(sought.length ? found : []).filter((group) => group.lines.length).map((group, n) => {
        const part = make("div");
        part.setAttribute("role", "group");
        const title = make("p", "", group.name);
        title.id = `finds-${n}`;
        part.setAttribute("aria-labelledby", title.id);
        part.append(title);
        const lines = group.more ? group.lines.concat({ label: say("allFound"), hint: String(group.total), href: group.more, icon: "next" }) : group.lines;
        for (const line of lines) {
          const one = make("a");
          one.href = line.href;
          one.id = `find-${options.length}`;
          one.tabIndex = -1;
          one.setAttribute("role", "option");
          one.append(sign(line, group.icon), make("span", "called", line.label));
          if (line.hint) one.append(" ", make("small", "", line.hint));
          if (line.href === "#scan") one.addEventListener("click", scan);
          const place = options.length;
          one.addEventListener("mousemove", () => { if (at !== place) { at = place; mark(); } });
          options.push(one);
          part.append(one);
        }
        return part;
      }));
      at = keep ? Math.max(0, options.findIndex((one) => one.getAttribute("href") === now)) : 0;
      status.textContent = options.length || list.hasAttribute("aria-busy") || !sought.length ? "" : say("nothing").replace("{text}", input.value.trim());
      mark();
    };
    const open = () => {
      if (!box) build();
      if (box.open) return;
      input.value = "";
      found = [];
      asked++;
      render();
      box.showModal();
      input.focus();
    };
    for (const opener of openers) opener.addEventListener("click", open);
    document.addEventListener("keydown", (e) => {
      if ((e.ctrlKey || e.metaKey) && !e.altKey && !e.shiftKey && e.key.toLowerCase() === "k") { e.preventDefault(); if (box && box.open) box.close(); else open(); }
    });
  }

  // -- on a phone, the filters of a list wait behind a button, so that the list itself is on the first screen ------
  for (const fold of document.querySelectorAll("[data-folds]")) {
    const held = fold.closest("form");
    held.classList.add("folded");
    fold.hidden = false;
    fold.addEventListener("click", () => fold.setAttribute("aria-expanded", String(!held.classList.toggle("folded"))));
    // a list redrawn under its filters leaves the button as it was: it counts them again itself
    if (fold.hasAttribute("data-count")) held.addEventListener("change", () => {
      const n = [...held.querySelectorAll("select:not([name=sort])")].filter((one) => one.value).length;
      const dot = fold.querySelector(".dot");
      dot.textContent = n;
      dot.hidden = !n;
    });
  }

  // -- the library keeps the view you chose (grid or list) ------------------------------------------------------
  if (document.querySelector(".views")) {
    const VIEW = "lb-view";
    const params = new URLSearchParams(location.search);
    if (!params.get("view") && store(VIEW) === "list") { params.set("view", "list"); location.replace(`${location.pathname}?${params}`); }
    // the list is redrawn under its filters, and the switch with it: listened from the page
    document.addEventListener("click", (e) => {
      const a = e.target.closest && e.target.closest(".views a[href*='view=']");
      if (a) store(VIEW, new URL(a.href).searchParams.get("view") === "list" ? "list" : "grid");
    });
  }

  // -- a title's sheet beside the shelf, without leaving it; the arrows go to the next or the previous one -----------
  let peekAt = null; // opens the sheet of the title at this place in the shelf (set once the panel exists)
  if (document.querySelector("[data-peek], #results") && typeof HTMLDialogElement === "function") {
    let panel = null, body, shown = -1;
    const buttons = () => [...document.querySelectorAll("[data-peek]")];
    const close = () => { if (panel && panel.open) panel.close(); };
    const step = (by) => { const to = shown + by; if (to >= 0 && to < buttons().length) peekAt(to); };
    const make = () => {
      panel = document.createElement("dialog");
      panel.className = "peekpanel";
      const bar = document.createElement("div");
      bar.className = "peekbar";
      const go = document.createElement("a");
      go.className = "button small";
      go.textContent = `${say("open")} →`;
      const move = document.createElement("span");
      move.className = "peekmove";
      const arrow = (text, name, by) => {
        const b = document.createElement("button");
        b.type = "button"; b.className = "ghost small"; b.textContent = text; b.setAttribute("aria-label", say(name)); b.title = say(name);
        b.addEventListener("click", () => step(by));
        return b;
      };
      move.append(arrow("←", "previous", -1), arrow("→", "next", 1));
      const x = document.createElement("button");
      x.type = "button"; x.className = "ghost small"; x.textContent = "×"; x.setAttribute("aria-label", say("cancel"));
      x.addEventListener("click", close);
      bar.append(go, move, x);
      body = document.createElement("div");
      body.className = "peekbody";
      panel.append(bar, body);
      panel.addEventListener("click", (e) => { if (e.target === panel) close(); });
      panel.addEventListener("keydown", (e) => {
        if (e.key === "ArrowRight" || e.key === "ArrowLeft") { e.preventDefault(); step(e.key === "ArrowRight" ? 1 : -1); }
      });
      panel.addEventListener("close", () => { const list = buttons(); if (list[shown]) list[shown].focus(); });
      panel.go = go; panel.move = move;
      document.body.append(panel);
    };
    peekAt = (index) => {
      const list = buttons();
      if (!list[index]) return;
      if (!panel) make();
      shown = index;
      const href = list[index].dataset.peek;
      panel.go.href = href;
      panel.move.children[0].disabled = index === 0;
      panel.move.children[1].disabled = index === list.length - 1;
      body.replaceChildren();
      body.setAttribute("aria-busy", "true");
      if (!panel.open) panel.showModal();
      fetch(href, { credentials: "same-origin" }).then((r) => (r.ok ? r.text() : Promise.reject(r.status))).then((html) => {
        if (shown !== index) return; // the arrows went on
        const doc = new DOMParser().parseFromString(html, "text/html");
        const parts = [...doc.querySelectorAll("main .hero, main .shots, main .atlas")];
        if (!parts.length) { location.href = href; return; }
        body.replaceChildren(...parts.map((p) => document.importNode(p, true)));
        body.removeAttribute("aria-busy");
      }).catch(() => { if (shown === index) location.href = href; });
    };
    document.addEventListener("click", (e) => {
      const button = e.target.closest && e.target.closest("[data-peek]");
      if (button) peekAt(buttons().indexOf(button));
    });
  }

  // -- the activity page on a screen across the room: only the big figures, the day and the transfers --------------
  const tvOn = document.querySelector("[data-tv]");
  if (tvOn) {
    const body = document.body, exit = document.querySelector("[data-tv-exit]");
    const set = (on) => {
      body.classList.toggle("tv", on);
      if (exit) exit.hidden = !on;
      if (on && exit) exit.focus(); else tvOn.focus({ preventScroll: true });
      if (!on && document.fullscreenElement) document.exitFullscreen().catch(() => {});
    };
    tvOn.addEventListener("click", () => {
      set(true);
      if (document.documentElement.requestFullscreen) document.documentElement.requestFullscreen().catch(() => {}); // refused: the page still fills the window
    });
    if (exit) exit.addEventListener("click", () => set(false));
    document.addEventListener("fullscreenchange", () => { if (!document.fullscreenElement && body.classList.contains("tv")) set(false); });
    document.addEventListener("keydown", (e) => { if (e.key === "Escape" && body.classList.contains("tv") && !document.querySelector("dialog[open]")) set(false); });
    if (new URLSearchParams(location.search).get("tv") === "1") set(true); // a screen that opens the address by itself
  }

  // -- keys: j and k walk the shelf (or the list), Space looks at the title, ? lists them ---------------------------
  {
    const typing = (el) => !!el && (el.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(el.tagName));
    const rows = () => [...document.querySelectorAll(".shelf > li a.game, table.list tbody .lead a:first-of-type")];
    let help = null;
    const showHelp = () => {
      if (typeof HTMLDialogElement !== "function") return;
      if (!help) {
        help = document.createElement("dialog");
        help.className = "helpbox";
        help.setAttribute("aria-label", say("shortcuts"));
        const title = document.createElement("h2");
        title.textContent = say("shortcuts");
        const list = document.createElement("dl");
        const rowsOf = [["Ctrl K", say("search")], ["/", say("search")], ["j", say("next")], ["k", say("previous")], ["Space", say("open")], ["?", say("shortcuts")]];
        for (const [key, label] of rowsOf) {
          const dt = document.createElement("dt"), kbd = document.createElement("kbd");
          kbd.className = "key"; kbd.textContent = key; dt.append(kbd);
          const dd = document.createElement("dd"); dd.textContent = label;
          list.append(dt, dd);
        }
        help.append(title, list);
        help.addEventListener("click", (e) => { if (e.target === help) help.close(); });
        document.body.append(help);
      }
      if (help.open) help.close(); else help.showModal();
    };
    document.addEventListener("keydown", (e) => {
      if (!say("shortcuts")) return; // the accounts' own pages have none
      if (e.ctrlKey || e.metaKey || e.altKey || typing(e.target) || e.target.closest("dialog[open]") && e.key !== "?") return;
      if (e.key === "?") { e.preventDefault(); showHelp(); return; }
      const list = rows();
      if (!list.length) return;
      const here = list.findIndex((a) => a === document.activeElement || a.closest("li, tr").contains(document.activeElement));
      if (e.key === "j" || e.key === "k") {
        e.preventDefault();
        const to = Math.max(0, Math.min(list.length - 1, here < 0 ? 0 : here + (e.key === "j" ? 1 : -1)));
        list[to].focus();
        list[to].scrollIntoView({ block: "nearest" });
      } else if (e.key === " " && here >= 0 && peekAt) {
        const row = list[here].closest("li");
        const button = row && row.querySelector("[data-peek]");
        if (button) { e.preventDefault(); peekAt([...document.querySelectorAll("[data-peek]")].indexOf(button)); }
      }
    });
  }

  // -- "/" jumps to the search box, as on most sites; Escape leaves it ---------------------------------------
  const search = document.getElementById("q");
  if (search) {
    document.addEventListener("keydown", (e) => {
      const typing = /^(INPUT|SELECT|TEXTAREA)$/.test(document.activeElement ? document.activeElement.tagName : "");
      if (e.key === "/" && !typing && !e.ctrlKey && !e.metaKey) { e.preventDefault(); search.focus(); search.select(); }
      else if (e.key === "Escape" && document.activeElement === search) search.blur();
    });
  }

  // -- logs -------------------------------------------------------------------------------------------
  const log = document.getElementById("log");
  if (log && window.EventSource) {
    let paused = false;
    const grep = document.getElementById("grep");
    const pause = document.getElementById("pause");
    const live = document.getElementById("live");
    const stamp = (t) => new Date(t * 1000).toLocaleString();
    const matches = (row) => !grep || !grep.value || row.textContent.toLowerCase().includes(grep.value.toLowerCase());
    const refilter = () => { for (const row of log.children) row.hidden = !matches(row); };
    const add = (l) => {
      const row = document.createElement("div");
      row.className = `ln ${l.level.toLowerCase()}`;
      for (const [tag, text] of [["time", stamp(l.time)], ["b", l.level], ["span", l.message]]) {
        const part = document.createElement(tag);
        part.textContent = text;
        row.append(part, " ");
      }
      row.hidden = !matches(row);
      log.append(row);
      while (log.children.length > 1000) log.firstChild.remove();
    };
    log.scrollTop = log.scrollHeight;
    const source = new EventSource(`/admin/logs/stream?level=${encodeURIComponent(log.dataset.level)}&after=${log.dataset.last}`);
    source.onmessage = (e) => {
      if (paused) return;
      const stick = log.scrollTop + log.clientHeight >= log.scrollHeight - 24;
      add(JSON.parse(e.data));
      if (stick) log.scrollTop = log.scrollHeight;
    };
    source.onerror = () => { if (live) { live.textContent = live.dataset.offline; live.className = "pill wait"; } };
    source.onopen = () => { if (live) { live.textContent = live.dataset.live; live.className = "pill ok"; } };
    if (grep) grep.addEventListener("input", refilter);
    const level = document.getElementById("level");
    if (level) level.addEventListener("change", () => level.form.requestSubmit());
    if (pause) pause.addEventListener("click", () => {
      paused = !paused;
      pause.textContent = paused ? pause.dataset.resume : pause.dataset.pause;
      if (!paused) log.scrollTop = log.scrollHeight;
    });
    refilter();
  }

  // -- what the server asks for: the warning and the day only count once something is required ----------
  for (const more of document.querySelectorAll("[data-asks-required]")) {
    const form = more.closest("form");
    const look = () => { more.hidden = !form.querySelector('.askset:not([data-own]) input[value="required"]:checked'); };
    form.addEventListener("change", look);
    look();
  }
  // What a line newly refused erases, and the box that confirms it, show only then
  for (const more of document.querySelectorAll("[data-asks-refused]")) {
    const form = more.closest("form");
    const look = () => { more.hidden = !form.querySelector('.askset:not([data-own]) .askline:not([data-refused]) input[value="refused"]:checked'); };
    form.addEventListener("change", look);
    look();
  }

  // What refusing erases of the apps' backups, and the box that confirms it
  for (const more of document.querySelectorAll("[data-apps-refused]")) {
    const form = more.closest("form");
    const look = () => { more.hidden = !form.querySelector('input[name="ask_app_backups"][value="refused"]:checked'); };
    form.addEventListener("change", look);
    look();
  }

  // -- pairings: the tab says how many wait, and the page follows --------------------------------------
  const pairings = document.getElementById("pairings");
  const waiting = Number(pairings ? pairings.dataset.waiting : 0);
  if (pairings) {
    if (waiting > 0) document.title = `(${waiting}) ${document.title}`;
    setInterval(() => get().then((state) => {
      const typing = document.activeElement && document.activeElement.tagName === "INPUT";
      if (String(state.waiting) !== pairings.dataset.waiting && !typing) location.reload();
    }).catch(() => {}), 3000);
  }

  // -- a confirmation dialog in place of the browser's -------------------------------------------------
  const dialog = document.createElement("dialog");
  dialog.className = "ask";
  dialog.innerHTML = '<form method="dialog"><p></p><div class="row"><button value="no" class="ghost"></button><button value="yes" class="danger"></button></div></form>';
  document.body.append(dialog);
  ask = (message, sure = say("confirmLabel"), not = say("cancel")) => new Promise((resolve) => {
    dialog.querySelector("p").textContent = message;
    const [no, yes] = dialog.querySelectorAll("button");
    no.textContent = not;
    yes.textContent = sure;
    dialog.addEventListener("close", () => resolve(dialog.returnValue === "yes"), { once: true });
    dialog.returnValue = "no";
    dialog.showModal();
    no.focus();
  });
  document.addEventListener("click", (e) => {
    const trigger = e.target.closest && e.target.closest("[data-confirm]");
    if (!trigger || trigger.dataset.confirmed || !dialog.showModal) return;
    if (trigger.form && trigger.type === "submit" && !trigger.formNoValidate && !trigger.form.reportValidity()) return e.preventDefault(); // what is missing comes before the question
    e.preventDefault();
    // the button of the box says what it does, as the one that was pressed: never "Yes", nor "Confirm"
    const deed = trigger.dataset.yes || (trigger.querySelector(".now") || trigger).innerText.trim();
    ask(trigger.dataset.confirm, deed || say("confirmLabel")).then((yes) => {
      trigger.focus({ preventScroll: true });
      if (!yes) return;
      trigger.dataset.confirmed = "1";
      trigger.click();
    });
  });

  // -- what was saved is said once, then goes -----------------------------------------------------------
  const toasts = document.getElementById("toasts");
  // `?m=` names what was saved: out of the address, so that a page loaded again or kept as a bookmark does not repeat it
  const kept = new URL(location.href);
  if (kept.searchParams.has("m")) { kept.searchParams.delete("m"); history.replaceState(history.state, "", kept); listed = location.search; }
  toast = (text, level = "good", href = "") => {
    if (!toasts || document.hidden) return;
    const note = document.createElement(href ? "a" : "p");
    note.className = `toast ${level}`;
    note.setAttribute("role", "status");
    note.textContent = text;
    if (href) note.href = href;
    toasts.append(note);
    while (toasts.children.length > 3) toasts.firstElementChild.remove();
    setTimeout(() => note.classList.add("gone"), 7000);
    setTimeout(() => note.remove(), 7600);
  };
  for (const note of document.querySelectorAll("[data-toast]")) {
    if (!toasts) break;
    note.classList.add("toast");
    toasts.append(note);
    setTimeout(() => note.classList.add("gone"), 6000);
    setTimeout(() => note.remove(), 6600);
  }

  // -- copy ---------------------------------------------------------------------------------------------
  // -- what is wrong in a closed part of a form: the part opens, so that the browser can show it --------------------
  document.addEventListener("invalid", (e) => { const part = e.target.closest("details"); if (part) part.open = true; }, true);
  // -- the age limit of an account says what an empty box means: a child's has one all the same ----------------------
  for (const age of document.querySelectorAll(".access [name=age]")) {
    age.form.addEventListener("change", (e) => { if (e.target.name === "preset") age.placeholder = e.target.value === "child" ? "12" : age.dataset.none; });
  }

  // The pages are often read over http, on the local network, where a browser gives no clipboard: the old way still works
  const clip = (text) => {
    if (navigator.clipboard) return navigator.clipboard.writeText(text);
    const box = document.createElement("textarea"), back = document.activeElement;
    box.value = text;
    box.className = "unseen";
    box.readOnly = true;
    document.body.append(box);
    box.select();
    const done = document.execCommand("copy");
    box.remove();
    if (back) back.focus({ preventScroll: true });
    return done ? Promise.resolve() : Promise.reject(new Error("no clipboard"));
  };
  document.addEventListener("click", (e) => {
    const copy = e.target.closest && e.target.closest("[data-copy-text]");
    if (!copy || copy.dataset.done) return;
    clip(copy.dataset.copyText).then(() => {
      const label = [...copy.childNodes];
      copy.style.minWidth = `${copy.offsetWidth}px`;
      copy.dataset.done = "1";
      copy.replaceChildren(say("copied"));
      setTimeout(() => { copy.replaceChildren(...label); copy.style.minWidth = ""; delete copy.dataset.done; }, 1500);
    }).catch(() => { // the browser said no: the text is selected, for the keyboard to copy it
      const text = copy.previousElementSibling;
      if (text && text.matches("code")) getSelection().selectAllChildren(text);
    });
  });

  // -- a field can start from what the sources say ---------------------------------------------------------
  document.addEventListener("click", (e) => {
    const fill = e.target.closest && e.target.closest("[data-fill]");
    const field = fill && document.getElementById(fill.dataset.fill);
    if (!field) return;
    field.value = fill.dataset.text;
    field.focus();
    fill.hidden = true;
  });

  // -- a password can be looked at, a form is sent once ---------------------------------------------------
  for (const toggle of document.querySelectorAll("[data-reveal]")) {
    const input = toggle.previousElementSibling;
    toggle.addEventListener("click", () => {
      const shown = input.type === "text";
      input.type = shown ? "password" : "text";
      toggle.textContent = shown ? say("show") : say("hide");
    });
  }
  // The form of downloads: only the fields its "when" uses
  for (const select of document.querySelectorAll("select[data-when]")) {
    const update = () => {
      for (const label of select.form.querySelectorAll("[data-when-is]")) {
        label.hidden = label.dataset.whenIs !== select.value;
        for (const input of label.querySelectorAll("input")) {
          input.disabled = label.hidden;
          input.required = !label.hidden;
        }
      }
    };
    select.addEventListener("change", update);
    update();
  }
  // -- a button of a page another site can lead to: off until it was in view for half a second, so that a click begun
  // on the page before, or a window brought up under the pointer, does nothing --
  const held = document.querySelectorAll("[data-wait]");
  if (held.length && "IntersectionObserver" in window) {
    const timers = new Map(), shown = new Set();
    const start = (button) => {
      if (timers.has(button) || !shown.has(button) || document.hidden || !document.hasFocus()) return;
      timers.set(button, setTimeout(() => { button.disabled = false; }, 500));
    };
    const stop = (button) => {
      clearTimeout(timers.get(button));
      timers.delete(button);
      if (!button.hasAttribute("aria-busy")) button.disabled = true;
    };
    const eye = new IntersectionObserver((entries) => {
      for (const { target, intersectionRatio } of entries) {
        if (intersectionRatio >= 0.99) { shown.add(target); start(target); } else { shown.delete(target); stop(target); }
      }
    }, { threshold: [0, 0.99] });
    for (const button of held) { button.disabled = true; eye.observe(button); }
    window.addEventListener("focus", () => held.forEach(start));
    window.addEventListener("blur", () => held.forEach(stop));
    document.addEventListener("visibilitychange", () => held.forEach(document.hidden ? stop : start));
  }
  document.addEventListener("submit", (e) => {
    const form = e.target;
    if (form.method !== "post" || (e.submitter && e.submitter.formTarget === "_blank")) return; // this page stays as it is
    setTimeout(() => {
      for (const button of form.querySelectorAll("button:not([type=button])")) {
        button.disabled = true;
        button.setAttribute("aria-busy", "true");
        const text = button.textContent;
        if (!button.classList.contains("link")) button.textContent = say("working");
        if (button.hasAttribute("data-again")) setTimeout(() => { button.disabled = false; button.removeAttribute("aria-busy"); button.textContent = text; }, 3000); // a download
      }
    }, 0);
  });
  // Drafts were kept in this browser until 0.2: those of this operator go to the bridge, once, and leave the browser.
  // To be removed with the first version of 2027-07 or after.
  const mine = document.querySelector("[data-operator]"), csrf = document.querySelector('.mebox [name="csrf"]');
  if (mine && csrf) (async () => {
    for (const key of Object.keys(localStorage).filter((k) => k.startsWith(`lb-draft:${mine.dataset.operator}:`))) {
      let old = null;
      try { old = JSON.parse(localStorage.getItem(key)); } catch { /* nothing to read */ }
      if (old && old.schema === 1 && old.fields) {
        const fields = new URLSearchParams({ ...old.fields, ...(old.html ? { escaped: "1" } : {}), csrf: csrf.value, client_id: crypto.getRandomValues(new Uint8Array(12)).reduce((all, n) => all + n.toString(16).padStart(2, "0"), "") });
        if (old.image) fields.set("image_data", old.image);
        const answer = await fetch("/admin/messages/draft", { method: "POST", credentials: "same-origin", body: fields }).catch(() => null);
        if (!answer || answer.redirected || !(answer.ok || answer.status === 409)) return;
      }
      localStorage.removeItem(key);
    }
  })();

  // -- a message just sent can be stopped for a few seconds (base.html); then what follows it on the page is read again --
  for (const strip of document.querySelectorAll("[data-leaving]")) {
    // counted from when the page came, never by this device's own time of day, which may be wrong
    const came = performance.getEntriesByType("navigation")[0]?.responseStart || 0;
    const until = came + Number(strip.dataset.for), left = strip.querySelector("[data-left]");
    let over = false;
    const look = async () => {
      const answer = await fetch("/admin/messages/leaving", { credentials: "same-origin" }).catch(() => null);
      const found = answer && answer.ok && !answer.redirected ? await answer.json().catch(() => null) : null;
      if (!found || found.held.includes(strip.dataset.leaving)) { setTimeout(look, 1500); return; }
      const missed = found.missed.includes(strip.dataset.leaving);
      toast(missed ? strip.dataset.missed : strip.dataset.sent, missed ? "bad" : "good", missed ? `/admin/messages/outbox/${strip.dataset.leaving}` : "");
      if (strip.contains(document.activeElement)) document.getElementById("content").focus({ preventScroll: true });
      strip.remove();
      const talk = document.querySelector(".talk");
      const page = talk && await fetch(location.href, { credentials: "same-origin" }).then((r) => (r.ok ? r.text() : "")).catch(() => "");
      const fresh = page && new DOMParser().parseFromString(page, "text/html").querySelector(".talk");
      if (fresh) { talk.replaceWith(fresh); moments(document); }
    };
    const tick = () => {
      const seconds = Math.max(0, Math.ceil((until - performance.now()) / 1000));
      left.textContent = seconds || "";
      if (seconds) setTimeout(tick, 250); else if (!over) { over = true; strip.querySelector("button").disabled = true; look(); }
    };
    tick();
  }
  window.addEventListener("pageshow", (e) => {
    if (e.persisted) location.reload(); // back to a form: it comes up fresh, its buttons usable
  });
})();
