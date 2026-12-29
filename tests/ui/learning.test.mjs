// As recomendações aprendidas na página real, com o servidor simulado.
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { after, test } from "node:test";

import { JSDOM } from "jsdom";

let company = 0;
const view = (pode = ["regras", "curadoria"]) => {
  company += 1; // outra empresa a cada vez: a tela recomeça
  const empresa = { id: `c${company}`, nome: "Loja fictícia", perfil: "owner" };
  return { etapa: "pronta", nome: "Ana", email: "ana@demo.example", empresa, empresas: [empresa], pode, impedimento: null, unidades: [], recorte: { empresa_toda: true, unidades: [] } };
};
const html = await readFile(new URL("../../app/static/index.html", import.meta.url), "utf8");
const dom = new JSDOM(html, { url: "http://bling-ai.localhost:8000/", pretendToBeVisual: true });
const { window } = dom;
const { document } = window;
after(() => window.close());
window.HTMLDialogElement.prototype.showModal ??= function showModal() { this.open = true; };
window.HTMLDialogElement.prototype.close ??= function close() { this.open = false; };
let agree = true;
const said = [];
window.confirm = (text) => { said.push(text); return agree; };
const routes = new Map();
const calls = [];
window.fetch = async (path, { method = "GET", body } = {}) => {
  calls.push([`${method} ${path}`, body ? JSON.parse(body) : null]);
  const reply = await routes.get(`${method} ${path}`);
  if (reply === undefined) throw new TypeError(`sem resposta: ${method} ${path}`);
  const { httpStatus = 200, ...data } = reply;
  return { ok: httpStatus < 400, status: httpStatus, json: async () => data };
};
Object.assign(globalThis, { window, document });
const every = globalThis.setInterval;
globalThis.setInterval = (...options) => every(...options).unref();

const LEARNING = "/aprendizado";
const DONE = { resultado: "feito" };
const rules = (aprendizado, regras = []) => ({ regras, produtos_disponiveis: true, motivo: null, unidades: [], aprendizado });
const RUN = {
  id: "a1", estado: "done", motivo: null, unidade: null, inicio: "2026-06-30", fim: "2026-12-26", fonte: "vendas inventadas", simulada: true,
  pedida_por: "Ana", pedida_em: "2026-12-28T12:00:00Z", terminou_em: "2026-12-28T12:01:00Z", regra: 1, conexao_atual: true,
  criterios: { dias: 180, cestas_minimas: 200, juntos_minimo: 10, confianca_minima: 0.1, lift_minimo: 1.5, semanas_minimas: 4 },
  resumo: { pedidos: 1360, cestas: 270, cestas_depois: 90, descoberta_ate: "2026-11-11", fora: { nao_conta: 12, outra: 1 }, pares: 1 },
};
const counts = (more) => ({ cestas: 270, com_x: 90, com_y: 45, juntos: 45, suporte: 0.1667, confianca: 0.5, popularidade: 0.1667, lift: 3, ...more });
const pair = (more = {}) => ({
  id: "p1", produto_x: { id: "31", codigo: "BOMBA-1", descricao: "Bomba <b>fictícia</b>" }, produto_y: { id: "32", codigo: null, descricao: "Retentor fictício" },
  descoberta: counts(), depois: counts({ cestas: 90, com_x: 0, juntos: 0, confianca: null, lift: null }), semanas: 20, regra_manual: false, decisao: null, ...more,
});
const ACCEPTED = { id: "d1", numero: 1, aceito: true, titulo: "Bomba com retentor", compatibilidade: "confirmed", evidencia: "Catálogo", motivo: null, estoque_minimo: "2", prioridade: 5, por: null, em: "2026-12-28T13:00:00Z" };
const PUBLICATION = { id: "u1", numero: 1, analise: "a1", regras: 1, valendo: 1, restaura: null, publicada_por: "Ana", publicada_em: "2026-12-28T14:00:00Z", terminou_em: null };
const status = (more = {}) => ({ ligado: true, motivo: null, unidades: [{ id: "n", nome: "Norte" }], regra_atual: 1, em_vigor: null, analises: [RUN], publicacoes: [], ...more });

routes.set("GET /sessao", view());
routes.set("GET /sugestoes/regras", rules(false));
routes.set("GET /sugestoes/modo", { modo: "off", desde: null, avisos_liberados: false });
await import("../../app/static/app.js");

