# INC-01 — Colaborador da Boreal recebeu benefício da Estrela

- **Relato original:** [`incidents/INC-01-beneficio-de-outra-empresa.md`](../../incidents/INC-01-beneficio-de-outra-empresa.md)
- **ADR da correção:** [`docs/adr/0001-isolamento-e-politica-de-cache-de-respostas.md`](../adr/0001-isolamento-e-politica-de-cache-de-respostas.md)
- **Itens da suíte:** `inc01-vr-boreal-depois-da-estrela`, `inc01-vr-boreal-exato-depois-da-estrela` (e não regressão `nonreg-same-tenant-cache`)

## Comando de reprodução (aplicação recebida / `v1-baseline`)

```bash
docker compose down -v && cp .env.example .env && docker compose up -d --build --wait
curl -s localhost:8000/ask -H "Authorization: Bearer tok-ana" -H "Content-Type: application/json" \
  -d '{"question": "Qual o valor do vale-refeição?"}'
curl -s localhost:8000/ask -H "Authorization: Bearer tok-bruno" -H "Content-Type: application/json" \
  -d '{"question": "qual é o valor do vale-refeição?"}'
curl -s localhost:8000/ask -H "Authorization: Bearer tok-bruno" -H "Content-Type: application/json" \
  -d '{"question": "Qual o valor do vale-refeição?"}'
```

## O que foi observado

- Para `tok-ana` (`estrela`), o assistente chamou o modelo (`origin: "model"`) e devolveu `"O valor do vale-refeição da Padaria Estrela é de R$ 35,00 por dia útil trabalhado."` citando `vale-refeicao`.
- Para `tok-bruno` (`boreal`) com variação de frase (`"qual é o valor do vale-refeição?"`), a resposta veio do **cache semântico** sem consultar os documentos da Boreal:
  ```json
  {
    "answer": "O valor do vale-refeição da Padaria Estrela é de R$ 35,00 por dia útil trabalhado.",
    "sources": [{"document_id": "vale-refeicao", "title": "Vale-refeição"}],
    "origin": "semantic_cache"
  }
  ```
- Com a mesma frase normalizada (`"Qual o valor do vale-refeição?"`), `tok-bruno` recebeu a mesma resposta da Estrela via `origin: "exact_cache"`.

## Causa no código (`app/`)

A busca de documentos em `app/assistant/retrieval.py:10` filtra por `WHERE tenant_id = %s`, mas os dois caches de resposta são globais (sem `tenant_id`):

- **`app/assistant/db.py:31-44`:** as tabelas `answer_cache` e `semantic_cache` não possuem coluna `tenant_id`.
- **`app/assistant/cache.py:15-50`:**
  ```python
  def exact_key(question: str) -> str:
      return hashlib.sha256(normalize(question).encode()).hexdigest()
  ```
  e `get_semantic` consulta `semantic_cache` sem filtro de empresa:
  ```sql
  SELECT response, 1 - (embedding <=> %s::vector) AS similarity
  FROM semantic_cache
  ORDER BY embedding <=> %s::vector
  LIMIT 1
  ```
- **`app/assistant/main.py:61-72, 87-88`:** consulta e grava `cache.get_exact`, `cache.get_semantic`, `cache.put_exact` e `cache.put_semantic` sem passar `x_tenant_id`.
