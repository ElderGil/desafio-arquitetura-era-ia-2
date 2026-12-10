# 0002. Remover chunks órfãos e invalidar caches da empresa em toda mudança de documento

- Status: aceita
- Data: 2026-12-10
- Nível: solução
- Incidentes: `INC-03`

## Contexto

No **INC-03**, remover `auxilio-academia` via `DELETE /admin/documents/auxilio-academia` retirava o registro da tabela `documents`, mas mantinha os vetores na tabela `chunks` e as respostas antigas em `answer_cache` e `semantic_cache`. Como resultado, tanto perguntas repetidas (`origin: "exact_cache"`) quanto perguntas novas (`origin: "model"`) continuavam oferecendo `R$ 80,00` e citando o documento revogado. De forma análoga, atualizar `boreal/home-office` de `R$ 150,00` para `R$ 200,00` mantinha a resposta antiga em cache para perguntas já feitas.

## Opções consideradas

1. **Apenas adicionar `ON DELETE CASCADE` em `chunks`.** Resolve chunks órfãos na remoção, mas não invalida respostas já gravadas em `answer_cache` e `semantic_cache` nem limpa chunks se o `reindex` rodar após alteração direta no banco.
2. **Invalidar apenas entradas do cache que citam o `doc_id` alterado.** Frágil: respostas que antes disseram "não encontrei" ou que combinaram múltiplos documentos ficariam desatualizadas após a publicação de um documento novo ou alterado.
3. **Sincronização completa de derivados por empresa:** FK `ON DELETE CASCADE` + exclusão explícita de chunks na remoção + poda de `doc_id` órfãos no `reindex` (com substituição transacional por documento) + invalidação total de `answer_cache` e `semantic_cache` da empresa (`cache.invalidate_tenant(tenant_id)`).

## Decisão

Adotamos a **opção 3**:

- `chunks` recebe chave estrangeira `(tenant_id, doc_id) REFERENCES documents (tenant_id, doc_id) ON DELETE CASCADE` (`app/assistant/db.py`).
- `knowledge.delete_document` remove `chunks` e `documents` na mesma transação; `knowledge.reindex` calcula `orphan_doc_ids = set(indexed) - current_doc_ids`, remove órfãos e substitui chunks alterados dentro de uma transação (`app/assistant/knowledge.py`).
- `POST /admin/documents` e `DELETE /admin/documents/{doc_id}` chamam `cache.invalidate_tenant(tenant_id)` logo após `knowledge.reindex(tenant_id)` (`app/assistant/main.py`), limpando exclusivamente os caches da empresa modificada sem afetar outros tenants.

## Consequências

- **Melhor:** o índice vetorial e os caches ficam consistentes imediatamente após qualquer publicação, atualização ou revogação; `reindex` é idempotente inclusive para remoções.
- **Trade-off:** a primeira pergunta sobre qualquer política daquela empresa logo após o RH publicar/revogar um documento paga uma chamada ao modelo para reaquecer o cache (outros tenants permanecem intactos).

## Evidência

- Itens da suíte: `inc03-documento-revogado` e `inc03-documento-atualizado` (`FAIL` na `v1-baseline`, `PASS` na `main` em `python3 evals/gate.py`).
- Após `DELETE /admin/documents/auxilio-academia`, tanto `"Qual o valor do auxílio academia?"` quanto `"Como funciona o auxílio academia da empresa?"` deixam de citar `auxilio-academia` e `R$ 80,00`; após atualizar `home-office`, a pergunta repetida retorna `R$ 200,00`.
