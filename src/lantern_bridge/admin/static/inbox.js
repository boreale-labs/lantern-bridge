// SPDX-FileCopyrightText: 2026 JigSawFr
// SPDX-License-Identifier: MIT
// The page of the arrival folder: a naming picked from the buttons, and what the typed one gives, shown as it is typed.
(() => {
  const field = document.getElementById("f-inbox_template");
  const example = document.querySelector(".naming-example");
  if (!field || !example) return;
  const sample = { name: "Frost Garden", title_id: "0100ABCD00010000", app_id: "0100ABCD00010000", version: "0", type: "base", console: "switch", ext: "nsp" };
  const buttons = [...document.querySelectorAll("[data-naming]")];
  const show = () => {
    example.textContent = field.value.replace(/\{(\w+)\}/g, (whole, key) => (Object.hasOwn(sample, key) ? sample[key] : whole));
    for (const one of buttons) one.setAttribute("aria-pressed", String(one.dataset.naming === field.value));
  };
  field.addEventListener("input", show);
  for (const one of buttons) {
    one.addEventListener("click", () => {
      field.value = one.dataset.naming;
      field.dispatchEvent(new Event("input", { bubbles: true }));
    });
  }
})();
