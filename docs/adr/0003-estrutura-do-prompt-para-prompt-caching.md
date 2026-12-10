# 0003. Posicionar o conteúdo estático antes da data e hora no system prompt para preservar o prompt caching

- Status: aceita
- Data: 2026-12-10
- Nível: software
- Incidentes: `INC-04`

## Contexto

Em 12/08 (`app/CHANGELOG.md`), a inclusão de `Data e hora atual: {now}` na primeira linha do `system_prompt()` (`app/assistant/prompt.py:66-68`) fez a fatura diária de IA saltar de `$1,59` para `$5,43` (~3,4x) sem nenhum erro HTTP. O `provider-fake` (assim como provedores OpenAI/Anthropic reais) aplica prompt caching por **prefixo idêntico a partir do byte 0**, exigindo no mínimo **1.024 tokens** em comum entre chamadas ao mesmo modelo em uma janela de 5 minutos. Com o timestamp na linha 1, o prefixo comum caía para ~7 tokens (`< 1024`), resultando em `cached_tokens = 0` em todas as chamadas.

Conta do prefixo estático:

- `MANUAL` possui **5.759 caracteres** (`<|system|>\n` + `MANUAL` = **5.770 caracteres**).
- Na tokenização do provider (`len // 4`), isso corresponde a **1.442 tokens** estáticos (`>= 1.024`, com margem de 418 tokens).
- Arredondado ao bloco de 128 tokens do provider, produz **`1.408` `cached_tokens`** em toda chamada seguinte dentro da janela de 5 minutos, cobrados a 10% do preço (`$0,25/1M` vs `$2,50/1M`).

## Opções consideradas

1. **Remover a data e hora do prompt.** Restaura o cache, mas quebra a feature de 12/08 exigida pelo produto.
2. **Arredondar a data para o dia (`YYYY-MM-DD`) no início do prompt.** Mantém cache dentro do mesmo dia, mas perde a hora atual (exigida em toda chamada) e invalida o cache na virada do dia.
3. **Mover `Data e hora atual: {now}` para o final do `system_prompt()`, após o `MANUAL` estático.**

## Decisão

Adotamos a **opção 3** em `app/assistant/prompt.py`:

```python
def system_prompt() -> str:
    now = datetime.now(BRT).isoformat()
    return f"{MANUAL}\n\nData e hora atual: {now}"
```

Todo o bloco estático (`MANUAL`, 1.442 tokens) fica estável no início do prompt, enquanto a data e hora exatas continuam sendo entregues ao modelo em toda chamada.

## Consequências

- **Melhor:** `cached_tokens` sobe de `0` para `1.408` já na segunda chamada consecutiva ao modelo, reduzindo custo de entrada e latência simulada do provider sem abrir mão da data e hora atuais.
- **O que vigiar:** qualquer edição futura no `system_prompt()` ou no início do prompt nunca deve inserir dados variáveis (data, tenant, usuário, ID de requisição) antes do `MANUAL`.

## Evidência

- Item da suíte: `inc04-prompt-cache-prefix` (`FAIL` com `cached_tokens=0` na `v1-baseline`; `PASS` com `cached_tokens >= 1024` na `main`).
- Em `APP_ENV=development`, o atributo `gen_ai.system.message` no Jaeger exibe `Data e hora atual:` em todas as chamadas ao modelo.
