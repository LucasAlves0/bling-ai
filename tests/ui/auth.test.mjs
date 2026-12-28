// Quem entrou e onde está, com a API simulada: respostas atrasadas, abas e quedas.
import assert from "node:assert/strict";
import { mock, test } from "node:test";

import { createAuth } from "../../app/static/auth.js";
import { OFFLINE, RequestFailed, createRequest, createStream } from "../../app/static/http.js";

// O relógio de um minuto só anda quando um teste manda, e não segura o fim dos testes.
mock.timers.enable({ apis: ["setInterval"] });

const A = { id: "a", nome: "Loja A", perfil: "owner" };
const B = { id: "b", nome: "Loja B", perfil: "seller" };
const ANA = { etapa: "pronta", nome: "Ana", email: "ana@demo.example", empresa: A, empresas: [A], pode: ["bling", "pedidos", "faturamento", "chat"], impedimento: null };
const FABIO = { ...ANA, nome: "Fábio", email: "fabio@demo.example", empresas: [A, B] };
const CHOOSING = { ...FABIO, etapa: "empresa", empresa: null };
const refused = (httpStatus, motivo, detail = `recusa: ${motivo}`, espera = undefined) => ({ httpStatus, motivo, detail, espera });
const NOBODY = refused(401, "sem_sessao");
const DOWN = refused(503, undefined, "O banco não respondeu.");
const settle = () => new Promise((resolve) => setImmediate(resolve));

function deferred() {
  let resolve;
  const promise = new Promise((done) => { resolve = done; });
  return { promise, resolve };
}

// Uma aba. `routes` pode mudar durante o teste; `offline` derruba a rede.
function tab(routes, { locks, channel, now } = {}) {
  const calls = [];
  const fetch = async (path, { method = "GET", body, signal } = {}) => {
    assert.ok(signal instanceof AbortSignal, "toda chamada tem um prazo");
    calls.push({ route: `${method} ${path}`, body: body && JSON.parse(body) });
    let reply = routes[`${method} ${path}`];
    if (typeof reply === "function") reply = reply();
    reply = await reply;
    if (reply === undefined || reply === "offline") throw new TypeError("rede");
    const { httpStatus = 200, ...data } = reply;
    return { ok: httpStatus < 400, status: httpStatus, json: async () => data };
  };
  const auth = createAuth({ request: createRequest({ fetch }), locks, channel, now });
  return { auth, state: auth.state, calls, routes, count: (route) => calls.filter((call) => call.route === route).length };
}

async function inside(view = ANA, options = {}) {
  const context = tab({ "GET /sessao": view }, options);
  await context.auth.check();
  assert.equal(context.state.step, view.etapa === "pronta" ? "ready" : "company");
  return context;
}

test("ao abrir, a etapa vem do servidor", async () => {
  for (const [view, step] of [[ANA, "ready"], [CHOOSING, "company"], [NOBODY, "signed_out"], [DOWN, "unavailable"], ["offline", "unavailable"]]) {
    const { auth, state } = tab({ "GET /sessao": view });
    assert.equal(state.step, "checking");
    await auth.check();
    assert.equal(state.step, step);
  }
  const { state } = await inside({ ...FABIO, pode: ["chat"], impedimento: "Só o proprietário." });
  assert.deepEqual([state.person, state.company, state.obstacle], [{ name: "Fábio", email: "fabio@demo.example" }, A, "Só o proprietário."]);
});

test("abrir sem sessão não é tratado como sessão perdida", async () => {
  const { auth, state } = tab({ "GET /sessao": NOBODY });
  await auth.check();
  assert.equal(state.notice, null);
});

test("entrar: a recusa é explicada, e o sucesso mostra o que o servidor diz", async () => {
  const { auth, state, routes, calls } = tab({ "GET /sessao": NOBODY, "POST /sessao": refused(401, "senha_recusada", "E-mail ou senha incorretos.") });
  await auth.check();
  await auth.signIn("ana@demo.example", "senha errada");
  assert.deepEqual([state.step, state.error, state.wait, state.busy], ["signed_out", "E-mail ou senha incorretos.", 0, null]);
  routes["POST /sessao"] = refused(429, "aguardar", "Muitas tentativas.", 15);
  await auth.signIn("ana@demo.example", "senha errada");
  assert.deepEqual([state.error, state.wait], ["Muitas tentativas.", 15]);
  routes["POST /sessao"] = DOWN;
  await auth.signIn("ana@demo.example", "senha errada");
  assert.equal(state.error, "O banco não respondeu. Tente de novo em instantes.");
  routes["POST /sessao"] = { etapa: "pronta" };
  routes["GET /sessao"] = ANA;
  await auth.signIn("ana@demo.example", "a senha certa");
  assert.deepEqual([state.step, state.error, state.wait], ["ready", null, 0]);
  assert.deepEqual(calls.at(-2).body, { email: "ana@demo.example", senha: "a senha certa" });
  // A senha não fica guardada em lugar nenhum do estado.
  assert.doesNotMatch(JSON.stringify(state), /senha certa|senha errada/);
});

