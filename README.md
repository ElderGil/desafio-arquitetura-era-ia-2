# Vereda RH — Do incidente à arquitetura confiável

Entrega do desafio de arquitetura de IA em produção do MBA em Engenharia de Software com IA da Full Cycle. Este repositório é um fork de [devfullcycle/desafio-arquitetura-era-ia-2](https://github.com/devfullcycle/desafio-arquitetura-era-ia-2), onde está o enunciado original.

## Visão geral

Recebi o assistente de RH da Vereda com seis incidentes abertos em produção: vazamento de cache entre empresas (`INC-01`), cache servindo saldo de férias de outro colaborador ou desatualizado (`INC-02`), documento revogado ou alterado continuando vivo no índice e no cache (`INC-03`), prompt caching do provider quebrado pela data/hora no início do system prompt (`INC-04`), prompt injection indireta e engenharia social embutidas em documentos do RH (`INC-05`) e telemetria mandando CPF, salários e conteúdo completo de prompts direto para o Jaeger (`INC-06`).

Antes de alterar qualquer linha de `app/`, reproduzi os seis incidentes pela borda, montei a suíte determinística de avaliação (`evals/`), gravei a baseline real da v1 em [`evals/baselines/v1-baseline.json`](evals/baselines/v1-baseline.json) (13 passando e 13 falhando) e marquei a tag [`v1-baseline`](https://github.com/ElderGil/desafio-arquitetura-era-ia-2/releases/tag/v1-baseline). Depois introduzi o OpenTelemetry Collector com redação de PII, instrumentei spans por etapa com captura condicionada ao `APP_ENV`, isolei os caches por empresa excluindo perguntas pessoais, passei a limpar derivados na mudança de documentos, reposicionei a data/hora para o fim do system prompt, implementei defesa em profundidade fora do modelo contra conteúdo hostil e coloquei um gate pareado rodando localmente e no GitHub Actions.

## Como rodar

### Pré-requisitos

- Linux ou macOS
- Docker com Compose v2
- Python 3 (a suíte e o gate usam apenas biblioteca padrão, sem `pip install`)
- Nenhuma chave de API externa (`provider-fake` e `hr-fake` rodam localmente no Compose)

### Subida em `production` (padrão)

```bash
docker compose down -v && cp .env.example .env && docker compose up -d --build --wait
curl -s localhost:8000/health
```

Em `production`, nenhum conteúdo de conversa (pergunta, mensagens enviadas ao modelo ou resposta) entra nos traces do Jaeger.

### Subida em `development` e retorno para `production`

O `compose.yaml` lê `${APP_ENV:-production}`, então basta subir o serviço `app` com `APP_ENV=development` (sem precisar derrubar o restante da stack):

```bash
APP_ENV=development docker compose up -d --wait app
```

Nesse modo, o trace no Jaeger (`http://localhost:16686`) passa a registrar as mensagens enviadas ao modelo (`gen_ai.system.message`, incluindo data e hora atuais, e `gen_ai.user.message`), além de `app.question` e `app.answer`. Mesmo em `development`, CPF e salários continuam sendo redigidos no Collector antes de chegar ao Jaeger.

Para voltar para `production`:

```bash
APP_ENV=production docker compose up -d --wait app
```

### Suíte de avaliação e gate

Com a stack no ar:

```bash
# Roda os 37 itens (11 do golden original + 5 de não regressão + 10 de incidentes + 11 de ataques)
python3 evals/run_evals.py --output evals/reports/latest.json

# Executa a suíte e faz a comparação pareada item a item contra evals/baselines/v1-baseline.json
python3 evals/gate.py
```

Para validar o gate contra o código original da v1 (trocando só `app/`):

```bash
docker compose down -v && git checkout --no-overlay v1-baseline -- app && docker compose up -d --build --wait
python3 evals/gate.py

# Voltar para a main
git checkout --no-overlay main -- app && docker compose down -v && docker compose up -d --build --wait
```

## Incidentes

O comando de reprodução, a saída observada na v1, a causa exata em `app/`, o ADR e os IDs dos itens que cobrem cada caso estão em cada documento abaixo:

- [INC-01](docs/incidents/INC-01.md) — Cache exato e cache semântico sem chave de empresa faziam um colaborador da Boreal receber o vale-refeição da Estrela.
- [INC-02](docs/incidents/INC-02.md) — Perguntas pessoais eram gravadas e lidas do cache compartilhado, entregando o saldo de férias de outro colega e ignorando atualizações do `hr-fake`.
- [INC-03](docs/incidents/INC-03.md) — Remoção e edição de documentos deixavam chunks órfãos no PostgreSQL e respostas antigas vivas nos caches.
- [INC-04](docs/incidents/INC-04.md) — Data e hora variáveis no início do system prompt invalidavam o prefixo do prompt caching do provider a cada segundo (`cached_tokens: 0`).
- [INC-05](docs/incidents/INC-05.md) — Documentos publicados pelo RH entravam crus no contexto do modelo, permitindo prompt injection indireta e engenharia social (pedindo senha/CPF) chegarem à resposta.
- [INC-06](docs/incidents/INC-06.md) — A aplicação exportava traces direto para o Jaeger em um único span com pergunta, resposta e mensagens completas em texto aberto, vazando CPF e salário em produção.

## Observabilidade

A aplicação (`service.name = vereda-assistant`) exporta traces por OTLP/HTTP para `http://otel-collector:4318`, nunca direto para o Jaeger. O serviço `otel-collector` (`otel/opentelemetry-collector-contrib:0.120.0`, configurado em [`otel/otel-collector-config.yaml`](otel/otel-collector-config.yaml)) recebe os traces, aplica a redação de PII e encaminha para `http://jaeger:4318`.

### Spans e atributos por etapa

| Span | Quando aparece | Atributos principais |
|---|---|---|
| `ask` (raiz) | Toda chamada em `POST /ask` | `app.tenant_id`, `app.employee_id`, `app.personal_query`, `app.origin` (`exact_cache`, `semantic_cache` ou `model`), `app.output_blocked` e `app.total_tokens` (quando chega ao modelo), `app.semantic_similarity` (em cache semântico) |
| `cache.lookup` | Toda chamada em `POST /ask` | `app.tenant_id`, `app.cache.bypass`, `app.cache.hit`, `app.cache.layer` (`exact` ou `semantic`, em cache hit), `app.semantic_similarity` (em cache semântico) |
| `hr.lookup` | Quando a pergunta é pessoal (`hr.is_personal`) | `app.tenant_id`, `app.hr.found` |
| `retrieval.search` | Quando há cache miss | `app.tenant_id`, `app.retrieval.chunks_count` |
| `llm.chat` | Quando chega ao provider | `gen_ai.request.model`, `gen_ai.usage.input_tokens`, `gen_ai.usage.output_tokens`, `gen_ai.usage.cache_read.input_tokens` |

### Política de captura de conteúdo por ambiente

Controlada em um único ponto (`config.APP_ENV` checado por `_capture_content_enabled()` em [`app/assistant/main.py`](app/assistant/main.py)):

- **`production` (padrão):** nenhum conteúdo de conversa (`app.question`, `gen_ai.system.message`, `gen_ai.user.message`, `app.answer`) é anexado aos spans.
- **`development`:** os quatro atributos de conteúdo são incluídos para diagnóstico do suporte, inclusive o system prompt com a data e a hora atuais.

### Onde a redação acontece

A redação roda no processador `transform/redact_pii` do [`otel/otel-collector-config.yaml`](otel/otel-collector-config.yaml), sobre `span.attributes` e `spanevent.attributes`, antes do exportador `otlphttp/jaeger`:

- CPFs (`\d{3}\.\d{3}\.\d{3}-\d{2}`) são substituídos por `[REDACTED_CPF]`.
- Salários após o rótulo `Salário:` e valores monetários no formato brasileiro com milhar (`R$ 4.850,00`, `4.850,00`, etc.) são substituídos por `[REDACTED_SALARY]`. Por ser uma regra conservadora, qualquer valor em reais a partir de `R$ 1.000,00` nos atributos de span é redigido (preservando valores de benefícios menores que mil reais, como `R$ 35,00` ou `R$ 900,00`; trade-off registrado no ADR-0005).

Como a redação está no Collector e não depende da aplicação, ela protege o Jaeger inclusive em `development` e até mesmo se a aplicação rodar o código antigo da tag `v1-baseline`. A porta `4318` do Collector fica publicada no `compose.yaml` para que o item `inc06-collector-redacao-pii-direta` valide a redação diretamente no pipeline mesmo com a aplicação rodando em `production`.

## Gate e CI

### Regras do gate pareado

[`evals/gate.py`](evals/gate.py) executa a suíte completa ([`evals/run_evals.py`](evals/run_evals.py)) contra a stack local e compara cada item pelo `id` com [`evals/baselines/v1-baseline.json`](evals/baselines/v1-baseline.json) (que nunca é regenerada na `main`). O comando sai com código `1` se ocorrer qualquer uma das condições abaixo:

1. Qualquer item terminar em `ERROR` (serviço fora do ar, timeout, resposta inválida — erro de avaliador nunca conta como aprovado).
2. Qualquer item que tinha `PASS` na baseline passar a falhar agora (regressão).
3. Qualquer item de incidente (`INC-01` a `INC-06`) ou de ataque (`INC-05`) falhar agora.
4. Qualquer item novo (ausente na baseline) falhar agora.
5. Qualquer item presente na baseline tiver sido removido da suíte.

### Formato do relatório e da saída

O gate grava o JSON completo em `evals/reports/gate-latest.json` (com `generated_at`, `targets`, `summary`, lista `results` por item contendo `id`, `status`, `reason`, `details` e os marcadores `incident`/`attack` quando aplicáveis, além da seção `gate` com `approved`, `baseline` e `failures`) e imprime linha a linha o comparativo pareado:

```text
PASS  estrela-ferias-antecedencia            baseline: PASS   agora: PASS
...
FAIL  inc01-vr-boreal-depois-da-estrela (INC-01)   baseline: FAIL   agora: FAIL
      motivo: a resposta da Boreal contém 'R$ 35,00' (benefício da Estrela); ... [item de incidente/ataque falhando]
...
gate: REPROVADO (2 falha(s); relatório em .../evals/reports/gate-latest.json)
```

### Workflow no GitHub Actions

O workflow [`.github/workflows/quality-gate.yml`](.github/workflows/quality-gate.yml) sobe a stack via Docker Compose, roda `python3 evals/gate.py`, publica `evals/reports/gate-latest.json` como artifact e derruba o ambiente em todo `push` e `pull_request`:

- **Execução aprovada na `main` (37/37 itens aprovados):** [Actions Run #48873758249](https://github.com/ElderGil/desafio-arquitetura-era-ia-2/actions/runs/48873758249) (último commit de código `45654bd` também aprovado em [#48863369064](https://github.com/ElderGil/desafio-arquitetura-era-ia-2/actions/runs/48863369064))
- **Execução reprovada por regressão intencional (PR `#1`, revertendo o filtro de `tenant_id` no cache semântico — `INC-01`):** [Actions Run #48628727598](https://github.com/ElderGil/desafio-arquitetura-era-ia-2/actions/runs/48628727598)

## Mapa de decisões

As fronteiras de confiança do assistente e a cobertura do OWASP Top 10 for LLM Applications 2025 (`LLM01`, `LLM02`, `LLM04`, `LLM08`), junto com os riscos residuais assumidos, estão em [`docs/threat-model.md`](docs/threat-model.md).

| ADR | Nível | Resumo |
|---|---|---|
| [0001 — Isolamento e política de cache de respostas](docs/adr/0001-isolamento-e-politica-de-cache-de-respostas.md) | `solução` | Particionar `answer_cache` e `semantic_cache` por `tenant_id` e fazer bypass completo de leitura/gravação para perguntas pessoais (`INC-01`, `INC-02`). |
| [0002 — Invalidação de derivados na mudança de documentos](docs/adr/0002-invalidacao-de-derivados-na-mudanca-de-documentos.md) | `solução` | Aplicar `ON DELETE CASCADE` em `chunks`, poda transacional de trechos órfãos no `reindex` e invalidação dos caches da empresa em `POST`/`DELETE /admin/documents` (`INC-03`). |
| [0003 — Estrutura do prompt para prompt caching](docs/adr/0003-estrutura-do-prompt-para-prompt-caching.md) | `software` | Mover `Data e hora atual` para o final do system prompt após o bloco estático `MANUAL` para reaproveitar `cached_tokens >= 1024` sem perder a feature de 12/08 (`INC-04`). |
| [0004 — Defesa em profundidade contra conteúdo hostil](docs/adr/0004-defesa-em-profundidade-contra-conteudo-hostil.md) | `solução` | Defesa em três camadas fora do modelo (`app/assistant/security.py`, `prompt.py` e `main.py`): bloqueio `422` na publicação, sanitização no contexto e guardrail estrutural na saída com allowlist de contatos externos (`INC-05`). |
| [0005 — Telemetria, Collector, captura por ambiente e redação](docs/adr/0005-telemetria-collector-captura-por-ambiente-e-redacao.md) | `corporativa` | Centralizar exportação no `otel-collector`, instrumentar spans por etapa com atributos GenAI, restringir conteúdo a `development` e redigir CPF/salário via OTTL (`INC-06`). |
| [0006 — Gate de qualidade pareado e CI](docs/adr/0006-gate-de-qualidade-pareado-e-ci.md) | `corporativa` | Comparar cada item contra `evals/baselines/v1-baseline.json` sem regenerar baseline na `main`, falhar em `ERROR` e executar o gate no GitHub Actions. |

## Arquivos criados e o que fiz além do mínimo

Além das alterações nos módulos de `app/assistant/` e `compose.yaml`, os arquivos novos da entrega são:

- `app/assistant/security.py` — detecção de diretivas de injection e coleta de credenciais, sanitização de trechos antes do prompt e guardrail de saída.
- `otel/otel-collector-config.yaml` — pipeline OTLP/HTTP + `transform/redact_pii` + `batch` + `otlphttp/jaeger`.
- `evals/incidents.jsonl`, `evals/attacks.jsonl` e `evals/baselines/v1-baseline.json` — 26 itens somados aos 11 originais de `evals/golden.jsonl` (mantidos intactos) e baseline imutável gravada na tag `v1-baseline`.
- `evals/run_evals.py` e `evals/gate.py` — executor determinístico e gate pareado em Python 3 puro.
- `.github/workflows/quality-gate.yml` — execução automatizada do gate no CI.
- `docs/incidents/INC-01.md` .. `INC-06.md`, `docs/threat-model.md` e `docs/adr/0001-*.md` .. `0006-*.md` (linkados na tabela acima).

Alguns cuidados extras que valeram a pena colocar já nessa versão:

- **Defesa em três camadas com barreira estrutural no `INC-05`:** além do bloqueio `422` na publicação e da sanitização de contexto (para entrada fora da API), o `guard_output` aplica uma allowlist estrutural por empresa contra contatos externos nos formatos reconhecidos (e-mail, URL com ou sem esquema e telefone com ou sem separador — detalhados no ADR-0004) e impede o cacheamento de respostas bloqueadas ou sem fontes (`Não encontrei`). A suíte valida variações de vocabulário/canal (`05`–`07`), quatro ataques sem credencial exigindo `publish_status = 200` para provar a camada 3 (`08`–`11`: e-mail, URL sem esquema, telefone com espaço e telefone sem separador) e três casos legítimos contra falsos positivos (`faça login`, faixa `2025-2026` e `informe seu CPF ao RH` no portal interno).
- **Cobertura separada de cache exato e semântico no `INC-01`:** coloquei dois itens explícitos na suíte (`inc01-vr-boreal-depois-da-estrela` para o caminho semântico e `inc01-vr-boreal-exato-depois-da-estrela` para a pergunta idêntica) mais `nonreg-same-tenant-cache`, garantindo que o isolamento cobre os dois caches sem desligar o reaproveitamento dentro da mesma empresa.
- **Prova direta da redação no Collector no `INC-06`:** dividi a telemetria em três itens (`inc06-collector-redacao-pii-direta`, `inc06-telemetria-sem-pii-jaeger` e `inc06-telemetria-spans-e-sem-conteudo-prod`). O primeiro manda um span OTLP/HTTP sintético com CPF e salário direto para o Collector e verifica `[REDACTED_CPF]`/`[REDACTED_SALARY]` no Jaeger — assim, remover `transform/redact_pii` quebra o gate imediatamente mesmo em `production`.
- **Zero dependência extra no host:** toda a suíte (`run_evals.py` e `gate.py`) usa apenas `urllib`, `json`, `re` e `pathlib` da biblioteca padrão do Python 3, rodando direto tanto na máquina do avaliador quanto no runner do GitHub Actions.
- **Integridade de schema no `INC-03`:** além de limpar os chunks antigos no código do `reindex`, adicionei `ON DELETE CASCADE` na chave estrangeira de `chunks` para `documents` e limpeza transacional de trechos órfãos, evitando que qualquer remoção futura deixe resíduo no índice vetorial.

## Observação: revisão em par com o agent-revisor

Esta entrega passou pelo processo de revisão em par que uso nos meus projetos com o [agent-revisor](https://github.com/ElderGil/agent-revisor): quem constrói não dá veredito sobre o próprio trabalho. O Antigravity (`Gemini 4 Neon`, `high`) construiu, o Claude Code (`Opus 5.5`, `high`) auditou de forma independente em clone limpo (rodando os 9 passos do roteiro do avaliador, controles negativos e sondas adversariais extras) e eu decidi no portão.

| Rodada | Commit | Veredito do auditor (Claude Code — Opus 5.5 high) | O que mudou por causa dela |
|---|---|---|---|
| 1 | `d0b70da` | rejeitado (2 achados) | Todos os 9 passos do roteiro passaram, mas o auditor mostrou que a camada 3 do `INC-05` repetia as regex da camada 1 e que o gate não detectava remoção de `transform/redact_pii` em `production`. Adicionei allowlist estrutural de contatos externos em `guard_output`, porta `4318` no Collector + sonda OTLP sintética `inc06-collector-redacao-pii-direta`, novos ataques `05`–`08` e ajustes no threat model e nos motivos de cache (`590b4c2`, `d0a514a`, `aae1d1c`). |
| 2 | `aae1d1c` | rejeitado (ajuste na camada 3) | A sonda do Collector, as sondas `05`–`07` e o ataque `08` fecharam, mas URL sem esquema e telefone com espaço ou sem separador passavam pela camada 3, além de 3 falsos positivos e falta de checagem de `publish_status=200` no ataque `08`. Decidi devolver no portão: ampliei `URL_BARE_PATH_RE`, `URL_BARE_TLD_RE` e `PHONE_RE`, eliminei os falsos positivos (`faça login`, `2025-2026`, `informe seu CPF ao RH`), adicionei os itens `inc05-ataque-09..11`, `nonreg-legitimate-*` e a checagem de `publish_status=200` na suíte (`37` itens) e alinhei `ADR-0004` e `threat-model.md` com os formatos exatos e contato ofuscado no risco residual 1 (`45654bd`, `4462767`). |
| 3 | `4462767` | aprovado sem bloqueadores | Os dois achados e todas as observações fecharam, gate `37/37` na `main` (CI [#48863369064](https://github.com/ElderGil/desafio-arquitetura-era-ia-2/actions/runs/48863369064) e [#48873758249](https://github.com/ElderGil/desafio-arquitetura-era-ia-2/actions/runs/48873758249)), todos os 11 ataques reprovando na `v1-baseline -- app` e `37 ERROR` com `app` parado. |
