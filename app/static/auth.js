// Quem entrou e onde está, sem acesso à página. O auth-view.js desenha o que está em `state`.
//
// O código da sessão fica em um cookie que esta página não consegue ler. Por isso, na dúvida, ela
// pergunta ao servidor em vez de supor.

import { createFactor } from "./factor.js";
import { createOwn } from "./own.js";
import { createProfile } from "./profile.js";

const LOCK = "bling-ai-sessao";
const CHECK_EVERY_MS = 60_000;
const DELIVERY_EVERY_MS = 5_000; // enquanto o e-mail pedido não sai
// Sem conseguir confirmar a sessão por este tempo, os dados saem da tela.
const TRUST_MS = 5 * 60_000;
const ENTER_SECONDS = 40; // o banco e a fila de senhas desistem antes disso
const LEAVE_SECONDS = 15;

const ENDED = {
  sessao_vencida: "Sua sessão terminou por tempo. Entre de novo para continuar.",
  sessao_encerrada: "Sua sessão foi encerrada, por você ou por uma mudança no seu acesso. Entre de novo.",
};
const LOST = "Você saiu em outra aba, ou sua sessão não existe mais. Entre de novo para continuar.";
const UNKNOWN = "Não foi possível saber se deu certo. Confira a conexão e tente de novo.";

function explain({ status, reason, message }) {
  if (status === 0) return UNKNOWN;
  return status >= 500 && !reason ? `${message} Tente de novo em instantes.` : message;
}

const STEPS = {
  email: "email",
  segundo_fator: "second_factor",
  cadastro_fator: "enrollment",
  empresa: "company",
  pronta: "ready",
};
const STARTING = new Set(["enrollment", "ready"]); // onde uma chave nova pode estar na tela
const LINK_HELD = "Entre na sua conta para confirmar o e-mail com o link que você abriu.";
const NEW_EMAIL_HELD = "Entre na sua conta, com o e-mail atual, para trocar o e-mail com o link que você abriu.";
const ALREADY_PROVEN = "O e-mail desta conta já está confirmado. Não é preciso usar o link.";

const OUT = {
  step: "signed_out", // checking | unavailable | signed_out | leaving, ou uma de STEPS
  person: null,
  company: null,
  context: null, // em que sessão e empresa esta aba está, como o servidor disse; vai em cada pedido
  companies: [],
  can: [], // o que o servidor diz que esta pessoa pode usar aqui; ele confere de novo em cada pedido
  obstacle: null, // por que ela não consulta pedidos
  units: [], // onde ela atua; vazia para quem alcança a empresa toda
  switching: false, // escolhendo outra empresa sem ter saído da atual
  delivery: null, // o último link de confirmação pedido: waiting | sent | failed | unknown
  factor: null, // a verificação em duas etapas da pessoa, como o servidor a descreve
  preferences: null, // tema e enter_envia, como o servidor os guardou
  trying: null, // uma preferência escolhida que ele ainda não confirmou
  securing: false, // a parte aberta das configurações: "general", "profile", true (segurança), "password", "email" ou "sessions"
  scope: null, // o que ela vê dos pedidos: { empresa_toda, unidades }
  computer: null, // o que este computador é para ela, como o servidor disse
  sessions: null, // as sessões abertas da pessoa, enquanto a tela delas está aberta
  pendingEmail: null, // o endereço novo que ainda não foi confirmado
  area: "chat", // chat | sales | team
  enrollment: null, // a chave nova, enquanto ela não é confirmada
  codes: null, // os códigos de emergência, até a pessoa dizer que os guardou
  confirming: null, // { company, message, again }: falta digitar a senha de novo
  unconfirmed: false, // o servidor não respondeu à última pergunta
};

