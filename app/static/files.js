// Os arquivos da conversa aberta: enviar, acompanhar a análise e tirar. Sem acesso à página.

import { holdContext, STALE } from "./http.js";

export const MAX_FILES = 5;
export const MAX_BYTES = 10 * 1024 * 1024;
const TYPES = ["image/jpeg", "image/png", "application/pdf"];
const WAIT_MS = 2000;
const WAITS = 90;
const NOT_STARTED = "Não foi possível começar a conversa para enviar o arquivo.";

// O fetch não conta quanto já foi enviado; o XMLHttpRequest, sim.
export function createUpload({ open = () => new XMLHttpRequest(), onSession = () => {}, context = () => ({ token: null }) } = {}) {
  return ({ path, file, headers, signal, onProgress }) => new Promise((resolve, reject) => {
    const sending = open();
    const held = holdContext(context);
    const fail = (message) => reject(new Error(message));
    // O que é de uma geração anterior não chega a quem pediu, e o resto do arquivo não é enviado.
    const current = () => {
      try {
        held.check();
        return true;
      } catch (error) {
        reject(error);
        sending.abort();
        return false;
      }
    };
    sending.open("POST", path);
    for (const [name, value] of Object.entries({ "Content-Type": "application/octet-stream", ...held.headers, ...headers })) sending.setRequestHeader(name, value);
    sending.upload.addEventListener("progress", (event) => { if (current() && event.lengthComputable) onProgress(event.loaded / event.total); });
    sending.addEventListener("load", () => {
      if (!current()) return;
      let data = null;
      try { data = JSON.parse(sending.responseText); } catch { /* fica sem resposta */ }
      if (sending.status === 200 && data) return resolve(data);
      if (sending.status === 401 || data?.motivo === STALE) onSession();
      fail(typeof data?.detail === "string" ? data.detail : "O arquivo não pôde ser enviado. Tente de novo.");
    });
    sending.addEventListener("error", () => current() && fail("O envio foi interrompido. Confira a conexão e tente de novo."));
    sending.addEventListener("abort", () => fail("Envio cancelado."));
    signal.addEventListener("abort", () => sending.abort());
    sending.send(file);
  });
}

