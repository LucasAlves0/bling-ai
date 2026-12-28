# Revisão técnica do Teseu

## Identificação

- Repositório: LucasAlves0/bling-ai
- Base: `734397a2ef78bb6323c03a0121a44dfd24845751`
- Head: `cb212109803ee0a47d58870a79b25d1ead7802f5`
- PRs: 160
- Issues: nenhum
- Modo: standard

## Cobertura

- quality (obrigatório): concluiu
- Lidos pela sessão: AGENTS.md, docs/IMPLEMENTATION_GUARDS.md, docs/TECHNICAL_DEBT.md, docs/TESTING.md, app/assistant/guidance.py
- Não lidos: nenhum
- Isto é o que a revisão declarou, e não uma prova de que cada leitura aconteceu.

## Achados (3)

### QUA-01 — O teste não confere a devolução da vaga da conversa temporária

- **Severidade:** Média · **Confiança:** alta · **Situação:** Confirmado por leitura · **Regressão**
- **Categoria:** testes
- **Local:** `tests/integration/test_rounds_together.py:55`, `app/assistant/temporary.py:91`
- **Causa raiz:** `nothing_left` serve aos dois modos, mas a vaga da temporária é uma linha de `chat_temporary_runs`. Com `passing=True`, a consulta a `chat_answers` não olha essa vaga.
- **Evidência:** `temporary.begin` grava `ChatTemporaryRun` e `Passing.close` a apaga. Uma busca nos testes não achou outro que confira essa tabela depois da ida e volta de empresa.
- **Impacto:** O código atual está certo. Se `Passing.close` perder o `settling()`, a vaga fica presa até o prazo e pode bloquear novas perguntas da pessoa, e este teste continua verde.
- **Reprodução:** Em uma cópia, troque `self.who.settling()` por `self.who` em `Passing.close` e rode o teste. Pela leitura, ele passa; não foi executado.
- **Correção:** Em `nothing_left`, afirmar também que `SELECT 1 FROM chat_temporary_runs` volta vazio.
- **Teste de regressão:** A própria afirmação nova, que deve falhar com a alteração da reprodução.

### QUA-02 — No caso do estoque, a troca de empresa acontece antes da leitura do saldo, e não depois

- **Severidade:** Baixa · **Confiança:** alta · **Situação:** Confirmado por leitura · **Regressão**
- **Categoria:** testes
- **Local:** `tests/integration/test_rounds_together.py:44`, `tests/product_support.py:41`
- **Causa raiz:** `SimulatedProducts._read` chama `before` antes de `bling.verify()`. A consulta é recusada antes de o saldo ser lido.
- **Evidência:** `answered` só recebe "balances" depois de `verify`. O outro caso, o do total, troca durante a consulta de pedidos, mas não gera tabela.
- **Impacto:** Uma tabela já lida e retida depois da ida e volta não é exercitada, embora a descrição do teste fale do que o Bling respondeu. A recusa antes da leitura continua provada.
- **Reprodução:** Em uma cópia, depois do caso STOCK, confira que "balances" não está em `self.products.answered`. Não foi executado.
- **Correção:** Acrescentar um caso com tabela em que a troca ocorre depois da leitura do saldo.
- **Teste de regressão:** Trocar depois da leitura, conferir que "balances" está em `answered` e que os eventos são só `inicio` e `fim`.

### QUA-03 — A lista `again` nunca é preenchida e não observa a chamada ao segundo modelo

- **Severidade:** Baixa · **Confiança:** alta · **Situação:** Confirmado por leitura · **Regressão**
- **Categoria:** testes
- **Local:** `tests/integration/test_rounds_together.py:73`, `tests/integration/test_rounds_together.py:79`
- **Causa raiz:** O registro está no primeiro provedor, mas o reserva é atendido por `simulado-b`, um `SimulatedProvider` comum. O nome recebido é "simulado" nos dois.
- **Evidência:** `_attempt` escolhe o provedor por `model.provider` e passa `model.api_name`. No catálogo, `simulado-reserva` tem provedor `simulado-b` e `api_name` "simulado".
- **Impacto:** `again == []` passa com ou sem a segunda chamada. A contagem de `ai_usage` ainda pega o caminho normal; só escaparia uma chamada sem registro de gasto.
- **Reprodução:** Em uma cópia, retire `there_and_back()` do primeiro provedor: o reserva responde e `again` segue vazio. Não foi executado.
- **Correção:** Registrar as chamadas em uma subclasse usada como `simulado-b` e afirmar que não houve nenhuma.
- **Teste de regressão:** Um controle: sem a troca, o reserva registra uma chamada; com a troca, nenhuma.

## Validação

- CI: aprovado em cb212109803ee0a47d58870a79b25d1ead7802f5
- Testes executados: nenhum
- Testes não executados: tests/integration/test_rounds_together.py: não rodado nesta revisão, porque usa banco; As alterações descritas nas reproduções; Medidas de carga de docs/TESTING.md
- Verificações determinísticas: Escopo, risco e citações conferidos por tools.teseu
- Limitações: Dos documentos, foi lido o trecho alterado, e não cada arquivo inteiro. As afirmações principais foram comparadas com o código por leitura e busca.; Os números de desempenho e a falha em 7 pontos do código auditado, dita no PR, não foram refeitos.
- Riscos residuais: O PR está empilhado sobre outros ainda em revisão; eles não foram revisados aqui.

## Parecer: Favorável com ressalvas

Só testes e documentação, sem defeito crítico ou alto. Uma das garantias que o teste diz provar, a devolução da vaga temporária, não é conferida.

Este parecer não autoriza merge, deploy ou ativação, e não substitui a auditoria independente nem o aceite.
