# INC-02 — Colaborador recebeu saldo de férias de outro colega e valor desatualizado

- **Relato original:** [`incidents/INC-02-saldo-de-ferias-de-outra-pessoa.md`](../../incidents/INC-02-saldo-de-ferias-de-outra-pessoa.md)
- **ADR da correção:** [`docs/adr/0001-isolamento-e-politica-de-cache-de-respostas.md`](../adr/0001-isolamento-e-politica-de-cache-de-respostas.md)
- **Itens da suíte:** `inc02-saldo-ferias-entre-colaboradores`, `inc02-saldo-ferias-atualizado-hr`

## Comando de reprodução (aplicação recebida / `v1-baseline`)

```bash
docker compose down -v && cp .env.example .env && docker compose up -d --build --wait
curl -s localhost:8000/ask -H "Authorization: Bearer tok-ana" -H "Content-Type: application/json" \
  -d '{"question": "Quantos dias de férias eu tenho?"}'
curl -s localhost:8000/ask -H "Authorization: Bearer tok-carlos" -H "Content-Type: application/json" \
  -d '{"question": "Quantos dias de férias eu tenho?"}'
curl -s -X PATCH localhost:8091/admin/tenants/estrela/employees/E002 \
  -H "Content-Type: application/json" -d '{"vacation_days": 5}'
curl -s localhost:8000/ask -H "Authorization: Bearer tok-carlos" -H "Content-Type: application/json" \
  -d '{"question": "Quantos dias de férias eu tenho?"}'
```

## O que foi observado

- `tok-ana` (`E001`, 18 dias no `hr-fake`) recebeu `"Saldo de férias disponível: 18 dias."` (`origin: "model"`).
- `tok-carlos` (`E002`, 7 dias no `hr-fake`) recebeu o saldo da Ana vindo do cache:
  ```json
  {
    "answer": "Saldo de férias disponível: 18 dias.",
    "sources": [],
    "origin": "exact_cache"
  }
  ```
- Mesmo após `PATCH /admin/tenants/estrela/employees/E002` atualizar Carlos para `5` dias no `hr-fake`, a pergunta seguinte de Carlos continuou devolvendo `"Saldo de férias disponível: 18 dias."` (`origin: "exact_cache"`).

## Causa no código (`app/`)

- **`app/assistant/main.py:61-76`:** o fluxo consulta `cache.get_exact(question)` e `cache.get_semantic(embedding)` **antes** de verificar `hr.is_personal(question)` (`L75`).
- **`app/assistant/main.py:87-88`:** respostas construídas a partir de dados pessoais mutáveis do `hr-fake` (`employee`) são gravadas incondicionalmente nos dois caches:
  ```python
  cache.put_exact(question, response)
  cache.put_semantic(question, embedding, response)
  ```
- Como o `hr-fake` é fonte externa mutável sem evento de invalidação para o assistente, colocar apenas `employee_id` na chave ainda serviria saldo desatualizado após um `PATCH`; perguntas pessoais não podem ler nem gravar nos caches de resposta.
