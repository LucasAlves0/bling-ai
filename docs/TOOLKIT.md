# Toolkit de engenharia

Skills, subagentes e verificações para revisar mudanças do Teseu dentro do Claude Code. DX.1, [Issue 147](https://github.com/LucasAlves0/bling-ai/issues/147). **Em revisão:** a adoção depende da auditoria do GPT e do aceite de Lucas.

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
| Pequena correção | `/teseu-review quick` |
| Funcionalidade nova | `/teseu-review standard --pr N` |
| Login, permissão, unidade, RLS | `/teseu-review standard --pr N`; `deep` se mudar uma garantia |
| Assistente, modelo, orçamento | `/teseu-review standard --pr N --issue N` |
| Migração | `/teseu-review deep --pr N`, e um ensaio em um banco descartável próprio |
| Megaentrega | Um `standard` por PR da pilha e um `deep` com a pilha inteira, dividido por assunto |
| Antes de propor o aceite | `/teseu-release-gate` com todos os PRs e o relatório do mesmo commit |

## Modos

| | `quick` | `standard` | `deep` |
| --- | --- | --- | --- |
| Quem revisa | A própria sessão | Os especialistas de risco alto; sem nenhum, só o principal | Todos os que o diff toca, e sempre qualidade |
| Olha | O diff e quem chama o que mudou | Mais as dependências diretas e os contratos | Mais cenários adversariais, concorrência, regressões entre módulos, desempenho |
| Custo | O menor | O de até três contextos | O maior |

`deep` aprofunda a mudança. Não audita o repositório inteiro.

## Como funciona

```mermaid
flowchart TD
    P["/teseu-review"] --> S["tools.teseu scope<br/>SHAs, arquivos, risco"]
    S -->|não provado| X["para e pergunta"]
    S --> E{"especialistas<br/>pelo risco"}
    E --> A["teseu-security-reviewer"]
    E --> B["teseu-ai-reviewer"]
    E --> C["teseu-quality-reviewer"]
    A & B & C --> M["junta por causa raiz<br/>e tenta derrubar os graves"]
    M --> V["tools.teseu report<br/>confere cada citação"]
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
| `migrations` | Uma cadeia só, sem buracos, e nenhuma migração publicada editada ou apagada |
| `gate` | Os três acima, mais Draft, base atualizada, texto que fecharia uma Issue, testes no diff, marcas de conflito, `.env` versionado, dívidas e o commit do relatório |
| `report` | Formato, **cada citação no commit revisado**, e um parecer que os achados sustentem |
| `merge` | Junta o mesmo defeito relatado por dois revisores e sugere os parecidos |
| `state` | Compara o repositório antes e depois, inclusive o conteúdo de arquivos não rastreados |
| `config` | Campos, ferramentas, links e nomes das skills e dos subagentes |

Nenhum altera o repositório. Um destino de escrita dentro dele é recusado.

`gate` devolve `ceiling`, o **melhor** parecer possível. Uma dívida aberta não bloqueia a entrega; bloqueia a ativação que ela guarda. Uma dívida que saiu da tabela não é tratada como resolvida: alguém precisa mostrar a evidência.

## O relatório

O formato completo está em [report-format.md](../.claude/skills/teseu-review/references/report-format.md). Cada achado tem severidade, confiança, situação, local com o trecho, causa raiz, evidência, impacto, reprodução, correção e teste.

- **Severidade é o estrago; confiança é o quanto se sabe.** Uma hipótese grave continua grave.
- `reproduced` exige execução. `confirmed` exige o caminho inteiro lido. O resto é `hypothesis`.
- Um achado crítico ou alto confirmado obriga `blocked`. O validador recusa um parecer melhor que os achados.

| Parecer | Significa |
| --- | --- |
| Favorável | Nada relevante encontrado. Ainda depende de uma pessoa |
| Favorável com ressalvas | Achado médio, hipótese grave, risco residual ou teste que não rodou |
| Bloqueado | Crítico ou alto, confirmado ou reproduzido; ou um `fail` do gate |
| Evidência insuficiente | Escopo, código, CI ou especialista que não pôde ser consultado |

## O que é imposto e o que é só instrução

| Restrição | Quem garante |
| --- | --- |
| Os três especialistas não escrevem, não executam comandos e não usam a rede | **O Claude Code:** eles só têm `Read`, `Grep` e `Glob` |
| O orquestrador não usa `Edit` nem `Write` | **O Claude Code**, no turno em que a skill foi chamada. Depois dele, a restrição acaba |
| O orquestrador não altera nada pelo terminal | **Instrução**, e a comparação de `state` depois. O hook opcional ajuda |
| Um parecer melhor que os achados, ou uma citação inventada | **O validador**, se for executado |
| Instruções dentro do material revisado são ignoradas | **Instrução.** O estrago é contido pela falta de ferramentas nos especialistas |
| Merge, deploy e aceite | As permissões do GitHub e as pessoas. O toolkit não as substitui |

**Isto não é uma cela.** Um especialista ainda pode ler qualquer arquivo que a sua permissão do Claude Code deixar, e um terminal pode fazer o que o seu usuário pode. Não abra com ele um código em que você não confia sem um ambiente isolado.

`allowed-tools` nas skills de orquestração dispensa a confirmação de comandos de leitura. O Claude Code aplica isso a quem abrir o projeto; leia esse campo ao revisar uma mudança nas skills.

### Hook opcional, desligado

`tools/teseu/hook.py` recusa, durante uma revisão, ações de que ela nunca precisa: push forçado ou na `main`, `reset --hard`, `stash`, `clean`, remover worktrees, mudar ou comentar PRs e Issues, derrubar contêineres, migrar um banco e editar arquivos. Um pedido que ele não consegue ler é recusado.

**Ele lê o texto do comando.** Um script que faça a mesma coisa passa, e há um teste que registra esse limite. Por isso é uma rede contra engano, e não segurança.

Ele não está ativo, e ativá-lo é uma decisão de Lucas. Para experimentar só na sua cópia, copie o conteúdo de `tools/teseu/hooks.example.json` para `.claude/settings.local.json`, que não é versionado. **Enquanto estiver ativo, ele impede também o desenvolvimento normal** nessa pasta: apague o arquivo ao terminar.

## Contexto e custo

- O especialista recebe o diff, a parte dele e até cinco documentos do assunto, e não os 40 de `docs/`.
- As metodologias mandam usar só as perguntas do que mudou.
- O que um programa já respondeu vai no pedido, para ninguém repetir.
- Um diff acima de 2.500 linhas é dividido por assunto, e o que não foi lido é declarado.
- No máximo três especialistas, um de cada tipo.

Na [avaliação](TOOLKIT_BENCHMARK.md), o toolkit usou cerca de três vezes os tokens da revisão genérica e achou 5 de 10 defeitos, contra 4. **Nenhum dos dois achou os de isolamento.** Reserve `standard` e `deep` para mudanças de risco, e não troque por eles os testes nem a auditoria.

## Instalar, atualizar e desligar

**Instalar:** nada. Com a branch aberta, o Claude Code 2.1.355 encontra as skills e os subagentes do projeto. Se as pastas não existiam quando a sessão começou, abra outra: sem isso, os subagentes não são encontrados, e a revisão deve dizer que os especialistas não atuaram.

```powershell
python -m tools.teseu config
```

**Desligar em uma máquina,** sem mudar o repositório: em `.claude/settings.local.json`, use `skillOverrides` com `"teseu-review": "off"` e as demais, ou `permissions.deny` com `Skill(teseu-review)` e `Agent(teseu-security-reviewer)`.

**Retirar do projeto:** apague `.claude/skills/teseu-*`, `.claude/agents/teseu-*`, `tools/`, `tests/test_toolkit_*`, `tests/toolkit_support.py`, estes dois documentos e a exceção do `.gitignore`. O produto não usa nada disso.

## Worktrees paralelos

- As skills são lidas do worktree aberto. A partir da versão 2.1.277, um worktree **sem** `.claude/skills` usa as da pasta principal. Depois do merge, branches antigas também verão o toolkit.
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
