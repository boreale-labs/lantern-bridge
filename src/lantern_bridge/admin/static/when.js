// A day and a time to come, in a form (`data-when`: templates/message_new.html, maintenance.html): typed in the zone of
// this browser and sent in UTC, said in words under the field, with the moments one most often means as buttons.
// `changed` is called when the script changes the field; what is returned says the moment again.
window.dayAndTime = (form, changed, hours = [[0, 19], [1, 9], [1, 19]]) => {
  const el = (name, props = {}, ...inside) => { const made = Object.assign(document.createElement(name), props); made.append(...inside); return made; };
  const plan = form.querySelector("[data-when]"), field = form.elements.when;
  const lang = document.documentElement.lang || "en", said = plan.querySelector("[data-said]"), quick = plan.querySelector("[data-quick]");
  const at = el("input", { type: "hidden", name: "at" });
  form.append(at);
  const two = (n) => String(n).padStart(2, "0");
  const typed = (d) => `${d.getFullYear()}-${two(d.getMonth() + 1)}-${two(d.getDate())}T${two(d.getHours())}:${two(d.getMinutes())}`;
  const whole = new Intl.DateTimeFormat(lang, { weekday: "long", day: "numeric", month: "long", hour: "numeric", minute: "2-digit", timeZoneName: "short" });
  const near = new Intl.RelativeTimeFormat(lang, { numeric: "auto" });
  const place = Intl.DateTimeFormat().resolvedOptions().timeZone;
  const kept = plan.dataset.at && plan.dataset.at !== "gap" ? new Date(plan.dataset.at) : null;
  if (kept && !Number.isNaN(+kept)) field.value = typed(kept); // written in another zone, it is the same moment here
  const upper = (words) => words.charAt(0).toLocaleUpperCase(lang) + words.slice(1);
  const distance = (d) => {
    const minutes = Math.round((d - Date.now()) / 60000);
    return minutes < 90 ? near.format(minutes, "minute") : minutes < 2160 ? near.format(Math.round(minutes / 60), "hour") : near.format(Math.round(minutes / 1440), "day");
  };
  const say = () => {
    const d = field.value ? new Date(field.value) : null;
    const right = d && !Number.isNaN(+d), gap = right && typed(d) !== field.value.slice(0, 16); // the clocks jump over it
    at.value = !right ? "" : gap ? "gap" : d.toISOString().replace(/\.\d+Z$/, "Z");
    field.min = typed(new Date());
    for (const b of quick.children) b.setAttribute("aria-pressed", String(b.value === field.value));
    const coming = right && !gap && d > Date.now(), again = coming && typed(new Date(+d + 3600000)) === typed(d);
    said.hidden = !coming;
    if (coming) {
      const [before, after] = plan.dataset.says.split("{when}");
      said.replaceChildren(before, el("b", { textContent: whole.format(d) }), after, ` ${upper(distance(d))} · ${place}`, ...(again ? [el("br"), plan.dataset.twice] : []));
    }
  };
  // the moments one most often means, in the words of the language
  const hour = new Intl.DateTimeFormat(lang, { hour: "numeric", minute: "2-digit" }), weekday = new Intl.DateTimeFormat(lang, { weekday: "long" });
  const moment = (days, h) => { const d = new Date(); return new Date(d.getFullYear(), d.getMonth(), d.getDate() + days, h); };
  const monday = ((8 - new Date().getDay()) % 7) || 7;
  const offered = [...hours, ...(monday > 1 ? [[monday, 9]] : [])].filter(([days, h]) => moment(days, h) - Date.now() > 900000);
  for (const [days, h] of offered) {
    const d = moment(days, h), name = days < 2 ? near.format(days, "day") : weekday.format(d);
    const b = el("button", { type: "button", value: typed(d), textContent: `${upper(name)}, ${hour.format(d)}` });
    b.addEventListener("click", () => { field.value = b.value; changed(); });
    quick.append(b);
  }
  quick.hidden = false;
  setInterval(say, 30000);
  say();
  for (const r of form.querySelectorAll("[name=leaves]")) r.addEventListener("change", () => { if (r.value === "later" && r.checked && !field.value && offered.length) { field.value = quick.children[Math.min(1, offered.length - 1)].value; changed(); } });
  return say;
};
