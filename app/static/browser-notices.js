// Os avisos do Chrome deste computador. Só liga com um pedido claro da pessoa, e diz por que não dá quando não dá.

const WORKER = "/static/push-worker.js";
const LOCK = "teseu-avisos";

export const BLOCKED = {
  server: "Os avisos do navegador ainda não estão liberados neste servidor. As sugestões aparecem nesta página.",
  insecure: "O navegador só permite avisos em um endereço seguro (HTTPS, ou o endereço local do Teseu).",
  unsupported: "Este navegador não recebe avisos do Teseu. Use o Chrome.",
  alone: "Este navegador não deixa ligar os avisos com segurança entre as abas. Atualize o Chrome. As sugestões aparecem nesta página.",
  computer: "Peça primeiro a autorização deste computador, em Configurações.",
  denied: "O Chrome está bloqueando os avisos do Teseu. Libere no ícone ao lado do endereço da página e recarregue.",
};

const decode = (text) => Uint8Array.from(atob(text.replaceAll("-", "+").replaceAll("_", "/")), (one) => one.charCodeAt(0));
const encode = (buffer) => btoa(String.fromCharCode(...new Uint8Array(buffer))).replaceAll("+", "-").replaceAll("/", "_").replace(/=+$/, "");

export function createBrowserNotices(window) {
  const { navigator } = window;
  const registered = () => navigator.serviceWorker.getRegistration(WORKER);

  // A inscrição é uma só para todas as abas. Uma mudança por vez: sem isto, a limpeza que uma pediu antes cancelaria o
  // que outra acabou de ligar. Um navegador sem essa função não liga avisos. Nele só dá para desligar, e nenhuma ordem
  // entre as abas atrapalha: não há inscrição nova para cancelar.
  const alone = (work) => (navigator.locks ? navigator.locks.request(LOCK, work) : work());

  return {
    // Um dos motivos de BLOCKED, "on" ou "off".
    async state({ navegador, computador_autorizado: authorized }) {
      if (!navegador.liberados) return "server";
      if (!window.isSecureContext) return "insecure";
      if (!navigator.serviceWorker || !window.PushManager || !window.Notification) return "unsupported";
      if (!authorized) return "computer";
      if (window.Notification.permission === "denied") return "denied";
      // O servidor lembra desta pessoa aqui, mas a inscrição pode ter sido apagada do navegador.
      const local = navegador.ligados && window.Notification.permission === "granted" && (await (await registered())?.pushManager.getSubscription());
      return local ? "on" : navigator.locks ? "off" : "alone";
    },
    // `confirm` traz a chave, ou nada: a pessoa pode ter demorado a decidir, e a inscrição que está aqui agora pode ser
    // de outra sessão. Nada é cancelado antes dessa resposta. `send` entrega a nova ao servidor, ou devolve falso.
    async subscribe(confirm, send) {
      if (!navigator.locks) return;
      if ((await window.Notification.requestPermission()) !== "granted") return;
      await alone(async () => {
        const key = await confirm();
        if (!key) return;
        await navigator.serviceWorker.register(WORKER);
        const { pushManager } = await registered();
        // Uma inscrição antiga pode ser de outra pessoa ou de outra chave: a nova tem outro endereço.
        await (await pushManager.getSubscription())?.unsubscribe();
        const made = await pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: decode(key) });
        const target = { endereco: made.endpoint, chave: encode(made.getKey("p256dh")), segredo: encode(made.getKey("auth")) };
        try {
          if ((await send(target)) === false) await made.unsubscribe();
        } catch (error) {
          // Recusada, ela não serve a ninguém. Sem resposta, o servidor pode tê-la guardado, e ela fica.
          if (error.status >= 400) await made.unsubscribe();
          throw error;
        }
      });
    },
    // `confirm` desliga no servidor. Se falhar, ou devolver falso, nada muda aqui.
    unsubscribe: (confirm) =>
      alone(async () => {
        if ((await confirm()) === false) return;
        await (await (await registered())?.pushManager.getSubscription())?.unsubscribe();
      }),
  };
}
