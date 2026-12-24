// A lateral: fixa em telas largas, onde pode ser recolhida, e por cima da página nas outras.

import { $ } from "./ui.js";

const NARROW = "(max-width: 1000px)"; // a mesma medida do layout.css
const { classList } = document.body;

let narrow = null;
let inside = false; // há alguém dentro, em uma empresa
let collapsed = false; // recolhida em uma tela larga; vale até recarregar
let drawer = false; // aberta por cima da página

const overlaid = () => Boolean(narrow?.matches);

function draw() {
  const open = inside && (overlaid() ? drawer : !collapsed);
  $("sidebar").hidden = !open;
  $("open-sidebar").hidden = !inside || (open && !overlaid());
  $("open-sidebar").setAttribute("aria-expanded", String(open));
  $("close-sidebar").setAttribute("aria-label", overlaid() ? "Fechar a navegação" : "Recolher a navegação");
  $("veil").hidden = !(open && overlaid());
  // Com a lateral por cima, o teclado e o leitor de tela não alcançam a página atrás dela.
  $("page").inert = open && overlaid();
  classList.toggle("with-sidebar", open && !overlaid());
}

function toggle(open) {
  if (overlaid()) drawer = open;
  else collapsed = !open;
  draw();
  $(open ? "close-sidebar" : "open-sidebar").focus();
}

function dismiss() {
  if (drawer) toggle(false);
}

export function showSidebar(value) {
  if (!value) {
    drawer = false;
    collapsed = false;
  }
  inside = value;
  draw();
}

export function installSidebar() {
  narrow = window.matchMedia?.(NARROW) ?? null;
  narrow?.addEventListener("change", () => {
    const focused = $("sidebar").contains(document.activeElement);
    drawer = false;
    draw();
    if (focused && $("sidebar").hidden) $("open-sidebar").focus();
  });
  $("open-sidebar").addEventListener("click", () => toggle(true));
  $("close-sidebar").addEventListener("click", () => toggle(false));
  $("veil").addEventListener("click", dismiss);
  // Escape fecha primeiro o que está mais à frente: uma janela ou o menu da conta.
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && !document.querySelector("dialog[open], details.menu-holder[open]")) dismiss();
  }, true);
  // Escolher um destino fecha a lateral antes de ele abrir, para o foco poder ir ao título novo.
  $("sidebar").addEventListener("click", ({ target }) => {
    if (target.closest("#areas button, #new-question, .menu button")) dismiss();
  }, true);
}
