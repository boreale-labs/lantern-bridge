// Passkeys (WebAuthn): signing in with one, confirming with one, making one. A form holds what to ask the browser
// (data-ask, JSON in base64url) and takes its answer in the field "credential"; the server checks it all. The encoding
// is done here: a password manager that answers in place of the browser may give an object without toJSON().
(() => {
  "use strict";
  const PK = window.PublicKeyCredential, able = Boolean(window.isSecureContext && PK && navigator.credentials);
  const RENEW = 10 * 60 * 1000; // the server's challenge lasts twice as long
  const bytes = (text) => Uint8Array.from(atob(text.replace(/-/g, "+").replace(/_/g, "/").padEnd(Math.ceil(text.length / 4) * 4, "=")), (c) => c.charCodeAt(0));
  const text = (buffer) => { let out = ""; for (const one of new Uint8Array(buffer)) out += String.fromCharCode(one); return btoa(out).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, ""); };
  const listed = (keys) => (keys || []).map((key) => ({ ...key, id: bytes(key.id) }));

  const ask = (json) => {
    const asked = { ...JSON.parse(json) };
    asked.challenge = bytes(asked.challenge);
    if (asked.user) asked.user = { ...asked.user, id: bytes(asked.user.id) };
    if (asked.excludeCredentials) asked.excludeCredentials = listed(asked.excludeCredentials);
    if (asked.allowCredentials) asked.allowCredentials = listed(asked.allowCredentials);
    return asked;
  };
  const written = (found) => {
    const said = found.response, response = { clientDataJSON: text(said.clientDataJSON) };
    if (said.attestationObject) {
      response.attestationObject = text(said.attestationObject);
      response.transports = said.getTransports ? said.getTransports() : [];
    } else {
      response.authenticatorData = text(said.authenticatorData);
      response.signature = text(said.signature);
      if (said.userHandle) response.userHandle = text(said.userHandle);
    }
    return JSON.stringify({ id: text(found.rawId), response });
  };

  for (const form of document.querySelectorAll("form[data-passkey]")) {
    const go = form.querySelector("[data-passkey-go]"), wrong = form.querySelector("[data-passkey-error]");
    const making = form.dataset.passkey === "create";
    const complain = (key) => { wrong.textContent = key ? form.dataset[key] : ""; wrong.hidden = !key; };
    if (!able) { // a way to sign in that does not work is not shown; the page that makes a passkey says why
      if (making) { go.disabled = true; complain("unable"); }
      continue;
    }
    (form.closest("[data-passkey-part]") || form).hidden = false;
    let waiting = null, asked = Date.now(), sent = false;
    const send = (found) => {
      sent = true;
      form.elements.credential.value = written(found);
      form.submit();
    };
    const renew = async () => {
      if (!form.dataset.renew) return;
      const reply = await fetch(form.dataset.renew, { credentials: "same-origin", redirect: "error" }).catch(() => null);
      if (reply && reply.ok) { form.dataset.ask = await reply.text(); asked = Date.now(); }
    };
    // The passkeys offered in the field of the name, as the person types: it waits until one is picked
    const watch = async () => {
      if (!form.dataset.renew || sent || !PK.isConditionalMediationAvailable || !(await PK.isConditionalMediationAvailable())) return;
      const mine = waiting = new AbortController();
      try {
        const found = await navigator.credentials.get({ publicKey: ask(form.dataset.ask), mediation: "conditional", signal: mine.signal });
        if (found && !mine.signal.aborted) send(found);
      } catch (_) { /* stopped, or this browser would not: the button stays */ }
    };
    const stop = () => { if (waiting) waiting.abort(); waiting = null; };

    go.addEventListener("click", async () => {
      complain("");
      stop(); // a browser takes one question at a time
      go.disabled = true;
      go.setAttribute("aria-busy", "true");
      try {
        if (Date.now() - asked > 1.5 * RENEW) await renew(); // the computer slept; else nothing comes between the press and the question
        const publicKey = ask(form.dataset.ask);
        const found = await (making ? navigator.credentials.create({ publicKey }) : navigator.credentials.get({ publicKey }));
        if (found) return send(found);
        complain("cancelled");
      } catch (error) {
        complain(error.name === "InvalidStateError" ? "held" : error.name === "NotAllowedError" || error.name === "AbortError" ? "cancelled" : "refused");
      }
      go.disabled = false;
      go.removeAttribute("aria-busy");
      go.focus();
      watch();
    });
    watch();
    if (form.dataset.renew) {
      const again = async () => {
        if (sent || go.disabled || document.hidden || Date.now() - asked < RENEW) return;
        await renew();
        if (go.disabled || sent) return;
        stop();
        watch();
      };
      setInterval(again, 30 * 1000);
      document.addEventListener("visibilitychange", again);
    }
  }

  // The passkeys that still open something: the password manager that listens forgets the others
  const known = document.querySelector("[data-passkeys-known]");
  if (able && known && PK.signalAllAcceptedCredentials) PK.signalAllAcceptedCredentials(JSON.parse(known.dataset.passkeysKnown)).catch(() => {});
})();
