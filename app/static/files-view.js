// Desenha os arquivos da conversa: os da próxima pergunta, junto da caixa, e os de cada pergunta já feita.

import { $, el, icon } from "./ui.js";

const SIZE = new Intl.NumberFormat("pt-BR", { maximumFractionDigits: 1 });
const size = (bytes) => (bytes < 1024 * 1024 ? `${Math.max(1, Math.round(bytes / 1024))} KB` : `${SIZE.format(bytes / 1024 / 1024)} MB`);
const STATES = { em_analise: "em análise", pronto: "pronto", recusado: "recusado" };

const FIELDS = [["marca", "Marca"], ["codigo", "Código"], ["modelo", "Modelo"], ["revisao", "Revisão"], ["tensao", "Tensão"]];

const place = (one) => `“${one.trecho}”${one.pagina && one.metodo === "texto" ? `, página ${one.pagina}` : ""}`;

// De onde o dado saiu e quanto confiar nele. O trecho é texto do arquivo, e entra só como texto.
function origin(one) {
  if (one.certeza === "conflito") return `O arquivo traz mais de um: ${one.opcoes.join(", ")}. Escolha o certo.`;
  if (one.certeza === "incerto") return `Leitura incerta de ${place(one)}. Confira no arquivo.`;
  if (one.certeza === "lido") return `Lido em ${place(one)}.`;
  return "Não encontrado. Escreva, se estiver no arquivo.";
}

// O que a pessoa conferiu, em uma linha.
export function confirmed(one) {
  const said = (one.dados ?? []).filter((item) => item.confirmado);
  return said.map((item) => `${FIELDS.find(([name]) => name === item.campo)[1]} ${item.confirmado}`).join(" · ");
}

const address = (one) => `/anexos/${one.id}/conteudo`;

// Um arquivo que já passou pela análise. A imagem vem da própria aplicação; o PDF só é baixado.
export function attached(one) {
  const about = [size(one.tamanho), one.paginas ? `${one.paginas} ${one.paginas === 1 ? "página" : "páginas"}` : null].filter(Boolean).join(" · ");
  const link = el("a", { href: address(one), textContent: one.nome, target: "_blank", rel: "noopener" });
  if (one.tipo === "pdf") link.setAttribute("download", one.nome);
  const image = one.tipo === "pdf" ? icon("file") : el("img", { src: address(one), alt: "", loading: "lazy" });
  const used = confirmed(one);
  return el("li", { className: "attachment" }, image, el("div", {}, link, el("small", { textContent: about }), used ? el("small", { className: "used", textContent: `Você conferiu: ${used}` }) : null));
}

export function installFilesView(files, talks, { confirm = (text) => window.confirm(text) } = {}) {
  const picker = $("talk-files");
  const allowed = () => Boolean(talks.state.models?.anexos) && !talks.state.talk?.temporary && !talks.state.writing;
  const add = (found) => { if (found.length && allowed()) void files.add(found, () => talks.ensure()); };

  // Os cinco dados, para a pessoa conferir com o arquivo na mão. Um incerto ou em conflito nunca passa calado.
  function review(one) {
    const read = one.dados.some((item) => item.certeza !== "ausente");
    const answered = one.dados.every((item) => item.conferido);
    const simulated = one.dados.some((item) => item.metodo === "simulado");
    const inputs = FIELDS.map(([name, label]) => {
      const item = one.dados.find((other) => other.campo === name);
      const id = `file-${one.id}-${name}`;
      const input = el("input", { id, maxLength: 60, autocomplete: "off", spellcheck: false, value: item.conferido ? (item.confirmado ?? "") : (item.lido ?? "") });
      input.name = name;
      input.setAttribute("aria-describedby", `${id}-from`);
      const options = item.opcoes.length ? el("datalist", { id: `${id}-options` }, ...item.opcoes.map((value) => el("option", { value }))) : null;
      if (options) input.setAttribute("list", options.id);
      const doubt = ["incerto", "conflito"].includes(item.certeza);
      return el("div", { className: "field" }, el("label", { htmlFor: id, textContent: label }), input, options, el("small", { id: `${id}-from`, className: doubt ? "doubt" : "", textContent: origin(item) }));
    });
    const save = el("button", { type: "submit", className: "secondary", textContent: "Usar estes dados" });
    const form = el("form", { className: "file-review" },
      el("p", { className: "hint", textContent: read ? "Confira com o arquivo. O Teseu só usa o que você confirmar aqui, e isso não prova que uma peça serve." : "Nada foi lido neste arquivo. Se quiser, escreva o que está nele." }),
      simulated ? el("p", { className: "hint", textContent: "Leitura simulada, para demonstração." }) : null,
      ...inputs, save);
    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      save.disabled = true;
      const kept = await files.confirm(one.id, Object.fromEntries(FIELDS.map(([name]) => [name, form.elements[name].value.trim() || null])));
      save.disabled = false;
      if (kept) $("talk-question").focus();
    });
    const used = confirmed(one);
    return el("details", { open: read && !answered }, el("summary", { textContent: answered ? (used ? `Conferido: ${used}` : "Conferido: nenhum dado") : "Conferir os dados do arquivo" }), form);
  }

  const drawn = new Map(); // um arquivo que não mudou mantém o que está sendo digitado
  function kept(one) {
    const known = drawn.get(one.id);
    const now = JSON.stringify(one);
    if (known?.now === now) return known.row;
    const row = draft(one, { name: one.nome, id: one.id, label: "Tirar", warning: one.estado === "recusado", text: one.motivo ?? `${size(one.tamanho)} · ${STATES[one.estado]}` });
    if (one.estado === "pronto" && one.dados?.length) {
      row.classList.add("wide");
      row.append(review(one));
    }
    drawn.set(one.id, { now, row });
    return row;
  }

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
      ...files.drafts().map(kept),
      ...state.sending.map((one) => draft(one, { name: one.name, id: one.key, label: "Cancelar o envio de", sending: true, text: `${size(one.size)} · enviando ${Math.round(one.progress * 100)}%` })),
    ];
    $("talk-drafts").hidden = !on || !rows.length;
    $("talk-files-note").hidden = $("talk-drafts").hidden;
    for (const id of drawn.keys()) if (!state.kept.some((one) => one.id === id)) drawn.delete(id);
    // Trocar um campo de lugar tiraria o foco dele: só mexe se a lista for outra.
    const current = [...$("talk-drafts").children];
    if (current.length !== rows.length || rows.some((row, n) => row !== current[n])) $("talk-drafts").replaceChildren(...rows);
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