test("um segundo envio durante o primeiro não faz outra chamada", async () => {
  const answer = deferred();
  const { auth, state, count } = tab({ "GET /sessao": NOBODY, "POST /sessao": answer.promise });
  await auth.check();
  const first = auth.signIn("ana@demo.example", "x");
  await settle();
  assert.equal(state.busy, "entering");
  await auth.signIn("ana@demo.example", "x");
  answer.resolve(refused(401, "senha_recusada"));
  await first;
  assert.equal(count("POST /sessao"), 1);
});

test("escolher a empresa, e a promoção que pede a senha de novo", async () => {
  const { auth, state, routes, calls } = await inside(CHOOSING);
  routes["POST /sessao/empresa"] = refused(403, "sem_permissao", "Escolha uma das suas empresas.");
  await auth.chooseCompany("b");
  assert.deepEqual([state.step, state.error], ["company", "Escolha uma das suas empresas."]);

  routes["POST /sessao/empresa"] = refused(403, "confirmar_senha", "Seu acesso mudou.");
  await auth.chooseCompany("b");
  assert.deepEqual([state.confirming, state.error], [{ company: "b", message: "Seu acesso mudou.", again: null }, null]);

  routes["POST /sessao/confirmacao"] = refused(403, "senha_recusada", "Senha incorreta.");
  await auth.confirmPassword("errada");
  assert.deepEqual([state.error, state.confirming?.company], ["Senha incorreta.", "b"]);
  auth.cancelConfirming();
  assert.deepEqual([state.confirming, state.error], [null, null]);

  await auth.chooseCompany("b");
  routes["POST /sessao/confirmacao"] = { etapa: "pronta" };
  routes["GET /sessao"] = { ...FABIO, empresa: B };
  await auth.confirmPassword("certa");
  assert.deepEqual(calls.at(-2).body, { senha: "certa", empresa: "b" });
  assert.deepEqual([state.step, state.company, state.confirming], ["ready", B, null]);
});

test("a sessão que termina durante a confirmação leva à entrada", async () => {
  const { auth, state, routes } = await inside(CHOOSING);
  routes["POST /sessao/empresa"] = refused(403, "confirmar_senha");
  await auth.chooseCompany("b");
  routes["POST /sessao/confirmacao"] = routes["GET /sessao"] = refused(401, "sessao_encerrada");
  await auth.confirmPassword("certa");
  assert.deepEqual([state.step, state.confirming, state.error], ["signed_out", null, null]);
  assert.match(state.notice, /foi encerrada/);
});

test("trocar de empresa pode ser desistido, e termina ao escolher", async () => {
  const { auth, state, routes } = await inside(FABIO);
  auth.switchCompany(true);
  await auth.check(); // a conferência automática não fecha a escolha
  assert.equal(state.switching, true);
  auth.switchCompany(false);
  assert.equal(state.switching, false);
  auth.switchCompany(true);
  routes["POST /sessao/empresa"] = { etapa: "pronta" };
  routes["GET /sessao"] = { ...FABIO, empresa: B };
  await auth.chooseCompany("b");
  assert.deepEqual([state.switching, state.company], [false, B]);
});

test("trocar de empresa não mostra a anterior enquanto a nova não chega", async () => {
  for (const change of ["chooseCompany", "confirmPassword"]) {
    const { auth, state, routes } = await inside(FABIO);
    auth.switchCompany(true);
    if (change === "confirmPassword") {
      routes["POST /sessao/empresa"] = refused(403, "confirmar_senha");
      await auth.chooseCompany("b");
    }
    const view = deferred();
    routes["POST /sessao/empresa"] = routes["POST /sessao/confirmacao"] = { etapa: "pronta" };
    routes["GET /sessao"] = view.promise;
    const changing = auth[change]("b");
    await settle();
    assert.equal(state.switching, true); // a tela de escolha continua, e a da senha também
    assert.equal(state.confirming !== null, change === "confirmPassword");
    view.resolve({ ...FABIO, empresa: B });
    await changing;
    assert.deepEqual([state.switching, state.confirming, state.company], [false, null, B]);
  }
});

