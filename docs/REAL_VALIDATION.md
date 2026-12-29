# Validação na loja: 8.5 e 9.6

**Nada daqui foi executado.** É o roteiro para quando o proprietário autorizar, com a equipe junto. Até lá, vendas ao vivo, sugestões e avisos valem só com dados simulados.

## Antes de começar

O que já tem prova e o que não tem está em [READINESS.md](READINESS.md).

Cada item precisa estar pronto. Sem um deles, não comece:

- [ ] Autorização expressa do proprietário para esta sessão, com data, conta e pessoas.
- [ ] Entregas 6 a 9 revisadas e na `main`.
- [ ] DT-27 e DT-41 resolvidas antes de qualquer dado real: backup cifrado fora deste computador, e um caminho de volta para quem perder todas as provas de acesso.
- [ ] Exposição do endereço dos avisos decidida. Fora deste computador, DT-39 e DT-40 vêm antes. **Só a rota `/eventos/bling/…` pode ser alcançada de fora**, e pelo tempo do teste.
- [ ] A [decisão 0001](decisions/0001-conectores-do-bling.md) aceita, e a conta do aplicativo de avisos conferida: precisa ser a mesma da conexão MCP.
- [ ] "Pedidos em aberto" definido em [BUSINESS_RULES.md](BUSINESS_RULES.md#ainda-pendentes). Sem isso, nenhuma venda aparece como aberta, e nada é sugerido.
- [ ] Contrato de produtos e estoque lido no Bling real (DT-49). Sem isso, a 9.6 não tem estoque para conferir.
- [ ] De 10 a 20 pares X → Y aprovados pela equipe.
- [ ] Um produto e um cliente de teste, escolhidos pela loja, e um horário sem movimento.

**Quem mexe no Bling é a equipe.** O Teseu só lê.

## 8.5 · Vendas

Com a avaliação **em silêncio** (`PDV_OFFERS` desligada). Anote o horário de cada passo no caixa e o que a Central mostrou.

| # | No caixa | Confere quando |
| --- | --- | --- |
| 1 | Abrir uma venda, com e sem vendedor escolhido | Fica registrado em que momento o Bling avisa pela primeira vez |
| 2 | Incluir, mudar a quantidade e retirar uma peça | A Central termina igual ao Bling |
| 3 | Dar desconto | O valor é o do Bling |
| 4 | Trocar o cliente | Nenhum dado do cliente aparece ou fica guardado |
| 5 | Trocar o vendedor | A venda muda de pessoa, e o anterior deixa de vê-la |
| 6 | Deixar a venda parada por mais tempo que o limite | Ela aparece como parada, sem sumir |
| 7 | Finalizar | Aparece como finalizada |
| 8 | Cancelar e excluir | Aparece como cancelada ou excluída, sem voltar |
| 9 | Desligar o Teseu no meio de uma venda e ligar de novo | **O caixa não percebe**, e a Central se completa sozinha |

**Meça também:** o tempo do gesto até o aviso chegar; do aviso até a venda lida; o tempo que sobra entre a peça X entrar e a venda fechar; e o limite de consultas que o Bling aplica (DT-19).

**Reprova se:** uma venda aparece para a pessoa errada, um total difere do Bling, um dado de cliente é guardado ou o caixa fica mais lento.

## 9.6 · Avisos

Só depois de a 8.5 passar. Comece com um par X → Y, um vendedor e as sugestões na página. Depois, os avisos do navegador.

| # | Teste | Confere quando |
| --- | --- | --- |
| 1 | Entrar no Bling com um login ligado ao cadastro de vendedor | O campo já vem preenchido desde a primeira peça (DT-22) |
| 2 | Vender X para um cliente de teste | A sugestão chega uma vez, a tempo de ser dita |
| 3 | Vender X e Y juntos | Nada é sugerido |
| 4 | Retirar X antes de o aviso chegar | Nenhum aviso aparece |
| 5 | Ligar os avisos do Chrome, com o Frente de Caixa em primeiro plano, em tela cheia e com a tela bloqueada | Fica registrado o que aparece em cada caso. O aviso não mostra peça nem cliente |
| 6 | **Dois computadores, dois vendedores, ao mesmo tempo** | Cada um recebe só o seu |
| 7 | Trocar de pessoa no mesmo computador | O anterior não recebe mais nada ali |
| 8 | Pausar a pessoa, a regra e o servidor (`PDV_PUSH`), um de cada vez | Nenhum aviso novo em nenhum dos três casos |

**Reprova se:** um aviso vai a outra pessoa, chega repetido, chega depois de a venda fechar ou atrapalha o caixa. **Um caso basta** para desligar `PDV_PUSH` e `PDV_OFFERS`.

## Encerrar

1. Desligar `PDV_PUSH`, `PDV_OFFERS` e `PDV_EVENTS`, e fechar a exposição do endereço.
2. Retirar o cadastro do aviso no aplicativo do Bling.
3. Apagar os dados de teste, como combinado antes de começar.
4. Registrar aqui os tempos e o resultado de cada linha, sem dados de clientes nem números de pedidos.

O aceite é do proprietário. Passar no roteiro não marca a caixa do [ROADMAP](ROADMAP.md) sozinho.
