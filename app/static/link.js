// O que é comum às páginas abertas por um link recebido: enviar, entender a resposta e conferir a senha nova.
//
// O código vem depois do "#", que o navegador não envia a ninguém, e fica só na memória da página.

import { $ } from "./ui.js";

export const OFFLINE = "Não foi possível falar com a aplicação. Confira a conexão e tente novamente.";
export const UNSTABLE = "A aplicação está com um problema temporário. Tente novamente em instantes.";

export async function send(path, body, seconds) {
  try {
    const response = await fetch(path, {
      method: "POST",
      cache: "no-store",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
      signal: AbortSignal.timeout(seconds * 1000),
    });
    const data = await response.json().catch(() => null);
    const { status } = response;
    // Um sucesso cortado no meio não diz nada: vale o mesmo que uma queda da conexão.
    if (status >= 200 && status < 300 && !data) return { status: 0, wait: 0 };
    const wait = Math.min(Math.max(Number(response.headers.get("Retry-After")) || 0, 0), 3600);
    return { status, data, wait, detail: typeof data?.detail === "string" ? data.detail : "" };
  } catch {
    return { status: 0, wait: 0 };
  }
}

// 0: sem resposta, ou resposta fora do prazo.
export const isTemporary = (status) => status === 0 || status === 408 || status === 429 || status >= 500;

// Tira o código do endereço antes de qualquer outra coisa.
export function takeCode() {
  const code = window.location.hash.slice(1);
  if (code) window.history.replaceState(null, "", window.location.pathname);
  return code;
}

// O problema da senha nova e o campo onde ele está. As senhas comuns, só o servidor conhece.
export function passwordMistake(password, repeat) {
  const { min, max } = $(password).dataset;
  // Como no servidor: conta caracteres, e não as partes de um símbolo.
  const length = [...$(password).value.normalize("NFC")].length;
  if (length < min || length > max) return [`Use de ${min} a ${max} caracteres. A sua senha tem ${length}.`, password];
  return $(password).value === $(repeat).value ? null : ["As duas senhas não são iguais.", repeat];
}
