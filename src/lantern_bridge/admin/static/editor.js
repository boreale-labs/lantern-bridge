// The editor of messages (templates/message_new.html, conversation.html). The text is written as it will look, the
// bridge draws what a console shows of it, and keeps what is written as a draft until it is sent.
// Without this script the forms still send all but an image: the text area takes three marks.
(() => {
  const mac = /Mac|iP(hone|ad|od)/.test(navigator.platform);
  const wait = (ms, then) => { let timer = 0; return () => { clearTimeout(timer); timer = setTimeout(then, ms); }; };
  // An answer that moves the page waits until the button of the mouse or the finger is up: a button that slips away
  // between the press and the release is not clicked.
  let pressed = null;
  addEventListener("pointerdown", () => {
    pressed ||= new Promise((up) => {
      const heard = new AbortController();
      const over = () => { heard.abort(); clearTimeout(most); setTimeout(() => { pressed = null; up(); }); }; // after the click
      const most = setTimeout(over, 3000); // let go outside the window, it is not always said
      for (const end of ["pointerup", "pointercancel"]) addEventListener(end, over, { capture: true, signal: heard.signal });
    });
  }, true);
  const el = (name, props = {}, ...inside) => { const made = Object.assign(document.createElement(name), props); made.append(...inside); return made; };

  // -- the text: what is in the box, or on the clipboard, read as the blocks a message may hold ---------------------
  // A block: { kind: "heading" | "item" | "paragraph", runs: [[text, bold], …] }. All that is not one of the three
  // becomes a paragraph, and all that is not bold becomes plain.
  const BLOCKS = /^(ADDRESS|ARTICLE|ASIDE|BLOCKQUOTE|DD|DIV|DL|DT|FIGCAPTION|FIGURE|FOOTER|FORM|H[1-6]|HEADER|HR|LI|MAIN|NAV|OL|P|PRE|SECTION|TABLE|TBODY|TFOOT|THEAD|TR|UL)$/;
  const SKIPPED = /^(SCRIPT|STYLE|TEMPLATE|TITLE|META|LINK|HEAD|NOSCRIPT|IFRAME|OBJECT|SVG|SELECT|BUTTON|TEXTAREA)$/i;
  const read = (root, pasted = false) => {
    const found = [];
    let open = null;
    const close = () => { open = null; };
    const put = (text, bold, kind) => {
      if (!open) { if (!text.trim() && pasted) return; found.push(open = { kind, runs: [] }); }
      const last = open.runs[open.runs.length - 1];
      if (last && last[1] === bold) last[0] += text; else open.runs.push([text, bold]);
    };
    const walk = (node, kind, bold, pre) => {
      for (const child of node.childNodes) {
        if (child.nodeType === 3) {
          const text = child.data.replace(/\u00a0/g, " ").replace(/[\u200b\ufeff]/g, "");
          put(pasted && !pre ? text.replace(/\s+/g, " ") : text.replace(/\r\n?/g, "\n"), bold && kind !== "heading", kind);
        } else if (child.nodeType !== 1 || SKIPPED.test(child.nodeName)) {
          continue;
        } else if (child.nodeName === "BR") {
          if (kind !== "paragraph") put(" ", bold, kind); else if (open || !pasted) put("\n", bold, kind);
        } else {
          const name = child.nodeName, weight = (/font-weight:\s*(\w+)/.exec(child.getAttribute("style") || "") || [])[1] || "";
          const heavy = weight ? weight === "bold" || Number(weight) >= 600 : bold || name === "B" || name === "STRONG" || name === "TH";
          const inner = /^H[1-6]$/.test(name) ? "heading" : name === "LI" ? "item" : kind;
          if (BLOCKS.test(name)) {
            close();
            walk(child, inner, inner === "heading" ? false : heavy, pre || name === "PRE");
            close();
          } else {
            walk(child, inner, heavy, pre);
            if (/^T[DH]$/.test(name)) put(" ", false, inner);
          }
        }
      }
    };
    walk(root, "paragraph", false, false);
    for (const block of found) {
      const runs = block.runs;
      if (pasted) for (const run of runs) run[0] = run[0].replace(/ *\n */g, "\n");
      if (runs.length) {
        runs[0][0] = runs[0][0].replace(/^\s+/, "");
        runs[runs.length - 1][0] = runs[runs.length - 1][0].replace(/\s+$/, "");
      }
      block.runs = runs.filter(([text]) => text);
    }
    return found.filter((block) => block.runs.some(([text]) => text.trim()));
  };
  // A pasted plain text: its lists are recognised, its empty lines part the paragraphs.
  const readText = (text) => {
    const found = [];
    for (const part of text.replace(/\r\n?/g, "\n").split(/\n\s*\n/)) {
      let kept = null;
      for (const line of part.split("\n")) {
        const item = /^\s*[-*•–]\s+(.*)$/.exec(line);
        if (item) { kept = null; if (item[1].trim()) found.push({ kind: "item", runs: [[item[1].trim(), false]] }); }
        else if (!line.trim()) continue;
        else if (kept) kept.runs[0][0] += `\n${line.trimEnd()}`;
        else found.push(kept = { kind: "paragraph", runs: [[line.trimEnd(), false]] });
      }
    }
    return found;
  };
  // The three marks the bridge reads (composer.py), a backslash before a sign that is not one.
  const marks = (found) => found.map((block, n) => {
    const quiet = (text) => text.replace(/[\\*]/g, "\\$&");
    const text = block.runs.map(([words, bold]) => {
      if (!bold) return quiet(words);
      return words.split("\n").map((line) => line.replace(/^(\s*)(.*?)(\s*)$/, (all, a, b, c) => (b ? `${a}**${quiet(b)}**${c}` : all))).join("\n");
    }).join("");
    const lines = text.replace(/\n{2,}/g, "\n").split("\n").map((line) => line.replace(/^(\s*)([#•-])/, "$1\\$2"));
    const sign = { heading: "# ", item: "- ", paragraph: "" }[block.kind];
    const gap = n === 0 ? "" : block.kind === "item" && found[n - 1].kind === "item" ? "\n" : "\n\n";
    return gap + sign + (block.kind === "paragraph" ? lines.join("\n") : lines.join(" "));
  }).join("");
  const html = (found) => {
    const safe = (text) => text.replace(/[&<>]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;" })[c]).replace(/\n/g, "<br>");
    const runs = (block) => {
      const words = block.runs.map(([text]) => text).join("");
      return written(block) + (!words || words.endsWith("\n") ? "<br>" : ""); // it keeps the line open
    };
    const written = (block) => block.runs.map(([text, bold]) => (bold && block.kind !== "heading" ? `<strong>${safe(text)}</strong>` : safe(text))).join("");
    let out = "", listed = false;
    for (const block of found) {
      const item = block.kind === "item";
      if (item !== listed) out += item ? "<ul>" : "</ul>";
      listed = item;
      out += item ? `<li>${runs(block)}</li>` : block.kind === "heading" ? `<h3>${runs(block)}</h3>` : `<p>${runs(block)}</p>`;
    }
    return listed ? `${out}</ul>` : out;
  };
  const parse = (text, pasted) => read(new DOMParser().parseFromString(text, "text/html").body, pasted);

  // -- the box that takes the place of the text area ----------------------------------------------------------------
  // The browser types; all that changes the blocks (a line parted or joined, a heading, a list, what is pasted, undo) is
  // done here on the blocks themselves, then drawn: browsers do it each their way, with inline styles the pages refuse.
  // A place in the text is { u: which block, o: how many signs into it }.
  const length = (runs) => runs.reduce((sum, [text]) => sum + text.length, 0);
  const slice = (runs, from, to = Infinity) => {
    const out = [];
    let at = 0;
    for (const [text, bold] of runs) {
      const part = text.slice(Math.max(0, from - at), Math.max(0, to - at));
      if (part) out.push([part, bold]);
      at += text.length;
    }
    return out;
  };
  const rich = (editor, form, takeImage) => {
    const area = editor.querySelector("textarea"), tools = editor.querySelector("[data-tools]"), title = editor.querySelector("input.title");
    const box = el("div", { className: "box", contentEditable: "true", dir: "auto", spellcheck: true });
    box.dataset.placeholder = editor.dataset.placeholder;
    for (const [name, value] of [["role", "textbox"], ["aria-multiline", "true"], ["aria-labelledby", "body-label"]]) box.setAttribute(name, value);
    for (const name of ["aria-invalid", "aria-describedby"]) if (area.hasAttribute(name)) box.setAttribute(name, area.getAttribute(name));
    area.after(box);
    area.hidden = true;
    area.required = false;
    area.removeAttribute("id");
    box.id = "message-text"; // never the name of the field: Firefox forgets a field by its name once it loses the same id
    editor.querySelector("label.hush").addEventListener("click", () => box.focus());
    tools.hidden = false;
    for (const plain of form.querySelectorAll("[data-plain]")) plain.hidden = true;
    form.append(el("input", { type: "hidden", name: "escaped", value: "1" }));

    // what the box holds, its empty blocks too
    const units = () => [...box.querySelectorAll("p,h3,li")];
    const KINDS = { P: "paragraph", H3: "heading", LI: "item" };
    const runsOf = (unit) => {
      const runs = [];
      const walk = (node, bold) => {
        for (const child of node.childNodes) {
          const text = child.nodeType === 3 ? child.data : child.nodeName === "BR" ? "\n" : null;
          if (text === null) walk(child, bold || /^(B|STRONG)$/.test(child.nodeName));
          else if (runs.length && runs[runs.length - 1][1] === bold) runs[runs.length - 1][0] += text;
          else if (text) runs.push([text, bold]);
        }
      };
      walk(unit, false);
      let last = unit.lastChild;
      while (last && last.lastChild) last = last.lastChild;
      return last && last.nodeName === "BR" ? slice(runs, 0, length(runs) - 1) : runs; // that one only keeps the line open
    };
    const proper = () => box.children.length > 0 && [...box.childNodes].every((n) => /^(P|H3)$/.test(n.nodeName) || (n.nodeName === "UL" && n.children.length && [...n.childNodes].every((li) => li.nodeName === "LI"))) && !box.querySelector("div,span,font,p p,p ul,li p,li ul");
    const blocks = () => units().map((unit) => ({ kind: KINDS[unit.nodeName], runs: runsOf(unit) }));
    const place = (node, offset) => {
      const all = units();
      if (node === box) return offset >= box.childNodes.length ? { u: all.length - 1, o: length(runsOf(all[all.length - 1])) } : { u: Math.max(0, all.findIndex((unit) => box.childNodes[offset].contains(unit))), o: 0 };
      let u = all.findIndex((unit) => unit.contains(node));
      if (u < 0) { u = all.findIndex((unit) => node.contains(unit)); return { u: Math.max(0, u), o: 0 }; }
      const range = document.createRange();
      range.setStart(all[u], 0);
      range.setEnd(node, offset);
      const before = range.cloneContents();
      return { u, o: Math.min(before.textContent.length + before.querySelectorAll("br").length, length(runsOf(all[u]))) };
    };
    const span = (range) => ({ a: place(range.startContainer, range.startOffset), b: place(range.endContainer, range.endOffset) });
    const caret = () => { const s = getSelection(); return s.rangeCount && box.contains(s.anchorNode) && box.contains(s.focusNode) ? s.getRangeAt(0) : null; };
    let last = { a: { u: 0, o: 0 }, b: { u: 0, o: 0 } };
    const spot = ({ u, o }) => {
      const unit = units()[u];
      let left = o, found = [unit, 0];
      const walk = (node) => {
        for (const child of node.childNodes) {
          if (child.nodeType === 3) { if (left <= child.data.length) { found = [child, left]; return true; } left -= child.data.length; }
          else if (child.nodeName === "BR") { if (!left) { found = [node, [...node.childNodes].indexOf(child)]; return true; } left -= 1; }
          else if (walk(child)) return true;
        }
        return false;
      };
      if (unit && !walk(unit)) found = [unit, unit.childNodes.length];
      return found;
    };
    const select = ({ a, b }) => {
      const range = document.createRange();
      range.setStart(...spot(a));
      range.setEnd(...spot(b));
      last = { a, b };
      const now = getSelection();
      now.removeAllRanges();
      now.addRange(range);
      const at = range.getClientRects()[0] || (units()[b.u] || box).getBoundingClientRect(), frame = box.getBoundingClientRect();
      if (at.bottom > frame.bottom) box.scrollTop += at.bottom - frame.bottom + 12; else if (at.top < frame.top) box.scrollTop -= frame.top - at.top + 12;
    };
    const draw = (found) => { box.innerHTML = html(found.length ? found : [{ kind: "paragraph", runs: [] }]); };

    // undo and redo: what is typed at one go is one step
    let past = [], at = 0;
    const record = (typed) => {
      const step = { found: blocks(), sel: last, typed, when: Date.now() }, top = past[at];
      if (typed && at > 0 && top.typed && step.when - top.when < 900) past[at] = step;
      else { past = [...past.slice(Math.max(0, at - 199), at + 1), step]; at = past.length - 1; }
    };
    const travel = (by) => { if (!past[at + by]) return; at += by; draw(past[at].found); select(past[at].sel); changed(); };

    const kind = () => { const found = units()[last.a.u]; return found ? KINDS[found.nodeName] : "paragraph"; };
    const button = (name) => tools.querySelector(`[data-do=${name}]`);
    const press = () => {
      const here = document.activeElement === box, now = here ? kind() : "";
      const set = (name, on) => button(name).setAttribute("aria-pressed", String(on));
      set("heading", now === "heading");
      set("list", now === "item");
      set("bold", here && now !== "heading" && document.queryCommandState("bold"));
      button("bold").setAttribute("aria-disabled", String(now === "heading")); // a heading is bold already
      button("undo").setAttribute("aria-disabled", String(at === 0));
      button("redo").setAttribute("aria-disabled", String(at === past.length - 1));
    };
    const changed = (told = true) => {
      const found = blocks();
      area.value = marks(found.filter((one) => one.runs.some(([text]) => text.trim())));
      box.classList.toggle("empty", found.length < 2 && !length(found.length ? found[0].runs : []) && kind() === "paragraph");
      press();
      if (told) form.dispatchEvent(new Event("input", { bubbles: true }));
    };
    // a change of the blocks: `then` gets them with what is selected, and gives them back with where the caret goes
    const edit = (then, sel = last) => {
      const [found, now] = then(blocks(), sel);
      draw(found);
      select(now);
      record(false);
      changed();
    };
    const at1 = (u, o) => ({ a: { u, o }, b: { u, o } });
    const cut = (found, { a, b }) => {
      if (a.u === b.u && a.o === b.o) return found;
      const whole = { kind: found[a.u].kind, runs: [...slice(found[a.u].runs, 0, a.o), ...slice(found[b.u].runs, b.o)] };
      return [...found.slice(0, a.u), whole, ...found.slice(b.u + 1)];
    };
    const insert = (added) => {
      if (added.length) edit((before, sel) => {
        const found = cut(before, sel), { u, o } = sel.a, here = found[u];
        const [head, tail] = [slice(here.runs, 0, o), slice(here.runs, o)];
        if (here.kind === "heading" && length(here.runs)) added = [{ kind: "paragraph", runs: [[added.map((one) => one.runs.map(([text]) => text).join("")).join(" ").replace(/\s+/g, " "), false]] }];
        if (added.length === 1 && added[0].kind === "paragraph") return [[...found.slice(0, u), { ...here, runs: [...head, ...added[0].runs, ...tail] }, ...found.slice(u + 1)], at1(u, o + length(added[0].runs))];
        const all = [...(length(head) ? [{ ...here, runs: head }] : []), ...added], end = u + all.length - 1;
        if (length(tail)) all.push({ ...here, runs: tail });
        return [[...found.slice(0, u), ...all, ...found.slice(u + 1)], at1(end, length(added[added.length - 1].runs))];
      });
    };
    const part = () => edit((before, sel) => { // Enter
      const found = cut(before, sel), { u, o } = sel.a, here = found[u];
      if (here.kind === "item" && !length(here.runs)) return [[...found.slice(0, u), { ...here, kind: "paragraph" }, ...found.slice(u + 1)], at1(u, 0)];
      const [head, tail] = [slice(here.runs, 0, o), slice(here.runs, o)];
      const kinds = here.kind === "heading" ? (length(tail) ? ["paragraph", "heading"] : ["heading", "paragraph"]) : [here.kind, here.kind];
      if (here.kind === "heading" && length(head)) kinds[0] = "heading";
      return [[...found.slice(0, u), { kind: kinds[0], runs: head }, { kind: kinds[1], runs: tail }, ...found.slice(u + 1)], at1(u + 1, 0)];
    });
    const turn = (to) => edit((found, { a, b }) => { // the blocks selected become `to`, or paragraphs again
      const on = found.slice(a.u, b.u + 1).every((one) => one.kind === to), out = found.slice(0, a.u);
      let from = null, end = null;
      found.slice(a.u, b.u + 1).forEach((one, n) => {
        const next = on ? "paragraph" : to;
        let parts = [one.runs];
        if (next === "item" && one.kind === "paragraph") { // each of its lines is an item
          parts = [[]];
          for (const [text, bold] of one.runs) text.split("\n").forEach((line, k) => { if (k) parts.push([]); if (line) parts[parts.length - 1].push([line, bold]); });
        } else if (next === "heading") parts = [one.runs.map(([text]) => [text.replace(/\n/g, " "), false])];
        const place1 = (o) => { let k = 0; while (parts.length > 1 && k < parts.length - 1 && o > length(parts[k])) { o -= length(parts[k]) + 1; k += 1; } return { u: out.length + k, o }; };
        if (n === 0) from = place1(a.o);
        if (n === b.u - a.u) end = place1(b.o);
        out.push(...parts.map((runs) => ({ kind: next, runs })));
      });
      return [[...out, ...found.slice(b.u + 1)], { a: from, b: end }];
    });
    const bold = () => {
      if (last.a.u === last.b.u && last.a.o === last.b.o) { if (kind() !== "heading") { document.execCommand("bold"); press(); } return; }
      edit((found, { a, b }) => {
        const mine = (n) => [n === a.u ? a.o : 0, n === b.u ? b.o : Infinity];
        const inside = found.slice(a.u, b.u + 1).filter((one) => one.kind !== "heading");
        const on = inside.length > 0 && found.every((one, n) => n < a.u || n > b.u || one.kind === "heading" || slice(one.runs, ...mine(n)).every(([text, heavy]) => heavy || !text.trim()));
        return [found.map((one, n) => {
          if (n < a.u || n > b.u || one.kind === "heading") return one;
          const [from, to] = mine(n);
          return { ...one, runs: [...slice(one.runs, 0, from), ...slice(one.runs, from, to).map(([text]) => [text, !on]), ...slice(one.runs, to)] };
        }), { a, b }];
      });
    };
    const act = (name) => {
      const kept = last;
      if (document.activeElement !== box) { box.focus({ preventScroll: true }); select(kept); }
      ({ bold, heading: () => turn("heading"), list: () => turn("item"), undo: () => travel(-1), redo: () => travel(1) })[name]();
    };
    document.addEventListener("selectionchange", () => { const range = caret(); if (range) { last = span(range); press(); } });
    for (const name of ["focus", "blur"]) box.addEventListener(name, press);

    // the toolbar is one stop of the keyboard; the arrows go from a button to the next
    const buttons = [...tools.querySelectorAll("button")];
    buttons.forEach((b, n) => { b.tabIndex = n ? -1 : 0; });
    tools.addEventListener("mousedown", (e) => e.preventDefault()); // what is selected stays selected
    tools.addEventListener("click", (e) => { const b = e.target.closest("[data-do]"); if (b) act(b.dataset.do); });
    tools.addEventListener("keydown", (e) => {
      const now = buttons.indexOf(document.activeElement);
      const to = { ArrowRight: now + 1, ArrowLeft: now - 1, Home: 0, End: buttons.length - 1 }[e.key];
      if (to === undefined) return;
      e.preventDefault();
      const next = buttons[(to + buttons.length) % buttons.length];
      for (const b of buttons) b.tabIndex = b === next ? 0 : -1;
      next.focus();
    });

    box.addEventListener("beforeinput", (e) => {
      const type = e.inputType, range = caret();
      if (range) last = span(range);
      const { a, b } = last, one = a.u === b.u && a.o === b.o;
      const instead = (then) => { if (e.cancelable) { e.preventDefault(); then(); } };
      if (type === "insertParagraph" || (type === "insertLineBreak" && kind() !== "paragraph")) instead(part);
      else if (type === "insertLineBreak") instead(() => insert([{ kind: "paragraph", runs: [["\n", false]] }]));
      else if (type.startsWith("format")) instead(type === "formatBold" ? bold : () => {});
      else if (type === "historyUndo" || type === "historyRedo") instead(() => travel(type === "historyUndo" ? -1 : 1));
      else if (type.startsWith("delete")) {
        const target = e.getTargetRanges && e.getTargetRanges()[0], back = /Backward$/.test(type);
        if (one && back && a.o === 0) instead(() => {
          if (kind() !== "paragraph") turn(kind());
          else if (a.u) edit((found) => { const end = length(found[a.u - 1].runs); return [cut(found, { a: { u: a.u - 1, o: end }, b: a }), at1(a.u - 1, end)]; });
        });
        else if (one && /Forward$/.test(type) && a.o === length(blocks()[a.u].runs)) instead(() => { if (units()[a.u + 1]) edit((found) => [cut(found, { a, b: { u: a.u + 1, o: 0 } }), at1(a.u, a.o)]); });
        else {
          const gone = target && one ? span(target) : last;
          if (gone.a.u !== gone.b.u) instead(() => edit((found) => {
            const kept = cut(found, gone);
            if (kept.length === 1 && !length(kept[0].runs)) kept[0].kind = "paragraph"; // all of it: a blank page
            return [kept, at1(gone.a.u, gone.a.o)];
          }));
        }
      } else if (a.u !== b.u && e.data) instead(() => insert([{ kind: "paragraph", runs: [[e.data, false]] }]));
    });
    box.addEventListener("keydown", (e) => {
      if (e.isComposing || !(mac ? e.metaKey : e.ctrlKey) || e.altKey) return;
      const key = e.key.toLowerCase();
      if (key === "z") { e.preventDefault(); travel(e.shiftKey ? 1 : -1); }
      else if (key === "y" && !mac) { e.preventDefault(); travel(1); }
      else if (key === "b") { e.preventDefault(); bold(); }
      else if (key === "i" || key === "u") e.preventDefault();
    });
    box.addEventListener("input", (e) => {
      if (!proper() && !e.isComposing) { const found = read(box); draw(found); const end = units().length - 1; select(at1(end, length(runsOf(units()[end])))); }
      const range = caret();
      if (range) last = span(range);
      if (e.inputType && e.inputType.startsWith("delete") && units().length === 1 && kind() === "heading" && !length(runsOf(units()[0]))) { turn("heading"); return; }
      record(true);
      // "- " and "# " at the start of a paragraph do what they do in other editors
      if (e.data && e.data.endsWith(" ") && kind() === "paragraph") {
        const typed = /^(#|[-*•])[ \u00a0]/.exec(runsOf(units()[last.a.u]).map(([text]) => text).join(""));
        if (typed && last.a.o === 2) {
          const { u } = last.a, to = typed[1] === "#" ? "heading" : "item";
          edit((found) => [found.map((one, n) => (n === u ? { kind: to, runs: slice(one.runs, 2) } : one)), at1(u, 0)]);
          return;
        }
      }
      e.stopPropagation(); // the form hears of it from here, once the marks are written
      changed();
    });

    const take = (data) => {
      const image = [...data.files].find((f) => f.type.startsWith("image/"));
      const styled = data.getData("text/html"), text = data.getData("text/plain");
      if (image && takeImage && !text.trim()) takeImage(image);
      else {
        const found = styled ? parse(styled, true) : readText(text), runs = found.length === 1 && found[0].kind === "paragraph" ? found[0].runs : null;
        if (runs && /^[ \u00a0]/.test(text)) runs.unshift([" ", false]); // words alone keep the spaces around them
        if (runs && /[ \u00a0]$/.test(text)) runs.push([" ", false]);
        insert(found);
      }
    };
    box.addEventListener("paste", (e) => { e.preventDefault(); const range = caret(); if (range) last = span(range); take(e.clipboardData); });
    box.addEventListener("dragstart", (e) => e.preventDefault());
    box.addEventListener("drop", (e) => {
      e.preventDefault();
      if ([...e.dataTransfer.files].length) return; // the form takes the images
      const now = document.caretPositionFromPoint ? document.caretPositionFromPoint(e.clientX, e.clientY) : null;
      const range = !now && document.caretRangeFromPoint ? document.caretRangeFromPoint(e.clientX, e.clientY) : null;
      const [node, offset] = now ? [now.offsetNode, now.offset] : range ? [range.startContainer, range.startOffset] : [null, 0];
      box.focus();
      if (node && box.contains(node)) { const to = place(node, offset); select({ a: to, b: to }); }
      take(e.dataTransfer);
    });
    if (title) title.addEventListener("keydown", (e) => {
      if ((e.key === "Enter" || e.key === "ArrowDown") && !e.isComposing) { e.preventDefault(); box.focus(); }
    });
    const fill = (text) => { draw(parse(text)); last = at1(0, 0); past = []; at = 0; record(false); changed(false); };
    fill(editor.querySelector("template").innerHTML);
    return { box, fill, html: () => html(blocks()) };
  };

  // -- what is written is a draft the bridge keeps (outbox.py): saved as one types, one save at a time ----------------
  // A save says which revision it changes, so that a draft open in two windows is never written over by the older one,
  // and which page it is of and its number there: it may follow one whose answer never came back.
  const drafts = (form, { state, address = () => {} }) => {
    const { client_id: ident, revision } = form.elements, data = form.elements.image_data;
    const page = [...crypto.getRandomValues(new Uint32Array(3))].map((n) => n.toString(36)).join("");
    let dirty = false, busy = null, stopped = false, again = 0, turn = 0;
    const body = () => {
      const fields = new URLSearchParams();
      for (const [name, value] of new FormData(form)) if (typeof value === "string" && !/^(image_data|try_on|template_name|mark)$/.test(name)) fields.append(name, value);
      if (data && data.value) fields.set("image_data", data.value);
      fields.set("page", page);
      fields.set("turn", String(turn += 1));
      return fields;
    };
    const say = (text) => { if (state && state.textContent !== text) state.textContent = text; };
    const save = async () => {
      if (stopped || busy || !dirty || form.dataset.leaving) return busy;
      clearTimeout(again);
      again = 0;
      dirty = false;
      const fields = body(), image = fields.get("image_data") || "";
      const ask = async () => {
        const answer = await fetch("/admin/messages/draft", { method: "POST", credentials: "same-origin", body: fields }).catch(() => null);
        const out = answer && (answer.redirected || answer.status === 401 || answer.status === 403);
        const told = answer && !out ? await answer.json().catch(() => null) : null;
        if (told && told.error) { stopped = true; say(told.error); return; } // sent, erased or changed elsewhere: it is not written over
        if (!told) { dirty = true; say(out ? form.dataset.signedOut : form.dataset.notKept); again = setTimeout(save, 8000); return; }
        revision.value = told.revision;
        if (image && data.value === image) { form.elements.image.value = told.image; data.value = ""; } // the bridge has it now
        await pressed;
        say(told.revision ? form.dataset.kept : "");
        address(told.revision ? ident.value : "");
      };
      busy = ask();
      await busy;
      busy = null;
      if (dirty && !again) save();
      return null;
    };
    const soon = wait(700, save);
    addEventListener("online", save);
    // the page goes: what was typed a moment ago is sent along, short enough for the browser to carry it
    addEventListener("pagehide", () => {
      if (stopped || !(dirty || busy) || form.dataset.leaving) return;
      const fields = body();
      if (fields.has("image_data")) { fields.delete("image_data"); fields.set("image_waits", "1"); }
      if (fields.toString().length < 60000) fetch("/admin/messages/draft", { method: "POST", credentials: "same-origin", body: fields, keepalive: true }).catch(() => {});
      dirty = false;
    });
    addEventListener("beforeunload", (e) => { if (!form.dataset.leaving && dirty && again) e.preventDefault(); }); // only when it could not be kept
    return {
      changed: () => { dirty = true; soon(); },
      now: async () => { while (busy) await busy; if (dirty) await save(); }, // before the form goes
      kept: () => Number(revision.value) > 0,
    };
  };

  // -- an answer in a conversation: the text alone --------------------------------------------------------------------
  const reply = document.querySelector("[data-reply]");
  if (reply) {
    const editor = reply.querySelector("[data-rich]"), area = reply.elements.body;
    const text = editor ? rich(editor, reply) : null;
    const draft = drafts(reply, { state: reply.querySelector("[data-state]") });
    reply.addEventListener("input", draft.changed);
    if ("given" in reply.dataset) draft.changed();
    reply.addEventListener("submit", (e) => {
      const opens = e.submitter && e.submitter.name === "open";
      if (area.value.trim() && !opens) { reply.dataset.leaving = "1"; return; }
      e.preventDefault();
      e.stopImmediatePropagation();
      if (opens) { // the editor goes on with the draft
        draft.now().then(() => location.assign(`/admin/messages/new?${draft.kept() ? `draft=${reply.elements.client_id.value}` : `to=${encodeURIComponent(reply.elements.user.value)}`}`));
        return;
      }
      (text ? text.box : area).focus();
    }, true);
    addEventListener("pageshow", () => { delete reply.dataset.leaving; });
  }

  // -- the whole editor -------------------------------------------------------------------------------------------------
  const form = document.querySelector("[data-compose]");
  if (!form) return;
  const one = (name, from = form) => from.querySelector(`[data-${name}]`);
  const all = (name, from = form) => [...from.querySelectorAll(`[data-${name}]`)];
  const changed = () => form.dispatchEvent(new Event("input", { bubbles: true }));
  const state = one("state"), say = one("say");

  // the image, drawn again (which drops what the file says of its place and date) as a PNG or a JPEG within the bounds
  const field = one("image-field");
  let picture = null, busy = null, takeImage = null;
  if (field) {
    const file = one("image"), now = one("image-now"), data = one("image-data"), canvas = now.querySelector("canvas");
    const wrong = field.querySelector("[data-fault=image]"), pick = one("pick"), off = one("image-off"), again = one("pick-again");
    field.hidden = false;
    off.hidden = again.hidden = false;
    let turn = 0;
    const show = (image, w, h, behind = false) => {
      canvas.width = w;
      canvas.height = h;
      const pen = canvas.getContext("2d");
      if (behind) { pen.fillStyle = "#0b1424"; pen.fillRect(0, 0, w, h); } // a JPEG has no transparency
      pen.imageSmoothingQuality = "high";
      pen.drawImage(image, 0, 0, w, h);
    };
    const settle = (on) => {
      picture = on ? canvas : null;
      canvas.hidden = !on;
      now.hidden = !on;
      pick.hidden = on;
      for (const old of now.querySelectorAll("img")) old.remove();
    };
    const prepare = async (blob) => {
      const mine = (turn += 1);
      wrong.hidden = true;
      try {
        const image = await createImageBitmap(blob);
        const most = 512 * 1024, scale = Math.min(1, 1280 / image.width, 720 / image.height);
        const [w, h] = [Math.round(image.width * scale), Math.round(image.height * scale)];
        if (w < 64 || h < 64) throw new Error("too small");
        if (mine !== turn) return;
        const fits = (url) => (url.split(",")[1].length * 0.75 <= most ? url.split(",")[1] : "");
        let found = "";
        if (blob.type === "image/png") { show(image, w, h); found = fits(canvas.toDataURL("image/png")); }
        for (const quality of [0.9, 0.8, 0.65, 0.5, 0.3]) {
          if (found) break;
          show(image, w, h, true);
          found = fits(canvas.toDataURL("image/jpeg", quality));
        }
        if (!found) throw new Error("too large");
        data.value = found;
        form.elements.image.value = "";
        settle(true);
      } catch {
        if (mine !== turn) return;
        if (!data.value && !form.elements.image.value) settle(false);
        wrong.querySelector("span").textContent = file.dataset.failed;
        wrong.hidden = false;
      } finally {
        if (mine === turn) { busy = null; file.value = ""; changed(); }
      }
    };
    takeImage = (blob) => (busy = prepare(blob));
    const kept = now.querySelector("img"); // the bridge has it already
    if (kept) {
      const ready = () => { if (!kept.naturalWidth || data.value) return; show(kept, kept.naturalWidth, kept.naturalHeight); settle(true); changed(); };
      if (kept.complete) ready(); else kept.addEventListener("load", ready);
    }
    pick.addEventListener("click", () => file.click());
    again.addEventListener("click", () => file.click());
    file.addEventListener("change", () => { if (file.files[0]) takeImage(file.files[0]).then(() => { if (!again.closest("[hidden]")) again.focus(); }); });
    off.addEventListener("click", () => { turn += 1; busy = null; data.value = form.elements.image.value = ""; settle(false); pick.focus(); changed(); });
    // an image may be dropped anywhere on the form
    for (const name of ["dragover", "dragleave", "drop"]) form.addEventListener(name, (e) => {
      if (![...(e.dataTransfer ? e.dataTransfer.types : [])].includes("Files")) return;
      e.preventDefault();
      form.classList.toggle("over-it", name === "dragover");
      const dropped = name === "drop" && [...e.dataTransfer.files].find((f) => f.type.startsWith("image/"));
      if (dropped) takeImage(dropped);
    });
    takeImage.from = (base64) => takeImage(new Blob([Uint8Array.from(atob(base64), (c) => c.charCodeAt(0))], { type: base64.startsWith("iVBOR") ? "image/png" : "image/jpeg" }));
  }

  const editor = form.querySelector("[data-rich]");
  const text = editor ? rich(editor, form, takeImage) : null;
  if (!text) form.elements.body.required = false; // said beside the field, like the rest

  // a game or a homebrew by its name: a list under the field, which the arrows go through
  let lists = 0;
  const finder = (input) => {
    const real = el("input", { type: "hidden", name: input.name, value: input.value });
    const id = `found-${(lists += 1)}`, list = el("ul", { className: "found", id, hidden: true });
    const bare = (value) => value.replace(/\s*\[[^\]]*\]$/, "");
    let names = [], at = -1, turn = 0;
    input.removeAttribute("name");
    list.setAttribute("role", "listbox");
    list.setAttribute("aria-label", input.placeholder);
    for (const [name, value] of [["role", "combobox"], ["aria-autocomplete", "list"], ["aria-expanded", "false"], ["aria-controls", id]]) input.setAttribute(name, value);
    const holder = el("span", { className: "finder" });
    input.before(holder);
    holder.append(input);
    input.closest("label").after(real);
    holder.append(list);
    const show = (on) => { list.hidden = !on; input.setAttribute("aria-expanded", String(on)); if (!on) { at = -1; input.removeAttribute("aria-activedescendant"); } };
    const mark = (n) => {
      at = n;
      [...list.children].forEach((li, k) => li.setAttribute("aria-selected", String(k === n)));
      if (n < 0) input.removeAttribute("aria-activedescendant"); else { input.setAttribute("aria-activedescendant", `${id}-${n}`); list.children[n].scrollIntoView({ block: "nearest" }); }
    };
    const choose = (n) => { real.value = names[n]; input.value = bare(names[n]); show(false); changed(); };
    const ask = async () => {
      const mine = (turn += 1);
      const answer = await fetch(`/admin/messages/find?${new URLSearchParams({ kind: input.dataset.find, q: input.value })}`, { credentials: "same-origin" }).catch(() => null);
      if (mine !== turn || !answer || !answer.ok || document.activeElement !== input) return;
      names = await answer.json();
      list.replaceChildren(...names.map((name, n) => {
        const li = el("li", { id: `${id}-${n}`, textContent: bare(name) });
        li.setAttribute("role", "option");
        li.setAttribute("aria-selected", "false");
        return li;
      }));
      if (!names.length) { const li = el("li", { className: "none", textContent: input.dataset.none }); li.setAttribute("role", "option"); li.setAttribute("aria-disabled", "true"); list.append(li); }
      show(true);
    };
    const later = wait(150, ask);
    input.addEventListener("input", () => { real.value = input.value; later(); });
    input.addEventListener("click", () => { if (list.hidden) ask(); });
    list.addEventListener("mousedown", (e) => e.preventDefault());
    list.addEventListener("click", (e) => { e.preventDefault(); const n = [...list.children].indexOf(e.target.closest("li")); if (names[n]) choose(n); });
    input.addEventListener("blur", () => show(false));
    input.addEventListener("keydown", (e) => {
      if (e.isComposing) return;
      if (e.key === "ArrowDown" || e.key === "ArrowUp") {
        e.preventDefault();
        if (list.hidden) ask(); else if (names.length) mark((at + (e.key === "ArrowDown" ? 1 : at < 0 ? 0 : -1) + names.length) % names.length);
      } else if (e.key === "Enter") { e.preventDefault(); if (!list.hidden && at >= 0) choose(at); }
      else if (e.key === "Escape" && !list.hidden) { e.stopPropagation(); show(false); }
    });
    const sync = () => { input.value = bare(real.value); };
    sync();
    real.sync = sync;
  };
  for (const input of all("find")) finder(input);

  // the buttons: a row for each, the ones left out hidden
  const rows = all("button"), more = one("more");
  const kindOf = (row) => row.querySelector("select");
  const fieldsOf = (row) => [...row.querySelectorAll("[name]")].filter((input) => input !== kindOf(row));
  const arrange = () => {
    const shown = rows.filter((row) => !row.hidden);
    for (const row of rows) {
      const kind = kindOf(row).value;
      for (const part of all("for", row)) part.hidden = part.dataset.for !== kind;
      one("up", row).hidden = shown.indexOf(row) < 1;
    }
    more.hidden = shown.length === rows.length;
  };
  // what a row holds goes to another, or goes: the rows themselves stay in their order
  const values = (row) => [kindOf(row), ...fieldsOf(row)].map((input) => input.value);
  const give = (row, held) => { [kindOf(row), ...fieldsOf(row)].forEach((input, n) => { input.value = held ? held[n] : input.nodeName === "SELECT" && n ? input.options[0].value : ""; if (input.sync) input.sync(); }); };
  if (rows.length) {
    const clear = (row) => { for (const fault of row.querySelectorAll(".fault")) fault.hidden = true; kindOf(row).removeAttribute("aria-invalid"); };
    rows.forEach((row, n) => {
      row.hidden = !kindOf(row).value;
      one("off", row).hidden = false;
      kindOf(row).addEventListener("change", () => { clear(row); arrange(); });
      one("up", row).addEventListener("click", () => {
        const [mine, above] = [values(row), values(rows[n - 1])];
        give(row, above); give(rows[n - 1], mine);
        arrange(); changed();
        kindOf(rows[n - 1]).focus();
      });
      one("off", row).addEventListener("click", () => {
        const shown = rows.filter((r) => !r.hidden), at = shown.indexOf(row);
        for (let k = at; k < shown.length - 1; k += 1) give(shown[k], values(shown[k + 1]));
        give(shown[shown.length - 1]);
        shown[shown.length - 1].hidden = true;
        rows.forEach(clear);
        arrange(); changed();
        more.focus();
      });
    });
    more.addEventListener("click", () => { const row = rows.find((r) => r.hidden); row.hidden = false; arrange(); kindOf(row).focus(); });
    arrange();
  }

  // a quiet message only waits in the list, and a banner or a full screen needs an end: the choice follows
  const radios = (name) => [...form.querySelectorAll(`[type=radio][name=${name}]`)];
  const checked = (name) => (radios(name).find((r) => r.checked) || { value: "" }).value;
  const check = (name, value) => { const found = radios(name).find((r) => r.value === value); if (found) found.checked = true; };
  let was = { display: "", days: "" };
  const follow = () => {
    const quiet = checked("level") === "quiet";
    if (quiet && !was.display && checked("display") !== "list") { was.display = checked("display"); check("display", "list"); }
    if (!quiet && was.display) { check("display", was.display); was.display = ""; }
    for (const r of radios("display")) r.disabled = quiet && r.value !== "list";
    const ends = /^(banner|poster)$/.test(checked("display"));
    if (ends && !checked("days")) { was.days = "none"; check("days", "7"); }
    if (!ends && was.days) { if (checked("days") === "7") check("days", ""); was.days = ""; }
    for (const r of radios("days")) if (!r.value) r.disabled = ends;
  };

  // who receives it: the button names them
  const main = one("main"), label = main && main.querySelector(".now");
  const aim = () => {
    if (!main) return;
    const person = form.elements.user.value;
    if (checked("to") === "one") {
      label.textContent = person ? main.dataset.one.replace("{name}", person) : main.dataset.nobody;
    } else label.textContent = main.dataset.all;
  };

  // when it leaves: a day and a time of this browser's zone, which the bridge gets in UTC
  const plan = one("when"), whenField = form.elements.when;
  let sayWhen = () => {};
  if (plan) {
    const lang = document.documentElement.lang || "en", said = one("said"), quick = one("quick");
    const at = el("input", { type: "hidden", name: "at" });
    form.append(at);
    const two = (n) => String(n).padStart(2, "0");
    const typed = (d) => `${d.getFullYear()}-${two(d.getMonth() + 1)}-${two(d.getDate())}T${two(d.getHours())}:${two(d.getMinutes())}`;
    const whole = new Intl.DateTimeFormat(lang, { weekday: "long", day: "numeric", month: "long", hour: "numeric", minute: "2-digit", timeZoneName: "short" });
    const near = new Intl.RelativeTimeFormat(lang, { numeric: "auto" });
    const place = Intl.DateTimeFormat().resolvedOptions().timeZone;
    const kept = plan.dataset.at && plan.dataset.at !== "gap" ? new Date(plan.dataset.at) : null;
    if (kept && !Number.isNaN(+kept)) whenField.value = typed(kept); // written in another zone, it is the same moment here
    const upper = (words) => words.charAt(0).toLocaleUpperCase(lang) + words.slice(1);
    const distance = (d) => {
      const minutes = Math.round((d - Date.now()) / 60000);
      return minutes < 90 ? near.format(minutes, "minute") : minutes < 2160 ? near.format(Math.round(minutes / 60), "hour") : near.format(Math.round(minutes / 1440), "day");
    };
    sayWhen = () => {
      const d = whenField.value ? new Date(whenField.value) : null;
      const right = d && !Number.isNaN(+d), gap = right && typed(d) !== whenField.value.slice(0, 16); // the clocks jump over it
      at.value = !right ? "" : gap ? "gap" : d.toISOString().replace(/\.\d+Z$/, "Z");
      whenField.min = typed(new Date());
      for (const b of quick.children) b.setAttribute("aria-pressed", String(b.value === whenField.value));
      const coming = right && !gap && d > Date.now(), again = coming && typed(new Date(+d + 3600000)) === typed(d);
      said.hidden = !coming;
      if (coming) {
        const [before, after] = plan.dataset.says.split("{when}");
        said.replaceChildren(before, el("b", { textContent: whole.format(d) }), after, ` ${upper(distance(d))} · ${place}`, ...(again ? [el("br"), plan.dataset.twice] : []));
      }
    };
    // the moments one most often means, in the words of the language
    const day = new Intl.RelativeTimeFormat(lang, { numeric: "auto" }), hour = new Intl.DateTimeFormat(lang, { hour: "numeric", minute: "2-digit" }), weekday = new Intl.DateTimeFormat(lang, { weekday: "long" });
    const moment = (days, h) => { const d = new Date(); return new Date(d.getFullYear(), d.getMonth(), d.getDate() + days, h); };
    const monday = ((8 - new Date().getDay()) % 7) || 7;
    const offered = [[0, 19], [1, 9], [1, 19], ...(monday > 1 ? [[monday, 9]] : [])].filter(([days, h]) => moment(days, h) - Date.now() > 900000);
    for (const [days, h] of offered) {
      const d = moment(days, h), name = days < 2 ? day.format(days, "day") : weekday.format(d);
      const b = el("button", { type: "button", value: typed(d), textContent: `${upper(name)}, ${hour.format(d)}` });
      b.addEventListener("click", () => { whenField.value = b.value; changed(); });
      quick.append(b);
    }
    quick.hidden = false;
    setInterval(sayWhen, 30000);
    sayWhen();
    for (const r of form.querySelectorAll("[name=leaves]")) r.addEventListener("change", () => { if (r.value === "later" && r.checked && !whenField.value && offered.length) { whenField.value = quick.children[Math.min(1, offered.length - 1)].value; changed(); } });
  }

  // -- what the console shows, asked of the bridge, so that the message is read in one place alone --------------------
  const seen = one("seen"), looks = all("look"), counter = one("count");
  let view = checked("display") || "list", faults = [], told = "", abort = null, newest = null;
  let tried = all("fault").some((p) => !p.hidden);
  const draw = () => {
    for (const screen of all("view", seen)) screen.hidden = screen.dataset.view !== view;
    for (const bar of looks) for (const b of bar.children) b.setAttribute("aria-pressed", String(b.value === (bar.dataset.look === "view" ? view : seen.dataset[bar.dataset.look])));
    if (picture) for (const slot of all("picture", seen)) {
      const copy = el("canvas", { width: picture.width, height: picture.height });
      copy.getContext("2d").drawImage(picture, 0, 0);
      slot.replaceChildren(copy);
    }
  };
  const blame = () => { // beside each field, what is wrong with it: once the person tried to send
    for (const p of all("fault")) {
      const found = faults.find((f) => f.field === p.dataset.fault), name = p.dataset.fault;
      if (/^(image|try_on|follow|template_name)$/.test(name)) continue;
      const show = tried && !!found;
      p.hidden = !show;
      if (show) p.querySelector("span").textContent = found.text;
      for (const input of name === "body" && text ? [text.box] : name === "days" || name === "level" || name === "display" ? radios(name) : [form.elements[name]].filter((x) => x && x.setAttribute)) {
        if (show) { input.setAttribute("aria-invalid", "true"); input.setAttribute("aria-describedby", p.id); }
        else { input.removeAttribute("aria-invalid"); input.removeAttribute("aria-describedby"); }
      }
    }
  };
  const ask = async () => {
    if (abort) abort.abort();
    const mine = (abort = new AbortController());
    const fields = new URLSearchParams(new FormData(form));
    fields.delete("image_data");
    if (picture) fields.set("pictured", "1");
    const answer = await fetch("/admin/messages/preview", { method: "POST", credentials: "same-origin", body: fields, signal: mine.signal }).catch(() => null);
    const page = answer && answer.ok && !answer.redirected ? await answer.text().catch(() => "") : "";
    await pressed;
    if (mine.signal.aborted) return newest; // what was typed since is asked already: its answer is the one that counts
    if (!page) return false;
    const fresh = el("template");
    fresh.innerHTML = page;
    const scrolls = () => [...seen.querySelectorAll(".poster .text,.poster .words,.list .talk-area")], tops = scrolls().map((x) => x.scrollTop);
    seen.replaceChildren(fresh.content);
    const checks = one("checks", seen);
    faults = [...checks.querySelectorAll(".is-todo")].map((li) => ({ field: li.dataset.field || "", text: li.querySelector("b").textContent }));
    const used = Number(one("size", seen).dataset.size), most = form.elements.body.maxLength;
    const number = new Intl.NumberFormat(document.documentElement.lang);
    counter.hidden = !used;
    counter.textContent = form.dataset.of.replace("{count}", number.format(used)).replace("{most}", number.format(most));
    counter.classList.toggle("near", used > most * 0.85 && used <= most);
    counter.classList.toggle("over", used > most);
    const words = checks.innerText.trim();
    if (told && words !== told) say.textContent = words;
    told = words;
    draw();
    scrolls().forEach((x, n) => { x.scrollTop = tops[n] || 0; });
    blame();
    return true;
  };
  const look = () => (newest = ask());
  // what is kept has an address: a reload, or the way back, finds it
  for (const plain of all("plain")) if (plain.name === "keep") plain.hidden = true;
  const start = one("starts"), carried = all("carry").map((a) => [a, a.getAttribute("href")]);
  const draft = "keeps" in form.dataset ? drafts(form, {
    state,
    address: (ident) => {
      const url = new URL(location.href);
      for (const name of ["m", "template"]) url.searchParams.delete(name);
      if (ident) { url.searchParams.set("draft", ident); url.searchParams.delete("to"); } else url.searchParams.delete("draft");
      if (url.href !== location.href) history.replaceState(null, "", url);
      for (const [a, href] of carried) { const to = new URL(href, location.href); if (ident) to.searchParams.set("draft", ident); else to.searchParams.delete("draft"); a.href = to.href; }
      one("forget").hidden = !ident;
    },
  }) : { changed: () => {}, now: async () => {}, kept: () => false };
  for (const [a] of carried) a.addEventListener("click", async (e) => { // what is typed goes along
    if (e.ctrlKey || e.metaKey || e.shiftKey) return;
    e.preventDefault();
    await draft.now();
    location.assign(a.href);
  });
  const lookSoon = wait(250, look);
  let checkedOnce = false;
  form.addEventListener("input", () => { checkedOnce = false; if (start) start.hidden = true; follow(); aim(); sayWhen(); draft.changed(); lookSoon(); });
  form.addEventListener("change", (e) => { if (e.target.name === "display") { view = e.target.value; draw(); } if (e.target.name === "level") { view = checked("display") || view; draw(); } });
  follow();
  aim();
  if ("given" in form.dataset) draft.changed();
  for (const bar of looks) {
    bar.hidden = false;
    bar.addEventListener("click", (e) => { const b = e.target.closest("button"); if (!b) return; if (bar.dataset.look === "view") view = b.value; else seen.dataset[bar.dataset.look] = b.value; draw(); });
  }
  seen.dataset.mode = document.documentElement.dataset.theme === "light" ? "light" : "dark";
  draw();
  look();

  // the preview in the whole window: the same one, moved there and back
  const preview = one("preview"), home = preview.nextElementSibling, side = preview.parentNode;
  const larger = el("dialog", { className: "larger" });
  larger.setAttribute("aria-labelledby", "preview-title");
  form.append(larger);
  let from = null;
  const enlarge = (e) => {
    from = e.currentTarget;
    larger.append(preview);
    one("larger").hidden = true;
    one("smaller").hidden = false;
    larger.showModal();
    one("smaller").focus();
  };
  one("larger").hidden = one("see").hidden = false;
  one("larger").addEventListener("click", enlarge);
  one("see").addEventListener("click", enlarge);
  one("smaller").addEventListener("click", () => larger.close());
  larger.addEventListener("click", (e) => { if (e.target === larger) larger.close(); });
  larger.addEventListener("close", () => { side.insertBefore(preview, home); one("larger").hidden = false; one("smaller").hidden = true; if (from) from.focus(); });

  // -- before it goes: what is missing is said beside its field, then only is one asked ---------------------------------
  const last = () => text ? text.box : form.elements.body;
  let asking = false;
  form.addEventListener("click", async (e) => {
    const button = e.target.closest("[data-send],[data-try]");
    if (!button || checkedOnce) return;
    e.preventDefault();
    e.stopPropagation(); // app.js asks once this is right
    if (asking) return; // a second press while the first one is looked at
    asking = true;
    tried = true;
    const trying = button.matches("[data-try]");
    while (busy) await busy; // the image is still being read
    const ok = await look().finally(() => { asking = false; });
    if (ok === false) return state.textContent = form.dataset.offline;
    const stops = trying ? faults.filter((f) => f.field !== "user") : faults;
    if (trying && !form.elements.try_on.value) { const p = form.querySelector("[data-fault=try_on]"); p.querySelector("span").textContent = form.elements.try_on.dataset.missing; p.hidden = false; form.elements.try_on.setAttribute("aria-invalid", "true"); form.elements.try_on.focus(); return; }
    if (stops.length) {
      const name = stops[0].field;
      state.textContent = form.dataset.fix.replace("{count}", stops.length);
      const target = name === "body" || !name ? last() : radios(name)[0] ? radios(name).find((r) => r.checked) || radios(name)[0] : form.elements[name];
      (target || last()).focus();
      (target || last()).scrollIntoView({ block: "center", behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth" });
      return;
    }
    checkedOnce = true;
    button.click();
  }, true);
  form.addEventListener("submit", (e) => { if (!e.submitter || e.submitter.formTarget !== "_blank") form.dataset.leaving = "1"; });
  addEventListener("pageshow", () => { delete form.dataset.leaving; });
})();
