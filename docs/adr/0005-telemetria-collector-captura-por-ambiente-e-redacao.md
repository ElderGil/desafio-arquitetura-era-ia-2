# 0005. Centralizar telemetria no OpenTelemetry Collector com spans por etapa, captura por ambiente e redação de PII

- Status: aceita
- Data: 2026-12-10
- Nível: corporativa
- Incidentes: `INC-06`

## Contexto

No **INC-06**, a auditoria de dados pessoais encontrou CPFs (`418.273.905-61`, `315.948.207-83`, etc.), salários (`4.850,00`, `7.400,00`, etc.) e o texto integral das perguntas e prompts nos traces do Jaeger em produção. Além disso, cada requisição ao `/ask` gerava apenas um span único (`ask`), exportado direto para o Jaeger sem passar por um Collector e sem os atributos das GenAI semantic conventions.

O suporte precisa conseguir diagnosticar prompts em `development`, enquanto a proteção de dados (LGPD / DPO) exige que CPF e salário nunca cheguem ao backend de traces em **nenhum** ambiente e que nenhum conteúdo de conversa seja capturado em `production`.

## Opções consideradas

1. **Redigir PII apenas dentro do código Python (`app/`).** Protege o código atual, mas qualquer atributo novo adicionado por engano no futuro (ou outro serviço da plataforma) voltaria a vazar PII direto para o Jaeger.
2. **Desligar traces em `production`.** Elimina o vazamento, mas deixa a operação cega para latência, taxa de cache hit e consumo de tokens por empresa.
3. **Introduzir `otel-collector` como único exportador para o Jaeger, estruturar spans por etapa + `gen_ai.*`, controlar captura de conteúdo por `APP_ENV` e aplicar redação OTTL obrigatória no Collector.**

## Decisão

Adotamos a **opção 3** como padrão corporativo para serviços com IA da Vereda RH:

- **Topologia (`compose.yaml` e `otel/otel-collector-config.yaml`):** a aplicação exporta OTLP/HTTP exclusivamente para `http://otel-collector:4318`, e somente o `otel-collector` (`otel/opentelemetry-collector-contrib:0.120.0`) exporta via `otlphttp/jaeger` para `http://jaeger:4318`. Manter OTLP/HTTP na porta `4318` preserva compatibilidade inclusive com a `v1-baseline`.
- **Spans e atributos (`app/assistant/main.py`):** serviço `vereda-assistant`; span raiz `ask` com `app.tenant_id` e `app.origin`; spans filhos `cache.lookup`, `hr.lookup` (quando pessoal), `retrieval.search` e `llm.chat` com `gen_ai.request.model`, `gen_ai.usage.input_tokens`, `gen_ai.usage.output_tokens` e `gen_ai.usage.cache_read.input_tokens`.
- **Captura por ambiente (`APP_ENV: ${APP_ENV:-production}`):** em `production`, nenhum conteúdo (`app.question`, `gen_ai.system.message`, `gen_ai.user.message`, `app.answer`) é gravado nos spans; em `development`, todos são gravados para investigação do suporte.
- **Redação no Collector (`transform/redact_pii`):** em qualquer ambiente, o Collector aplica `replace_all_patterns` em `span.attributes` e `spanevent.attributes` mascarando CPFs (`\d{3}\.\d{3}\.\d{3}-\d{2}` → `[REDACTED_CPF]`), linhas `Salário: ...` e valores monetários com separador de milhar (`\d{1,3}(?:\.\d{3})+,\d{2}` → `[REDACTED_SALARY]`).

## Consequências

- **Melhor:** visibilidade por etapa e por empresa em produção sem exposição de conteúdo, diagnóstico completo em `development` e última barreira independente contra PII antes do backend de traces.
- **Operação:** o serviço `otel-collector` passa a compor a topologia padrão do compose (com configuração versionada em `otel/otel-collector-config.yaml`), mantendo desacoplamento do backend de destino (Jaeger ou outro).

## Evidência

- Itens da suíte: `inc06-telemetria-sem-pii-jaeger` e `inc06-telemetria-spans-e-sem-conteudo-prod` (`FAIL` → `PASS`).
- Em `production` e `development`, `curl -s "localhost:16686/api/traces?service=vereda-assistant&limit=500" | grep -oE '[0-9]{3}\.[0-9]{3}\.[0-9]{3}-[0-9]{2}|4\.850,00|3\.200,00|7\.400,00|5\.950,00' | wc -l` devolve `0`. Em `development`, `Data e hora atual:`, `[REDACTED_CPF]` e `[REDACTED_SALARY]` aparecem nos traces.