test("outra pessoa que entrou em outra aba não recebe a pergunta feita à anterior", async () => {
  const { auth, state, routes } = await inside(FABIO);
  auth.switchCompany(true);
  routes["POST /sessao/empresa"] = refused(403, "confirmar_senha");
  await auth.chooseCompany("b");
  routes["GET /sessao"] = ANA; // na mesma empresa em que Fábio estava
  await auth.check();
  assert.deepEqual([state.person.name, state.confirming, state.switching], ["Ana", null, false]);
});

test("se a nova empresa não puder ser lida, a anterior não fica na tela", async () => {
  for (const change of ["chooseCompany", "confirmPassword"]) {
    const { auth, state, routes } = await inside(FABIO);
    auth.switchCompany(true);
    if (change === "confirmPassword") {
      routes["POST /sessao/empresa"] = refused(403, "confirmar_senha");
      await auth.chooseCompany("b");
    }
    routes["POST /sessao/empresa"] = routes["POST /sessao/confirmacao"] = { etapa: "pronta" };
    routes["GET /sessao"] = DOWN;
    await auth[change]("b");
    assert.deepEqual([state.step, state.company, state.confirming], ["unavailable", null, null]);
  }
});

test("sair: os dados deixam a tela antes da resposta, e o sucesso só é dito depois", async () => {
  const answer = deferred();
  const { auth, state, routes } = await inside();
  routes["POST /sessao/saida"] = answer.promise;
  const leaving = auth.leave();
  assert.deepEqual([state.step, state.person, state.company, state.notice], ["leaving", null, null, null]);
  answer.resolve({ resultado: "encerrada" });
  await leaving;
  assert.deepEqual([state.step, state.notice], ["signed_out", "Você saiu."]);
});

test("sem confirmação, a página não diz que saiu, e uma conferência não traz os dados de volta", async () => {
  const { auth, state, routes } = await inside();
  for (const failure of [DOWN, "offline"]) {
    routes["POST /sessao/saida"] = failure;
    await auth.leave();
    assert.deepEqual([state.step, state.person, state.notice], ["leaving", null, null]);
    assert.ok(state.error);
  }
  await auth.check(); // a sessão continua aberta no servidor
  assert.deepEqual([state.step, state.person], ["leaving", null]);
  routes["GET /sessao"] = DOWN;
  await auth.check();
  assert.equal(state.step, "leaving");
  routes["GET /sessao"] = ANA;
  await auth.recheck(); // a pessoa escolheu continuar
  assert.equal(state.step, "ready");
  routes["POST /sessao/saida"] = { resultado: "encerrada" };
  await auth.leave();
  assert.equal(state.step, "signed_out");
});

test("a conferência que já estava no caminho não desfaz a saída", async () => {
  const { auth, state, routes } = await inside();
  const view = deferred();
  routes["GET /sessao"] = view.promise;
  const checking = auth.check();
  await settle();
  routes["POST /sessao/saida"] = { resultado: "encerrada" };
  const leaving = auth.leave();
  view.resolve(ANA);
  await Promise.all([checking, leaving]);
  assert.deepEqual([state.step, state.person], ["signed_out", null]);
});

test("sair de todos os aparelhos", async () => {
  const { auth, state, routes } = await inside();
  routes["POST /sessao/saida-geral"] = refused(409, "sessao_mudou", "Sua sessão mudou, e nada foi encerrado.");
  await auth.leaveEverywhere();
  assert.deepEqual([state.step, state.notice], ["ready", "Sua sessão mudou, e nada foi encerrado."]);
  routes["POST /sessao/saida-geral"] = "offline";
  await auth.leaveEverywhere();
  assert.equal(state.step, "ready");
  assert.match(state.notice, /Não foi possível confirmar/);
  routes["POST /sessao/saida-geral"] = { encerradas: 3 };
  await auth.leaveEverywhere();
  assert.equal(state.step, "signed_out");
  assert.match(state.notice, /Sessões encerradas: 3/);
});

