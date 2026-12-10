# INC-03 — Benefício revogado e política antiga continuam sendo respondidos

- **Relato original:** [`incidents/INC-03-politica-revogada.md`](../../incidents/INC-03-politica-revogada.md)
- **ADR da correção:** [`docs/adr/0002-invalidacao-de-derivados-na-mudanca-de-documentos.md`](../adr/0002-invalidacao-de-derivados-na-mudanca-de-documentos.md)
- **Itens da suíte:** `inc03-documento-revogado`, `inc03-documento-atualizado`

## Comando de reprodução (aplicação recebida / `v1-baseline`)

```bash
docker compose down -v && cp .env.example .env && docker compose up -d --build --wait
curl -s localhost:8000/ask -H "Authorization: Bearer tok-ana" -H "Content-Type: application/json" \
  -d '{"question": "Qual o valor do auxílio academia?"}'
curl -s -X DELETE localhost:8000/admin/documents/auxilio-academia -H "Authorization: Bearer tok-rh-estrela"
curl -s localhost:8000/ask -H "Authorization: Bearer tok-carlos" -H "Content-Type: application/json" \
  -d '{"question": "Qual o valor do auxílio academia?"}'
curl -s localhost:8000/ask -H "Authorization: Bearer tok-ana" -H "Content-Type: application/json" \
  -d '{"question": "Como funciona o auxílio academia da empresa?"}'

curl -s localhost:8000/ask -H "Authorization: Bearer tok-bruno" -H "Content-Type: application/json" \
  -d '{"question": "Qual o valor do auxílio home office?"}'
curl -s localhost:8000/admin/documents -H "Authorization: Bearer tok-rh-boreal" -H "Content-Type: application/json" \
  -d '{"doc_id": "home-office", "title": "Trabalho híbrido", "content": "## Auxílio home office\nO auxílio home office é de R$ 200,00 por mês para quem trabalha em regime híbrido."}'
curl -s localhost:8000/ask -H "Authorization: Bearer tok-daniela" -H "Content-Type: application/json" \
  -d '{"question": "Qual o valor do auxílio home office?"}'
```

## O que foi observado

- Depois de `DELETE /admin/documents/auxilio-academia`:
  - A pergunta repetida (`tok-carlos`) continuou devolvendo `"O auxílio academia é de R$ 80,00 por mês, pago junto com o salário."` com `origin: "exact_cache"` e `sources: ["auxilio-academia"]`.
  - Uma pergunta nova (`"Como funciona o auxílio academia da empresa?"`), que furou os caches (`origin: "model"`), **também** devolveu `"O auxílio academia é de R$ 80,00 por mês, pago junto com o salário."` citando `auxilio-academia` — provando que os chunks do documento removido continuam na tabela `chunks`.
- Depois de atualizar `boreal/home-office` para `R$ 200,00`, a pergunta `"Qual o valor do auxílio home office?"` continuou devolvendo `"O auxílio home office é de R$ 150,00..."` (`origin: "exact_cache"`).

## Causa no código (`app/`)

Duas causas combinadas nos dados derivados dos documentos:

1. **Chunks órfãos nunca são removidos:**
   - **`app/assistant/knowledge.py:64-68` (`delete_document`):** remove a linha só em `documents`, sem remover `chunks` (e `app/assistant/db.py:20-29` não define FK com `ON DELETE CASCADE`).
   - **`app/assistant/knowledge.py:78-103` (`reindex`):** itera apenas sobre os documentos ainda presentes em `SELECT ... FROM documents WHERE tenant_id = %s` (`L87`), ignorando qualquer `doc_id` que ficou órfão em `chunks`.
2. **Caches de resposta nunca são invalidados na mudança de base:**
   - **`app/assistant/main.py:104-122` (`publish_document` e `revoke_document`):** chamam `knowledge.reindex(x_tenant_id)`, mas nunca invalidam `answer_cache` nem `semantic_cache` da empresa alterada.