const $ = (id) => document.getElementById(id);
const settle = () => new Promise((resolve) => setTimeout(resolve, 5));
const inside = () => [...$("learning").querySelectorAll("button")].filter((one) => !one.closest("[hidden]"));
async function press(text) {
  const found = inside().find(({ textContent }) => textContent === text);
  assert.ok(found, `sem o botão ${text}: ${inside().map(({ textContent }) => textContent)}`);
  found.click();
  await settle();
}
const submit = async (form) => {
  form.dispatchEvent(new window.Event("submit", { cancelable: true, bubbles: true }));
  await settle();
};
const sent = (path) => calls.filter(([route]) => route === `POST ${LEARNING}${path}`).map(([, body]) => body);
async function open(current, shown = rules(true)) {
  routes.set("GET /sugestoes/regras", shown);
  routes.set(`GET ${LEARNING}`, current);
  routes.set("GET /sessao", view());
  calls.length = said.length = 0;
  agree = true;
  document.dispatchEvent(new window.Event("visibilitychange"));
  await settle();
}
const pairs = (...pares) => routes.set(`GET ${LEARNING}/analises/a1`, { analise: RUN, pares });
await settle();

test("na instalação padrão a seção não aparece, e nada é pedido", async () => {
  await open(status(), rules(false));
  assert.equal($("learning").hidden, true);
  assert.deepEqual(calls.filter(([route]) => route.includes(LEARNING)), []);
});

test("sem vendas para analisar, a tela diz por quê e não oferece o pedido", async () => {
  await open(status({ motivo: "Ainda não há vendas passadas.", analises: [] }));
  assert.equal($("learning").hidden, false);
  assert.deepEqual([$("learning-why").textContent, $("learning-ask").hidden], ["Ainda não há vendas passadas.", true]);
  assert.match($("learning-runs").textContent, /Nenhuma análise ainda/);
  assert.match($("learning-current").textContent, /Valem só as escritas à mão/);
});

test("uma falha ao abrir é dita, e atualizar tenta de novo", async () => {
  await open({ httpStatus: 503, detail: "Banco indisponível." });
  assert.equal($("learning-error").textContent, "Banco indisponível.");
  routes.set(`GET ${LEARNING}`, status());
  await press("Atualizar");
  assert.deepEqual([$("learning-error").textContent, $("learning-ask").hidden], ["", false]);
});

test("pedir leva a unidade, e uma análise sem resultado explica o motivo", async () => {
  await open(status({ analises: [] }));
  $("learning-unit").value = "n";
  routes.set(`POST ${LEARNING}/analises`, DONE);
  const refused = { ...RUN, id: "a2", estado: "refused", motivo: "poucas_vendas", resumo: null, unidade: { id: "n", nome: "Norte" }, simulada: false };
  routes.set(`GET ${LEARNING}`, status({ analises: [{ ...RUN, id: "a3", estado: "waiting", resumo: null }, refused, { ...refused, id: "a4", motivo: "novo_motivo" }] }));
  await submit($("learning-ask"));
  assert.deepEqual(sent("/analises"), [{ unidade: "n" }]);
  assert.match($("learning-runs").textContent, /Na fila.*Norte, 30\/06\/2026 a 26\/12\/2026.*há poucas vendas.*novo_motivo/);
  assert.equal($("learning-unit").value, "n");
  assert.equal(inside().some(({ textContent }) => textContent === "Ver pares"), false);
});

test("os pares mostram as contagens, o que ficou de fora e o que não se sabe", async () => {
  pairs(pair({ regra_manual: true }));
  await open(status({ regra_atual: 2 }));
  await press("Ver pares");
  const text = $("learning-details").textContent;
  assert.match($("learning").textContent, /Pode ser coincidência/);
  assert.match(text, /1\.360 pedidos lidos.*270 vendas, até 11\/11\/2026.*12 não contam como venda; 1 outra/);
  assert.match(text, /As regras de negócio mudaram depois/);
  assert.match(text, /Bomba <b>fictícia<\/b> \(código BOMBA-1\) → Retentor fictício \(ID 32\)Em 45 das 90 vendas com o primeiro, o segundo também saiu: 3× o acaso\./);
  assert.doesNotMatch(text, /costuma|Passaram dos mínimos/);
  assert.match(text, /escrita à mão.*Margem: desconhecida.*Ninguém decidiu/);
  const [found, later] = [...$("learning-details").querySelectorAll("tbody tr")].map((row) => [...row.cells].map(({ textContent }) => textContent));
  assert.deepEqual(found, ["Descoberta", "270", "90", "45", "45", "50%", "16,7%", "3×"]);
  assert.deepEqual(later.slice(5), ["não se aplica", "16,7%", "não se aplica"]);
  assert.equal($("learning-details").querySelector("b"), null);
  pairs();
  await press("Atualizar");
  assert.match($("learning-details").textContent, /Nenhum par passou dos mínimos/);
});