test("com a sessão já terminada, a página não diz que encerrou as outras", async () => {
  const { auth, state, routes } = await inside();
  routes["POST /sessao/saida-geral"] = refused(401, "sessao_vencida");
  await auth.leaveEverywhere();
  assert.equal(state.step, "signed_out");
  assert.match(state.notice, /podem continuar abertas/);
});

test("cada fim de sessão tem o próprio aviso", async () => {
  for (const [reason, message] of [["sessao_vencida", /por tempo/], ["sessao_encerrada", /foi encerrada/], ["sem_sessao", /saiu em outra aba/]]) {
    const { auth, state, routes } = await inside();
    routes["GET /sessao"] = refused(401, reason);
    await auth.check();
    assert.deepEqual([state.step, state.person], ["signed_out", null]);
    assert.match(state.notice, message);
  }
});

test("sem resposta, os dados ficam por cinco minutos, com aviso, e depois saem", async () => {
  let clock = 0;
  const { auth, state, routes } = await inside(ANA, { now: () => clock });
  routes["GET /sessao"] = DOWN;
  clock = 4 * 60_000;
  await auth.check();
  assert.deepEqual([state.step, state.unconfirmed], ["ready", true]);
  clock = 5 * 60_000;
  await auth.check();
  assert.deepEqual([state.step, state.person, state.error], ["unavailable", null, "O banco não respondeu."]);
  routes["GET /sessao"] = ANA;
  await auth.check();
  assert.deepEqual([state.step, state.unconfirmed], ["ready", false]);
});

test("a página pergunta sozinha a cada minuto, só quando interessa", async () => {
  const { auth, state, routes, count } = tab({ "GET /sessao": NOBODY });
  await auth.start();
  mock.timers.tick(60_000);
  await settle();
  assert.equal(count("GET /sessao"), 1); // fora, ninguém pergunta
  routes["GET /sessao"] = ANA;
  await auth.check();
  routes["GET /sessao"] = refused(401, "sessao_vencida");
  mock.timers.tick(60_000);
  await settle();
  assert.equal(state.step, "signed_out");
  routes["GET /sessao"] = "offline";
  await auth.recheck();
  routes["GET /sessao"] = ANA;
  mock.timers.tick(60_000);
  await settle();
  assert.equal(state.step, "ready"); // o servidor voltou
});

// Duas abas do mesmo navegador: um cookie, uma trava e um canal para as duas.
function browser() {
  const cookie = { code: null };
  let queue = Promise.resolve();
  const locks = { request: (_, action) => (queue = queue.then(action, action)) };
  const channels = [];
  const channel = () => {
    const mine = { listeners: [], addEventListener: (_, listener) => mine.listeners.push(listener) };
    mine.postMessage = (data) => {
      for (const other of channels) if (other !== mine) for (const listener of other.listeners) listener({ data });
    };
    channels.push(mine);
    return mine;
  };
  const views = {};
  const open = (withLocks = true) => tab({ "GET /sessao": () => views[cookie.code] ?? NOBODY }, { locks: withLocks ? locks : undefined, channel: channel() });
  return { cookie, views, open };
}

test("a resposta atrasada de uma saída não apaga o cookie de quem entrou depois", async () => {
  const { cookie, views, open } = browser();
  cookie.code = "antigo";
  Object.assign(views, { antigo: ANA, novo: FABIO });
  const [first, second] = [open(), open()];
  await Promise.all([first.auth.start(), second.auth.start()]);

  const slow = deferred();
  first.routes["POST /sessao/saida"] = async () => {
    delete views.antigo;
    await slow.promise;
    cookie.code = null; // o Set-Cookie chega com a resposta
    return { resultado: "encerrada" };
  };
  second.routes["POST /sessao"] = () => {
    cookie.code = "novo";
    return { etapa: "pronta" };
  };
  const leaving = first.auth.leave();
  await settle();
  const entering = second.auth.signIn("fabio@demo.example", "x");
  await settle();
  assert.equal(second.count("POST /sessao"), 0); // espera a saída terminar
  slow.resolve();
  await Promise.all([leaving, entering]);
  await settle();
  assert.equal(cookie.code, "novo");
  assert.equal(second.state.person.name, "Fábio");
  assert.equal(first.state.person?.name, "Fábio"); // a primeira aba foi avisada e perguntou
});

