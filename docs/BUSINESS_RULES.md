# Regras de negócio

A IA interpreta a pergunta, mas os critérios dos indicadores devem ser consistentes. Não invente definições para terminar uma implementação.

### Confirmadas pelo usuário em 22 de dezembro de 2026

- **Indicador:** total de pedidos de venda. Não é valor faturado nem recebido.
- **Situações:** entram só os pedidos **Atendidos**. A situação é localizada pelo nome no catálogo da conta, sem ID fixo.
- **Cancelados e em devolução:** fora do total, assim como as demais situações.
- **Lojas:** visão consolidada, com todas somadas.
- **Data:** data do pedido, campo `data`, com os dois limites incluídos.
- **Valor:** campo `total` do Bling, o valor final do pedido. Desconto e frete não são recalculados.

Desde a 7.1, cada empresa guarda as próprias regras em [versões](RULES.md), e a acima é a inicial.

### Ainda pendentes

- **Pedidos em aberto:** quais situações formam esse grupo.
- **Mais vendidos:** definir se a lista é por quantidade ou por valor. Sem a decisão, o assistente pergunta.
- **Períodos anteriores:** definir se “ontem”, “semana passada” e “mês passado” são os do calendário.
- **Períodos e fuso:** definir “hoje”, “esta semana” e “este mês”, com os limites de datas e o fuso da empresa. `America/Sao_Paulo` é a referência local a validar.
- **Cancelamento e devolução:** o que conta como um e outro no resultado das sugestões (D9-07, [#45](https://github.com/LucasAlves0/bling-ai/issues/45)).
- **Comparação às segundas:** com qual período uma segunda-feira se compara ([#69](https://github.com/LucasAlves0/bling-ai/issues/69)).
- **Fim do período do painel:** onde termina o período mostrado ([#68](https://github.com/LucasAlves0/bling-ai/issues/68)).

Registre essas decisões quando forem tomadas e use os mesmos critérios em todas as ferramentas e respostas. Não proponha fine-tuning para resolver uma definição de negócio pendente.

## Acesso e cadastro — decisões do proprietário em 23/12/2026

- **Login próprio no FastAPI**, com bibliotecas consolidadas e módulo substituível. Senhas com Argon2id, no mínimo 15 caracteres e recusa das comuns. Sessões no PostgreSQL, com identificador opaco e só o hash guardado. Nenhuma primitiva criptográfica própria.
- **Convites** por link individual, de uso único e consumido só ao confirmar. São enviados só ao e-mail convidado.
- **Recuperação de senha** só pelo e-mail comprovado da própria pessoa, sem contornar o segundo fator. Ninguém entrega nem vê o link de outra pessoa.
- **Sessões** de até 12 h; inatividade de 30 min, ou 60 min para vendedores, configuráveis. Consultas automáticas não prolongam. Operações sensíveis pedem nova autenticação.
- **Segundo fator** obrigatório para proprietário, administrador e gerente; opcional para vendedores.
- **Até a entrega 6**, uma instalação atendia uma empresa do Bling, indicada no servidor. Desde a 6.1, cada empresa conecta a própria conta (sem aceite ainda). Pedidos ficam bloqueados para gerentes e vendedores até existir o vínculo entre unidade e loja.
- **Administrador:** consulta unidades e estoque de toda a empresa e define onde gerentes e vendedores atuam. Criar, editar e desativar unidades é só do proprietário.
- **Convites:** as nove regras da 4.1 estão em [docs/ACCESS.md](ACCESS.md#regras-da-entrega-41). Prazos de 24 h para o primeiro proprietário e 72 h para os demais. Permissões adicionais não vêm no convite. Quem volta à empresa precisa de um convite novo.
- **Só pessoas fictícias** até haver segurança, recuperação e backup externo cifrado.

## Como alterar uma regra

Registre a decisão explícita do proprietário, data, motivo, escopo, evidência e Issue/PR. Atualize testes e documentos especializados no mesmo PR. Uma hipótese, fonte externa ou resposta de IA não é aprovação. Quando uma regra ainda não foi decidida, mantenha a pendência visível e peça esclarecimento antes de depender dela. A implementação e os limites técnicos estão em [ACCESS.md](ACCESS.md), [ACCOUNT_SECURITY.md](ACCOUNT_SECURITY.md) e [IMPLEMENTATION_GUARDS.md](IMPLEMENTATION_GUARDS.md).
