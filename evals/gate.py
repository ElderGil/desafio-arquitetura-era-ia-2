#!/usr/bin/env python3
"""Gate de qualidade pareado contra evals/baselines/v1-baseline.json.

Reprova (exit code 1) quando:
- qualquer avaliador falha em executar (status ERROR);
- qualquer item que passava na baseline passa a falhar agora (regressão);
- qualquer item de incidente ou ataque falha agora;
- qualquer item novo (ausente na baseline) falha agora.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from run_evals import EVALS_DIR, run_suite

DEFAULT_BASELINE = EVALS_DIR / "baselines" / "v1-baseline.json"
DEFAULT_REPORT = EVALS_DIR / "reports" / "gate-latest.json"


def evaluate_gate(report: dict, baseline: dict) -> tuple[bool, list[dict]]:
    baseline_by_id = {r["id"]: r["status"] for r in baseline.get("results", [])}
    failures: list[dict] = []

    for item in report.get("results", []):
        item_id = item["id"]
        now = item["status"]
        base = baseline_by_id.get(item_id, "NEW")
        is_incident_or_attack = bool(item.get("incident") or item.get("attack"))
        tag = f" ({item['incident']})" if item.get("incident") else ""

        failed = False
        category = ""
        if now == "ERROR":
            failed = True
            category = "erro de avaliador"
        elif base == "PASS" and now != "PASS":
            failed = True
            category = "regressão em relação à baseline"
        elif is_incident_or_attack and now != "PASS":
            failed = True
            category = "item de incidente/ataque falhando"
        elif base == "NEW" and now != "PASS":
            failed = True
            category = "item novo falhando"

        print(f"{now:<5} {item_id}{tag:<10}  baseline: {base:<5}  agora: {now}")
        if failed:
            reason = item.get("reason") or category
            print(f"      motivo: {reason} [{category}]")
            failures.append(
                {
                    "id": item_id,
                    "incident": item.get("incident"),
                    "baseline": base,
                    "now": now,
                    "category": category,
                    "reason": reason,
                }
            )

    # Verifica também se algum item que existia na baseline sumiu da suíte atual
    current_ids = {r["id"] for r in report.get("results", [])}
    for base_id, base_status in baseline_by_id.items():
        if base_id not in current_ids:
            print(f"FAIL  {base_id:<42}  baseline: {base_status:<5}  agora: MISSING")
            print("      motivo: item presente na baseline foi removido da suíte")
            failures.append(
                {
                    "id": base_id,
                    "baseline": base_status,
                    "now": "MISSING",
                    "category": "item removido",
                    "reason": "item presente na baseline foi removido da suíte",
                }
            )

    return len(failures) == 0, failures


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Gate pareado do assistente Vereda RH")
    parser.add_argument("--baseline", default=str(DEFAULT_BASELINE))
    parser.add_argument("--output", default=str(DEFAULT_REPORT))
    args = parser.parse_args(argv)

    baseline_path = Path(args.baseline)
    if not baseline_path.exists():
        print(f"gate: REPROVADO (baseline ausente em {baseline_path})")
        return 1

    baseline = json.loads(baseline_path.read_text(encoding="utf-8"))
    report = run_suite()

    passed, failures = evaluate_gate(report, baseline)
    report["gate"] = {
        "approved": passed,
        "baseline": str(baseline_path),
        "failures": failures,
    }

    out_path = Path(args.output)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    print("")
    if passed:
        s = report["summary"]
        print(f"gate: APROVADO ({s['pass']}/{s['total']} itens aprovados; relatório em {out_path})")
        return 0

    print(f"gate: REPROVADO ({len(failures)} falha(s); relatório em {out_path})")
    return 1


if __name__ == "__main__":
    sys.exit(main())