test("aceitar e rejeitar levam a decisão mostrada, e o foco segue a pessoa", async () => {
  pairs(pair());
  await open(status());
  await press("Ver pares");
  await press("Decidir");
  const form = $("learning-form");
  const { elements } = form;
  assert.equal(document.activeElement, elements.decisao);
  assert.deepEqual([elements.titulo.value, elements.compatibilidade.value], ["Bomba <b>fictícia</b> com Retentor fictício", "unknown"]);
  elements.titulo.value = "Bomba com retentor";
  elements.compatibilidade.value = "confirmed";
  elements.evidencia.value = " Catálogo ";
  routes.set(`POST ${LEARNING}/pares/p1/decisao`, { httpStatus: 409, detail: "As decisões mudaram." });
  // Outra pessoa rejeitou antes: a tela mostra isso, guarda o que foi escrito, e a decisão seguinte parte da dela.
  pairs(pair({ decisao: { ...ACCEPTED, aceito: false, motivo: "Já rejeitado" } }));
  $("learning-save").focus();
  const sending = submit(form);
  $("learning-save").blur(); // como o navegador faz com um botão desativado
  await sending;
  assert.equal(document.activeElement.id, "learning-save");
  assert.deepEqual([$("learning-error").textContent, form.hidden, elements.evidencia.value], ["As decisões mudaram.", false, " Catálogo "]);
  assert.match($("learning-form-now").textContent, /Agora: Rejeitado: Já rejeitado/);
  assert.match($("learning-details").textContent, /Rejeitado: Já rejeitado/);
  routes.set(`POST ${LEARNING}/pares/p1/decisao`, DONE);
  pairs(pair({ decisao: ACCEPTED }));
  await submit(form);
  assert.deepEqual(sent("/pares/p1/decisao")[1], { aceito: true, titulo: "Bomba com retentor", compatibilidade: "confirmed", evidencia: "Catálogo", estoque_minimo: "1", prioridade: 50, vista: 1 });
  assert.deepEqual([form.hidden, document.activeElement.id], [true, "learning-title"]);
  assert.match($("learning-details").textContent, /Aceito como “Bomba com retentor”, compatibilidade confirmada: Catálogo — alguém que saiu/);
  await press("Mudar decisão");
  assert.deepEqual([elements.evidencia.value, elements.estoque_minimo.value, elements.prioridade.value], ["Catálogo", "2", "5"]);
  elements.decisao.value = "rejeitar";
  elements.decisao.dispatchEvent(new window.Event("change"));
  assert.deepEqual([$("learning-accepting").hidden, $("learning-rejecting").hidden, form.checkValidity()], [true, false, false]);
  elements.motivo.value = "Não serve";
  elements.estoque_minimo.value = ""; // o que está oculto não impede o envio
  assert.equal(form.checkValidity(), true);
  pairs(pair({ decisao: { ...ACCEPTED, id: "d2", numero: 2, aceito: false, motivo: "Não serve" } }));
  await submit(form);
  assert.deepEqual(sent("/pares/p1/decisao")[2], { aceito: false, motivo: "Não serve", vista: 1 });
  assert.match($("learning-details").textContent, /Rejeitado: Não serve/);
  await press("Mudar decisão");
  await press("Cancelar");
  assert.deepEqual([form.hidden, document.activeElement.id], [true, "learning-title"]);
});

