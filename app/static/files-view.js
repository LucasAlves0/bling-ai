// Desenha os arquivos da conversa: os da próxima pergunta, junto da caixa, e os de cada pergunta já feita.

import { $, el, icon } from "./ui.js";

const SIZE = new Intl.NumberFormat("pt-BR", { maximumFractionDigits: 1 });
const size = (bytes) => (bytes < 1024 * 1024 ? `${Math.max(1, Math.round(bytes / 1024))} KB` : `${SIZE.format(bytes / 1024 / 1024)} MB`);
const STATES = { em_analise: "em análise", pronto: "pronto", recusado: "recusado" };

const address = (one) => `/anexos/${one.id}/conteudo`;

// Um arquivo que já passou pela análise. A imagem vem da própria aplicação; o PDF só é baixado.
export function attached(one) {
  const about = [size(one.tamanho), one.paginas ? `${one.paginas} ${one.paginas === 1 ? "página" : "páginas"}` : null].filter(Boolean).join(" · ");
  const link = el("a", { href: address(one), textContent: one.nome, target: "_blank", rel: "noopener" });
  if (one.tipo === "pdf") link.setAttribute("download", one.nome);
  const image = one.tipo === "pdf" ? icon("file") : el("img", { src: address(one), alt: "", loading: "lazy" });
  return el("li", { className: "attachment" }, image, el("div", {}, link, el("small", { textContent: about })));
}

export function installFilesView(files, talks, { confirm = (text) => window.confirm(text) } = {}) {
  const picker = $("talk-files");
  const allowed = () => Boolean(talks.state.models?.anexos) && !talks.state.talk?.temporary && !talks.state.writing;
  const add = (found) => { if (found.length && allowed()) void files.add(found, () => talks.ensure()); };

  function draft(one, { name, text, warning, id, label, sending }) {
    const remove = el("button", { type: "button", className: "icon-button" }, icon("close"));
    remove.setAttribute("aria-label", `${label} ${name}`);
    remove.addEventListener("click", () => {
      if (sending || warning || confirm(`Tirar ${name}? O arquivo é apagado.`)) void files.remove(id);
      $("talk-question").focus();
    });
    const row = el("li", { className: "attachment" }, icon("file"), el("div", {}, el("span", { textContent: name }), el("small", { className: warning ? "warning" : "", textContent: text })), remove);
    row.dataset.file = one.id ?? one.key;
    return row;
  }

  function render(state) {
    const on = Boolean(talks.state.models?.anexos) && !talks.state.talk?.temporary;
    $("talk-attach").hidden = !on;
    $("talk-attach").disabled = !allowed();
    const rows = [
      ...files.drafts().map((one) => draft(one, {
        name: one.nome, id: one.id, label: "Tirar", warning: one.estado === "recusado",
        text: one.motivo ?? `${size(one.tamanho)} · ${STATES[one.estado]}`,
      })),
      ...state.sending.map((one) => draft(one, { name: one.name, id: one.key, label: "Cancelar o envio de", sending: true, text: `${size(one.size)} · enviando ${Math.round(one.progress * 100)}%` })),
    ];
    $("talk-drafts").hidden = !on || !rows.length;
    $("talk-drafts").replaceChildren(...rows);
    $("talk-files-error").textContent = on ? (state.error ?? "") : "";
    // Só as mudanças que importam são anunciadas, e não cada porcentagem.
    const said = files.drafts().map((one) => `${one.nome}: ${STATES[one.estado]}`).join(". ");
    if ($("talk-files-status").textContent !== said) $("talk-files-status").textContent = said;
  }

  $("talk-attach").addEventListener("click", () => picker.click());
  picker.addEventListener("change", () => {
    add([...picker.files]);
    picker.value = "";
  });
  $("talk-question").addEventListener("paste", (event) => {
    const found = [...(event.clipboardData?.files ?? [])];
    if (!found.length || !allowed()) return; // um texto colado segue o caminho normal
    event.preventDefault();
    add(found);
  });
  const area = $("talk");
  const carries = (event) => [...(event.dataTransfer?.types ?? [])].includes("Files");
  area.addEventListener("dragover", (event) => {
    if (!carries(event)) return;
    event.preventDefault(); // sem isto, o navegador abriria o arquivo no lugar da página
    area.classList.toggle("dropping", allowed());
  });
  area.addEventListener("dragleave", (event) => { if (!area.contains(event.relatedTarget)) area.classList.remove("dropping"); });
  area.addEventListener("drop", (event) => {
    if (!carries(event)) return;
    event.preventDefault();
    area.classList.remove("dropping");
    add([...event.dataTransfer.files]);
  });
  return { render };
}
