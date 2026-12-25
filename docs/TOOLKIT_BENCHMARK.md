# Avaliação do toolkit de engenharia

Compara a revisão com o [toolkit](TOOLKIT.md) e uma revisão genérica do Claude, em versões históricas do Teseu com defeitos conhecidos. DX.1.5, [Issue 152](https://github.com/LucasAlves0/bling-ai/issues/152).

## Critérios, definidos antes de executar

Esta seção foi publicada em um commit **anterior** à leitura do conjunto reservado. O que mudou depois está em [Desvios](#desvios-do-plano).

### Os dois braços

| | Genérica | Toolkit |
| --- | --- | --- |
| Instrução | Um pedido curto de revisão, sem skill nem subagente | `teseu-review standard`, com os especialistas que a triagem escolhe |
| Iguais nos dois | Modelo e esforço herdados da mesma sessão, código, diff, intenção da mudança, limites, formato da resposta e aviso de que pode não haver defeito | |
| Contexto | Um subagente novo por execução | O mesmo, mais os especialistas |

### Conjuntos

- **Desenvolvimento** (`development`): defeitos da primeira auditoria, cujos resumos eu já conhecia ao escrever as skills. Servem para testar o harness e ajustar as skills. **Não contam como prova de eficácia.**
- **Reservado** (`holdout`): defeitos cujas descrições e correções só são abertas depois do commit que congela as skills. Inclui controles: a mesma mudança já corrigida, em que o defeito do gabarito não existe mais.
- Depois de abrir o reservado, as skills e os subagentes não mudam. Se mudarem, estes casos deixam de valer como avaliação independente.

### O que conta

Um defeito do gabarito foi encontrado se o achado aponta a **mesma causa raiz** e um efeito compatível. Citar o arquivo certo com outra causa não conta.

| Rótulo | Quando |
| --- | --- |
| `match` | Corresponde a um defeito do gabarito |
| `duplicate` | Repete, na mesma execução, um defeito já relatado |
| `valid` | Não está no gabarito, e a leitura do código confirma o defeito |
| `wrong` | O código contradiz o achado, ou ele não tem consequência |
| `unproven` | Não deu para confirmar nem refutar por leitura |

- **Recall** = defeitos do gabarito encontrados ÷ defeitos do gabarito.
- **Precisão** = (`match` + `valid`) ÷ achados distintos. `unproven` conta contra.
- **Precisão estrita** = `match` ÷ achados distintos. Penaliza defeitos reais que o gabarito não tem, e por isso é só um limite inferior.
- **F1** usa a precisão e o recall.
- **Evidência**: parte dos achados em que toda citação existe no código entregue, conferida por programa.
- Sem denominador, a métrica é nula. As somas são feitas antes da divisão.

O julgamento é feito com os achados embaralhados e sem a execução de origem.

### Quando dizer que o toolkit é melhor

Só se, no conjunto reservado, o **recall for maior** e a **precisão não cair mais de 10 pontos**. Com poucos casos, isso é um indício, e nunca uma prova estatística. Se o recall empatar, o toolkit só se justifica por outra qualidade medida, e o custo é dito ao lado. Se for pior, é isso que se publica.

### Custo

Tokens, chamadas de ferramenta e subagentes vêm das transcrições. O **tempo não é representativo**: outra sessão usa a mesma máquina. Nenhuma chamada paga por API: tudo roda na assinatura, e por isso a amostra é pequena.

### Como se evita que o revisor saiba a resposta

- Recebe uma cópia do código sem histórico, sem testes e sem os documentos de planejamento, dívida e auditoria. O nome da pasta é aleatório.
- Identificadores de achados, dívidas, Issues e PRs são apagados do código, dos comentários e do diff.
- Depois da execução, as transcrições são lidas por um programa que lista tudo o que foi aberto fora da pasta. Uma execução que leu a resposta é descartada, e isso é publicado.

### Contaminação que não dá para evitar

- **Quem escreveu as skills conhece o projeto.** O pedido desta entrega cita as categorias dos defeitos, e as skills têm perguntas sobre elas. O texto não descreve os casos, mas a categoria foi sugerida.
- O mesmo agente escreve as skills, monta o gabarito e julga. O embaralhamento reduz a preferência, e não a elimina. A auditoria do GPT é que é independente.
- O isolamento da pasta é uma instrução verificada depois, e não uma barreira: o subagente genérico tem ferramentas para sair dela.
- Comentários do código corrigido explicam a proteção, o que ajuda qualquer revisor a não errar nos controles.
- Subagentes recebem o `CLAUDE.md` do projeto e o índice da memória do usuário, iguais nos dois braços.

## Desvios do plano

- **Os subagentes registrados não puderam ser chamados.** O Claude Code só os registra em uma sessão aberta depois que `.claude/agents` existe. Na avaliação, cada especialista é um agente genérico que lê o texto exato do subagente e da metodologia. Isso mede o **conteúdo** do toolkit; a restrição de ferramentas e o carregamento pelo campo `skills` não são exercitados.