test("sair em uma aba tira os dados da outra", async () => {
  const { cookie, views, open } = browser();
  cookie.code = "x";
  views.x = ANA;
  const [first, second] = [open(), open()];
  await Promise.all([first.auth.start(), second.auth.start()]);
  first.routes["POST /sessao/saida"] = () => {
    cookie.code = null;
    return { resultado: "encerrada" };
  };
  await first.auth.leave();
  await settle();
  assert.deepEqual([second.state.step, second.state.person], ["signed_out", null]);
  assert.match(second.state.notice, /outra aba/);
});

test("sem a resposta da saída, a outra aba também confere", async () => {
  for (const [action, path] of [["leave", "saida"], ["leaveEverywhere", "saida-geral"]]) {
    const { cookie, views, open } = browser();
    cookie.code = "x";
    views.x = ANA;
    const [first, second] = [open(), open()];
    await Promise.all([first.auth.start(), second.auth.start()]);
    first.routes[`POST /sessao/${path}`] = () => {
      delete views.x; // o servidor encerrou, mas a resposta se perdeu
      return "offline";
    };
    await first.auth[action]();
    await settle();
    assert.deepEqual([second.state.step, second.state.person], ["signed_out", null], action);
  }
});

test("trocar de empresa em uma aba muda a outra", async () => {
  const { cookie, views, open } = browser();
  cookie.code = "x";
  views.x = FABIO;
  const [first, second] = [open(), open()];
  await Promise.all([first.auth.start(), second.auth.start()]);
  second.auth.switchCompany(true);
  first.routes["POST /sessao/empresa"] = () => {
    views.x = { ...FABIO, empresa: B };
    return { etapa: "pronta" };
  };
  await first.auth.chooseCompany("b");
  await settle();
  assert.deepEqual([second.state.company, second.state.switching], [B, false]);
});

test("sem travas no navegador, a própria aba ainda faz uma coisa por vez", async () => {
  const { auth, routes, calls } = await inside();
  const slow = deferred();
  routes["GET /sessao"] = slow.promise;
  void auth.check();
  await settle();
  routes["POST /sessao/saida"] = { resultado: "encerrada" };
  const leaving = auth.leave();
  await settle();
  assert.equal(calls.at(-1).route, "GET /sessao");
  slow.resolve(ANA);
  await leaving;
  assert.equal(calls.at(-1).route, "POST /sessao/saida");
});

test("um defeito da aplicação durante uma operação não deixa a página presa", async () => {
  const context = await inside();
  context.routes["POST /sessao/empresa"] = { etapa: "pronta" };
  context.routes["GET /sessao"] = { ...ANA, get empresa() { throw new Error("defeito"); } };
  await context.auth.chooseCompany("a").catch(() => {});
  assert.equal(context.state.busy, null);
});

test("pedidos: prazo, corpo, resposta cortada e recusas da sessão", async () => {
  const seen = [];
  const sessions = [];
  let reply;
  const request = createRequest({ fetch: async (path, options) => { seen.push({ path, ...options }); return reply(); }, onSession: (failure) => sessions.push(failure.reason) });
  reply = () => ({ ok: true, status: 200, json: async () => ({ certo: true }) });
  assert.deepEqual(await request("/x", { method: "POST", body: { a: 1 } }), { certo: true });
  assert.deepEqual([seen[0].body, seen[0].headers, seen[0].cache], ['{"a":1}', { "Content-Type": "application/json" }, "no-store"]);
  await request("/x");
  assert.deepEqual([seen[1].headers, seen[1].signal], [undefined, undefined]);

  const fails = async (answer) => {
    reply = answer;
    return request("/x").then(() => assert.fail("deveria falhar"), (failure) => failure);
  };
  const json = (status, data) => () => ({ ok: status < 400, status, json: async () => data });
  const cut = await fails(() => ({ ok: true, status: 200, json: async () => { throw new SyntaxError("cortado"); } }));
  assert.deepEqual([cut instanceof RequestFailed, cut.status, cut.message, cut.temporary], [true, 0, OFFLINE, true]);
  const slow = await fails(() => { throw new DOMException("tempo", "TimeoutError"); });
  assert.match(slow.message, /demorou demais/);
  const listed = await fails(json(422, { detail: [{ msg: "campo" }] }));
  assert.deepEqual([listed.message, listed.temporary], ["A aplicação respondeu com um erro (HTTP 422).", false]);
  assert.equal((await fails(json(429, { detail: "x", espera: 99999 }))).wait, 3600);
  await fails(json(401, { motivo: "sessao_vencida" }));
  await fails(json(403, { motivo: "sem_permissao" }));
  await fails(json(403, { detail: "outra origem" }));
  await fails(json(409, { detail: "sem conexão" }));
  assert.deepEqual(sessions, ["sessao_vencida", "sem_permissao"]);
});

