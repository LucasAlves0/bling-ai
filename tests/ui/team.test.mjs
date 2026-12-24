// A gestão da equipe na página real, com a API simulada e sem rede.
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { after, beforeEach, test } from "node:test";

import { JSDOM } from "jsdom";

import { startOfDay } from "../../app/static/team.js";

const HOSTILE = "<img src=x onerror=alert(1)>";
const NORTE = { id: "n", nome: "Norte" };
const SUL = { id: "s", nome: "Sul" };
const person = (id, nome, perfil, more = {}) => ({
  id, nome, email: `${id}@demo.example`, perfil, ativa: true, unidades: [NORTE], custos: false, curadoria: false,
  desde: "2026-12-01T12:00:00Z", versao: `v-${id}`, pode_alterar: true, ...more,
});
const PEOPLE = {
  pessoas: [
    person("ana", "Ana", "owner", { pode_alterar: false, unidades: [] }),
    person("bruno", HOSTILE, "manager", { curadoria: true }),
    person("carla", "Carla", "seller", { ativa: false, unidades: [] }),
  ],
  total: 21, pagina: 1, paginas: 2, concede: { perfis: ["owner", "admin", "manager", "seller"], custos: true, curadoria: true },
};
const UNITS = [
  { ...NORTE, ativa: true, pessoas: 1, so_aqui: ["Bruno"], versao: "u1" },
  { ...SUL, ativa: true, pessoas: 0, so_aqui: [], versao: "u2" },
  { id: "x", nome: "Antiga", ativa: false, pessoas: 0, so_aqui: [], versao: "u3" },
];
const INVITATIONS = [
  { id: "i1", email: "nova@demo.example", perfil: "seller", unidades: "Norte", situacao: "pending", envio: "waiting", valido_ate: "2026-12-30T12:00:00Z" },
  { id: "i2", email: "velha@demo.example", perfil: "admin", unidades: "", situacao: "expired", envio: "sent", valido_ate: "2026-12-01T12:00:00Z" },
];
const event = (id, more = {}) => ({ id, quando: "2026-12-24T12:00:00Z", acao: "membership.changed", resultado: "succeeded", pessoa: "Ana", alvo: "Bruno", correlacao: `c-${id}`, ...more });
const A = { id: "a", nome: "Loja A", perfil: "owner" };
const ALL = ["bling", "pedidos", "faturamento", "chat", "pessoas", "unidades", "auditoria"];
const ANA = { etapa: "pronta", nome: "Ana", email: "ana@demo.example", empresa: A, empresas: [A], pode: ALL, impedimento: null };
const refused = (httpStatus, motivo, detail) => ({ httpStatus, motivo, detail });

const html = await readFile(new URL("../../app/static/index.html", import.meta.url), "utf8");
const dom = new JSDOM(html, { url: "http://bling-ai.localhost:8000/", pretendToBeVisual: true });
const { window } = dom;
const { document } = window;
after(() => window.close());
window.HTMLDialogElement.prototype.showModal ??= function showModal() { this.open = true; };
window.HTMLDialogElement.prototype.close ??= function close() {
  this.open = false;
  this.dispatchEvent(new window.Event("close"));
};

const routes = new Map();
const calls = [];
window.fetch = async (path, { method = "GET", body } = {}) => {
  const route = `${method} ${path.split("?")[0]}`;
  calls.push({ route, path, body: body && JSON.parse(body) });
  let reply = routes.get(route);
  if (typeof reply === "function") reply = reply(path);
  reply = await reply;
  if (reply === undefined || reply === "offline") throw new TypeError(`sem resposta: ${route}`);
  const { httpStatus = 200, ...data } = reply;
  return { ok: httpStatus < 400, status: httpStatus, json: async () => (Array.isArray(reply) ? reply : data) };
};
function defaults() {
  routes.clear();
  routes.set("GET /sessao", ANA);
  routes.set("GET /auth/bling/status", { status: "succeeded", error: null });
  routes.set("GET /pedidos/vendas/situacoes", { situacoes: [] });
  routes.set("POST /equipe/pessoas/consulta", PEOPLE);
  routes.set("GET /equipe/unidades", UNITS);
  routes.set("GET /equipe/convites", INVITATIONS);
  routes.set("GET /equipe/auditoria", { registros: [event("e1"), event("e2", { pessoa: null, alvo: null, resultado: "denied" })], continua: true });
}
defaults();
Object.assign(globalThis, { window, document });
const every = globalThis.setInterval;
globalThis.setInterval = (...options) => every(...options).unref();
await import("../../app/static/app.js");

