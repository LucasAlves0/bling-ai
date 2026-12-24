// Quem entrou e onde está, sem acesso à página. O auth-view.js desenha o que está em `state`.
//
// O código da sessão fica em um cookie que esta página não consegue ler. Por isso, na dúvida, ela
// pergunta ao servidor em vez de supor.

const LOCK = "bling-ai-sessao";
const CHECK_EVERY_MS = 60_000;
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

const OUT = {
  step: "signed_out", // checking | unavailable | signed_out | company | ready | leaving
  person: null,
  company: null,
  companies: [],
  obstacle: null, // por que esta pessoa não consulta pedidos
  switching: false, // escolhendo outra empresa sem ter saído da atual
  confirming: null, // { company, message }: falta digitar a senha de novo
  unconfirmed: false, // o servidor não respondeu à última pergunta
};

export function createAuth({ request, onChange = () => {}, locks, channel, now = () => Date.now() }) {
  const state = { ...OUT, step: "checking", busy: null, notice: null, error: null, wait: 0 };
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

  const entered = () => state.step === "company" || state.step === "ready";

  async function look() {
    try {
      const view = await request("/sessao", { seconds: 10 });
      // Quem pediu para sair não volta para dentro porque uma conferência terminou depois.
      if (state.step === "leaving") return;
      confirmedAt = now();
      const step = view.etapa === "pronta" ? "ready" : "company";
      const moved = state.company?.id !== view.empresa?.id || state.person?.email !== view.email;
      update({
        step,
        person: { name: view.nome, email: view.email },
        company: view.empresa,
        companies: view.empresas,
        obstacle: view.impedimento,
        switching: state.switching && step === "ready" && !moved,
        confirming: moved ? null : state.confirming,
        unconfirmed: false,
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
        if (failure.reason === "confirmar_senha") {
          update({ confirming: { company: empresa, message: failure.message } });
          return false;
        }
        update({ error: explain(failure) });
        await look();
        return failure.temporary;
      }
      await lookAgain();
      update({ switching: false });
      return true;
    });
  }

  function confirmPassword(senha) {
    const { company } = state.confirming;
    return change("confirming", async () => {
      try {
        const body = { senha, empresa: company };
        await request("/sessao/confirmacao", { method: "POST", body, seconds: ENTER_SECONDS });
      } catch (failure) {
        if (failure.status === 401) await look();
        else update({ error: explain(failure), wait: failure.wait });
        return failure.temporary;
      }
      await lookAgain();
      update({ confirming: null, switching: false });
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

  function start() {
    channel?.addEventListener("message", () => void check());
    const worthAsking = () => (entered() || state.step === "unavailable") && !state.busy;
    setInterval(() => worthAsking() && void check(), CHECK_EVERY_MS);
    return check();
  }

  // A página foi para o histórico do navegador, que a guarda inteira: ela vai sem dados.
  const suspend = () => update({ ...OUT, step: "checking", notice: null, error: null });

  function recheck() {
    suspend();
    return check();
  }

  return {
    state,
    start,
    check,
    suspend,
    recheck,
    signIn,
    chooseCompany,
    confirmPassword,
    leave,
    leaveEverywhere,
    switchCompany: (switching) => update({ switching, error: null }),
    cancelConfirming: () => update({ confirming: null, error: null, wait: 0 }),
  };
}
