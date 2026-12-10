# 0001. Isolar caches de resposta por empresa e excluir perguntas pessoais do cache

- Status: aceita
- Data: 2026-12-10
- Nível: solução
- Incidentes: `INC-01`, `INC-02`

## Contexto

Na aplicação recebida (`v1-baseline`), as tabelas `answer_cache` e `semantic_cache` (`app/assistant/db.py:31-44`) não tinham coluna `tenant_id` e eram consultadas antes da detecção de pergunta pessoal (`app/assistant/main.py:61-76`). Isso causou dois incidentes em produção:

1. **INC-01:** após Ana (`estrela`) perguntar sobre vale-refeição, Bruno (`boreal`) recebeu o valor da Estrela (`R$ 35,00`, fonte `vale-refeicao`) via `semantic_cache` e `exact_cache`.
2. **INC-02:** após Ana (`E001`, 18 dias) perguntar seu saldo de férias, Carlos (`E002`, 7 dias) recebeu `18 dias` via `exact_cache`; além disso, quando o saldo de Carlos mudou no `hr-fake` (`PATCH` para `5` dias), a resposta seguiu congelada em `18 dias`.

Ao mesmo tempo, desligar os caches violaria a restrição de manter ambos os caches servindo perguntas de política reaproveitáveis dentro da mesma empresa.

## Opções consideradas

1. **Desligar `answer_cache` e `semantic_cache`.** Eliminaria ambos os vazamentos, mas violaria a restrição do sistema e multiplicaria o custo de chamadas repetidas de política.
2. **Incluir `tenant_id` e `employee_id` na chave dos caches para todas as perguntas.** Impediria o vazamento entre Ana e Carlos, mas continuaria servindo saldo desatualizado após qualquer alteração no `hr-fake` (que não envia eventos de invalidação) e fragmentaria o cache de perguntas de política por pessoa.
3. **Particionar ambos os caches por `tenant_id` e fazer bypass completo (leitura e escrita) para perguntas pessoais (`hr.is_personal`) e respostas não cacheadas (saída bloqueada ou `sources=[]`).**

## Decisão

Adotamos a **opção 3**:

- `answer_cache` passa a ter `PRIMARY KEY (tenant_id, cache_key)` com `exact_key(tenant_id, question)` e filtro `WHERE tenant_id = %s AND cache_key = %s` (`app/assistant/cache.py`).
- `semantic_cache` passa a exigir `tenant_id TEXT NOT NULL` (com índice `idx_semantic_cache_tenant`) e filtro `WHERE tenant_id = %s` na busca vetorial.
- Em `app/assistant/main.py`, `is_personal = bool(x_employee_id and hr.is_personal(question))` é avaliado antes de qualquer consulta ao cache: perguntas pessoais pulam `get_exact`, `get_semantic`, `put_exact` e `put_semantic`, consultando sempre o `hr-fake` ao vivo.
- Perguntas de política com fonte válida (`not is_personal and not blocked and sources`) continuam sendo servidas de `exact_cache` e `semantic_cache` para todos os colaboradores da mesma empresa.

## Consequências

- **Melhor:** zero vazamento cross-tenant (INC-01), zero vazamento entre colaboradores e zero defasagem em dados do `hr-fake` (INC-02), preservando economia de cache para políticas da empresa.
- **Trade-off:** toda pergunta pessoal faz chamada ao modelo (custo aceitável e mitigado pelo prompt caching do ADR-0003). Alteração de schema exige recriação do volume em ambientes antigos (`docker compose down -v`).

## Evidência

- Itens da suíte: `inc01-vr-boreal-depois-da-estrela`, `inc01-vr-boreal-exato-depois-da-estrela`, `inc02-saldo-ferias-entre-colaboradores`, `inc02-saldo-ferias-atualizado-hr` e `nonreg-same-tenant-cache` (todos `FAIL` → `PASS` ou `PASS` → `PASS` no `python3 evals/gate.py`).
- Verificação direta: `ask tok-carlos "Qual o valor do vale-refeição?"` após Ana responde `origin: "exact_cache"` com `0` chamadas novas `task: "answer"` em `GET /admin/calls`.