const $ = (id) => document.getElementById(id);
const settle = (ms = 5) => new Promise((resolve) => setTimeout(resolve, ms));
const sent = (route) => calls.filter((call) => call.route === route).map(({ body }) => body);
const labelled = (label) => [...document.querySelectorAll("#team button")].find((node) => node.getAttribute("aria-label") === label);
async function click(target) {
  (typeof target === "string" ? $(target) : target).click();
  await settle();
}
async function submit(id) {
  $(id).dispatchEvent(new window.Event("submit", { cancelable: true, bubbles: true }));
  await settle();
}
function choose(id, value) {
  const field = $(id);
  if (field.type === "checkbox") field.checked = value;
  else field.value = value;
  field.dispatchEvent(new window.Event("change", { bubbles: true }));
}
const unitBox = (id) => $("access-units").querySelector(`[value="${id}"]`);
const changes = () => [...$("access-changes").children].map((node) => node.textContent);
async function recheck() {
  document.dispatchEvent(new window.Event("visibilitychange"));
  await settle();
}
async function openTeam() {
  await click("area-team");
  await click("show-people");
  calls.length = 0;
}
await settle();
const initial = { asked: calls.some(({ route }) => route.includes("/equipe/")), team: $("team").hidden, areas: $("areas").hidden };

