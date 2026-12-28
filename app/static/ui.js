// Peças de todas as páginas: elementos, ícones, nomes dos perfis e botões que esperam.

export const ROLES = { owner: "Proprietário", admin: "Administrador", manager: "Gerente", seller: "Vendedor" };

const MOMENT = new Intl.DateTimeFormat("pt-BR", { dateStyle: "short", timeStyle: "short" });
export const moment = (value) => MOMENT.format(new Date(value));

// O número de conferência em dois grupos: é lido em voz alta de uma tela para outra.
export const spaced = (digits) => digits?.replace(/^(\d{3})(\d{3})$/, "$1 $2") ?? "";

export const $ = (id) => document.getElementById(id);

// Os textos do servidor e do Bling entram sempre como texto, nunca como HTML.
export function el(tag, props = {}, ...children) {
  const node = Object.assign(document.createElement(tag), props);
  node.append(...children.filter((child) => child !== null));
  return node;
}

// O que uma tela não tem como mostrar, e por quê.
export const missing = (reasons) => el("details", {}, el("summary", { textContent: "O que esta tela não mostra" }),
  el("dl", {}, ...Object.entries(reasons).flatMap(([name, why]) => [el("dt", { textContent: name }), el("dd", { textContent: why })])));

const SVG = "http://www.w3.org/2000/svg";

// Um desenho de icons.svg. É só um reforço: quem o usa escreve também o texto, ou um aria-label.
export function icon(name) {
  const drawing = document.createElementNS(SVG, "svg");
  drawing.setAttribute("class", "icon");
  drawing.setAttribute("aria-hidden", "true");
  const use = document.createElementNS(SVG, "use");
  use.setAttribute("href", `/static/icons.svg#${name}`);
  drawing.append(use);
  return drawing;
}

// A primeira letra do nome e a do último sobrenome.
export function initials(name) {
  const words = (name ?? "").trim().split(/\s+/).filter(Boolean);
  const chosen = words.length > 1 ? [words[0], words.at(-1)] : words;
  return chosen.map((word) => [...word][0].toLocaleUpperCase("pt-BR")).join("");
}

const countdowns = new WeakMap();

// O texto normal do botão fica em data-label.
export function release(button) {
  clearInterval(countdowns.get(button));
  button.disabled = false;
  button.textContent = button.dataset.label;
}

export function busy(button, label) {
  clearInterval(countdowns.get(button));
  button.disabled = true;
  button.textContent = label;
}

// O servidor pediu para esperar. O botão volta sozinho, mas quem tenta de novo é a pessoa.
export function hold(button, seconds) {
  if (!seconds) return release(button);
  const end = Date.now() + seconds * 1000;
  const tick = () => {
    const left = Math.ceil((end - Date.now()) / 1000);
    if (left <= 0) release(button);
    else button.textContent = `${button.dataset.label} em ${left} s`;
  };
  busy(button, "");
  countdowns.set(button, setInterval(tick, 1000));
  tick();
}
