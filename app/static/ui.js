// Peças das duas páginas: elementos, nomes dos perfis e botões que esperam.

export const ROLES = { owner: "Proprietário", admin: "Administrador", manager: "Gerente", seller: "Vendedor" };

const MOMENT = new Intl.DateTimeFormat("pt-BR", { dateStyle: "short", timeStyle: "short" });
export const moment = (value) => MOMENT.format(new Date(value));

export const $ = (id) => document.getElementById(id);

// Os textos do servidor e do Bling entram sempre como texto, nunca como HTML.
export function el(tag, props = {}, ...children) {
  const node = Object.assign(document.createElement(tag), props);
  node.append(...children.filter((child) => child !== null));
  return node;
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
