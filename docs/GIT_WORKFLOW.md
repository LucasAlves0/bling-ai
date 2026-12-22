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

**Versões:** depois do aceite de uma entrega, marque a `main` com uma tag anotada `v0.N.0`, em que N é o número da entrega. Correções incrementam o último número. A `v1.0.0` fica para a entrega 17. Uma tag publicada não é movida nem recriada. A `v0.1.0` marca o commit `acd0d31`.

## Situação atual

Em 22/12/2026 os PRs 1 a 6 entraram na `main`, que passou a conter todo o projeto. Até então as branches eram empilhadas, cada uma criada a partir da anterior, e a `main` ficava para trás. As próximas partem sempre da `main` atualizada:

```powershell
git switch main
git pull
git switch -c feat/assunto-curto
```

Se um PR precisar depender de outro ainda aberto, troque a base dele para `main` antes do merge; sem isso, ele entra na branch do outro PR. Nesse caso, não use *squash*: ele troca os commits por outros, e a branch seguinte passa a mostrar mudanças repetidas e conflitos.

A `main` ainda não tem proteção no GitHub. Vale exigir pull request e as verificações da API e da interface (DT-13).
