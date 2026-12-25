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

const aboutSession = ({ status, reason }) => status === 401 || (status === 403 && reason);

// Uma resposta que chega aos poucos. Uma recusa antes do começo é a mesma de um pedido comum.
export function createStream({ fetch, onSession = () => {} }) {
  return async function* stream(path, { body, signal }) {
    let response;
    try {
      response = await fetch(path, { method: "POST", cache: "no-store", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body), signal });
    } catch {
      throw new RequestFailed(0, unreachable());
    }
    if (!response.ok) {
      const failure = failureOf(response, await response.json().catch(() => null));
      if (aboutSession(failure)) onSession(failure);
      throw failure;
    }
    yield* readEvents(response.body);
  };
}

// `onSession` recebe as recusas que falam da sessão, venham de onde vierem.
export function createRequest({ fetch, onSession = () => {} }) {
  return async function request(path, { body, seconds, ...options } = {}) {
    const sent = { cache: "no-store", ...options };
    if (body !== undefined) {
      sent.headers = { "Content-Type": "application/json" };
      sent.body = JSON.stringify(body);
    }
    if (seconds) sent.signal = AbortSignal.timeout(seconds * 1000);
    let response;
    let data = null;
    try {
      response = await fetch(path, sent);
      data = await response.json().catch(() => null);
    } catch (error) {
      throw new RequestFailed(0, error?.name === "TimeoutError" ? NO_ANSWER : unreachable());
    }
    if (response.ok && data !== null) return data;
    // Um sucesso cortado no meio não diz nada: vale o mesmo que uma queda.
    if (response.ok) throw new RequestFailed(0, OFFLINE);
    const failure = failureOf(response, data);
    if (aboutSession(failure)) onSession(failure);
    throw failure;
  };
}
