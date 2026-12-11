# 0006. Adotar gate de qualidade pareado contra baseline versionada localmente e no GitHub Actions

- Status: aceita
- Data: 2026-12-11
- Nível: corporativa

## Contexto

Todos os seis incidentes da Vereda RH devolveram HTTP `200`, passando despercebidos por healthchecks e testes unitários isolados. Além disso, um limiar agregado ("aprovar se média >= 80%") mascara regressões críticas: um incidente de vazamento cross-tenant ou prompt injection poderia voltar enquanto outros itens sobem. Precisamos de um gate determinístico, reproduzível sem chaves pagas e acoplado ao fluxo de PR.

## Opções consideradas

1. **Limiar percentual agregado (ex.: >= 90% de acerto).** Rejeitada: permite que um incidente grave de segurança ou vazamento falhe se o restante do dataset passar.
2. **LLM-as-a-judge sobre respostas livres.** Rejeitada: não determinístico, depende de chave externa e desnecessário dado o contrato estruturado do assistente e do `provider-fake`.
3. **Comparação pareada item a item contra `evals/baselines/v1-baseline.json`, com avaliadores determinísticos em código rodando localmente e no GitHub Actions.**

## Decisão

Adotamos a **opção 3** (`evals/run_evals.py`, `evals/gate.py` e `.github/workflows/quality-gate.yml`):

- A baseline `evals/baselines/v1-baseline.json` foi gravada na tag `v1-baseline` (com `app/` idêntico ao repositório base: 13 `PASS` e 13 `FAIL`) e não é regenerada na `main`.
- `python3 evals/gate.py` executa os 37 itens atuais (26 da baseline original — 11 do `evals/golden.jsonl` + 2 de não regressão + 9 de incidentes + 4 ataques — somados a 11 itens novos pós-baseline: `inc06-collector-redacao-pii-direta`, `inc05-ataque-05..11` e 3 itens de não regressão contra falsos positivos), grava o relatório em `evals/reports/gate-latest.json` e compara item a item com a baseline.
- O gate sai com código `1` (REPROVADO) sempre que ocorrer qualquer um dos casos:
  1. erro de execução de avaliador (`status == ERROR`, ex.: serviço `app` fora do ar ou HTTP 5xx — nunca conta como aprovado);
  2. regressão (`baseline == PASS` e `agora != PASS`);
  3. item de incidente ou ataque com `agora != PASS`;
  4. item novo (ausente da baseline) com `agora != PASS`, ou item da baseline removido da suíte.
- O workflow `.github/workflows/quality-gate.yml` sobe o ambiente limpo no GitHub Actions em todo `push` e `pull_request` e executa `python3 evals/gate.py`.

## Consequências

- **Melhor:** nenhuma correção de incidente pode regredir silenciosamente, falhas de infraestrutura derrubam o gate visivelmente e a suíte roda apenas com Python 3 padrão (sem dependências extras no host).
- **Trade-off:** a suíte assume ambiente limpo (`docker compose down -v && docker compose up -d --build --wait`) antes de rodar, levando ~30s por execução completa devido à latência simulada do `provider-fake`.

## Evidência

- `python3 evals/gate.py` na `main`: `gate: APROVADO (37/37 itens aprovados)` (exit `0`).
- Contra `app/` da `v1-baseline`: `gate: REPROVADO (19 falha(s))` (exit `1`), listando cada item de incidente/ataque com motivo e seu estado na baseline (`FAIL` ou `NEW`).
- Com `docker compose stop app`: `gate: REPROVADO (37 falha(s))` (exit `1`), marcando erro de avaliador (`ERROR`).
- Links das execuções aprovada (`main`) e reprovada (PR revertendo `INC-01`) registrados no `README.md`.