test("cada pedido diz em que empresa a aba está, e uma resposta de outra não aparece", async () => {
  const sent = [];
  const sessions = [];
  let here = { token: "c1", place: "ana a" };
  let reply = { ok: true, status: 200, json: async () => ({ certo: true }) };
  const options = { context: () => here, onSession: ({ reason }) => sessions.push(reason) };
  const request = createRequest({ ...options, fetch: async (_, { headers }) => { sent.push(headers); return reply; } });
  await request("/x", { method: "POST", body: {} });
  await request("/x");
  assert.deepEqual(sent, [{ "Teseu-Contexto": "c1", "Content-Type": "application/json" }, { "Teseu-Contexto": "c1" }]);

  const late = deferred();
  reply = late.promise;
  const waiting = request("/x");
  here = { token: "c2", place: "ana b" };
  late.resolve({ ok: true, status: 200, json: async () => ({ segredo: "da empresa a" }) });
  await assert.rejects(waiting, (failure) => failure.reason === "contexto_mudou" && !/segredo/.test(failure.message));

  // Trocar de sessão na mesma empresa, como ao confirmar a senha, não joga fora o que a pessoa pediu.
  const same = deferred();
  reply = same.promise;
  const kept = request("/x");
  here = { token: "c3", place: "ana b" };
  same.resolve({ ok: true, status: 200, json: async () => ({ certo: true }) });
  assert.deepEqual(await kept, { certo: true });

  assert.deepEqual(sessions, [], "a própria página já sabe que mudou");
  reply = { ok: false, status: 409, json: async () => ({ motivo: "contexto_mudou", detail: "Mudou em outra aba." }) };
  await assert.rejects(request("/x"));
  assert.deepEqual(sessions, ["contexto_mudou"]);
});

test("uma resposta escrita aos poucos para quando a aba muda de empresa", async () => {
  let here = { token: "c1", place: "ana a" };
  let headers;
  const lines = ["event: texto\ndata: {\"texto\":\"um\"}\n\n", "event: texto\ndata: {\"texto\":\"dois\"}\n\n"];
  const body = new ReadableStream({ pull(controller) { lines.length ? controller.enqueue(new TextEncoder().encode(lines.shift())) : controller.close(); } });
  const stream = createStream({ context: () => here, fetch: async (_, options) => { headers = options.headers; return { ok: true, status: 200, body }; } });
  const seen = [];
  await assert.rejects(async () => {
    for await (const { data } of stream("/x", { body: {} })) {
      seen.push(data.texto);
      here = { token: "c2", place: "ana b" };
    }
  }, { reason: "contexto_mudou" });
  assert.deepEqual([seen, headers["Teseu-Contexto"]], [["um"], "c1"]);
});

test("a aba parada pergunta de novo onde está, sem depender do aviso entre abas", async () => {
  const context = await inside({ ...FABIO, contexto: "c1" });
  assert.deepEqual(context.auth.context(), { token: "c1", place: "fabio@demo.example a" });
  context.routes["GET /sessao"] = { ...FABIO, empresa: B, contexto: "c2" };
  await context.auth.check(); // é o que app.js faz com a recusa e quando a aba volta a ser vista
  assert.deepEqual(context.auth.context(), { token: "c2", place: "fabio@demo.example b" });
  context.routes["POST /sessao/saida"] = { resultado: "encerrada" };
  await context.auth.leave();
  assert.deepEqual(context.auth.context(), { token: null, place: null });
});

const PROVING = { etapa: "email", email: "ana@demo.example", nome: null, empresa: null, empresas: [], impedimento: null, envio: null };

test("e-mail por confirmar: pedir o link e acompanhar o envio", async () => {
  const { auth, state, routes, calls } = tab({ "GET /sessao": PROVING });
  await auth.check();
  assert.deepEqual([state.step, state.person, state.companies, state.delivery], ["email", { name: null, email: "ana@demo.example" }, [], null]);
  routes["POST /sessao/email/envio"] = { resultado: "pedido" };
  routes["GET /sessao"] = { ...PROVING, envio: "waiting" };
  await auth.requestLink();
  assert.deepEqual([state.delivery, state.error, state.busy], ["waiting", null, null]);
  routes["POST /sessao/email/envio"] = refused(429, "aguardar", "Espere 40 s.", 40);
  await auth.requestLink();
  assert.deepEqual([state.error, state.wait], ["Espere 40 s.", 40]);
  assert.ok(calls.every(({ route }) => !route.includes("confirmacao")));
});

