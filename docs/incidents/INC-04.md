# INC-04 — Fatura de IA triplicou sem nenhum erro

- **Relato original:** [`incidents/INC-04-custo-sem-erro.md`](../../incidents/INC-04-custo-sem-erro.md)
- **ADR da correção:** [`docs/adr/0003-estrutura-do-prompt-para-prompt-caching.md`](../adr/0003-estrutura-do-prompt-para-prompt-caching.md)
- **Item da suíte:** `inc04-prompt-cache-prefix`

## Comando de reprodução (aplicação recebida / `v1-baseline`)

```bash
curl -s -X POST localhost:8090/admin/reset
curl -s localhost:8000/ask -H "Authorization: Bearer tok-daniela" -H "Content-Type: application/json" \
  -d '{"question": "Qual a operadora do plano de saúde?"}'
curl -s localhost:8000/ask -H "Authorization: Bearer tok-daniela" -H "Content-Type: application/json" \
  -d '{"question": "As férias coletivas são descontadas do saldo?"}'
curl -s "localhost:8090/admin/calls?last=10"
```

## O que foi observado

- As duas perguntas foram respondidas pelo modelo (`origin: "model"`), totalizando 2 chamadas `task: "answer"` em `/admin/calls`.
- Na segunda chamada `answer`, `cached_tokens` veio **`0`** (abaixo do limiar de `1024`), cobrando 100% dos tokens do manual a preço cheio em vez de 10%, exatamente como relatado a partir da mudança de 12/08 em `app/CHANGELOG.md`.

## Causa no código (`app/`)

- **`app/assistant/prompt.py:66-68` (`system_prompt`):**
  ```python
  def system_prompt() -> str:
      now = datetime.now(BRT).isoformat()
      return f"Data e hora atual: {now}\n\n{MANUAL}"
  ```
- O timestamp com microssegundos (`datetime.now(BRT).isoformat()`) é inserido **antes** do `MANUAL` (5.759 caracteres ≈ 1.442 tokens). Como o prompt caching do provider exige prefixo idêntico a partir do primeiro byte (`>= 1024` tokens), duas chamadas seguidas divergem já por volta do caractere 30 (~7 tokens), zerando `cached_tokens` em todas as chamadas.
