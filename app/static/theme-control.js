// Os botões de tema das páginas. Quem aplica e guarda a escolha é o theme.js.

import { $ } from "./ui.js";

export function installThemeControl() {
  const theme = window.teseuTheme;
  const options = [...$("theme").querySelectorAll("input")];
  $("theme").hidden = !theme;
  if (!theme) return;
  const mark = () => {
    for (const option of options) option.checked = option.value === theme.choice;
  };
  for (const option of options) option.addEventListener("change", () => theme.choose(option.value));
  window.addEventListener("teseu-tema", mark);
  mark();
}
