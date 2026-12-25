// Desenha a memória, em Configurações. O texto entra sempre como texto, nunca como HTML.

import { $, busy, el, moment, release } from "./ui.js";

export function installRememberView(memory, { confirm = (text) => window.confirm(text) } = {}) {
  const form = $("memory-form");
  const box = form.elements.texto;
  let editing = null; // o item que está sendo corrigido
  let drawn = null;

  function origin(item) {
    const from = item.origem === "conversa" ? (item.conversa ? "Guardado em uma conversa" : "Guardado em uma conversa já apagada") : "Escrito aqui";
    return `${from}, ${moment(item.criada_em)}${item.alterada_em ? ` · alterado ${moment(item.alterada_em)}` : ""}`;
  }

  function line(item) {
    const edit = el("button", { type: "button", className: "secondary", textContent: "Corrigir" });
    const erase = el("button", { type: "button", className: "secondary", textContent: "Apagar" });
    edit.setAttribute("aria-label", `Corrigir: ${item.texto}`);
    erase.setAttribute("aria-label", `Apagar: ${item.texto}`);
    edit.addEventListener("click", () => {
      editing = item.id;
      box.value = item.texto;
      render(memory.state);
      box.focus();
    });
    erase.addEventListener("click", async () => {
      if (await memory.erase(item.id)) $("memory-title").focus();
    });
    return el("li", {}, el("div", {}, el("p", { textContent: item.texto }), el("small", { className: "hint", textContent: origin(item) })), el("div", { className: "actions" }, edit, erase));
  }

  function render(state) {
    const { active, items, limit, loading, saving, error, notice, source } = state;
    if (editing && !items.some((one) => one.id === editing)) editing = null;
    $("memory-on").checked = active;
    $("memory-on").disabled = loading || saving;
    form.hidden = !active;
    $("memory-cancel").hidden = !editing;
    $("memory-source").hidden = !source;
    const save = $("memory-save");
    save.dataset.label = editing ? "Salvar a correção" : "Guardar";
    if (saving) busy(save, "Salvando…");
    else release(save);
    if (drawn !== items) {
      $("memory-items").replaceChildren(...items.map(line));
      drawn = items;
    }
    $("memory-count").textContent = loading ? "Carregando…" : items.length ? `${items.length} de ${limit}` : "Nada guardado.";
    $("memory-erase").hidden = !items.length;
    $("memory-status").textContent = notice ?? "";
    $("memory-error").textContent = error ?? "";
  }

  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const text = box.value.trim();
    if (!text) return;
    const saved = await (editing ? memory.change(editing, text) : memory.add(text));
    if (!saved) {
      box.focus();
      return;
    }
    editing = null;
    box.value = "";
    render(memory.state);
    box.focus();
  });
  $("memory-cancel").addEventListener("click", () => {
    editing = null;
    box.value = "";
    render(memory.state);
    box.focus();
  });
  $("memory-on").addEventListener("change", async ({ target }) => {
    await memory.turn(target.checked);
    render(memory.state); // se não deu certo, o controle volta ao que vale
    target.focus();
  });
  $("memory-erase").addEventListener("click", async () => {
    if (!confirm("Apagar tudo o que está na memória? Não há como desfazer.")) return;
    if (await memory.eraseAll()) $("memory-title").focus();
  });

  return {
    render,
    forget() {
      editing = null;
      drawn = null;
      box.value = "";
    },
  };
}
