import { el } from "/shared/dom.js";

const $ = (id) => document.getElementById(id);
const REFRESH_MS = 1000;

const ACTIONS = { created: "criação", updated: "atualização", deleted: "exclusão" };
const CHANGES = {
  primeira_leitura: "primeira leitura", produto_adicionado: "produto incluído", produto_removido: "produto removido",
  quantidade: "quantidade", preco_ou_desconto: "preço ou desconto", desconto_do_pedido: "desconto do pedido",
  situacao: "situação", vendedor: "vendedor", loja: "loja", unidade: "unidade",
};
const words = (value) => (value ?? "").replaceAll("_", " ");
const number = (value, digits = 1) =>
  value === null || value === undefined ? "—" : Number(value).toLocaleString("pt-BR", { maximumFractionDigits: digits });

async function request(method, path, body) {
  const options = { method, cache: "no-store" };
  if (body !== undefined) {
    options.headers = { "Content-Type": "application/json" };
    options.body = JSON.stringify(body);
  }
  const response = await fetch(path, options);
  const data = response.status === 204 ? null : await response.json().catch(() => null);
  if (!response.ok) throw new Error(typeof data?.detail === "string" ? data.detail : "O pedido não pôde ser concluído.");
  return data;
}

function table(headers, rows, empty) {
  if (!rows.length) return el("p", { className: "muted", textContent: empty });
  const cell = (tag, value, index) => {
    const numeric = headers[index].numeric ? "numeric" : "";
    return value instanceof Node ? el(tag, { className: numeric }, value) : el(tag, { className: numeric, textContent: value });
  };
  return el("table", {},
    el("thead", {}, el("tr", {}, ...headers.map((header, index) => cell("th", header.text, index)))),
    el("tbody", {}, ...rows.map((row) => el("tr", {}, ...row.map((value, index) => cell("td", value, index))))));
}

const text = (...names) => names.map((name) => ({ text: name }));
const numeric = (...names) => names.map((name) => ({ text: name, numeric: true }));

function describeChange({ tipo, produto, de, para }) {
  const values = [de, para].some((value) => value !== null) ? `: ${de ?? "—"} → ${para ?? "—"}` : "";
  return `${CHANGES[tipo] ?? tipo}${produto ? ` ${produto}` : ""}${values}`;
}

function options(select, entries, first) {
  const wanted = [...(first ? [["", first]] : []), ...entries];
  const signature = JSON.stringify(wanted);
  if (select.dataset.options === signature) return; // não atrapalha quem está escolhendo
  const { value } = select;
  select.dataset.options = signature;
  select.replaceChildren(...wanted.map(([key, label]) => el("option", { value: key, textContent: label })));
  if (wanted.some(([key]) => key === value)) select.value = value;
}

