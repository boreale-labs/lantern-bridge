// SPDX-FileCopyrightText: 2026 JigSawFr
// SPDX-License-Identifier: MIT
// The end of a suspension (templates/_suspension_fields.html): the day and time of `when.js`, said as they are typed.
for (const form of document.querySelectorAll("form[data-suspension]")) {
  let say = () => {};
  say = window.dayAndTime(form, () => say());
  form.elements.when.addEventListener("input", () => say());
}