test("publicar pede confirmação e leva exatamente o que está na tela", async () => {
  const waiting = pair({ id: "p2", decisao: { ...ACCEPTED, id: "d9", compatibilidade: "unknown", evidencia: null } });
  pairs(pair({ decisao: ACCEPTED }), waiting);
  await open(status());
  await press("Ver pares");
  assert.match($("learning-details").textContent, /1 par aceito espera a confirmação da compatibilidade/);
  agree = false;
  await press("Publicar 1 regra");
  assert.deepEqual([sent("/publicacao"), said.length], [[], 1]);
  agree = true;
  routes.set(`POST ${LEARNING}/publicacao`, DONE);
  routes.set(`GET ${LEARNING}`, status({ em_vigor: PUBLICATION, publicacoes: [PUBLICATION] }));
  calls.length = 0;
  await press("Publicar 1 regra");
  assert.deepEqual(sent("/publicacao"), [{ analise: "a1", decisoes: ["d1"], vista: null }]);
  assert.match($("learning-current").textContent, /Publicação 1Em vigor1 regra sem pausa e nesta conexão, por Ana/);
  assert.match(said.at(-1), /voltam pausadas/);
  assert.deepEqual([document.activeElement.id, $("learning-said").textContent], ["learning-title", "Publicado."]);
  assert.equal(calls.filter(([route]) => route === "GET /sugestoes/regras").length, 1); // a lista de regras acompanha
});

test("voltar atrás e voltar a uma publicação anterior", async () => {
  const former = { ...PUBLICATION, id: "u0", terminou_em: "2026-12-28T15:00:00Z" };
  await open(status({ em_vigor: { ...PUBLICATION, numero: 2 }, publicacoes: [{ ...PUBLICATION, numero: 2 }, former] }));
  for (const path of ["reversao", "restauracao"]) routes.set(`POST ${LEARNING}/publicacao/${path}`, DONE);
  await press("Voltar a esta");
  assert.deepEqual(sent("/publicacao/restauracao"), [{ publicacao: "u0", vista: "u1" }]);
  await press("Tirar de vigor");
  assert.deepEqual(sent("/publicacao/reversao"), [{ vista: "u1" }]);
  assert.match(said.at(-1), /As escritas à mão continuam valendo/);
});

test("desligado, ainda se lê e se tira de vigor, e nada mais", async () => {
  pairs(pair({ decisao: ACCEPTED }));
  const former = { ...PUBLICATION, id: "u0", terminou_em: "2026-12-28T15:00:00Z" };
  await open(status({ ligado: false, motivo: "Desligadas neste servidor.", em_vigor: PUBLICATION, publicacoes: [PUBLICATION, former] }));
  await press("Ver pares");
  assert.match($("learning-current").textContent, /Ignorada: recurso desligado/);
  assert.deepEqual(inside().map(({ textContent }) => textContent), ["Tirar de vigor", "Atualizar"]);
  // Sem nenhuma aprendida, o servidor já não pede a área. Quem está nela ainda precisa ler o resultado.
  routes.set(`POST ${LEARNING}/publicacao/reversao`, DONE);
  routes.set(`GET ${LEARNING}`, status({ ligado: false, publicacoes: [former] }));
  routes.set("GET /sugestoes/regras", rules(false));
  await press("Tirar de vigor");
  assert.deepEqual([$("learning").hidden, document.activeElement.id, $("learning-said").textContent], [false, "learning-title", "As regras aprendidas saíram de vigor."]);
  await open(status(), rules(false));
  assert.equal($("learning").hidden, true);
});

test("uma análise da conexão anterior só se lê", async () => {
  routes.set(`GET ${LEARNING}/analises/a1`, { analise: { ...RUN, conexao_atual: false }, pares: [pair({ decisao: ACCEPTED })] });
  await open(status());
  await press("Ver pares");
  assert.match($("learning-details").textContent, /conectou de novo/);
  assert.equal(inside().some(({ textContent }) => /Publicar|decisão/.test(textContent)), false);
});

test("o ensaio diz que é um ensaio, com ou sem conclusão", async () => {
  const arm = { blocos: 70, oportunidades: 1750, vistas: 1400, compras: 260, mantidas: 250, taxa: 0.143 };
  const report = { simulado: true, efeito_real: 0.0456, oferta: arm, controle: { ...arm, vistas: 0, taxa: null }, resultado: "mais_compras", diferenca: 0.05, minimo: 0.03, maximo: 0.07, margem: null };
  await open(status());
  routes.set(`GET ${LEARNING}/experimento`, report);
  await press("Ver o ensaio do experimento");
  assert.match($("learning-rehearsal").textContent, /loja inventada.*não se aplica.*comprou mais.*Diferença de 5%, entre 3% e 7%\. A diferença certa.*é 4,6%\.Margem: desconhecida/);
  routes.set(`GET ${LEARNING}/experimento`, { ...report, resultado: "amostra_insuficiente", diferenca: null, minimo: null, maximo: null });
  await press("Ver o ensaio do experimento");
  assert.equal(document.activeElement.getAttribute("aria-label") ?? document.activeElement.ariaLabel, "Ensaio do experimento");
  assert.match($("learning-rehearsal").textContent, /Amostra insuficiente/);
});

