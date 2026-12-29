# Fluxo de Git

## Regras

- **`main`** é a única branch permanente e deve estar sempre utilizável.
- **Uma branch por entrega ou funcionalidade coesa**, criada a partir da `main` atualizada. Uma alteração pequena no mesmo assunto vai na branch já aberta.
- **Nomes:** `tipo/assunto-curto`, em inglês e minúsculas. Exemplos: `feat/sales-totals`, `fix/bling-reconnect`, `chore/project-foundation`.
- **Commits** no padrão [Conventional Commits](https://www.conventionalcommits.org/pt-br/v1.0.0/): `feat`, `fix`, `test`, `docs`, `refactor`, `style`, `ci`, `build` ou `chore`. Cada commit deve fazer sentido sozinho e manter os testes passando.
- **Nunca** commitar `.env`, tokens ou dados reais. O repositório é público.
- Sem `push --force` e sem reescrever histórico já publicado.

## Colaboração

- Antes de iniciar, confirme a autorização e o escopo na Issue (ou tópico do roadmap), a branch atual e eventuais alterações locais de outra sessão.
- Uma autorização explícita de entrega pode abranger commits, pushes e PRs naquele escopo; não abrange merge, ampliação do escopo ou ações sensíveis. Veja [COLLABORATION.md](COLLABORATION.md).
- Identifique o papel e vincule a Issue com `Refs #N` ou o ID do roadmap. Não atribua revisão independente a si mesmo; registre o SHA revisado e os resultados. Quando mudar o SHA, revalide antes de integrar.
- Use o [modelo de PR](../.github/pull_request_template.md). Não feche automaticamente uma Issue antes do aceite. Lucas pode autorizar integrações em lote, respeitando dependências e verificações por PR.

## Pull requests

O PR descreve o que muda para quem usa, como foi verificado e o que falta validar. O merge exige:

1. verificações do GitHub Actions aprovadas;
2. diff revisado, sem segredos;
3. documentação coerente com a mudança;
4. validação real registrada, quando o comportamento depende do Bling ou do modelo.

Use **Create a merge commit** enquanto houver branches empilhadas. Com branches curtas a partir da `main`, *squash* também serve.

**Correções:** um defeito em uma branch aberta é corrigido nela. Um defeito já na `main` recebe uma branch `fix/...` própria, com o teste que o reproduz.

**Versões:** depois do aceite de uma entrega, marque a `main` com uma tag anotada `v0.N.0`, em que N é o número da entrega. Correções incrementam o último número. A `v1.0.0` fica para a entrega 17. Uma tag publicada não é movida nem recriada. A `v0.1.0` marca o commit `acd0d31`.

## Fila de PRs pequena

- **Normalmente de três a cinco PRs de produto abertos.** Até dez é exceção, com a justificativa escrita no PR e a aprovação do proprietário. Passar de dez, não.
- **Integrar vem antes de começar.** Com a fila acima de cinco, não se abre escopo que dependa de algo ainda fora da `main`.
- **Toda branch nova parte da `main` atualizada.** Empilhar só quando a dependência for inevitável, e dizendo isso no PR.
- **A correção vai no próprio PR** que tem o defeito, salvo os casos da pilha, abaixo.
- **Uma entrega extensa entra na `main` por partes.** Cada parte coesa passa por CI, revisão e autorização antes de a seguinte crescer sobre ela.

Em 28/12/2026 a fila chegou a 72 PRs empilhados, do #32 ao #209. Reuni-los em um só candidato é uma exceção pontual, que depende da autorização do proprietário para aquele lote e não vira regra.

## Revisar uma pilha de PRs

Em uma pilha, cada PR tem como base a branch do anterior e mostra só a própria parte. Foi assim na entrega 4, do PR 13 ao 20. Revise e integre na ordem, um de cada vez:

1. Confira que o PR mais antigo tem `main` como base e verificações aprovadas no commit mais recente. Revise, dê o aceite e use **Create a merge commit**.
2. No PR seguinte, troque a base para `main`, em **Edit**, ao lado do título. Ele deve continuar mostrando só a própria parte.
3. Clique em **Update branch**. Trocar a base não roda as verificações de novo, e **Re-run jobs** repetiria o resultado do código antigo. A atualização cria um commit, e as verificações passam a valer para ele.
4. Espere as verificações e volte ao passo 1 com esse PR.

- **Não apague uma branch** enquanto outro PR a usar como base.
- **Não use *squash* nem *rebase*:** os commits mudariam de identificador, e o PR seguinte mostraria tudo de novo, com conflitos.
- **Achou um defeito em um PR do meio?** Corrija na branch dele e leve a correção às seguintes com `git merge`, na ordem.
- **O defeito atravessa vários PRs, ou está em uma migração já publicada?** Abra um PR de correção no fim da pilha, com uma migração nova. Foi o caso da revisão final da entrega 4: editar a `0016` mudaria o que já foi aplicado, e a correção toca a recuperação, a quarentena e a gestão de acesso. **Só use a `main` com dados depois de integrar também esse PR.** Na entrega 4, ele já entrou.
- **O banco acompanha.** Depois de cada merge que traga uma migração, repita `ops.provision` e `alembic upgrade head`.

## Situação atual

Em 22/12/2026 os PRs 1 a 6 entraram na `main`, que passou a conter todo o projeto. Até então as branches eram empilhadas, cada uma criada a partir da anterior, e a `main` ficava para trás. As próximas partem sempre da `main` atualizada:

```powershell
git switch main
git pull
git switch -c feat/assunto-curto
```

Se um PR precisar depender de outro ainda aberto, troque a base dele para `main` antes do merge; sem isso, ele entra na branch do outro PR. Nesse caso, não use *squash*: ele troca os commits por outros, e a branch seguinte passa a mostrar mudanças repetidas e conflitos.

Em 24/12/2026 a entrega 4 terminou de entrar, do PR 13 ao 20. Cada merge esperou as verificações do próprio commit, e a `main`, no `2f9ff8a`, ficou com o mesmo conteúdo do código revisado, `8d7005c`.

A entrega 5 foi integrada na ordem 22, 24, 25 e 26, com merge commits e CI aprovado após cada merge. A `main` em `de9c35f` contém o código revisado em `cdcbd51`. A migração `0021` foi validada apenas em bancos descartáveis; não aplicar em banco real sem autorização.

A `main` é protegida: só recebe pull requests com as quatro verificações aprovadas, sem envio forçado, e isso vale também para administradores. Uma aprovação ainda não é exigida (DT-13).