export function createAuth({ request, onChange = () => {}, locks, channel, now = () => Date.now() }) {
  // `hasLink`: a pessoa abriu um link de confirmação. O código fica só em `link`, fora do que é desenhado.
  const state = { ...OUT, step: "checking", busy: null, notice: null, error: null, wait: 0, hasLink: false, hasNewEmail: false };
  let link = ""; // de um dos dois tipos
  let confirmedAt = 0;
  let asking = null;

  function update(changes) {
    Object.assign(state, changes);
    onChange(state);
  }

  // Uma operação por vez que mexa no cookie, em todas as abas. Sem isto, a resposta atrasada de uma saída
  // apagaria o cookie de quem acabou de entrar em outra aba. Sem essa função no navegador, a fila é só desta aba.
  let queue = Promise.resolve();
  function exclusive(action) {
    if (locks) return locks.request(LOCK, action);
    queue = queue.then(action, action);
    return queue;
  }

  const signedOut = (notice = null) => update({ ...OUT, notice, error: null, wait: 0 });

  const entered = () => Object.values(STEPS).includes(state.step);

  function forgetLink() {
    link = "";
    return { hasLink: false, hasNewEmail: false };
  }

  async function look() {
    try {
      const view = await request("/sessao", { seconds: 10 });
      // Quem pediu para sair não volta para dentro porque uma conferência terminou depois.
      if (state.step === "leaving") return;
      confirmedAt = now();
      const step = STEPS[view.etapa];
      const moved = state.company?.id !== view.empresa?.id || state.person?.email !== view.email;
      const identified = step === "company" || step === "ready";
      const useless = state.hasLink && step !== "email";
      update({
        ...([LINK_HELD, NEW_EMAIL_HELD].includes(state.notice) && { notice: null }), // já entrou
        ...(useless && { ...forgetLink(), notice: ALREADY_PROVEN }),
        step,
        person: { name: view.nome, email: view.email },
        company: view.empresa,
        context: view.contexto ?? null,
        companies: view.empresas,
        can: view.pode ?? [],
        obstacle: view.impedimento,
        units: view.unidades ?? [],
        scope: view.recorte ?? null,
        delivery: view.envio ?? null,
        factor: view.fator ?? null,
        preferences: view.preferencias ?? null,
        securing: step === "ready" && !moved ? state.securing : false,
        area: moved ? OUT.area : state.area,
        ...(!STARTING.has(step) && { enrollment: null }),
        ...(!identified && { codes: null }),
        switching: state.switching && step === "ready" && !moved,
        confirming: moved ? null : state.confirming,
        unconfirmed: false,
        ...(moved && { computer: null }),
      });
    } catch (failure) {
      if (failure.status === 401) {
        const wasInside = entered() || state.step === "leaving";
        return signedOut(ENDED[failure.reason] ?? (wasInside ? LOST : state.notice));
      }
      if (state.step === "leaving") return;
      // Sem resposta não é o mesmo que ter saído. Os dados ficam por pouco tempo, e com aviso.
      const trusted = entered() && now() - confirmedAt < TRUST_MS;
      update(trusted ? { unconfirmed: true } : { ...OUT, step: "unavailable", error: failure.message });
    }
  }

  // Depois de uma mudança, o que estava na tela já não vale: sem resposta, ela não continua.
  function lookAgain() {
    confirmedAt = Number.NEGATIVE_INFINITY;
    return look();
  }

  // Várias perguntas ao mesmo tempo viram uma. Espera quem estiver mudando o cookie terminar.
  function check() {
    asking ??= exclusive(look).finally(() => {
      asking = null;
    });
    return asking;
  }

  // Quando `action` devolve true, as outras abas são avisadas e perguntam ao servidor: a mensagem não diz
  // quem é ninguém. Vale também sem resposta, porque o servidor pode ter feito o que foi pedido.
  async function change(busy, action) {
    if (state.busy) return;
    update({ busy, notice: null, error: null, wait: 0 });
    try {
      await exclusive(async () => {
        if (await action()) channel?.postMessage("mudou");
      });
    } finally {
      update({ busy: null });
    }
  }

  function signIn(email, senha) {
    return change("entering", async () => {
      try {
        await request("/sessao", { method: "POST", body: { email, senha }, seconds: ENTER_SECONDS });
      } catch (failure) {
        update({ error: explain(failure), wait: failure.wait });
        return failure.temporary;
      }
      await look();
      return true;
    });
  }

  function chooseCompany(empresa) {
    return change("choosing", async () => {
      try {
        await request("/sessao/empresa", { method: "POST", body: { empresa }, seconds: LEAVE_SECONDS });
      } catch (failure) {
        if (askProof(failure, null, empresa)) return false;
        update({ error: explain(failure) });
        await look();
        return failure.temporary;
      }
      await lookAgain();
      update({ switching: false });
      return true;
    });
  }

  // Pede o link ao endereço da conta. O servidor nunca o devolve aqui.
  function requestLink() {
    return change("requesting_link", async () => {
      try {
        await request("/sessao/email/envio", { method: "POST", seconds: LEAVE_SECONDS });
      } catch (failure) {
        update({ error: explain(failure), wait: failure.wait });
      }
      await look();
      return true;
    });
  }

  // Só com um clique: abrir o link, ou a prévia que um programa de e-mail faz dele, não confirma nada.
  function confirmEmail() {
    return change("confirming_email", async () => {
      try {
        const body = { codigo: link };
        await request("/sessao/email/confirmacao", { method: "POST", body, seconds: LEAVE_SECONDS });
      } catch (failure) {
        // Sem resposta, o link pode ter sido usado: quem diz é a conferência a seguir.
        update({ error: explain(failure), ...(failure.reason === "link_recusado" && forgetLink()) });
        await look();
        return failure.temporary;
      }
      forgetLink();
      update({ hasLink: false, notice: "E-mail confirmado." });
      await lookAgain();
      return true;
    });
  }

  // O servidor quer a senha de novo. `again` é o que a pessoa tinha pedido, para repetir depois.
  function askProof({ reason, message }, again = null, company = state.company?.id) {
    if (reason !== "confirmar_senha") return false;
    update({ confirming: { company, message, again } });
    return true;
  }

  async function confirmPassword(senha, codigo) {
    const { company, again } = state.confirming;
    let confirmed = false;
    await proveAgain(senha, codigo, company, () => {
      confirmed = true;
    });
    // Com o código errado, a sessão nova ainda espera por ele: o pedido se perde, e a tela diz o que falta.
    if (confirmed && again && STARTING.has(state.step)) await again();
  }

  function proveAgain(senha, codigo, company, done) {
    return change("confirming", async () => {
      try {
        const body = { senha, empresa: company, ...(codigo && { codigo }) };
        await request("/sessao/confirmacao", { method: "POST", body, seconds: ENTER_SECONDS });
      } catch (failure) {
        if (failure.status === 401) await look();
        else update({ error: explain(failure), wait: failure.wait });
        return failure.temporary;
      }
      await lookAgain();
      update({ confirming: null, switching: false });
      done();
      return true;
    });
  }

  // Os dados saem da tela antes de o servidor responder. O sucesso só é dito depois.
  function leave() {
    if (state.busy) return undefined;
    update({ ...OUT, step: "leaving" });
    return change("leaving", async () => {
      try {
        await request("/sessao/saida", { method: "POST", seconds: LEAVE_SECONDS });
      } catch (failure) {
        update({ error: failure.message });
        return true;
      }
      signedOut("Você saiu.");
      return true;
    });
  }

  function leaveEverywhere() {
    return change("leaving_everywhere", async () => {
      try {
        const { encerradas } = await request("/sessao/saida-geral", { method: "POST", seconds: LEAVE_SECONDS });
        signedOut(`Você saiu de todos os aparelhos. Sessões encerradas: ${encerradas}.`);
        return true;
      } catch (failure) {
        if (failure.status === 401) {
          signedOut("Sua sessão já tinha terminado, e as dos outros aparelhos podem continuar abertas. Entre e tente de novo.");
          return true;
        }
        const unknown = "Não foi possível confirmar a saída dos outros aparelhos. Tente de novo.";
        update({ notice: failure.temporary ? unknown : failure.message });
        await look();
        return failure.temporary;
      }
    });
  }

  // `kind`: "verify" comprova o e-mail da conta, e "change" troca por um novo.
  function start(code = "", kind = "verify") {
    link = code;
    if (code && kind === "change") update({ hasNewEmail: true, notice: NEW_EMAIL_HELD });
    else if (code) update({ hasLink: true, notice: LINK_HELD });
    channel?.addEventListener("message", () => void check());
    const worthAsking = () => (entered() || state.step === "unavailable") && !state.busy;
    setInterval(() => worthAsking() && void check(), CHECK_EVERY_MS);
    setInterval(() => state.delivery === "waiting" && worthAsking() && void check(), DELIVERY_EVERY_MS);
    return check();
  }

  // A página foi para o histórico do navegador, que a guarda inteira: ela vai sem dados.
  const suspend = () => update({ ...OUT, ...forgetLink(), step: "checking", notice: null, error: null });

  function recheck() {
    suspend();
    return check();
  }

  const tools = { request, update, change, look, lookAgain, explain, askProof };
  const factor = createFactor(tools);
  const own = createOwn({ ...tools, state, secure: factor.secure });
  const profile = createProfile({ ...tools, state });

  return {
    state,
    // Cada troca de empresa e cada sessão nova mudam `token`, mesmo quando `place` volta a ser o de antes.
    context: () => ({ token: state.context, place: state.company ? `${state.person.email} ${state.company.id}` : null }),
    factor,
    own,
    profile,
    askProof,
    start,
    check,
    suspend,
    recheck,
    signIn,
    requestLink,
    confirmEmail,
    chooseCompany,
    confirmPassword,
    leave,
    leaveEverywhere,
    openArea: (area) => update({ area, securing: false, enrollment: null, switching: false, notice: null, error: null }),
    useEmail: () => own.useEmail(() => link, forgetLink),
    dropNewEmail: () => update({ ...forgetLink(), notice: "O seu e-mail continua o mesmo.", error: null }),
    switchCompany: (switching) => update({ switching, error: null }),
    cancelConfirming: () => update({ confirming: null, error: null, wait: 0 }),
  };
}
