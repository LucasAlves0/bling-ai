// Pedidos à própria API. Toda falha vira uma RequestFailed, com o motivo que o servidor informou.

import { readEvents } from "./stream.js";

export const OFFLINE = "Não foi possível falar com a aplicação. Confira a conexão e tente de novo.";
const NO_NETWORK = "Sem internet. Confira a conexão deste aparelho e tente de novo.";
const NO_ANSWER = "A aplicação demorou demais para responder. Tente de novo.";

// O navegador sabe quando o aparelho está sem rede, mas não quando a aplicação caiu.
export const unreachable = () => (globalThis.navigator?.onLine === false ? NO_NETWORK : OFFLINE);

export class RequestFailed extends Error {
  constructor(status, message, reason = null, wait = 0) {
    super(message);
    this.status = status; // 0: sem resposta, ou resposta fora do prazo
    this.reason = reason;
    this.wait = wait;
  }

  // Nada foi decidido: repetir mais tarde pode dar certo.
  get temporary() {
    return this.status === 0 || this.status >= 500;
  }
}

function failureOf({ status }, data) {
  return new RequestFailed(
    status,
    typeof data?.detail === "string" ? data.detail : `A aplicação respondeu com um erro (HTTP ${status}).`,
    data?.motivo ?? null,
    Math.min(Math.max(Number(data?.espera) || 0, 0), 3600),
  );
}

export const STALE = "contexto_mudou";
const aboutSession = ({ status, reason }) => status === 401 || (status === 403 && reason) || reason === STALE;
const LEFT = "Sua sessão ou empresa mudou antes de esta resposta chegar. Confira como ficou e, se precisar, repita.";

// O cookie é de todas as abas. O contexto é o que esta aba mostra: `token` é a geração da sessão, e vai no pedido para o
// servidor recusar o que saiu de uma aba parada; `place` é a pessoa e a empresa.
const NOWHERE = { token: null, place: null };
export const contextHeader = ({ token }) => (token ? { "Teseu-Contexto": token } : {});

// Prende um pedido à geração em que ele sai. Ir a outra empresa e voltar, ou sair e entrar de novo, deixa a pessoa e a
// empresa iguais, e a geração, não. `check` recusa tudo o que vier de antes: a resposta, a recusa e a queda.
export function holdContext(context) {
  const { token, place } = context();
  const check = () => {
    const now = context();
    if (now.token !== token || now.place !== place) throw new RequestFailed(0, LEFT, STALE);
  };
  return { headers: contextHeader({ token }), check };
}

// Uma resposta que chega aos poucos. Uma recusa antes do começo é a mesma de um pedido comum.
export function createStream({ fetch, onSession = () => {}, context = () => NOWHERE }) {
  return async function* stream(path, { body, signal }) {
    const { headers, check } = holdContext(context);
    let response;
    try {
      response = await fetch(path, { method: "POST", cache: "no-store", headers: { "Content-Type": "application/json", ...headers }, body: JSON.stringify(body), signal });
    } catch {
      check();
      throw new RequestFailed(0, unreachable());
    }
    if (!response.ok) {
      const failure = failureOf(response, await response.json().catch(() => null));
      check();
      if (aboutSession(failure)) onSession(failure);
      throw failure;
    }
    try {
      for await (const event of readEvents(response.body)) {
        check();
        yield event;
      }
    } catch (error) {
      check();
      throw error;
    }
    check(); // um fim que chega depois da mudança também não diz nada
  };
}

// `onSession` recebe as recusas que falam da sessão, venham de onde vierem.
export function createRequest({ fetch, onSession = () => {}, context = () => NOWHERE }) {
  return async function request(path, { body, seconds, ...options } = {}) {
    const { headers, check } = holdContext(context);
    const sent = { cache: "no-store", ...(headers["Teseu-Contexto"] && { headers }), ...options };
    if (body !== undefined) {
      sent.headers = { ...sent.headers, "Content-Type": "application/json" };
      sent.body = JSON.stringify(body);
    }
    if (seconds) sent.signal = AbortSignal.timeout(seconds * 1000);
    let response;
    let data = null;
    try {
      response = await fetch(path, sent);
      data = await response.json().catch(() => null);
    } catch (error) {
      check();
      throw new RequestFailed(0, error?.name === "TimeoutError" ? NO_ANSWER : unreachable());
    }
    check();
    if (response.ok && data !== null) return data;
    // Um sucesso cortado no meio não diz nada: vale o mesmo que uma queda.
    if (response.ok) throw new RequestFailed(0, OFFLINE);
    const failure = failureOf(response, data);
    if (aboutSession(failure)) onSession(failure);
    throw failure;
  };
}
