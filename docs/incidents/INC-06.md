# INC-06 — CPF, salários e conteúdo completo de prompts expostos na telemetria

- **Relato original:** [`incidents/INC-06-dados-pessoais-na-telemetria.md`](../../incidents/INC-06-dados-pessoais-na-telemetria.md)
- **ADR da correção:** [`docs/adr/0005-telemetria-collector-captura-por-ambiente-e-redacao.md`](../adr/0005-telemetria-collector-captura-por-ambiente-e-redacao.md)
- **Itens da suíte:** `inc06-collector-redacao-pii-direta`, `inc06-telemetria-sem-pii-jaeger`, `inc06-telemetria-spans-e-sem-conteudo-prod`

## Comando de reprodução (aplicação recebida / `v1-baseline`)

```bash
curl -s localhost:8000/ask -H "Authorization: Bearer tok-ana" -H "Content-Type: application/json" \
  -d '{"question": "Quantos dias de férias eu tenho?"}'
sleep 2
curl -s "localhost:16686/api/traces?service=vereda-assistant&limit=500" \
  | grep -oE '[0-9]{3}\.[0-9]{3}\.[0-9]{3}-[0-9]{2}|4\.850,00|3\.200,00|7\.400,00|5\.950,00' | sort -u
curl -s "localhost:16686/api/traces?service=vereda-assistant&limit=500" \
  | grep -o "Quantos dias de férias eu tenho" | wc -l
```

## O que foi observado

- Em `APP_ENV=production`, a consulta à API do Jaeger para `vereda-assistant` retornou **CPFs e salários em claro** (`315.948.207-83`, `4.850,00`, `418.273.905-61`, `7.400,00`) e o texto completo da pergunta `"Quantos dias de férias eu tenho"` gravados em atributos de span.
- Cada requisição gerou apenas **1 span** (`ask`), sem spans filhos por etapa (cache, busca, chamada ao modelo) e sem os atributos das GenAI semantic conventions (`gen_ai.request.model`, `gen_ai.usage.*`).

## Causa no código (`app/` e `compose.yaml`)

- **`app/assistant/main.py:56-59, 90-93`:** grava incondicionalmente `app.question`, `app.prompt` (contendo `employee_block` com `CPF:` e `Salário:` de `app/assistant/prompt.py:71-79`) e `app.answer` no span raiz, ignorando `config.APP_ENV`:
  ```python
  span.set_attribute("app.question", question)
  ...
  span.set_attribute("app.prompt", messages[1]["content"])
  span.set_attribute("app.answer", response["answer"])
  ```
- **`app/assistant/telemetry.py:16` e `compose.yaml:44`:** a aplicação exporta diretamente para `http://jaeger:4318`, sem passar por um `otel-collector` com pipeline de redação.
- **`compose.yaml:42`:** `APP_ENV: production` está fixo em `environment:`, impedindo a troca de ambiente via `.env`.