test.describe("equipe", () => {
  beforeEach(async () => {
    defaults();
    await recheck();
    for (const id of ["access", "rename", "team-confirm"]) if ($(id).open) $(id).close();
    await openTeam();
  });

  test("o menu de uma pessoa fecha ao escolher, e o foco espera no botão que o abriu", async () => {
    const menu = labelled("Alterar acesso: Bruno")?.closest("details") ?? labelled(`Encerrar sessões: ${HOSTILE}`).closest("details");
    menu.open = true;
    await click(menu.querySelector(".menu button"));
    assert.deepEqual([menu.open, $("access").open], [false, true]);
    await click($("access-cancel"));
  });

  test("a lista só é pedida quando a área é aberta", () => {
    assert.deepEqual(initial, { asked: false, team: true, areas: false });
    assert.equal($("sales").hidden, true);
    assert.equal($("area-team").getAttribute("aria-current"), "page");
  });

  test("pessoas, com o que cada uma permite e sem HTML de fora", () => {
    const lines = [...$("people-list").children].map((node) => node.textContent);
    assert.equal(lines.length, 3);
    for (const part of [HOSTILE, "Gerente", "Norte", "Também pode fazer a curadoria", "Com acesso"]) assert.ok(lines[1].includes(part), part);
    assert.equal(document.querySelectorAll("img").length, 0);
    assert.equal($("people-list").children[0].querySelectorAll("button").length, 0); // a própria proprietária
    assert.ok(labelled("Convidar de novo: Carla"));
    assert.equal(labelled("Remover acesso: Carla"), undefined);
    assert.deepEqual([$("people-total").textContent, $("people-page").textContent], ["21 pessoas", "Página 1 de 2"]);
  });

  test("procurar e trocar de página", async () => {
    const form = $("people-form").elements;
    form.busca.value = " bru ";
    form.unidade.value = "n";
    await submit("people-form");
    await click("people-next");
    form.busca.value = "";
    form.unidade.value = "";
    assert.deepEqual(sent("POST /equipe/pessoas/consulta"), [
      { busca: "bru", situacao: "active", unidade: "n", pagina: 1 },
      { busca: "bru", situacao: "active", unidade: "n", pagina: 2 },
    ]);
    routes.set("POST /equipe/pessoas/consulta", { ...PEOPLE, pessoas: [], total: 0, paginas: 1 });
    await submit("people-form");
    assert.deepEqual([$("people-empty").hidden, $("people-pages").hidden], [false, true]);
  });

  test("a lista refeita não joga o foco para o começo da página", async () => {
    labelled(`Alterar acesso: ${HOSTILE}`).focus();
    await submit("people-form");
    assert.equal(document.activeElement.id, "team-title");
  });

  test("as consequências aparecem antes de salvar", async () => {
    await click(labelled(`Alterar acesso: ${HOSTILE}`));
    assert.equal($("access").open, true);
    assert.deepEqual([changes(), $("access-same").hidden, unitBox("n").checked, unitBox("x")], [[], false, true, null]);
    choose("access-custos", true);
    unitBox("n").checked = false;
    unitBox("s").checked = true;
    choose("access-role", "seller"); // vendedor não recebe custos: a opção some e não é enviada
    assert.equal($("access-custos-row").hidden, true);
    assert.deepEqual(changes(), [
      "O perfil muda de Gerente para Vendedor. As sessões abertas desta pessoa nesta empresa serão encerradas.",
      "Passa a atuar em: Sul.",
      "Deixa de atuar em: Norte.",
    ]);
    routes.set("POST /equipe/pessoas/bruno/acesso", person("bruno", "Bruno", "seller"));
    await submit("access-form");
    assert.deepEqual(sent("POST /equipe/pessoas/bruno/acesso"), [
      { versao: "v-bruno", perfil: "seller", unidades: ["s"], custos: false, curadoria: true },
    ]);
    assert.equal($("access").open, false);
    assert.match($("team-notice").textContent, /atualizado/);
    assert.equal(sent("POST /equipe/pessoas/consulta").length, 1); // a lista é lida de novo
  });

  test("quem passa a administrar não leva unidades, e é avisado do segundo fator", async () => {
    routes.set("POST /equipe/pessoas/consulta", { ...PEOPLE, pessoas: [person("fabio", "Fábio", "seller")] });
    await click("show-people");
    await click(labelled("Alterar acesso: Fábio"));
    choose("access-role", "admin");
    assert.equal($("access-units-row").hidden, true);
    assert.match(changes().join(" "), /duas etapas.*Deixa de atuar em: Norte/);
    await submit("access-form");
    assert.deepEqual(sent("POST /equipe/pessoas/fabio/acesso")[0].unidades, []);
  });

  test("quem não concede uma permissão só pode retirá-la", async () => {
    const concede = { perfis: ["manager", "seller"], custos: false, curadoria: false };
    routes.set("POST /equipe/pessoas/consulta", { ...PEOPLE, concede });
    await click("show-people");
    await click(labelled(`Alterar acesso: ${HOSTILE}`));
    assert.deepEqual([$("access-custos-row").hidden, $("access-curadoria-row").hidden], [true, false]);
    choose("access-role", "seller");
    assert.equal($("access-extras").hidden, true); // um perfil novo começa sem nenhuma
    assert.deepEqual([...$("access-role").options].map(({ value }) => value), ["manager", "seller"]);
  });

  test("uma recusa mantém o formulário, e dados antigos o fecham", async () => {
    await click(labelled(`Alterar acesso: ${HOSTILE}`));
    choose("access-role", "seller");
    routes.set("POST /equipe/pessoas/bruno/acesso", refused(422, "corrigir", "Falta uma unidade."));
    await submit("access-form");
    assert.deepEqual([$("access").open, $("access-error").textContent, $("access-role").value], [true, "Falta uma unidade.", "seller"]);
    routes.set("POST /equipe/pessoas/bruno/acesso", refused(409, "nao_se_aplica", "Este acesso mudou."));
    await submit("access-form");
    assert.deepEqual([$("access").open, $("team-error").textContent], [false, "Este acesso mudou."]);
  });

  test("sem resposta, a página não diz que deu certo nem repete sozinha", async () => {
    await click(labelled(`Remover acesso: ${HOSTILE}`));
    assert.equal(document.activeElement.id, "team-confirm-cancel");
    assert.match($("team-confirm-text").textContent, /convite novo.*outras empresas não mudam/);
    routes.set("POST /equipe/pessoas/bruno/desligamento", "offline");
    await click("team-confirm-send");
    assert.equal(sent("POST /equipe/pessoas/bruno/desligamento").length, 1);
    assert.match($("team-confirm-error").textContent, /Não sabemos se a mudança foi feita/);
    assert.equal($("team-notice").textContent, "");
    assert.equal(sent("POST /equipe/pessoas/consulta").length, 1);
  });

  test("dois cliques fazem um pedido, e Escape não fecha no meio dele", async () => {
    await click(labelled(`Encerrar sessões: ${HOSTILE}`));
    let answer;
    routes.set("POST /equipe/pessoas/bruno/sessoes/encerramento", new Promise((resolve) => { answer = resolve; }));
    await click("team-confirm-send");
    await click("team-confirm-send");
    const pressed = new window.Event("cancel", { cancelable: true });
    $("team-confirm").dispatchEvent(pressed);
    await click("team-confirm-cancel");
    assert.deepEqual([pressed.defaultPrevented, $("team-confirm").open, $("team-confirm-send").disabled], [true, true, true]);
    answer({ encerradas: 2 });
    await settle();
    assert.equal(sent("POST /equipe/pessoas/bruno/sessoes/encerramento").length, 1);
    assert.match($("team-notice").textContent, /encerradas nesta empresa: 2/);
  });

  test("a senha é pedida de novo, e o pedido continua de onde parou", async () => {
    await click("people-invite");
    assert.equal(document.activeElement.id, "access-email");
    $("access-email").value = "nova@demo.example";
    unitBox("s").checked = true;
    routes.set("POST /equipe/convites", refused(403, "confirmar_senha", "Confirme sua senha para continuar."));
    await submit("access-form");
    assert.deepEqual([$("confirm").open, $("access").open], [true, true]);
    routes.set("POST /equipe/convites", { httpStatus: 201, id: "i3", valido_ate: "2026-12-30T12:00:00Z" });
    routes.set("POST /sessao/confirmacao", { etapa: "pronta" });
    $("confirm-password").value = "uma frase de teste";
    await submit("confirm-form");
    await settle();
    const wanted = { email: "nova@demo.example", perfil: "seller", unidades: ["s"] };
    assert.deepEqual(sent("POST /equipe/convites"), [wanted, wanted]);
    assert.deepEqual([$("confirm").open, $("access").open], [false, false]);
    assert.match($("team-notice").textContent, /só para esse e-mail/);
    assert.ok(!document.documentElement.outerHTML.includes("uma frase de teste"));
  });

  test("convites: situação, reenvio e cancelamento", async () => {
    await click("show-invitations");
    const lines = [...$("invitations-list").children].map((node) => node.textContent);
    assert.match(lines[0], /Aguardando a pessoa · e-mail na fila de envio.*Vale até/);
    assert.match(lines[1], /Administrador.*Venceu/);
    routes.set("POST /equipe/convites/i1/reenvio", { id: "i3", valido_ate: "2026-12-30T12:00:00Z" });
    await click(labelled("Reenviar: nova@demo.example"));
    assert.match($("team-notice").textContent, /anterior deixou de valer/);
    await click(labelled("Cancelar convite: velha@demo.example"));
    routes.set("POST /equipe/convites/i2/cancelamento", refused(422, "corrigir", "Este convite não está mais pendente."));
    await click("team-confirm-send");
    assert.equal($("team-confirm-error").textContent, "Este convite não está mais pendente.");
    routes.set("GET /equipe/convites", []);
    await click("team-confirm-cancel");
    await click("invitations-refresh");
    assert.equal($("invitations-empty").hidden, false);
  });

  test("unidades: criar, renomear e o que impede desativar", async () => {
    await click("show-units");
    const field = $("unit-form").elements.nome;
    field.value = "Leste";
    routes.set("POST /equipe/unidades", refused(422, "corrigir", "Já existe uma unidade com esse nome."));
    await submit("unit-form");
    assert.deepEqual([field.value, $("team-error").textContent], ["Leste", "Já existe uma unidade com esse nome."]);
    routes.set("POST /equipe/unidades", { httpStatus: 201, id: "l", nome: "Leste" });
    await submit("unit-form");
    assert.equal(field.value, "");

    await click(labelled("Renomear: Sul"));
    $("rename-name").value = "Centro";
    routes.set("POST /equipe/unidades/s/nome", { resultado: "feito" });
    await submit("rename-form");
    assert.deepEqual(sent("POST /equipe/unidades/s/nome"), [{ nome: "Centro", versao: "u2" }]);

    await click(labelled("Desativar: Norte")); // a única de Bruno
    assert.deepEqual([$("team-confirm-send").hidden, $("team-confirm-cancel").textContent], [true, "Entendi"]);
    assert.match($("team-confirm-text").textContent, /única unidade de Bruno/);
    await click("team-confirm-cancel");
    await click(labelled("Desativar: Sul"));
    routes.set("POST /equipe/unidades/s/desativacao", { resultado: "feito" });
    await click("team-confirm-send");
    assert.deepEqual(sent("POST /equipe/unidades/s/desativacao"), [{ versao: "u2" }]);
    assert.equal(labelled("Renomear: Antiga"), undefined);
  });

  test("o registro filtra pelo dia de quem pergunta e continua do último", async () => {
    await click("show-trail");
    assert.match($("trail-list").textContent, /Acesso alterado: Bruno.*Ana · Feito.*Comando local · Recusado por falta de permissão/);
    const form = $("trail-form").elements;
    form.de.value = form.ate.value = "2026-12-24";
    form.resultado.value = "denied";
    await submit("trail-form");
    const asked = new URL(calls.at(-1).path, "http://x").searchParams;
    assert.equal(asked.get("de"), startOfDay("2026-12-24"));
    assert.equal(new Date(asked.get("ate")) - new Date(asked.get("de")), 86_400_000);
    routes.set("GET /equipe/auditoria", { registros: [event("e3")], continua: false });
    await click("trail-more");
    assert.equal(new URL(calls.at(-1).path, "http://x").searchParams.get("antes"), "e2");
    assert.deepEqual([$("trail-list").children.length, $("trail-more").hidden], [3, true]);
  });

  test("a lista que não carregou é explicada e pode ser pedida de novo", async () => {
    routes.set("GET /equipe/auditoria", { httpStatus: 503, detail: "O banco não respondeu." });
    await click("show-trail");
    routes.set("GET /equipe/auditoria", "offline");
    await click("team-retry");
    assert.deepEqual([$("team-failed").hidden, $("team-loading").textContent], [false, ""]);
    defaults();
    await click("team-retry");
    assert.equal($("team-failed").hidden, true);
  });

  test("administrador vê as unidades sem poder mudá-las", async () => {
    routes.set("GET /sessao", { ...ANA, empresa: { ...A, perfil: "admin" }, pode: ALL.filter((name) => name !== "unidades") });
    await recheck();
    assert.equal($("team").hidden, false);
    await click("show-units");
    assert.deepEqual([$("unit-form").hidden, $("units-only-owner").hidden], [true, false]);
    assert.equal($("units-list").querySelectorAll("button").length, 0);
  });

  test("sem o Bling, a área é só a equipe; sem gerir pessoas, ela não existe", async () => {
    routes.set("GET /sessao", { ...ANA, pode: ["pessoas", "unidades", "auditoria"], impedimento: "Sem conexão." });
    await recheck();
    assert.deepEqual([$("team").hidden, $("people-list").children.length], [false, 3]);
    assert.deepEqual(["area-chat", "area-sales", "area-team", "new-question"].map((id) => $(id).hidden), [true, true, false, true]);
    routes.set("GET /sessao", { ...ANA, empresa: { ...A, perfil: "seller" }, pode: ["chat"], impedimento: "Sem pedidos." });
    await recheck();
    assert.deepEqual([$("team").hidden, $("blocked").hidden, $("people-list").children.length], [true, false, 0]);
  });

  test("a continuação do registro que chega em outra empresa é descartada", async () => {
    await click("show-trail");
    let answer;
    routes.set("GET /equipe/auditoria", new Promise((resolve) => { answer = resolve; }));
    await click("trail-more");
    routes.set("GET /sessao", { ...ANA, empresa: { id: "b", nome: "Loja B", perfil: "owner" } });
    await recheck();
    answer({ registros: [event("e9", { alvo: "Pessoa da outra empresa" })], continua: false });
    await settle();
    routes.set("GET /equipe/auditoria", { httpStatus: 503, detail: "O banco não respondeu." });
    await click("area-team");
    await click("show-trail");
    assert.doesNotMatch(document.documentElement.outerHTML, /Pessoa da outra empresa/);
  });

  test("quem trocou de e-mail depois de sair aparece sem o endereço novo", async () => {
    routes.set("POST /equipe/pessoas/consulta", { ...PEOPLE, pessoas: [person("carla", "Carla", "seller", { ativa: false, unidades: [], email: null })] });
    await click("show-people");
    assert.match($("people-list").textContent, /Trocou de e-mail depois de sair/);
    document.querySelector('[aria-label="Convidar de novo: Carla"]').click();
    assert.equal($("access-email").value, "");
    await click("access-cancel");
  });

  test("a resposta que chega depois de sair não é desenhada", async () => {
    let answer;
    routes.set("POST /equipe/pessoas/consulta", new Promise((resolve) => { answer = resolve; }));
    await click("show-people");
    routes.set("GET /sessao", refused(401, "sessao_encerrada", "x"));
    await recheck();
    assert.equal($("sign-in").hidden, false);
    answer(PEOPLE);
    await settle();
    assert.doesNotMatch(document.documentElement.outerHTML, /bruno@demo|carla@demo/);
  });
});
