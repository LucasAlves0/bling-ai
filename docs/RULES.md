# Versões das regras de negócio

Como uma empresa muda o que conta como venda sem alterar o programa nem perder a explicação dos números antigos. É a entrega 7.1. As decisões em si estão em [BUSINESS_RULES.md](BUSINESS_RULES.md).

## O que uma regra diz

| Campo | Aceita hoje | Por que só isso |
| --- | --- | --- |
| `incluidas` | Situações da conta, pelo nome | Decisão de 22/12/2026: só **Atendido** |
| `excluidas` | Situações que ficam fora por escrito | Qualquer situação não citada já fica fora. Escrever impede incluir por engano |
| `canceladas` | Situações de uma venda desfeita | **A empresa ainda não definiu.** Também ficam fora do total |
| `abertas` | O grupo "pedido em aberto" | **A empresa ainda não definiu.** Vazio aparece como "Ainda não definido" |
| `valor` | `total` | É o campo final do Bling, com desconto e frete dentro. O Bling não descreve outro valor com segurança |
| `data` | `data` | É a data do pedido, com os dois limites. Os outros filtros não foram provados |
| `agrupamento` | `consolidado` | Todas as lojas somadas |
| `periodos` | Fuso, começo da semana e até onde vão a semana e o mês | **A empresa ainda não definiu.** Ou os três estão decididos, ou nenhum vale |
| `periodos.anteriores` | Se "ontem", "semana passada" e "mês passado" são o dia, a semana e o mês inteiros do calendário | **A empresa ainda não definiu.** "Semana passada" também pode ser os últimos sete dias. Vazio, a aplicação pergunta as datas |
| `mais_vendidos_por` | Quantidade ou valor | **A empresa ainda não definiu.** Vazio, a aplicação pergunta a cada vez |

**Fora do total não é o mesmo que cancelada.** Uma devolução pode ficar fora da conta e, mesmo assim, a venda aconteceu. `excluidas` só decide a conta. O que a Central de Operações e os resultados das sugestões chamam de cancelada vem de `canceladas`; uma situação que só está em `excluidas` aparece como desconhecida. Regras publicadas antes desta separação continuam valendo, sem nenhuma cancelada. **Decisão pendente do proprietário:** quais situações da conta são cancelamentos, e o que é uma devolução.

Um valor fora dessas listas é recusado, e não ignorado. O conteúdo é conferido em `app/business_rules/policy.py`.

**Regra inicial.** Sem nenhuma versão publicada, vale a decisão de 22/12/2026, escrita no código como versão 0. A migração não grava uma política em nome de ninguém.

**Unidades.** A regra é da empresa. O Bling não separa os pedidos por unidade ([DT-45](TECHNICAL_DEBT.md)); uma regra por unidade prometeria um número que não existe.

## Do rascunho ao total

```mermaid
stateDiagram-v2
    [*] --> Rascunho: gravar ou copiar uma versão antiga
    Rascunho --> Rascunho: gravar de novo
    Rascunho --> [*]: descartar
    Rascunho --> EmVigor: publicar
    EmVigor --> Antiga: outra é publicada
```

- Há no máximo **um rascunho** e **uma versão em vigor** por empresa.
- **Simular** aplica o rascunho e a regra em vigor aos mesmos pedidos, lidos uma vez. Não grava nada.
- **Publicar** pede a senha recente e procura todas as situações citadas na conta do Bling. Se uma não existe, ou se há duas com o mesmo nome e nenhuma foi escolhida, a regra continua rascunho.
- **Voltar a uma regra antiga** é copiá-la para o rascunho e publicar. Ela recebe um número novo: a história só cresce.
- **Um total usa uma versão só**, lida no começo, e a mostra na resposta (`regra`). Se outra for publicada durante o cálculo, `substituida` vem verdadeiro e a tela pede para calcular de novo.

| Problema na conta | O que acontece com o total |
| --- | --- |
| A situação somada não existe, ou aparece duas vezes | Erro, com o nome dela. Nenhuma soma é feita |
| Uma situação só informativa (`excluidas`, `canceladas`, `abertas`) não existe | O total sai igual. A simulação avisa, e publicar é recusado |
| A regra gravada não é reconhecida pelo programa | Erro 503. Usar outra regra no lugar mudaria os números sem ninguém saber |

## Quem pode

| Ação | Permissão | Quem |
| --- | --- | --- |
| Ver as regras, o rascunho e o histórico | `VIEW_REVENUE` | Proprietário e administrador |
| Gravar, simular, publicar, copiar e descartar | `MANAGE_RULES` | Só o proprietário |

As funções do banco repetem a conferência. Cada mudança entra na [trilha](ACCESS.md#trilha-administrativa) como `business_rules.saved`, `.published` ou `.discarded`, sem o conteúdo.

## No banco

A tabela `business_rules` (migração `0026`) guarda as três fases. O estado sai das datas, e não de uma coluna que pudesse discordar delas.

- Um gatilho recusa mudar ou apagar uma versão publicada, até para a dona da tabela. Só o fim da vigência pode ser escrito, uma vez.
- Dois índices parciais garantem um rascunho e uma versão em vigor.
- Quem publica informa qual rascunho e qual versão viu na tela. Se um deles mudou, o banco não publica.
- Voltar a migração é recusado enquanto houver uma regra gravada.

## Rotas

| Rota | Para quê |
| --- | --- |
| `GET /regras` | Em vigor, rascunho e antigas |
| `POST /regras/rascunho` | Gravar |
| `POST /regras/rascunho/simulacao` | Comparar em um período |
| `POST /regras/rascunho/publicacao` | Publicar |
| `POST /regras/rascunho/descarte` | Descartar |
| `POST /regras/{id_versao}/restauracao` | Copiar uma antiga para o rascunho |

## O que falta decidir

São decisões do proprietário, e nenhuma tem valor padrão no programa:

1. Quais situações formam "pedidos em aberto".
2. O fuso, o começo da semana e se "este mês" vai até hoje ou até o último dia.

Até lá, a tela mostra "Ainda não definido", e o chat pede as datas.

## Ver funcionando

Só com dados fictícios. Os testes simulam o Bling: `tests/test_business_rules.py` (conteúdo e cálculo), `tests/integration/test_rules_storage.py` (versões, concorrência e isolamento) e `tests/ui/rules.test.mjs` (tela).
