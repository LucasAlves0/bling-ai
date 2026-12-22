# Fluxo de Git

## Regras

- **`main`** é a única branch permanente e deve estar sempre utilizável.
- **Uma branch por entrega ou funcionalidade coesa**, criada a partir da `main` atualizada. Uma alteração pequena no mesmo assunto vai na branch já aberta.
- **Nomes:** `tipo/assunto-curto`, em inglês e minúsculas. Exemplos: `feat/sales-totals`, `fix/bling-reconnect`, `chore/project-foundation`.
- **Commits** no padrão [Conventional Commits](https://www.conventionalcommits.org/pt-br/v1.0.0/): `feat`, `fix`, `test`, `docs`, `refactor`, `style`, `ci`, `build` ou `chore`. Cada commit deve fazer sentido sozinho e manter os testes passando.
- **Nunca** commitar `.env`, tokens ou dados reais. O repositório é público.
- Sem `push --force` e sem reescrever histórico já publicado.

## Pull requests

O PR descreve o que muda para quem usa, como foi verificado e o que falta validar. O merge exige:

1. verificações do GitHub Actions aprovadas;
2. diff revisado, sem segredos;
3. documentação coerente com a mudança;
4. validação real registrada, quando o comportamento depende do Bling ou do modelo.

Use **Create a merge commit** enquanto houver branches empilhadas. Com branches curtas a partir da `main`, *squash* também serve.

**Correções:** um defeito em uma branch aberta é corrigido nela. Um defeito já na `main` recebe uma branch `fix/...` própria, com o teste que o reproduz.

**Versões:** depois do aceite de uma entrega, marque a `main` com uma tag anotada `v0.N.0`, em que N é o número da entrega. Correções incrementam o último número. A `v1.0.0` fica para a entrega 17.

## Consolidar as branches empilhadas

Situação em 22/12/2026. Cada linha contém a anterior e não há conflitos com a `main`.

| Ordem | Branch | PR | Base do PR | Último commit |
| --- | --- | --- | --- | --- |
| — | `main` | — | — | `4b786f2` |
| 1 | `feat/mcp-oauth-callback` | [1](https://github.com/LucasAlves0/bling-ai/pull/1), aberto | `main` | `d2629e0` |
| 2 | `feat/bling-sales-queries` | [2](https://github.com/LucasAlves0/bling-ai/pull/2), aberto | `feat/mcp-oauth-callback` | `2d0b505` |
| 3 | `feat/bling-sales-chat` | [3](https://github.com/LucasAlves0/bling-ai/pull/3), aberto | `main` | `25e7023` |
| 4 | `feat/bling-sales-mvp` | [4](https://github.com/LucasAlves0/bling-ai/pull/4), aberto | `feat/bling-sales-chat` | `95b0564` |
| 5 | `chore/project-foundation` | [5](https://github.com/LucasAlves0/bling-ai/pull/5), aberto | `feat/bling-sales-mvp` | o mais recente da branch |

O empilhamento serviu para dividir a revisão, mas deixou a `main` só com o health check. Recomendação: consolidar e parar de empilhar.

1. Fazer o merge do PR 1 com *merge commit*.
2. **Mudar a base do PR 2 para `main`** e então fazer o merge. Sem essa troca, ele entraria na branch do PR 1, e não na `main`.
3. Fazer o merge do PR 3.
4. Repetir o passo 2 com o PR 4 e depois com o PR 5: trocar a base para `main` e só então fazer o merge.
5. Criar as próximas branches a partir da `main`.

Não use *squash* nos PRs 1 a 5: ele troca os commits por outros, e as branches seguintes passariam a mostrar mudanças repetidas e conflitos.

O CI já foi aprovado nos PRs 4 e 5. Depois dos merges, vale proteger a `main` exigindo pull request e as verificações `API` e `Interface`. Hoje ela não tem proteção.