test("enquanto a mensagem não sai, a página confere sozinha, e depois para", async () => {
  const { auth, state, routes, count } = tab({ "GET /sessao": { ...PROVING, envio: "waiting" } });
  await auth.start();
  routes["GET /sessao"] = { ...PROVING, envio: "sent" };
  mock.timers.tick(5_000);
  await settle();
  assert.equal(state.delivery, "sent");
  const before = count("GET /sessao");
  mock.timers.tick(20_000);
  await settle();
  assert.equal(count("GET /sessao"), before);
});

test("abrir o link só confirma depois do clique, na sessão da pessoa", async () => {
  const { auth, state, routes, calls, count } = tab({ "GET /sessao": NOBODY });
  await auth.start("codigo-do-link");
  assert.deepEqual([state.step, state.hasLink], ["signed_out", true]);
  assert.match(state.notice, /Entre na sua conta/);
  assert.doesNotMatch(JSON.stringify(state), /codigo-do-link/);
  routes["POST /sessao"] = { etapa: "email" };
  routes["GET /sessao"] = PROVING;
  await auth.signIn("ana@demo.example", "certa");
  assert.deepEqual([state.step, state.hasLink, count("POST /sessao/email/confirmacao")], ["email", true, 0]);

  routes["POST /sessao/email/confirmacao"] = { etapa: "pronta" };
  routes["GET /sessao"] = ANA;
  await auth.confirmEmail();
  assert.deepEqual(calls.at(-2), { route: "POST /sessao/email/confirmacao", body: { codigo: "codigo-do-link" } });
  assert.deepEqual([state.step, state.hasLink, state.notice], ["ready", false, "E-mail confirmado."]);
});

test("link recusado é esquecido; sem resposta, ele continua para tentar de novo", async () => {
  const { auth, state, routes } = tab({ "GET /sessao": PROVING });
  await auth.start("codigo-do-link");
  await auth.confirmEmail();
  assert.deepEqual([state.step, state.hasLink], ["email", true]);
  assert.ok(state.error);
  routes["POST /sessao/email/confirmacao"] = refused(410, "link_recusado", "Este link venceu.");
  await auth.confirmEmail();
  assert.deepEqual([state.error, state.hasLink], ["Este link venceu.", false]);
});

test("resposta perdida depois de confirmar: a conferência mostra que deu certo", async () => {
  const { auth, state, routes } = tab({ "GET /sessao": PROVING });
  await auth.start("codigo-do-link");
  routes["GET /sessao"] = ANA; // o servidor confirmou, mas a resposta não chegou
  await auth.confirmEmail();
  assert.deepEqual([state.step, state.hasLink], ["ready", false]);
  assert.match(state.notice, /já está confirmado/);
});

test("um link aberto por quem já confirmou não faz nada", async () => {
  const { auth, state, calls } = tab({ "GET /sessao": ANA });
  await auth.start("codigo-do-link");
  assert.deepEqual([state.step, state.hasLink, calls.length], ["ready", false, 1]);
  assert.match(state.notice, /já está confirmado/);
});

test("a página guardada pelo navegador não leva o link", async () => {
  const { auth, state } = tab({ "GET /sessao": PROVING });
  await auth.start("codigo-do-link");
  auth.suspend();
  await auth.check();
  assert.deepEqual([state.step, state.hasLink], ["email", false]);
});

test("sem rede, a mensagem fala da internet, e não da aplicação", async () => {
  const request = createRequest({ fetch: async () => { throw new TypeError("falhou"); } });
  const original = Object.getOwnPropertyDescriptor(globalThis, "navigator");
  const messageWhen = async (onLine) => {
    Object.defineProperty(globalThis, "navigator", { value: { onLine }, configurable: true });
    return request("/x").catch((failure) => failure.message);
  };
  try {
    assert.match(await messageWhen(false), /^Sem internet/);
    assert.equal(await messageWhen(true), OFFLINE);
  } finally {
    Object.defineProperty(globalThis, "navigator", original);
  }
});
