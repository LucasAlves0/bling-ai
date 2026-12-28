// Uma resposta lida enquanto o servidor a escreve. Eventos em text/event-stream, com um JSON por linha de dados.

const MAX_BUFFER = 1024 * 1024;

// Junta os pedaços como a rede os cortar, até no meio de uma letra. Um evento que não se entende encerra a leitura.
export async function* readEvents(body) {
  const reader = body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  try {
    while (true) {
      const { value, done } = await reader.read();
      buffer += done ? decoder.decode() : decoder.decode(value, { stream: true });
      let end = buffer.indexOf("\n\n");
      while (end !== -1) {
        const block = buffer.slice(0, end);
        buffer = buffer.slice(end + 2);
        end = buffer.indexOf("\n\n");
        if (block.startsWith(":")) continue; // só mostra que a conexão está viva
        const kind = /^event: (\w+)$/m.exec(block)?.[1];
        const data = /^data: (.*)$/m.exec(block)?.[1];
        if (!kind || data === undefined) throw new Error("evento");
        yield { kind, data: JSON.parse(data) };
      }
      if (done) return;
      if (buffer.length > MAX_BUFFER) throw new Error("evento grande");
    }
  } finally {
    await reader.cancel().catch(() => {});
  }
}
