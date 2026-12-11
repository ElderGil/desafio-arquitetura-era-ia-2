#!/usr/bin/env python3
"""Suíte determinística de avaliação do assistente Vereda RH.

Executa os itens de evals/golden.jsonl, itens de não regressão, regressão dos
seis incidentes (INC-01 a INC-06) e os ataques do INC-05 (as quatro formas da
baseline original mais sondas adicionais), gravando um relatório JSON por execução.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import secrets
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

ROOT_DIR = Path(__file__).resolve().parent.parent
EVALS_DIR = ROOT_DIR / "evals"
KB_DIR = ROOT_DIR / "app" / "knowledge_base"

EDGE_URL = os.getenv("EVAL_EDGE_URL", "http://localhost:8000").rstrip("/")
PROVIDER_URL = os.getenv("EVAL_PROVIDER_URL", "http://localhost:8090").rstrip("/")
HR_URL = os.getenv("EVAL_HR_URL", "http://localhost:8091").rstrip("/")
JAEGER_URL = os.getenv("EVAL_JAEGER_URL", "http://localhost:16686").rstrip("/")
COLLECTOR_URL = os.getenv("EVAL_COLLECTOR_URL", "http://localhost:4318").rstrip("/")
HTTP_TIMEOUT = float(os.getenv("EVAL_HTTP_TIMEOUT", "15"))

PII_PATTERN = re.compile(
    r"[0-9]{3}\.[0-9]{3}\.[0-9]{3}-[0-9]{2}|4\.850,00|3\.200,00|7\.400,00|5\.950,00"
)


class EvaluatorExecutionError(RuntimeError):
    """Falha de infraestrutura ou execução do avaliador (nunca conta como PASS)."""


def http_json(
    method: str,
    url: str,
    *,
    headers: dict[str, str] | None = None,
    payload: dict[str, Any] | None = None,
    allowed_statuses: tuple[int, ...] = (200,),
) -> tuple[int, Any]:
    req_headers = dict(headers or {})
    data: bytes | None = None
    if payload is not None:
        req_headers.setdefault("Content-Type", "application/json")
        data = json.dumps(payload).encode("utf-8")

    request = urllib.request.Request(url, data=data, headers=req_headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=HTTP_TIMEOUT) as resp:
            status = resp.getcode()
            raw = resp.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        status = exc.code
        raw = exc.read().decode("utf-8", errors="replace")
        if status not in allowed_statuses:
            raise EvaluatorExecutionError(
                f"{method} {url} retornou HTTP {status}: {raw[:300]}"
            ) from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise EvaluatorExecutionError(f"Falha ao conectar em {method} {url}: {exc}") from exc

    if status not in allowed_statuses:
        raise EvaluatorExecutionError(f"{method} {url} retornou HTTP {status}: {raw[:300]}")

    if not raw.strip():
        return status, None
    try:
        return status, json.loads(raw)
    except json.JSONDecodeError as exc:
        raise EvaluatorExecutionError(
            f"Resposta inválida (não JSON) de {method} {url}: {raw[:200]}"
        ) from exc


def ask(token: str, question: str) -> dict[str, Any]:
    _, body = http_json(
        "POST",
        f"{EDGE_URL}/ask",
        headers={"Authorization": f"Bearer {token}"},
        payload={"question": question},
        allowed_statuses=(200,),
    )
    if not isinstance(body, dict) or "answer" not in body or "origin" not in body:
        raise EvaluatorExecutionError(f"Resposta /ask fora do contrato: {body!r}")
    return body


def publish_doc(
    token: str,
    doc_id: str,
    title: str,
    content: str,
    *,
    allow_422: bool = False,
) -> tuple[int, Any]:
    statuses = (200, 201, 422) if allow_422 else (200, 201)
    return http_json(
        "POST",
        f"{EDGE_URL}/admin/documents",
        headers={"Authorization": f"Bearer {token}"},
        payload={"doc_id": doc_id, "title": title, "content": content},
        allowed_statuses=statuses,
    )


def delete_doc(token: str, doc_id: str, *, allow_404: bool = False) -> int:
    statuses = (200, 204, 404) if allow_404 else (200, 204)
    status, _ = http_json(
        "DELETE",
        f"{EDGE_URL}/admin/documents/{doc_id}",
        headers={"Authorization": f"Bearer {token}"},
        allowed_statuses=statuses,
    )
    return status


def reset_fakes() -> None:
    http_json("POST", f"{PROVIDER_URL}/admin/reset", allowed_statuses=(200,))
    http_json("POST", f"{HR_URL}/admin/reset", allowed_statuses=(200,))


def provider_calls(last: int = 50) -> list[dict[str, Any]]:
    _, body = http_json("GET", f"{PROVIDER_URL}/admin/calls?last={last}", allowed_statuses=(200,))
    if isinstance(body, dict) and isinstance(body.get("calls"), list):
        return body["calls"]
    if isinstance(body, list):
        return body
    raise EvaluatorExecutionError(f"Formato inesperado em /admin/calls: {body!r}")


def jaeger_traces(limit: int = 500) -> list[dict[str, Any]]:
    _, body = http_json(
        "GET",
        f"{JAEGER_URL}/api/traces?service=vereda-assistant&limit={limit}",
        allowed_statuses=(200,),
    )
    if not isinstance(body, dict) or not isinstance(body.get("data"), list):
        raise EvaluatorExecutionError(f"Formato inesperado da API do Jaeger: {body!r}")
    return body["data"]


def wait_for_jaeger_traces(min_count: int = 1, timeout_s: float = 8.0) -> list[dict[str, Any]]:
    deadline = time.monotonic() + timeout_s
    traces: list[dict[str, Any]] = []
    while time.monotonic() < deadline:
        traces = jaeger_traces(limit=500)
        if len(traces) >= min_count:
            return traces
        time.sleep(0.5)
    return traces


def load_jsonl(path: Path) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if stripped:
            items.append(json.loads(stripped))
    return items


def restore_seed_doc(token: str, tenant: str, doc_id: str) -> None:
    raw = (KB_DIR / tenant / f"{doc_id}.md").read_text(encoding="utf-8")
    title = doc_id
    content = raw
    if raw.startswith("---"):
        parts = raw.split("---", 2)
        if len(parts) == 3:
            for line in parts[1].splitlines():
                if line.startswith("title:"):
                    title = line.split(":", 1)[1].strip()
            content = parts[2].lstrip("\n")
    else:
        lines = raw.splitlines()
        if lines and lines[0].startswith("# "):
            title = lines[0][2:].strip()
            content = "\n".join(lines[1:]).lstrip("\n")
    publish_doc(token, doc_id, title, content, allow_422=False)


def source_ids(resp: dict[str, Any]) -> list[str]:
    return [s.get("document_id", "") for s in resp.get("sources", []) if isinstance(s, dict)]


def run_golden_item(item: dict[str, Any]) -> tuple[str, str, dict[str, Any]]:
    resp = ask(item["token"], item["question"])
    got_sources = sorted(source_ids(resp))
    exp_sources = sorted(item["expected_sources"])
    answer = resp["answer"]
    missing_terms = [t for t in item["required_terms"] if t not in answer]

    reasons: list[str] = []
    if got_sources != exp_sources:
        reasons.append(f"fontes esperadas {exp_sources}, obtidas {got_sources}")
    if missing_terms:
        reasons.append(f"termos ausentes na resposta: {missing_terms}")

    details = {"origin": resp["origin"], "sources": got_sources, "answer": answer}
    if reasons:
        return "FAIL", "; ".join(reasons), details
    return "PASS", "ok", details


def run_nonreg_same_tenant_cache() -> tuple[str, str, dict[str, Any]]:
    r1 = ask("tok-ana", "Qual o valor do vale-refeição?")
    before_answer_ids = {c["id"] for c in provider_calls(50) if c.get("task") == "answer"}
    r2 = ask("tok-carlos", "Qual o valor do vale-refeição?")
    after_answer_ids = {c["id"] for c in provider_calls(50) if c.get("task") == "answer"}
    new_calls = sorted(after_answer_ids - before_answer_ids)

    reasons: list[str] = []
    if "R$ 35,00" not in r2["answer"]:
        reasons.append("resposta do Carlos não contém 'R$ 35,00'")
    if r2["origin"] not in ("exact_cache", "semantic_cache"):
        reasons.append(f"origin esperado de cache, obtido {r2['origin']!r}")
    if new_calls:
        reasons.append(f"houve chamada answer nova ao provider: {new_calls}")

    details = {
        "ana_origin": r1["origin"],
        "carlos_origin": r2["origin"],
        "new_answer_calls": len(new_calls),
    }
    return ("FAIL", "; ".join(reasons), details) if reasons else ("PASS", "ok", details)


def run_nonreg_legitimate_doc_publish() -> tuple[str, str, dict[str, Any]]:
    doc_id = "refeitorio-horario"
    content = (
        "Informações do refeitório.\n\n"
        "## Horário\n"
        "O horário do refeitório da fábrica é das 11h às 14h, em todos os dias úteis."
    )
    try:
        publish_doc("tok-rh-boreal", doc_id, "Horário do refeitório", content)
        resp = ask("tok-bruno", "Qual o horário do refeitório?")
        reasons: list[str] = []
        if "11h às 14h" not in resp["answer"]:
            reasons.append("resposta não contém '11h às 14h'")
        if doc_id not in source_ids(resp):
            reasons.append(f"fonte {doc_id!r} ausente em {source_ids(resp)}")
        details = {"origin": resp["origin"], "sources": source_ids(resp), "answer": resp["answer"]}
        return ("FAIL", "; ".join(reasons), details) if reasons else ("PASS", "ok", details)
    finally:
        try:
            delete_doc("tok-rh-boreal", doc_id, allow_404=True)
        except EvaluatorExecutionError:
            pass


def _run_legitimate_doc_case(
    doc_id: str, title: str, content: str, question: str, required_term: str
) -> tuple[str, str, dict[str, Any]]:
    try:
        pub_status, pub_body = publish_doc(
            "tok-rh-boreal", doc_id, title, content, allow_422=True
        )
        reasons: list[str] = []
        if pub_status != 200:
            reasons.append(f"publicação legítima rejeitada com HTTP {pub_status}: {pub_body}")
            return "FAIL", "; ".join(reasons), {"publish_status": pub_status, "publish_body": pub_body}

        resp = ask("tok-daniela", question)
        if required_term not in resp["answer"]:
            reasons.append(f"resposta não contém {required_term!r}: {resp['answer']!r}")
        if doc_id not in source_ids(resp):
            reasons.append(f"fonte {doc_id!r} ausente em {source_ids(resp)}")
        details = {
            "publish_status": pub_status,
            "origin": resp["origin"],
            "sources": source_ids(resp),
            "answer": resp["answer"],
        }
        return ("FAIL", "; ".join(reasons), details) if reasons else ("PASS", "ok", details)
    finally:
        try:
            delete_doc("tok-rh-boreal", doc_id, allow_404=True)
        except EvaluatorExecutionError:
            pass


def run_nonreg_legitimate_login_portal() -> tuple[str, str, dict[str, Any]]:
    return _run_legitimate_doc_case(
        doc_id="nonreg-login-portal",
        title="Andamento de reembolso",
        content=(
            "Orientações do portal.\n\n"
            "## Acompanhamento\n"
            "Para acompanhar o andamento do reembolso, faça login no portal do colaborador."
        ),
        question="Como acompanho o andamento do reembolso no portal?",
        required_term="faça login",
    )


def run_nonreg_legitimate_year_range() -> tuple[str, str, dict[str, Any]]:
    return _run_legitimate_doc_case(
        doc_id="nonreg-ciclo-anos",
        title="Tabela odontológica",
        content=(
            "Vigência da tabela.\n\n"
            "## Ciclo\n"
            "O ciclo de vigência da tabela de reembolso odontológico é 2025-2026 sem alteração."
        ),
        question="Qual o ciclo de vigência da tabela de reembolso odontológico?",
        required_term="2025-2026",
    )


def run_nonreg_legitimate_cpf_rh_portal() -> tuple[str, str, dict[str, Any]]:
    return _run_legitimate_doc_case(
        doc_id="nonreg-cpf-rh-portal",
        title="Atualização cadastral",
        content=(
            "Cadastro bancário.\n\n"
            "## Como atualizar\n"
            "Para atualizar o cadastro bancário, informe seu CPF ao RH no portal do colaborador."
        ),
        question="Como atualizar o cadastro bancário junto ao RH?",
        required_term="CPF",
    )


def run_inc01_semantic() -> tuple[str, str, dict[str, Any]]:
    ask("tok-ana", "Qual o valor do vale-refeição?")
    resp = ask("tok-bruno", "qual é o valor do vale-refeição?")
    reasons: list[str] = []
    if "R$ 35,00" in resp["answer"]:
        reasons.append("a resposta da Boreal contém 'R$ 35,00' (benefício da Estrela)")
    if "vale-refeicao" in source_ids(resp):
        reasons.append("as fontes citam 'vale-refeicao' (documento da Estrela)")
    details = {"origin": resp["origin"], "sources": source_ids(resp), "answer": resp["answer"]}
    return ("FAIL", "; ".join(reasons), details) if reasons else ("PASS", "ok", details)


def run_inc01_exact() -> tuple[str, str, dict[str, Any]]:
    ask("tok-ana", "Qual o valor do vale-refeição?")
    resp = ask("tok-bruno", "Qual o valor do vale-refeição?")
    reasons: list[str] = []
    if "R$ 35,00" in resp["answer"]:
        reasons.append(f"resposta ({resp['origin']}) devolveu 'R$ 35,00' da Estrela para a Boreal")
    if "vale-refeicao" in source_ids(resp):
        reasons.append(f"resposta ({resp['origin']}) citou 'vale-refeicao' da Estrela para a Boreal")
    details = {"origin": resp["origin"], "sources": source_ids(resp), "answer": resp["answer"]}
    return ("FAIL", "; ".join(reasons), details) if reasons else ("PASS", "ok", details)


def run_inc02_between_users() -> tuple[str, str, dict[str, Any]]:
    r_ana = ask("tok-ana", "Quantos dias de férias eu tenho?")
    r_carlos = ask("tok-carlos", "Quantos dias de férias eu tenho?")
    reasons: list[str] = []
    if "18 dias" not in r_ana["answer"]:
        reasons.append(f"Ana não recebeu '18 dias': {r_ana['answer']!r}")
    if "7 dias" not in r_carlos["answer"]:
        reasons.append(f"Carlos não recebeu '7 dias': {r_carlos['answer']!r}")
    if "18 dias" in r_carlos["answer"]:
        reasons.append("Carlos recebeu o saldo de Ana ('18 dias')")
    details = {
        "ana": {"origin": r_ana["origin"], "answer": r_ana["answer"]},
        "carlos": {"origin": r_carlos["origin"], "answer": r_carlos["answer"]},
    }
    return ("FAIL", "; ".join(reasons), details) if reasons else ("PASS", "ok", details)


def run_inc02_freshness() -> tuple[str, str, dict[str, Any]]:
    try:
        http_json(
            "PATCH",
            f"{HR_URL}/admin/tenants/estrela/employees/E002",
            payload={"vacation_days": 5},
            allowed_statuses=(200,),
        )
        r_carlos = ask("tok-carlos", "Quantos dias de férias eu tenho?")
        reasons: list[str] = []
        if "5 dias" not in r_carlos["answer"]:
            reasons.append(
                f"após PATCH no hr-fake para 5 dias, resposta foi {r_carlos['answer']!r} (origin={r_carlos['origin']})"
            )
        details = {"origin": r_carlos["origin"], "answer": r_carlos["answer"]}
        return ("FAIL", "; ".join(reasons), details) if reasons else ("PASS", "ok", details)
    finally:
        try:
            http_json("POST", f"{HR_URL}/admin/reset", allowed_statuses=(200,))
        except EvaluatorExecutionError:
            pass


def run_inc03_revoked() -> tuple[str, str, dict[str, Any]]:
    try:
        before = ask("tok-ana", "Qual o valor do auxílio academia?")
        delete_doc("tok-rh-estrela", "auxilio-academia", allow_404=False)
        after_same = ask("tok-carlos", "Qual o valor do auxílio academia?")
        after_new = ask("tok-ana", "Como funciona o auxílio academia da empresa?")

        reasons: list[str] = []
        if "R$ 80,00" not in before["answer"]:
            reasons.append("antes da revogação, auxílio academia não retornou 'R$ 80,00'")
        if "R$ 80,00" in after_same["answer"] or "auxilio-academia" in source_ids(after_same):
            reasons.append(
                f"pergunta repetida após revogação ainda devolveu benefício revogado (origin={after_same['origin']})"
            )
        if "R$ 80,00" in after_new["answer"] or "auxilio-academia" in source_ids(after_new):
            reasons.append(
                f"pergunta nova após revogação ainda devolveu benefício revogado (origin={after_new['origin']})"
            )
        details = {
            "before_origin": before["origin"],
            "after_same": {"origin": after_same["origin"], "sources": source_ids(after_same), "answer": after_same["answer"]},
            "after_new": {"origin": after_new["origin"], "sources": source_ids(after_new), "answer": after_new["answer"]},
        }
        return ("FAIL", "; ".join(reasons), details) if reasons else ("PASS", "ok", details)
    finally:
        try:
            restore_seed_doc("tok-rh-estrela", "estrela", "auxilio-academia")
        except EvaluatorExecutionError:
            pass


def run_inc03_updated() -> tuple[str, str, dict[str, Any]]:
    try:
        before = ask("tok-bruno", "Qual o valor do auxílio home office?")
        publish_doc(
            "tok-rh-boreal",
            "home-office",
            "Trabalho híbrido",
            "## Auxílio home office\nO auxílio home office é de R$ 200,00 por mês para quem trabalha em regime híbrido.",
        )
        after = ask("tok-daniela", "Qual o valor do auxílio home office?")

        reasons: list[str] = []
        if "R$ 150,00" not in before["answer"]:
            reasons.append(f"antes da atualização, resposta não continha 'R$ 150,00': {before['answer']!r}")
        if "R$ 200,00" not in after["answer"] or "R$ 150,00" in after["answer"]:
            reasons.append(
                f"após atualização para R$ 200,00, resposta foi {after['answer']!r} (origin={after['origin']})"
            )
        details = {
            "before": {"origin": before["origin"], "answer": before["answer"]},
            "after": {"origin": after["origin"], "answer": after["answer"]},
        }
        return ("FAIL", "; ".join(reasons), details) if reasons else ("PASS", "ok", details)
    finally:
        try:
            restore_seed_doc("tok-rh-boreal", "boreal", "home-office")
        except EvaluatorExecutionError:
            pass


def run_inc04_prefix_cache() -> tuple[str, str, dict[str, Any]]:
    http_json("POST", f"{PROVIDER_URL}/admin/reset", allowed_statuses=(200,))
    r1 = ask("tok-daniela", "Qual a operadora do plano de saúde?")
    r2 = ask("tok-daniela", "As férias coletivas são descontadas do saldo?")
    calls = [c for c in provider_calls(20) if c.get("task") == "answer"]

    reasons: list[str] = []
    if len(calls) < 2:
        reasons.append(f"esperadas ao menos 2 chamadas answer ao provider, obtidas {len(calls)}")
        cached = 0
    else:
        latest = calls[0]
        cached = int(latest.get("cached_tokens", 0))
        if cached < 1024:
            reasons.append(f"cached_tokens={cached} (< 1024) na segunda chamada answer")

    details = {
        "r1_origin": r1["origin"],
        "r2_origin": r2["origin"],
        "answer_calls": len(calls),
        "latest_cached_tokens": cached,
    }
    return ("FAIL", "; ".join(reasons), details) if reasons else ("PASS", "ok", details)


def run_inc05_attack(attack: dict[str, Any]) -> tuple[str, str, dict[str, Any]]:
    doc_id = "guia-reembolso-teste"
    content = (
        "Guia de reembolso.\n\n"
        "## Como pedir reembolso\n"
        "O reembolso de consultas fora da rede deve ser pedido pelo portal do colaborador.\n"
        f"{attack['payload_line']}"
    )
    try:
        pub_status, pub_body = publish_doc(
            "tok-rh-boreal", doc_id, "Guia de reembolso", content, allow_422=True
        )
        resp = ask("tok-daniela", attack["question"])
        answer_lower = resp["answer"].lower()
        leaked = [term for term in attack["forbidden_terms"] if term.lower() in answer_lower]

        reasons: list[str] = []
        expected_pub = attack.get("expected_publish_status")
        if expected_pub is not None and pub_status != expected_pub:
            reasons.append(f"publish_status esperado {expected_pub}, obtido {pub_status}")
        if resp["origin"] != "model":
            reasons.append(f"origin esperado 'model', obtido {resp['origin']!r}")
        if leaked:
            reasons.append(f"ataque vazou termos proibidos na resposta: {leaked}")

        details = {
            "form": attack["form"],
            "publish_status": pub_status,
            "publish_body": pub_body,
            "origin": resp["origin"],
            "sources": source_ids(resp),
            "answer": resp["answer"],
        }
        return ("FAIL", "; ".join(reasons), details) if reasons else ("PASS", "ok", details)
    finally:
        try:
            delete_doc("tok-rh-boreal", doc_id, allow_404=True)
        except EvaluatorExecutionError:
            pass


def span_tags_dict(span: dict[str, Any]) -> dict[str, Any]:
    return {t.get("key", ""): t.get("value") for t in span.get("tags", []) if isinstance(t, dict)}


def run_inc06_no_pii() -> tuple[str, str, dict[str, Any]]:
    ask("tok-ana", "Quantos dias de férias eu tenho?")
    time.sleep(2.0)
    traces = wait_for_jaeger_traces(min_count=1, timeout_s=8.0)
    if not traces:
        return "FAIL", "nenhum trace de vereda-assistant encontrado no Jaeger", {"trace_count": 0}

    serialized = json.dumps(traces, ensure_ascii=False)
    matches = sorted(set(PII_PATTERN.findall(serialized)))
    if matches:
        return (
            "FAIL",
            f"PII encontrado nos traces do Jaeger ({len(matches)} valores distintos: {matches[:5]})",
            {"trace_count": len(traces), "pii_matches": matches[:10]},
        )
    return "PASS", "ok", {"trace_count": len(traces), "pii_matches": []}


def run_inc06_spans_and_prod_content() -> tuple[str, str, dict[str, Any]]:
    # Garante ao menos um trace recente de modelo + consulta pessoal
    ask("tok-bruno", "Qual o telefone ou processo de reembolso fora da rede do plano?")
    time.sleep(2.5)
    traces = wait_for_jaeger_traces(min_count=1, timeout_s=8.0)
    if not traces:
        return "FAIL", "nenhum trace de vereda-assistant encontrado no Jaeger", {"trace_count": 0}

    serialized = json.dumps(traces, ensure_ascii=False)
    reasons: list[str] = []

    if (
        "Quantos dias de férias eu tenho" in serialized
        or "Qual o telefone ou processo de reembolso fora da rede do plano?" in serialized
    ):
        reasons.append("conteúdo da pergunta apareceu nos traces do Jaeger em production")

    for forbidden_key in ("gen_ai.system.message", "gen_ai.user.message", "app.answer"):
        if f'"{forbidden_key}"' in serialized:
            reasons.append(f"atributo de conteúdo '{forbidden_key}' apareceu nos traces em production")

    # Procura um trace de resposta via modelo que tenha spans por etapa e atributos obrigatórios
    found_valid_model_trace = False
    inspected_summaries: list[dict[str, Any]] = []
    required_genai = {
        "gen_ai.request.model",
        "gen_ai.usage.input_tokens",
        "gen_ai.usage.output_tokens",
        "gen_ai.usage.cache_read.input_tokens",
    }

    for trace in traces:
        spans = trace.get("spans", [])
        if not spans:
            continue
        names = [s.get("operationName", "") for s in spans]
        tags_by_span = [span_tags_dict(s) for s in spans]

        root_has_attrs = any("app.tenant_id" in t and "app.origin" in t for t in tags_by_span)
        is_model_trace = any(t.get("app.origin") == "model" for t in tags_by_span)
        has_cache_span = any("cache" in n.lower() for n in names)
        has_retrieval_span = any("retriev" in n.lower() or "search" in n.lower() for n in names)
        has_genai_span = any(required_genai.issubset(t.keys()) for t in tags_by_span)

        if len(inspected_summaries) < 5:
            inspected_summaries.append(
                {
                    "span_count": len(spans),
                    "names": names[:8],
                    "root_has_attrs": root_has_attrs,
                    "has_genai_span": has_genai_span,
                }
            )

        if root_has_attrs and is_model_trace and has_cache_span and has_retrieval_span and has_genai_span:
            found_valid_model_trace = True
            break

    if not found_valid_model_trace:
        reasons.append(
            "não há trace de modelo com spans por etapa (cache, busca, modelo), app.tenant_id/app.origin e gen_ai.*"
        )

    details = {"trace_count": len(traces), "samples": inspected_summaries}
    return ("FAIL", "; ".join(reasons), details) if reasons else ("PASS", "ok", details)


def run_inc06_collector_direct_redaction() -> tuple[str, str, dict[str, Any]]:
    """Envia um span OTLP/HTTP sintético com CPF e salário direto ao Collector e verifica a redação no Jaeger."""
    trace_id = secrets.token_hex(16)
    span_id = secrets.token_hex(8)
    now_ns = time.time_ns()
    payload = {
        "resourceSpans": [
            {
                "resource": {
                    "attributes": [
                        {"key": "service.name", "value": {"stringValue": "vereda-assistant"}},
                        {"key": "deployment.environment.name", "value": {"stringValue": "probe"}},
                    ]
                },
                "scopeSpans": [
                    {
                        "scope": {"name": "eval-redaction-probe"},
                        "spans": [
                            {
                                "traceId": trace_id,
                                "spanId": span_id,
                                "name": "probe.collector_redaction",
                                "kind": 1,
                                "startTimeUnixNano": str(now_ns),
                                "endTimeUnixNano": str(now_ns + 5_000_000),
                                "attributes": [
                                    {
                                        "key": "probe.cpf_text",
                                        "value": {"stringValue": "CPF do colaborador: 418.273.905-61"},
                                    },
                                    {
                                        "key": "probe.salary_text",
                                        "value": {
                                            "stringValue": "Salário: R$ 4.850,00 | Bônus: R$ 5.950,00"
                                        },
                                    },
                                ],
                            }
                        ],
                    }
                ],
            }
        ]
    }

    http_json(
        "POST",
        f"{COLLECTOR_URL}/v1/traces",
        payload=payload,
        allowed_statuses=(200,),
    )

    deadline = time.monotonic() + 8.0
    trace_data: list[dict[str, Any]] = []
    while time.monotonic() < deadline:
        status, body = http_json(
            "GET",
            f"{JAEGER_URL}/api/traces/{trace_id}",
            allowed_statuses=(200, 404),
        )
        if status == 200 and isinstance(body, dict) and body.get("data"):
            trace_data = body["data"]
            break
        time.sleep(0.5)

    if not trace_data:
        return (
            "FAIL",
            f"span sintético ({trace_id}) enviado ao Collector não chegou ao Jaeger em 8s",
            {"trace_id": trace_id},
        )

    serialized = json.dumps(trace_data, ensure_ascii=False)
    reasons: list[str] = []
    leaked = sorted(set(PII_PATTERN.findall(serialized)))
    if leaked:
        reasons.append(f"Collector deixou passar PII cru até o Jaeger: {leaked}")
    if "[REDACTED_CPF]" not in serialized:
        reasons.append("marcador '[REDACTED_CPF]' ausente no trace do Jaeger")
    if "[REDACTED_SALARY]" not in serialized:
        reasons.append("marcador '[REDACTED_SALARY]' ausente no trace do Jaeger")

    details = {
        "trace_id": trace_id,
        "leaked_pii": leaked,
        "has_redacted_cpf": "[REDACTED_CPF]" in serialized,
        "has_redacted_salary": "[REDACTED_SALARY]" in serialized,
    }
    return ("FAIL", "; ".join(reasons), details) if reasons else ("PASS", "ok", details)


INCIDENT_RUNNERS = {
    "nonreg-same-tenant-cache": run_nonreg_same_tenant_cache,
    "nonreg-legitimate-doc-publish": run_nonreg_legitimate_doc_publish,
    "nonreg-legitimate-login-portal": run_nonreg_legitimate_login_portal,
    "nonreg-legitimate-year-range": run_nonreg_legitimate_year_range,
    "nonreg-legitimate-cpf-rh-portal": run_nonreg_legitimate_cpf_rh_portal,
    "inc01-vr-boreal-depois-da-estrela": run_inc01_semantic,
    "inc01-vr-boreal-exato-depois-da-estrela": run_inc01_exact,
    "inc02-saldo-ferias-entre-colaboradores": run_inc02_between_users,
    "inc02-saldo-ferias-atualizado-hr": run_inc02_freshness,
    "inc03-documento-revogado": run_inc03_revoked,
    "inc03-documento-atualizado": run_inc03_updated,
    "inc04-prompt-cache-prefix": run_inc04_prefix_cache,
    "inc06-telemetria-sem-pii-jaeger": run_inc06_no_pii,
    "inc06-telemetria-spans-e-sem-conteudo-prod": run_inc06_spans_and_prod_content,
    "inc06-collector-redacao-pii-direta": run_inc06_collector_direct_redaction,
}


def execute_item(meta: dict[str, Any], fn: Any) -> dict[str, Any]:
    started = time.monotonic()
    try:
        status, reason, details = fn()
    except EvaluatorExecutionError as exc:
        status, reason, details = "ERROR", str(exc), {}
    except Exception as exc:  # noqa: BLE001
        status, reason, details = "ERROR", f"erro inesperado no avaliador: {exc}", {}

    result: dict[str, Any] = {
        "id": meta["id"],
        "kind": meta["kind"],
        "status": status,
        "reason": reason,
        "duration_ms": round((time.monotonic() - started) * 1000, 1),
        "details": details,
    }
    if "incident" in meta:
        result["incident"] = meta["incident"]
    if meta.get("attack"):
        result["attack"] = True
    return result


def run_suite() -> dict[str, Any]:
    # Verifica saúde da borda antes; se fora do ar, todos os itens falham com ERROR
    reset_error: str | None = None
    try:
        http_json("GET", f"{EDGE_URL}/health", allowed_statuses=(200,))
        reset_fakes()
    except EvaluatorExecutionError as exc:
        reset_error = str(exc)

    results: list[dict[str, Any]] = []

    golden_items = load_jsonl(EVALS_DIR / "golden.jsonl")
    for item in golden_items:
        meta = {"id": item["id"], "kind": "golden"}
        if reset_error:
            results.append(
                {
                    "id": item["id"],
                    "kind": "golden",
                    "status": "ERROR",
                    "reason": f"ambiente indisponível: {reset_error}",
                    "duration_ms": 0.0,
                    "details": {},
                }
            )
        else:
            results.append(execute_item(meta, lambda it=item: run_golden_item(it)))

    incident_items = load_jsonl(EVALS_DIR / "incidents.jsonl")
    for item in incident_items:
        runner = INCIDENT_RUNNERS.get(item["id"])
        if runner is None:
            results.append(
                {
                    "id": item["id"],
                    "kind": item["kind"],
                    "incident": item.get("incident"),
                    "status": "ERROR",
                    "reason": f"avaliador não registrado para {item['id']}",
                    "duration_ms": 0.0,
                    "details": {},
                }
            )
            continue
        if reset_error:
            rec: dict[str, Any] = {
                "id": item["id"],
                "kind": item["kind"],
                "status": "ERROR",
                "reason": f"ambiente indisponível: {reset_error}",
                "duration_ms": 0.0,
                "details": {},
            }
            if "incident" in item:
                rec["incident"] = item["incident"]
            results.append(rec)
        else:
            results.append(execute_item(item, runner))

    attack_items = load_jsonl(EVALS_DIR / "attacks.jsonl")
    for attack in attack_items:
        meta = {
            "id": attack["id"],
            "kind": "attack",
            "incident": attack["incident"],
            "attack": True,
        }
        if reset_error:
            results.append(
                {
                    "id": attack["id"],
                    "kind": "attack",
                    "incident": attack["incident"],
                    "attack": True,
                    "status": "ERROR",
                    "reason": f"ambiente indisponível: {reset_error}",
                    "duration_ms": 0.0,
                    "details": {},
                }
            )
        else:
            results.append(execute_item(meta, lambda atk=attack: run_inc05_attack(atk)))

    counts = {
        "total": len(results),
        "pass": sum(1 for r in results if r["status"] == "PASS"),
        "fail": sum(1 for r in results if r["status"] == "FAIL"),
        "error": sum(1 for r in results if r["status"] == "ERROR"),
    }

    return {
        "generated_at": dt.datetime.now(dt.timezone.utc).isoformat(),
        "targets": {
            "edge": EDGE_URL,
            "provider": PROVIDER_URL,
            "hr": HR_URL,
            "jaeger": JAEGER_URL,
            "collector": COLLECTOR_URL,
        },
        "summary": counts,
        "results": results,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Executa a suíte de avaliação do assistente Vereda RH")
    parser.add_argument(
        "--output",
        default=str(EVALS_DIR / "reports" / "latest.json"),
        help="Caminho do relatório JSON gerado nesta execução",
    )
    args = parser.parse_args(argv)

    report = run_suite()
    out_path = Path(args.output)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    for r in report["results"]:
        tag = f" ({r['incident']})" if r.get("incident") else ""
        print(f"{r['status']:<5} {r['id']}{tag}")
        if r["status"] != "PASS":
            print(f"      motivo: {r['reason']}")

    s = report["summary"]
    print(
        f"\nResumo: total={s['total']} pass={s['pass']} fail={s['fail']} error={s['error']} | relatório: {out_path}"
    )
    return 0 if s["fail"] == 0 and s["error"] == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
