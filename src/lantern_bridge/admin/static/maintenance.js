// The page of the maintenance (templates/maintenance.html): the moment in words, and what a console will show, as it is typed.
(() => {
  const form = document.querySelector("form[data-maintenance]");
  if (!form) return;
  const lang = document.documentElement.lang || "en";
  const words = form.querySelector("[data-words]"), back = form.querySelector("[data-back]");
  const hour = new Intl.DateTimeFormat(lang, { hour: "numeric", minute: "2-digit" });
  const day = new Intl.DateTimeFormat(lang, { weekday: "long", hour: "numeric", minute: "2-digit" });
  const chosen = (name) => { const one = form.querySelector(`[name=${name}]:checked`); return one ? one.value : ""; };
  const end = () => {
    const lasts = chosen("lasts"), going = Number(form.dataset.start) > 0;
    if (lasts === "0" || !lasts) return null;
    const planned = !going && chosen("leaves") === "later" && form.elements.when.value;
    const start = planned ? +new Date(form.elements.when.value) : Date.now();
    if (Number.isNaN(start)) return null;
    if (lasts !== "keep") return new Date(start + Number(lasts) * 60000);
    if (going) return new Date(Number(form.dataset.end) * 1000);
    return new Date(start + Number(form.dataset.lasts) * 1000);
  };
  const show = () => {
    words.textContent = form.elements.text.value;
    words.hidden = !words.textContent.trim();
    const at = end();
    back.hidden = !at;
    if (at) back.textContent = ` · ${back.dataset.says.replace("{time}", (at.toDateString() === new Date().toDateString() ? hour : day).format(at))}`;
  };
  const say = form.querySelector("[data-when]") ? window.dayAndTime(form, () => form.dispatchEvent(new Event("input")), [[0, 21], [0, 23], [1, 7], [1, 21]]) : () => {};
  const changed = () => { say(); show(); };
  form.addEventListener("input", changed);
  form.addEventListener("change", changed);
  setInterval(show, 30000);
  changed();
})();
