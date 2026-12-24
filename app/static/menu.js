// Os menus da página são <details class="menu-holder">: abrir pelo teclado já vem do navegador. Aqui fica o resto.

const HOLDER = "details.menu-holder";
const opened = () => document.querySelectorAll(`${HOLDER}[open]`);

// O foco volta antes de o item agir: se ele abrir uma janela, é para cá que o navegador o devolve depois.
function close(menu) {
  menu.querySelector("summary").focus();
  menu.open = false;
}

export function installMenus() {
  document.addEventListener("keydown", (event) => {
    if (event.key !== "Escape") return;
    for (const menu of opened()) close(menu);
  });
  // Na descida do clique, antes de o próprio item o receber.
  document.addEventListener("click", ({ target }) => {
    for (const menu of opened()) {
      if (!menu.contains(target)) menu.open = false;
      else if (target.closest(".menu button")) close(menu);
    }
  }, true);
}
