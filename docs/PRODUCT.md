# Produto — Teseu (Bling AI)

Bling AI é um assistente de IA para consultar informações do ERP Bling em linguagem natural. O primeiro uso real será na loja de peças de eletrodomésticos que participa do piloto, com testes feitos pelo próprio usuário e pelos funcionários.

O projeto também serve como aprendizado e portfólio para atuação em Conversational AI e Applied AI Engineering. Há interesse em divulgar o código para estudo e obter feedback de outras pessoas. Disponibilizar o código não autoriza publicar dados ou credenciais da empresa.

**Visão do produto:** evoluir para um assistente empresarial da loja, do segmento de peças de eletrodomésticos: consultas de vendas, produtos e estoque, sugestões de venda no balcão, histórico de conversas e base de conhecimento. São 17 entregas, com dependências e aceite explícito; pesquisa independente pode avançar em paralelo. Use o roadmap para não bloquear a evolução, sem antecipar funcionalidades.

### MVP definido

**Vendas: consultar pedidos, situações e totais por período.**

Exemplos de perguntas que o MVP deverá atender:

- Quais pedidos foram registrados em determinado período?
- Qual é a situação de um pedido específico?
- Quais pedidos estão em determinada situação?
- Quantos pedidos e qual o total de vendas do período, considerando as regras acordadas?

O escopo inicial é de consulta. Criação, alteração e exclusão de pedidos, produtos ou outros registros ficam fora do MVP atual.

## Limites e evolução

- O nome comercial é Teseu; o repositório continua `bling-ai`. Não renomeie rotas, cookies, banco ou integrações por causa da marca.
- O [roadmap](ROADMAP.md) é a fonte do escopo, das dependências e dos aceites; as Issues registram tarefas de execução.
- O caixa continua no Bling, mesmo se o Teseu falhar. Recomendações são informativas e não alteram pedidos.
- A autorização de desenvolvimento não autoriza uso de dados reais, gasto, envio externo ou deploy.
- A identidade visual aprovada foi implementada na entrega 5 e está documentada em [design/README.md](design/README.md). Preserve suas decisões; não invente funcionalidades nem publique materiais privados.

Consulte [BUSINESS_RULES.md](BUSINESS_RULES.md), [ARCHITECTURE.md](ARCHITECTURE.md) e [INTERFACE.md](INTERFACE.md).
