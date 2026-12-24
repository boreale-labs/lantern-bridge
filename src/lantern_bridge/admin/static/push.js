// The card "This device" of the notifications page, the same for an account and for an operator. The browser is asked
// for its permission on a press of the button only, never when the page opens.
(() => {
  "use strict";
  const card = document.querySelector("[data-push]"), zone = document.querySelector("[data-zone]");
  if (zone) {
    try { zone.value = zone.defaultValue = Intl.DateTimeFormat().resolvedOptions().timeZone || zone.value; } catch (_) { /* the one of the page stays */ }
  }
  const [turnOn, turnOff] = card ? [card.querySelector("[data-push-on]"), card.querySelector("[data-push-off]")] : [];
  if (!turnOn) return;
  const { base, csrf } = card.dataset, wrong = card.querySelector("[data-push-error]");
  const show = (state) => { for (const part of card.querySelectorAll("[data-when]")) part.hidden = part.dataset.when !== state; };
  const complain = (text) => { wrong.textContent = text || ""; wrong.hidden = !text; };
  // An iPad says it is a Mac, but a Mac has no touch screen
  const apple = /iPhone|iPad|iPod/.test(navigator.userAgent) || (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);
  const installed = navigator.standalone === true || matchMedia("(display-mode: standalone)").matches;
  const bytes = (text) => Uint8Array.from(atob(text.replace(/-/g, "+").replace(/_/g, "/").padEnd(Math.ceil(text.length / 4) * 4, "=")), (c) => c.charCodeAt(0));
  const text = (buffer) => btoa(String.fromCharCode(...new Uint8Array(buffer))).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
  const post = (path, fields) => fetch(base + path, { method: "POST", credentials: "same-origin", redirect: "manual", body: new URLSearchParams({ csrf, ...fields }) });
  const keep = (sub, more) => post("/notifications/devices", { endpoint: sub.endpoint, p256dh: text(sub.getKey("p256dh")), auth: text(sub.getKey("auth")), ...more });
  let worker, mine = null;

  const on = (id) => {
    mine = id;
    show("on");
    const here = document.querySelector(`[data-device="${id}"] [data-here]`);
    if (here) here.hidden = false;
  };

  const look = async () => {
    if (!window.isSecureContext) return show("insecure");
    if (!("serviceWorker" in navigator)) return show("none");
    if (!("PushManager" in window) || !("Notification" in window)) return show(apple ? (installed ? "old" : "phone") : "none");
    // A certificate the browser does not trust, accepted by hand, is no safe address for a service worker
    try { worker = await navigator.serviceWorker.register(`${base}/sw.js`, { scope: `${base}/` }); } catch (_) { return show("insecure"); }
    if (Notification.permission === "denied") return show("denied");
    const sub = await worker.pushManager.getSubscription().catch(() => null);
    if (!sub || Notification.permission !== "granted") return show("off");
    const reply = await keep(sub, { renew: "1" }).catch(() => null); // removed from another device: it is off here too
    if (reply && reply.ok) return on((await reply.json()).id);
    return show("off");
  };

  turnOn.addEventListener("click", async () => {
    complain("");
    turnOn.disabled = true;
    try {
      // first, and with nothing awaited before it: Safari wants the press itself to ask
      const answer = await Notification.requestPermission();
      if (answer === "denied") return show("denied");
      if (answer !== "granted") return;
      const got = await fetch(`${base}/notifications/key`, { credentials: "same-origin", redirect: "manual" });
      const { key } = got.ok ? await got.json() : {};
      if (!key) return complain(got.ok ? card.dataset.failed : card.dataset.expired);
      await navigator.serviceWorker.ready;
      let sub = await worker.pushManager.getSubscription();
      const made = sub && sub.options && sub.options.applicationServerKey;
      if (sub && !(made && text(made) === key)) { await sub.unsubscribe(); sub = null; } // for another key of the server
      sub = sub || await worker.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: bytes(key) });
      const reply = await keep(sub);
      if (reply.ok) location.assign(`${base}/notifications?m=device_on`);
      else complain(reply.status === 400 ? card.dataset.failed : card.dataset.expired);
    } catch (_) {
      complain(card.dataset.failed);
    } finally {
      turnOn.disabled = false;
    }
  });

  turnOff.addEventListener("click", async () => {
    turnOff.disabled = true;
    const reply = await post(`/notifications/devices/${mine}/remove`, {}).catch(() => null);
    const sub = await worker.pushManager.getSubscription().catch(() => null);
    if (sub) await sub.unsubscribe().catch(() => {});
    if (reply) location.assign(`${base}/notifications?m=device_removed`);
    turnOff.disabled = false;
  });

  look();
})();
