// Os botões de tema de quem não entrou. Quem já entrou escolhe em Configurações, e a escolha é da conta.

import { $ } from "./ui.js";

export function installThemeControl() {
  const theme = window.teseuTheme;
  const options = [...$("theme").querySelectorAll("input")];
  $("theme").hidden = !theme || theme.account;
  if (!theme) return;
  const mark = () => {
    for (const option of options) option.checked = option.value === theme.choice;
  };
  for (const option of options) option.addEventListener("change", () => theme.choose(option.value));
  window.addEventListener("teseu-tema", mark);
  mark();
}