test("uma regra aprendida não é editada na lista de regras", async () => {
  const version = {
    id: "v", numero: 1, titulo: "Aprendida ontem", produto_x: pair().produto_x, produto_y: pair().produto_y, unidade: null, compatibilidade: "confirmed", evidencia: "Catálogo",
    observacao: null, estoque_minimo: "1", prioridade: 50, inicio: null, fim: null, criada_por: "Ana", criada_em: "2026-12-28T14:00:00Z", publicada_por: "Ana",
    publicada_em: "2026-12-28T14:00:00Z", terminou_em: null, conexao_atual: true,
  };
  await open(status(), rules(true, [{ id: "r", revisao: 2, pausada: false, aprendida: true, ignorada: false, publicada: version, rascunho: null }]));
  const shown = $("offer-rules-list");
  assert.match(shown.textContent, /Aprendida ontemEm vigorAprendida/);
  assert.deepEqual([...shown.querySelectorAll("button")].map(({ textContent }) => textContent), ["Pausar", "Ver versões", "Arquivar"]);
  // Calar uma só muda quantas valem: a área das aprendidas acompanha.
  routes.set("POST /sugestoes/regras/r/pausa", DONE);
  routes.set(`GET ${LEARNING}`, status({ em_vigor: { ...PUBLICATION, valendo: 0 }, publicacoes: [PUBLICATION] }));
  shown.querySelector("button").click();
  await settle();
  assert.match($("learning-current").textContent, /0 de 1 regra sem pausa/);
  await open(status({ ligado: false }), rules(true, [{ id: "r", revisao: 2, pausada: false, aprendida: true, ignorada: true, publicada: version, rascunho: null }]));
  assert.match($("offer-rules-list").textContent, /Ignorada: recurso desligadoAprendida/);
  assert.doesNotMatch($("offer-rules-list").textContent, /Em vigor/);
});

test("uma lista cortada diz quantos pares ficaram de fora dela", async () => {
  routes.set(`GET ${LEARNING}/analises/a1`, { analise: { ...RUN, resumo: { ...RUN.resumo, pares: 412 } }, pares: [pair()] });
  await open(status());
  await press("Ver pares");
  assert.match($("learning-details").textContent, /Passaram dos mínimos 412 pares\. Esta lista traz só os 1 de maior lift/);
});

test("o foco vai para o que chegou, e quem não vê a tela ouve o resultado", async () => {
  pairs(pair());
  await open(status());
  const seen = inside().find(({ textContent }) => textContent === "Ver pares");
  seen.focus();
  await press("Ver pares");
  assert.deepEqual([document.activeElement.id, $("learning-said").textContent], ["learning-details-title", "Pares carregados."]);
  routes.set(`GET ${LEARNING}`, { httpStatus: 503, detail: "Banco indisponível." });
  $("learning-refresh").focus();
  await press("Atualizar");
  assert.deepEqual([document.activeElement.id, $("learning-said").textContent, $("learning-error").textContent], ["learning-refresh", "", "Banco indisponível."]);
});

test("a resposta que chega depois da saída não aparece para ninguém", async () => {
  for (const late of [{ analise: RUN, pares: [pair()] }, { httpStatus: 503, detail: "Tarde demais." }]) {
    await open(status());
    let answer;
    routes.set(`GET ${LEARNING}/analises/a1`, new Promise((resolve) => { answer = resolve; }));
    await press("Ver pares");
    routes.set("GET /sessao", view([]));
    document.dispatchEvent(new window.Event("visibilitychange"));
    await settle();
    answer(late);
    await settle();
    assert.deepEqual(["runs", "details", "error", "said"].map((name) => $(`learning-${name}`).textContent), ["", "", "", ""]);
  }
});

test("quem sai leva os dados junto", async () => {
  pairs(pair());
  await open(status());
  await press("Ver pares");
  await press("Decidir");
  routes.set("GET /sessao", view([]));
  document.dispatchEvent(new window.Event("visibilitychange"));
  await settle();
  assert.deepEqual([$("learning").hidden, $("learning-details").textContent, $("learning-runs").textContent], [true, "", ""]);
  assert.doesNotMatch($("learning").textContent, /fictíci/);
});
