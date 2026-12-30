// SPDX-FileCopyrightText: 2026 JigSawFr
// SPDX-License-Identifier: MIT
// The field where the code of a device is typed (_code_form.html): written as the device shows it, two groups of four,
// and read with the camera from the QR code on the device's screen. Without this script the field takes what it always
// took, and the server reads it the same. Nothing the camera sees leaves this device, and reading approves nothing.
(() => {
  "use strict";
  const form = document.querySelector("form[data-code-form]");
  if (!form) return;
  const field = form.elements.code;
  // the pairing alphabet (spec § 5.2) and how many symbols this server's codes have
  const other = /[^2-9A-HJ-NP-Z]/g;
  const size = Number(field.dataset.symbols) || 8;
  const clean = (text) => text.toUpperCase().replace(other, "");
  const written = (raw, open) => (raw.length > 4 || (open && raw.length === 4) ? `${raw.slice(0, 4)}-${raw.slice(4)}` : raw);

  // the code of a link that a device's QR code holds (`…/pair?code=…`): null for anything else, "" for a link of
  // another address. The link is never followed: only its code is taken.
  const hosts = new Set([location.host, ...(form.dataset.hosts || "").split(" ").filter(Boolean)]);
  const linked = (text) => {
    let url;
    try { url = new URL(text.trim()); } catch { return null; }
    if (!/^https?:$/.test(url.protocol) || !url.pathname.endsWith("/pair")) return null;
    if (!hosts.has(url.host)) return "";
    const raw = clean(url.searchParams.get("code") || "");
    return raw.length === size ? raw : null;
  };
  const plain = (text) => {
    const raw = text.replace(/[\s-]/g, "").toUpperCase();
    return raw.length === size && !raw.match(other) ? raw : null;
  };

  let last = clean(field.value).slice(0, size);
  field.value = written(last, true);

  const format = (event) => {
    if (event && event.isComposing) return;
    const deleting = Boolean(event && event.inputType && event.inputType.startsWith("delete"));
    const at = field.selectionStart ?? field.value.length;
    let before = clean(field.value.slice(0, at)).length;
    let raw = clean(field.value);
    // the key that erased only the dash erases the symbol beyond it
    if (deleting && raw === last && field.value.length < written(last, true).length) {
      if (event.inputType === "deleteContentForward") raw = raw.slice(0, before) + raw.slice(before + 1);
      else if (before > 0) { raw = raw.slice(0, before - 1) + raw.slice(before); before -= 1; }
    }
    // a full code takes nothing more: what is typed in its middle does not push its end out
    if (raw.length > size && last.length === size && event && event.inputType === "insertText") {
      raw = last;
      before = Math.max(0, before - 1);
    }
    raw = raw.slice(0, size);
    before = Math.min(before, raw.length);
    last = raw;
    const open = !deleting || before < raw.length;
    field.value = written(raw, open);
    const dashed = field.value.includes("-");
    const caret = dashed && (before > 4 || (before === 4 && !deleting)) ? before + 1 : before;
    if (document.activeElement === field) field.setSelectionRange(caret, caret);
  };
  field.addEventListener("input", format);
  field.addEventListener("compositionend", () => format());
  field.addEventListener("paste", (event) => {
    const code = linked(event.clipboardData?.getData("text") || "");
    if (!code) return;
    event.preventDefault();
    last = code;
    field.value = written(code, true);
  });

  // -- the camera ----------------------------------------------------------------------------------------
  const scan = form.querySelector("[data-scan-open]");
  const view = form.querySelector("[data-scan-view]");
  const said = form.querySelector("[data-scan-said]");
  if (!scan || !view) return;
  if (!window.isSecureContext || !navigator.mediaDevices?.getUserMedia) {
    form.querySelector("[data-scan-never]").hidden = false;
    return;
  }
  scan.hidden = false;
  const video = view.querySelector("video");
  const canvas = document.createElement("canvas");
  const say = (name) => {
    for (const words of said.children) words.hidden = words.dataset.say !== name;
  };
  let run = 0, stream = null, timer = 0;

  const stop = () => {
    run += 1;
    clearTimeout(timer);
    if (stream) for (const track of stream.getTracks()) track.stop();
    stream = video.srcObject = null;
    view.hidden = true;
    scan.hidden = false;
  };

  const read = (decode, mine) => {
    if (mine !== run) return;
    const { videoWidth: wide, videoHeight: high } = video;
    if (wide && high) {
      const scale = Math.min(1, 800 / Math.max(wide, high));
      canvas.width = Math.round(wide * scale);
      canvas.height = Math.round(high * scale);
      const pen = canvas.getContext("2d", { willReadFrequently: true });
      pen.drawImage(video, 0, 0, canvas.width, canvas.height);
      let text = null;
      try { text = decode(pen.getImageData(0, 0, canvas.width, canvas.height)); } catch { /* no code in this picture */ }
      if (text) {
        const code = linked(text) ?? plain(text);
        if (code) {
          stop();
          say("read");
          last = code;
          field.value = written(code, true);
          form.querySelector("[data-code-go]").focus();
          return;
        }
        say(code === "" ? "elsewhere" : "other");
      }
    }
    timer = setTimeout(() => read(decode, mine), 150);
  };

  scan.addEventListener("click", async () => {
    stop();
    const mine = run;
    scan.hidden = true;
    view.hidden = false;
    say("aim");
    try {
      // the camera first, while the click still counts as the person's own gesture
      const seen = await navigator.mediaDevices.getUserMedia({ video: { facingMode: { ideal: "environment" } }, audio: false });
      if (mine !== run) { for (const track of seen.getTracks()) track.stop(); return; }
      stream = video.srcObject = seen;
      await video.play();
      view.scrollIntoView({ block: "nearest" });
      const { decodeQR } = await import("./qr-decode.js");
      read(decodeQR, mine);
    } catch (error) {
      if (mine !== run) return;
      stop();
      say(error.name === "NotAllowedError" || error.name === "SecurityError" ? "refused" : error.name === "NotFoundError" || error.name === "OverconstrainedError" ? "none" : "failed");
    }
  });
  view.querySelector("[data-scan-stop]").addEventListener("click", () => { stop(); say(""); scan.focus(); });
  view.addEventListener("keydown", (event) => { if (event.key === "Escape") { stop(); say(""); scan.focus(); } });
  form.addEventListener("submit", stop);
  addEventListener("pagehide", stop);
  document.addEventListener("visibilitychange", () => { if (document.hidden && stream) { stop(); say(""); } });
})();