export function createFiles({
  request,
  upload,
  newId = () => globalThis.crypto.randomUUID(),
  wait = (ms) => new Promise((resolve) => setTimeout(resolve, ms)),
  onChange = () => {},
}) {
  const state = { talk: null, kept: [], sending: [], error: null };
  let visit = 0;
  let watching = false;
  let fresh = 0; // uma lista pedida antes de um envio terminar chegaria sem ele
  let turn = 0; // muda quando a pessoa ou a empresa muda

  function update(changes) {
    Object.assign(state, changes);
    onChange(state);
  }
  const drafts = () => state.kept.filter((one) => one.pergunta === null);
  const waiting = () => drafts().some((one) => one.estado === "em_analise");
  const change = (key, changes) => update({ sending: state.sending.map((one) => (one.key === key ? { ...one, ...changes } : one)) });

  async function load() {
    const mine = visit;
    const asked = fresh;
    const { talk } = state;
    if (!talk) return;
    try {
      const { anexos } = await request(`/conversas/${talk}/anexos`);
      if (mine !== visit) return;
      if (asked !== fresh) return void (await load());
      update({ kept: anexos });
    } catch (error) {
      if (mine === visit) update({ error: error.message });
    }
  }

  // Só enquanto há algo em análise nesta conversa.
  async function watch() {
    if (watching) return;
    watching = true;
    const mine = visit;
    for (let turn = 0; turn < WAITS && mine === visit && waiting(); turn += 1) {
      await wait(WAIT_MS);
      if (mine === visit) await load();
    }
    watching = false;
    if (mine !== visit && waiting()) void watch();
  }

  function why(file) {
    if (!TYPES.includes(file.type)) return `${file.name}: só são aceitas fotos JPEG ou PNG e documentos PDF.`;
    if (!file.size || file.size > MAX_BYTES) return `${file.name}: o arquivo está vazio ou passa de 10 MB.`;
    return null;
  }

  async function send(file, talk) {
    const mine = visit;
    const controller = new AbortController();
    const one = { key: newId(), name: file.name, size: file.size, progress: 0, cancel: () => controller.abort() };
    update({ sending: [...state.sending, one] });
    try {
      const headers = { "X-Anexo-Chave": one.key, "X-Anexo-Nome": encodeURIComponent(file.name.slice(-200)) };
      const onProgress = (progress) => { if (mine === visit) change(one.key, { progress }); };
      const kept = await upload({ path: `/conversas/${talk}/anexos`, file, headers, signal: controller.signal, onProgress });
      if (mine !== visit) return;
      fresh += 1;
      update({ sending: state.sending.filter(({ key }) => key !== one.key), kept: [...state.kept.filter(({ id }) => id !== kept.id), kept] });
      void watch();
    } catch (error) {
      if (mine !== visit) return;
      update({ sending: state.sending.filter(({ key }) => key !== one.key), error: controller.signal.aborted ? null : `${file.name}: ${error.message}` });
      if (error.reason === STALE) void load(); // o arquivo pode ter chegado: quem diz é o servidor, agora
    }
  }

  return {
    state,
    drafts,
    ready: () => drafts().filter((one) => one.estado === "pronto").map((one) => one.id),
    // Enviar a pergunta sem um arquivo que ainda não terminou enganaria quem o escolheu.
    blocked: () => state.sending.length > 0 || waiting() || drafts().some((one) => one.estado === "recusado"),
    follow(talk) {
      if (talk === state.talk) return Promise.resolve();
      visit += 1;
      for (const one of state.sending) one.cancel();
      update({ talk, kept: [], sending: [], error: null });
      return load().then(() => { if (waiting()) void watch(); });
    },
    // Outra pessoa, outra empresa ou ninguém: o que ainda ia começar também não vale mais.
    reset() {
      turn += 1;
      visit += 1;
      for (const one of state.sending) one.cancel();
      update({ talk: null, kept: [], sending: [], error: null });
    },
    load,
    // `start` cria a conversa, se ainda não houver uma: o arquivo precisa de um lugar.
    async add(files, start) {
      const room = MAX_FILES - drafts().length - state.sending.length;
      const chosen = [...files];
      const wrong = chosen.map(why).filter(Boolean);
      if (chosen.length > room) wrong.push(`Cada pergunta leva até ${MAX_FILES} arquivos.`);
      update({ error: wrong.join(" ") || null });
      const good = chosen.filter((file) => !why(file)).slice(0, Math.max(room, 0));
      if (!good.length) return;
      const mine = turn;
      const talk = await start();
      if (mine !== turn) return;
      if (!talk) {
        update({ error: NOT_STARTED });
        return;
      }
      if (talk !== state.talk) {
        visit += 1;
        update({ talk, kept: [], sending: [] });
      }
      await Promise.all(good.map((file) => send(file, talk)));
    },
    // Devolve se foi guardado: só então o formulário pode fechar.
    async confirm(id, values) {
      const mine = visit;
      update({ error: null });
      try {
        const kept = await request(`/anexos/${id}/dados`, { method: "POST", body: values });
        if (mine === visit) {
          fresh += 1;
          update({ kept: state.kept.map((one) => (one.id === id ? kept : one)) });
        }
        return true;
      } catch (error) {
        if (mine === visit) update({ error: error.message });
        return false;
      }
    },
    async remove(id) {
      const mine = visit;
      const sending = state.sending.find((one) => one.key === id);
      if (sending) return sending.cancel();
      try {
        await request(`/anexos/${id}/exclusao`, { method: "POST" });
        if (mine === visit) update({ kept: state.kept.filter((one) => one.id !== id), error: null });
      } catch (error) {
        if (mine === visit) update({ error: error.message });
      }
    },
    clear: () => update({ error: null }),
  };
}
