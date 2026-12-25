// Roda no navegador mesmo com o Teseu em outra aba. Recebe só qual aviso é, e pergunta ao Teseu se ainda deve mostrar.
// Não guarda nada nem intercepta pedidos da página.

const ID = /^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$/;
const EMPTY = "teseu-vazio";

async function stillValid(data) {
  try {
    const { aviso } = data.json();
    if (!ID.test(aviso)) return false;
    // Com a sessão de quem está neste navegador agora: outra pessoa, ou ninguém, recebe "não".
    const answer = await fetch(`/sugestoes/navegador/${aviso}/recebimento`, { method: "POST", cache: "no-store", signal: AbortSignal.timeout(10000) });
    return answer.ok && (await answer.json()).mostrar === true;
  } catch {
    return false; // na dúvida, nada é mostrado
  }
}

async function receive(data) {
  if (await stillValid(data)) {
    // Pode aparecer com a tela bloqueada: nem a venda, nem a peça, nem a pessoa.
    return self.registration.showNotification("Teseu", { body: "Há uma sugestão para uma venda em andamento.", tag: "teseu-sugestao", renotify: true, icon: "/static/brand/icon-192.png" });
  }
  // O Chrome exige uma notificação por aviso, ou escreve uma dele. Esta sai no mesmo instante.
  await self.registration.showNotification("Teseu", { body: "Nenhuma sugestão nova.", tag: EMPTY, silent: true });
  for (const shown of await self.registration.getNotifications({ tag: EMPTY })) shown.close();
}

async function open() {
  const pages = await self.clients.matchAll({ type: "window", includeUncontrolled: true });
  const page = pages.find(({ url }) => new URL(url).pathname === "/");
  if (!page) return self.clients.openWindow("/#sugestoes");
  page.postMessage({ abrir: "sugestoes" });
  return page.focus();
}

self.addEventListener("push", (event) => event.waitUntil(receive(event.data)));
self.addEventListener("notificationclick", (event) => {
  event.notification.close();
  event.waitUntil(open());
});
