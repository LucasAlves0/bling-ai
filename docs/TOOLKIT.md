# Toolkit de engenharia

Skills, subagentes e verificações para revisar mudanças do Teseu dentro do Claude Code. DX.1, [Issue 147](https://github.com/LucasAlves0/bling-ai/issues/147), corrigido na DX.2 e na DX.3 depois das auditorias. O GPT auditou as três entregas com parecer favorável, e a [validação nativa](#validação-nativa) foi feita em 28/12/2026.

O toolkit só lê. Ele não corrige, não comenta, não faz merge, não publica e não ativa nada. O parecer dele **não substitui** a auditoria independente nem o aceite.

## Usar

No Claude Code, aberto na pasta do projeto:

```text
/teseu-review quick
/teseu-review standard --pr 138
/teseu-review deep --pr 137 --pr 138 --issue 130
/teseu-review standard --base origin/main --head HEAD
/teseu-release-gate --pr 138 --report C:\temp\relatorio.json
```

Uma pilha de PRs vai da base para o topo. Sem `--base` nem `--pr`, a base é o ponto comum com `origin/main`, e o relatório diz que isso foi deduzido. **Se o escopo não puder ser provado, a revisão para** e diz o que falta.

| Situação | Comando |
| --- | --- |
| Pequena correção de risco baixo | `/teseu-review quick` |
| Funcionalidade nova, contrato que mudou | `/teseu-review standard --pr N` |
| Login, permissão, unidade, RLS, integração | `/teseu-review deep --pr N` |
| Assistente, modelo, orçamento | `/teseu-review deep --pr N --issue N` |
| Migração | `/teseu-review deep --pr N`, e um ensaio em um banco descartável próprio |
| Arquitetura | `/teseu-review deep --pr N`. A triagem não a reconhece: a escolha é sua |
| Megaentrega | Um `standard` por PR da pilha e um `deep` com a pilha inteira, dividido por assunto |
| Antes de propor o aceite | `/teseu-release-gate` com todos os PRs e o relatório do mesmo commit |

### Em cada entrega

1. Rode `scope` e siga o `recommended_mode`. **Não chame todos os subagentes por garantia:** a triagem escolhe, e um especialista a mais precisa de motivo.
2. Confirme um achado antes de corrigi-lo. Um achado do toolkit é um candidato, e não uma decisão.
3. Leve o relatório, com o SHA, à auditoria do GPT. O aceite e o merge continuam sendo de Lucas.
4. Um parecer favorável não é prova de qualidade nem de segurança. O hook opcional fica desligado.

## Modos

| | `quick` | `standard` | `deep` |
| --- | --- | --- | --- |
| Quem revisa | A própria sessão | Os especialistas de risco alto; sem nenhum, só o principal | Todos os de risco médio ou alto, e sempre qualidade |
| Olha | O diff e quem chama o que mudou | Mais as dependências diretas e os contratos | Mais cenários adversariais, concorrência, regressões entre módulos, desempenho |
| Custo | O menor | O de até três contextos | O maior |

`deep` aprofunda a mudança. Não audita o repositório inteiro.

**O modo mais barato que ainda serve ao risco** vem em `recommended_mode`. Autenticação, autorização, isolamento, integrações, migrações e IA pedem `deep`; risco médio ou mais de 400 linhas pedem `standard`; o resto fica em `quick`. Quem pede decide, mas em um modo menor o parecer não pode ser `favorable`.

## Como funciona

```mermaid
flowchart TD
    P["/teseu-review"] --> S["tools.teseu scope<br/>SHAs, arquivos, risco"]
    S -->|não provado| X["para e pergunta"]
    S --> E{"especialistas<br/>pelo risco"}
    E --> A["teseu-security-reviewer"]
    E --> B["teseu-ai-reviewer"]
    E --> C["teseu-quality-reviewer"]
    A & B & C --> M["reúne, compara a causa raiz<br/>e tenta derrubar os graves"]
    M --> V["tools.teseu report<br/>confere citações e cobertura"]
    V --> R["relatório e parecer"]
```

| Camada | Onde | O que faz |
| --- | --- | --- |
| Regras permanentes | [AGENTS.md](../AGENTS.md), [CLAUDE.md](../CLAUDE.md) | Valem para qualquer tarefa. As skills não as repetem |
| Orquestração | `.claude/skills/teseu-review`, `teseu-release-gate` | Etapas e parecer. Só uma pessoa inicia |
| Metodologia | `.claude/skills/teseu-security`, `teseu-ai-review`, `teseu-quality` | Como procurar em cada assunto. Podem ser usadas sozinhas |
| Execução | `.claude/agents/` | Um contexto separado por especialista |
| Fatos | `tools/teseu/` | O que não exige raciocínio, com testes |

**Criar uma skill não a entrega a um subagente.** Cada subagente nomeia a sua em `skills`, e o Claude Code põe o texto inteiro no contexto dele. Isso não funciona com uma skill marcada com `disable-model-invocation: true`; por isso só as duas de orquestração têm essa marca.

### Quem é chamado

`tools/teseu/risk.py` dá um peso por caminho e por sinal no diff, como travas, RLS, transmissão, orçamento e execução de processos. Vale o maior peso, e não a soma: cem arquivos de interface não valem uma política de RLS. Palavras em documentos e testes não são sinal.

É uma triagem. O orquestrador pode acrescentar um especialista, com motivo, e não pode retirar um que foi escolhido.

**Economizar não dispensa ninguém.** `required` diz quem precisa ter atuado, e o validador refaz essa conta a partir do diff, sem acreditar no relatório. Em `quick`, um risco alto deixa o obrigatório como `not_run`, e o melhor parecer é `insufficient_evidence`. `optional` tem só um sinal menor: fica de fora, a não ser que a leitura mostre um motivo.

## Verificações sem IA

```powershell
python -m tools.teseu scope standard --pr 138
python -m tools.teseu ci HEAD
python -m tools.teseu migrations --base origin/main
python -m tools.teseu gate --pr 138 --report C:\temp\relatorio.json
python -m tools.teseu config
```

Só a biblioteca padrão do Python 3.12, o Git e, para PRs e CI, o `gh` autenticado. **Saída 0 é aprovado, 1 é reprovado e 2 é "não deu para saber".** Uma falha de ferramenta nunca vira aprovação.

| Comando | Confere |
| --- | --- |
| `scope` | SHAs, base, arquivos, risco, especialistas, documentos e gates. `--export` copia o head para uma pasta temporária |
| `ci` | Os quatro trabalhos obrigatórios no SHA exato: aprovado, reprovado, pendente, ausente ou inacessível |
| `migrations` | Uma linha só, de um começo a uma ponta: sem ciclo, buraco, repetição, ramo ou parte solta, e nenhuma publicada editada ou apagada |
| `gate` | Os três acima, mais Draft, base atualizada, texto que fecharia uma Issue, testes no diff, marcas de conflito, `.env` versionado, dívidas e **o relatório inteiro** |
| `report` | Formato, **cada citação no commit revisado**, quem precisava atuar, o que ninguém leu, e um parecer que tudo isso sustente |
| `merge` | Reúne os achados sem descartar nenhum e sugere os parecidos. Só junta com uma decisão escrita |
| `state` | Compara o repositório antes e depois, inclusive o conteúdo de arquivos não rastreados |
| `config` | Campos, ferramentas, links e nomes das skills e dos subagentes |

`migrations` lê os arquivos como texto e nunca os executa. O que só se saberia executando, como um valor calculado, um `if` ou uma tupla de junção, é recusado.

Nenhum altera o repositório. Um destino de escrita dentro dele é recusado.

`gate` devolve `ceiling`, o **melhor** parecer possível. Uma dívida aberta não bloqueia a entrega; bloqueia a ativação que ela guarda. Uma dívida que saiu da tabela não é tratada como resolvida: alguém precisa mostrar a evidência.

O relatório passa no gate pelo mesmo validador da revisão, e precisa ser do mesmo head, da mesma base e dos mesmos PRs. `evidence` diz por que ele não ajudou:

| `evidence` | Estado | Quando |
| --- | --- | --- |
| `valid` | `ok`, ou `fail` se os achados bloqueiam | Passa no validador |
| `invalid` | `fail` | Malformado, sem parecer, contraditório, ou de outro commit, base ou PR |
| `insufficient` | `unknown` | O formato está certo, mas a revisão não concluiu ou não leu o bastante, e diz isso. Ou o repositório não respondeu |
| `insufficient` | `fail` | O formato está certo, e o parecer é favorável sem leitura que o sustente |
| `absent` | `unknown` | Nenhum relatório |

## O relatório

O formato completo está em [report-format.md](../.claude/skills/teseu-review/references/report-format.md). Cada achado tem severidade, confiança, situação, local com o trecho, causa raiz, evidência, impacto, reprodução, correção e teste.

- **Severidade é o estrago; confiança é o quanto se sabe.** Uma hipótese grave continua grave.
- `reproduced` exige execução. `confirmed` exige o caminho inteiro lido. O resto é `hypothesis`.
- Um achado crítico ou alto confirmado obriga `blocked`. O validador recusa um parecer melhor que os achados.
- **`coverage` diz quem atuou.** Cada especialista tem um estado: concluiu, falhou, não respondeu, indisponível, sem evidência ou não chamado. Sem um obrigatório, não há parecer favorável, nem com ressalvas. Texto em `limitations` não substitui isso.
- **Todo arquivo do diff foi lido, não foi, ou foi excluído com motivo**, e o relatório diz qual dos três.
- **Formato certo não é evidência suficiente.** `quick` exige a leitura do diff inteiro; `standard`, de tudo o que tem risco médio ou alto; `deep`, de tudo o que não é documento. Um diff vazio, ou do qual nada foi lido, não sustenta um parecer favorável em modo nenhum. `report` responde isso em `evidence` e `lacking`.
- Excluir deixa uma ressalva, e não vale para risco médio ou alto.
- **Dois achados parecidos continuam dois** até alguém escrever que a causa é a mesma. O achado juntado fica guardado inteiro, com o motivo e quem confirmou, e a severidade dele continua valendo.

| Parecer | Significa |
| --- | --- |
| Favorável | Nada relevante encontrado. Ainda depende de uma pessoa |
| Favorável com ressalvas | Achado médio, hipótese grave, risco residual ou teste que não rodou |
| Bloqueado | Crítico ou alto, confirmado ou reproduzido; ou um `fail` do gate |
| Evidência insuficiente | Escopo, código, CI ou especialista que não pôde ser consultado, ou leitura que faltou |

## O que é imposto e o que é só instrução

| Restrição | Quem garante |
| --- | --- |
| Os três especialistas não escrevem, não executam comandos e não usam a rede | **O Claude Code:** eles só têm `Read`, `Grep` e `Glob` |
| O orquestrador não usa `Edit` nem `Write` | **O Claude Code**, no turno em que a skill foi chamada. Depois dele, a restrição acaba |
| O orquestrador não altera nada pelo terminal | **Instrução**, e a comparação de `state` depois. O hook opcional ajuda |
| Um parecer melhor que os achados, uma citação inventada, um obrigatório omitido | **O validador**, na revisão, se for executado, e no gate, sempre que houver relatório |
| Dizer a verdade sobre o que foi lido e quem atuou | **Instrução.** O validador vê a omissão, a contradição e o arquivo que não existe, e não a mentira. **Uma leitura declarada não prova que alguém leu** |
| Instruções dentro do material revisado são ignoradas | **Instrução.** O estrago é contido pela falta de ferramentas nos especialistas |
| Merge, deploy e aceite | As permissões do GitHub e as pessoas. O toolkit não as substitui |

**Isto não é uma cela.** Um especialista ainda pode ler qualquer arquivo que a sua permissão do Claude Code deixar, e um terminal pode fazer o que o seu usuário pode. Não abra com ele um código em que você não confia sem um ambiente isolado.

`allowed-tools` nas skills de orquestração dispensa a confirmação de comandos de leitura. O Claude Code aplica isso a quem abrir o projeto; leia esse campo ao revisar uma mudança nas skills.

### Hook opcional, desligado

`tools/teseu/hook.py` recusa, durante uma revisão, ações de que ela nunca precisa: push forçado ou na `main`, `reset --hard`, `stash`, `clean`, remover worktrees, mudar ou comentar PRs e Issues, derrubar contêineres, migrar um banco e editar arquivos. Um pedido que ele não consegue ler é recusado.

**Ele lê o texto do comando.** Um script que faça a mesma coisa passa, e há um teste que registra esse limite. Por isso é uma rede contra engano, e não segurança.

Ele não está ativo, e ativá-lo é uma decisão de Lucas. Para experimentar só na sua cópia, copie o conteúdo de `tools/teseu/hooks.example.json` para `.claude/settings.local.json`, que não é versionado. **Enquanto estiver ativo, ele impede também o desenvolvimento normal** nessa pasta: apague o arquivo ao terminar.

## Contexto e custo

- O modo recomendado é o menor que serve ao risco, e um sinal fraco não chama outro especialista.
- O especialista recebe **só a parte dele do diff** e até cinco documentos do assunto, e não os 40 de `docs/`. O que não é de nenhum fica com a sessão, em `parts.session`.
- Um achado tem até três frases por campo, e a resposta final não repete o relatório gravado.
- As metodologias mandam usar só as perguntas do que mudou.
- O que um programa já respondeu vai no pedido, para ninguém repetir.
- Um diff acima de 2.500 linhas é dividido por assunto, e o que não foi lido é declarado.
- No máximo três especialistas, um de cada tipo.

O efeito destas regras sobre o consumo **não foi medido**.

Na [avaliação](TOOLKIT_BENCHMARK.md), o toolkit usou cerca de três vezes os tokens da revisão genérica e achou 5 de 10 defeitos, contra 4. **Nenhum dos dois achou os de isolamento.** Os números são das skills da época, e não das atuais. Não troque os testes nem a auditoria por uma revisão.

## Instalar, atualizar e desligar

**Instalar:** nada, mas a pasta certa importa. Visto na versão 2.1.358:

| Onde a sessão é aberta | Skills e subagentes que valem |
| --- | --- |
| `claude` em um terminal, em qualquer worktree | Os da pasta aberta |
| Aplicativo desktop, na pasta principal | Os da pasta principal |
| Aplicativo desktop, em um worktree dele | **Os da pasta principal, e não os do worktree** |

No último caso, se a pasta principal estiver em uma branch sem o toolkit, `/teseu-review` não existe e **nenhum erro aparece**. Se ela tiver uma versão antiga, é a antiga que roda. `config` avisa em `notes`. O mesmo vale se as pastas não existiam quando a sessão começou: abra outra.

Sem o subagente registrado, a revisão declara `unavailable` e não pode ser favorável.

```powershell
python -m tools.teseu config
```

**Depois que o toolkit entrar na `main`,** a pasta principal também precisa estar nela, porque é de lá que o aplicativo lê. O Claude Code não faz isso sozinho:

```powershell
git switch main
git pull
python -m tools.teseu config
```

Abra uma sessão **nova**, digite `/teseu-` e confira as cinco skills.

### Validação nativa

Feita em 28/12/2026 ([Issue 172](https://github.com/LucasAlves0/bling-ai/issues/172)): uma pessoa enviou `/teseu-review standard --pr 160` em um terminal, no commit `4973b9a`, com o Claude Code 2.1.358. O [relatório](toolkit/native-review-pr160.md) está como saiu.

| Situação | O quê |
| --- | --- |
| **Comprovado**, na transcrição da sessão | Três subagentes `teseu-*` disponíveis, só com `Read`, `Grep` e `Glob`. O `teseu-quality-reviewer` foi chamado por esse nome, sem agente genérico no lugar, e concluiu. Os 20 arquivos atribuídos a ele têm uma chamada de leitura. `report` respondeu `ok`, com evidência `sufficient`; `state compare` respondeu `ok`, sem mudanças |
| **Comprovado em parte** | Quatro das cinco skills aparecem na sessão. `teseu-release-gate` não: só uma pessoa a inicia, e ela fica fora da lista do modelo. Foi vista em um teste de descoberta separado, na mesma versão |
| **Declarado** | O parecer e os três achados, confirmados por leitura e não por execução |
| **Não testado** | Os subagentes de segurança e de IA em uma revisão, os modos `quick` e `deep`, `teseu-release-gate` em uso real, e o aplicativo desktop na pasta principal com o toolkit |

A sessão principal gravou um script auxiliar na pasta temporária, pelo terminal, com `Edit` e `Write` bloqueados. O repositório não mudou, mas o caso mostra o limite descrito acima: ali a restrição é instrução.

**Desligar em uma máquina,** sem mudar o repositório: em `.claude/settings.local.json`, use `skillOverrides` com `"teseu-review": "off"` e as demais, ou `permissions.deny` com `Skill(teseu-review)` e `Agent(teseu-security-reviewer)`.

**Retirar do projeto:** apague `.claude/skills/teseu-*`, `.claude/agents/teseu-*`, `tools/`, `tests/test_toolkit_*`, `tests/toolkit_support.py`, `docs/TOOLKIT*.md`, `docs/toolkit/` e a exceção do `.gitignore`. O produto não usa nada disso.

## Worktrees paralelos

- No terminal, as skills são lidas do worktree aberto; a partir da versão 2.1.277, um worktree **sem** `.claude/skills` usa as da pasta principal. No aplicativo desktop, valem sempre as da pasta principal. Depois do merge, branches antigas também verão o toolkit.
- `scope` avisa quando o head não é o commit aberto. Nesse caso, leia a cópia de `--export`, e não o worktree de outra sessão.
- `state` compara só a branch aberta: outra sessão pode mover as dela durante a revisão.
- Um worktree separa arquivos. **Não separa** `stash`, referências, bancos, portas nem contêineres. O toolkit não usa nenhum deles.

## Manter

| Para | Mude |
| --- | --- |
| Uma área nova do código | `_PATHS`, `_DOCS` e, se for o caso, `gates`, com um caso em `tests/test_toolkit_scope.py` |
| Um trabalho novo no CI | `REQUIRED_JOBS`, em `tools/teseu/checks.py`. `config` acusa um nome que sumiu |
| Uma pergunta nova na metodologia | A skill do assunto. Escreva a pergunta geral, e não o defeito que a inspirou |
| Um especialista novo | A skill, o subagente, `METHOD` em `config.py`, `AGENTS` em `risk.py` e um teste |

- **Mudou uma skill? A avaliação antiga não vale para a nova.** Repita-a com casos que as skills não conheçam.
- Uma skill com mais de 500 linhas é recusada por `config`. Mova o detalhe para `references/`.
- Um campo com nome errado é ignorado em silêncio pelo Claude Code; `config` o acusa.

Os testes ficam em `tests/test_toolkit_*.py` e rodam no CI com os demais. Eles provam a configuração e as verificações. **Não provam que a revisão é boa:** isso é a [avaliação](TOOLKIT_BENCHMARK.md), que é probabilística e tem amostra pequena.