function render(state) {
  const { consumo: usage, metricas: metrics } = state;
  const ready = state.autorizado && state.empresa_conhecida;
  $("status").textContent = `Modo ${state.modo === "real" ? "real" : "simulado"} · ${ready ? "receptor pronto" : "falta autorizar"}`;
  $("status").dataset.status = ready ? "on" : "off";
  $("authorize").hidden = state.modo !== "real" || ready;
  $("notices").textContent = state.avisos_ligados ? "Desligar avisos" : "Ligar avisos";
  $("notices").dataset.on = String(state.avisos_ligados);

  const facts = [
    ["Avisos", !state.regra ? "sem regra: só observa" : state.avisos_ligados ? "ligados" : "desligados"],
    ["Situações de venda aberta", state.situacoes_ativas],
    ["Eventos aceitos", number(metrics.contadores.aceitos ?? 0)],
    ["Eventos por pedido", number(usage.eventos_por_pedido)],
    ["Requisições por pedido", number(usage.requisicoes_por_pedido)],
    ["Na fila", number(usage.eventos_na_fila)],
    ["Memória", `${number(metrics.processo.memoria_mb)} MB`],
    ["Tokens de IA", number(metrics.processo.tokens_de_ia)],
    ["Encerra em", `${number(state.termina_em_minutos)} min`],
  ];
  $("facts").replaceChildren(...facts.map(([term, value]) =>
    el("div", {}, el("dt", { textContent: term }), el("dd", { textContent: value }))));

  const person = ({ apelido, rotulo }) => [apelido, rotulo ? `${rotulo} (${apelido})` : apelido];
  options($("seller"), state.vendedores.map(person), state.vendedores.length ? null : "Nenhum observado");
  options($("store"), state.lojas.map(person), "Qualquer loja");

  $("devices").replaceChildren(table(
    text("Dispositivo", "Vendedor", "Loja", "Canal", "Notificações", ""),
    state.dispositivos.map((device) => [
      device.nome, device.vendedor, device.loja ?? "qualquer",
      device.pausado ? "pausado" : device.conectado ? "conectado" : "desconectado",
      { granted: "permitidas", denied: "bloqueadas", default: "sem permissão" }[device.permissao] ?? device.permissao,
      el("button", { type: "button", className: "secondary", textContent: "Revogar", onclick: () => act(() => request("DELETE", `/api/dispositivos/${device.id}`)) }),
    ]), "Nenhum dispositivo pareado."));

  $("events").replaceChildren(table(
    [...text("Hora", "Pedido", "Evento", "Resultado", "Mudanças", "Vendedor no evento", "Vendedor no detalhe", "Loja"), ...numeric("Itens", "Detalhe", "Receptor")],
    state.eventos.map((event) => [
      new Date(event.recebido_em).toLocaleTimeString("pt-BR"),
      event.pedido,
      ACTIONS[event.acao] + (event.marca ? ` · ${event.marca}` : ""),
      words(event.resultado) + (event.motivo ? ` (${words(event.motivo)})` : ""),
      event.mudancas.map(describeChange).join("; ") || "—",
      event.vendedor_no_evento ?? "ausente",
      event.vendedor_no_detalhe ?? "ausente",
      event.loja ?? "ausente",
      number(event.itens_no_detalhe),
      number(event.tempos_ms.obter_detalhe),
      number(event.tempos_ms.receptor),
    ]), "Nenhum evento recebido."));

  $("times").replaceChildren(table(
    [...text("Etapa"), ...numeric("Amostras", "Média", "Mediana", "P95", "P99", "Máximo")],
    Object.values(metrics.tempos_ms).filter((stage) => stage.amostras).map((stage) =>
      [stage.descricao, ...["amostras", "media", "mediana", "p95", "p99", "maximo"].map((key) => number(stage[key]))]),
    "Sem medições."));

  $("counters").replaceChildren(table(
    [...text("Contador"), ...numeric("Total")],
    [["", metrics.contadores], ["suprimido: ", metrics.suprimidos], ["rejeitado: ", metrics.rejeitados]].flatMap(
      ([prefix, values]) => Object.entries(values).map(([name, total]) => [prefix + words(name), number(total)])),
    "Nada contado ainda."));
}

async function act(action) {
  try {
    await action();
    $("message").textContent = "";
    await refresh();
  } catch (error) {
    $("message").textContent = error.message;
  }
}

async function refresh() {
  render(await request("GET", "/api/estado"));
}

async function follow() {
  try {
    await refresh();
  } catch {
    $("status").textContent = "Experimento fora do ar";
    $("status").dataset.status = "off";
  }
  setTimeout(follow, REFRESH_MS);
}

async function prepareSimulator() {
  const { modo } = await request("GET", "/api/estado");
  if (modo !== "simulated") return;
  const scenarios = await request("GET", "/api/simulador");
  $("simulator").hidden = false;
  $("marks").hidden = true; // no simulador não há ação humana para marcar
  options($("scenario"), scenarios.map(({ nome, titulo }) => [nome, titulo]));
  const explain = () => {
    $("expected").textContent = `Esperado: ${scenarios.find(({ nome }) => nome === $("scenario").value).esperado}.`;
  };
  $("scenario").addEventListener("change", explain);
  explain();
}

$("play").addEventListener("click", () => act(() => request("POST", `/api/simulador/${$("scenario").value}`)));
$("notices").addEventListener("click", () => act(() => request("POST", "/api/avisos", { ligados: $("notices").dataset.on !== "true" })));
$("clear").addEventListener("click", () => act(() => request("POST", "/api/limpeza")));
$("authorize").addEventListener("click", () => act(async () => {
  const { url } = await request("POST", "/api/bling/autorizacao");
  window.open(url, "_blank", "noopener");
}));
$("pairing").addEventListener("submit", (event) => {
  event.preventDefault();
  void act(async () => {
    const body = { vendedor: $("seller").value, loja: $("store").value || null, nome: $("label").value.trim() };
    const { codigo } = await request("POST", "/api/pareamentos", body);
    $("code").textContent = `Código para ${body.nome}: ${codigo.slice(0, 4)}-${codigo.slice(4)}`;
  });
});
$("marking").addEventListener("submit", (event) => {
  event.preventDefault();
  void act(async () => {
    const { marcado_em: at } = await request("POST", "/api/marcas", { descricao: $("action").value.trim() });
    $("marked").textContent = `Marcado às ${new Date(at).toLocaleTimeString("pt-BR")}. Vale para o próximo evento.`;
  });
});

void prepareSimulator().catch(() => {});
void follow();
