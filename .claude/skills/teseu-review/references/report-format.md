# Formato do relatório

JSON em UTF-8. As chaves são em inglês; os textos, em português. `python -m tools.teseu report` valida e escreve o Markdown.

```json
{
  "identification": {
    "repository": "dono/repositorio", "base_sha": "40 caracteres", "head_sha": "40 caracteres",
    "prs": [], "issues": [], "mode": "quick | standard | deep | release-gate", "specialists": []
  },
  "findings": [{
    "id": "SEC-01",
    "title": "O defeito em uma frase",
    "severity": "critical | high | medium | low",
    "confidence": "high | medium | low",
    "status": "reproduced | confirmed | hypothesis",
    "category": "isolamento, revogação, concorrência, orçamento…",
    "locations": [{"file": "app/x.py", "line": 10, "quote": "trecho literal da linha"}],
    "root_cause": "Por que acontece",
    "evidence": "O que foi lido ou executado",
    "impact": "Quem é afetado, e como",
    "reproduction": "Passos ou intercalação, com dados fictícios",
    "fix": "A menor correção que ataca a causa",
    "regression_test": "O teste que falharia hoje",
    "regression": false,
    "reported_by": ["security"]
  }],
  "validation": {
    "ci": "aprovado em <sha> | não consultado | …",
    "tests_run": [], "tests_not_run": [], "deterministic": [], "limitations": [], "residual_risks": []
  },
  "verdict": {"state": "favorable | favorable_with_reservations | blocked | insufficient_evidence", "reason": "…"}
}
```

## Severidade

| Nível | Quando |
| --- | --- |
| `critical` | Dados de uma empresa ou pessoa chegam a outra, credencial exposta, escrita indevida, gasto sem limite |
| `high` | Autorização, cálculo ou garantia prometida falha em uso plausível; perda de dados |
| `medium` | Falha em situação menos comum, com contenção; informação enganosa sem dano direto |
| `low` | Efeito pequeno e localizado |

## Parecer

- `blocked`: há um achado crítico ou alto confirmado ou reproduzido.
- `favorable_with_reservations`: há um achado médio, uma hipótese grave, um risco residual ou um teste que não rodou.
- `insufficient_evidence`: o escopo, o código ou um especialista necessário não pôde ser lido.
- `favorable`: nada disso. Continua dependendo de uma pessoa.

Pode ser mais cauteloso que os achados. Nunca mais favorável.
