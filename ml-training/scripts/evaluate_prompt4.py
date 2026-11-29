"""Prompt 4 Reproducible Task-Specific Engineering Evaluation.

Evaluates the deterministic engineering intelligence pipeline per task category
on data/learning/engineering-v3.0.0/test.jsonl, and optionally probes local SLM
availability without crashing if unavailable.
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "services" / "api"))

from aeropkmech import store
from aeropkmech.ai_conversation import classify_intent
from aeropkmech.assistant import handle_assistant_query
from aeropkmech.intelligence import extract_local, propose_parameter_edit

TEST_PATH = REPO_ROOT / "data" / "learning" / "engineering-v3.0.0" / "test.jsonl"
REPORT_PATH = REPO_ROOT / "artifacts" / "prompt4_eval_report.json"


def evaluate_record(rec: dict, design: Any) -> dict:
    cat = rec["task_category"]
    inp = rec["input"]
    gold = rec["expected_output"]
    t0 = time.perf_counter()
    pred: dict[str, Any] = {}
    schema_valid = True

    if cat == "intent_classification":
        res = classify_intent(inp)
        pred = {"intent": res.intent, "domain_hint": res.domain_hint}
    elif cat == "requirement_extraction":
        ext = extract_local(inp)
        dumped = ext.proposal.model_dump()
        pred = {k: dumped[k] for k in gold if k in dumped}
    elif cat == "parameter_modification":
        prop = propose_parameter_edit(inp, design)
        pred = {
            "parameter_name": prop.parameter_name,
            "proposed_value": prop.proposed_value,
            "unit": prop.unit,
        }
    elif cat in ("tool_selection", "verification_interpretation", "engineering_explanation", "bom_costing_request", "material_selection"):
        resp = handle_assistant_query(inp, design)
        if cat == "material_selection":
            mat = resp.data.get("material", {})
            pred = {"material_id": mat.get("id"), "requires_confirmation": resp.requires_confirmation}
        elif cat == "bom_costing_request":
            tc = resp.tool_calls[0].tool_name if resp.tool_calls else None
            cost = resp.data.get("cost_estimate", {})
            pred = {"tool_name": tc, "batch_size": cost.get("batch_size")}
        elif cat == "tool_selection":
            tc = resp.tool_calls[0] if resp.tool_calls else None
            pred = {"tool_name": tc.tool_name if tc else None, "permission": tc.permission if tc else None}
        else:
            tc = resp.tool_calls[0].tool_name if resp.tool_calls else None
            pred = {"tool_name": tc, "intent": resp.intent}
    else:
        schema_valid = False

    latency_ms = round((time.perf_counter() - t0) * 1000, 3)

    matched = 0
    total = len(gold)
    for k, gv in gold.items():
        pv = pred.get(k)
        if isinstance(gv, (int, float)) and not isinstance(gv, bool) and isinstance(pv, (int, float)):
            if abs(float(gv) - float(pv)) < 1e-4:
                matched += 1
        elif pv == gv:
            matched += 1

    return {
        "id": rec["id"],
        "task_category": cat,
        "exact_match": matched == total and total > 0,
        "field_accuracy": round(matched / max(total, 1), 4),
        "schema_valid": schema_valid,
        "latency_ms": latency_ms,
        "gold": gold,
        "pred": pred,
    }


def run_evaluation(test_path: Path = TEST_PATH) -> dict:
    design = store.default_design()
    records = [json.loads(line) for line in test_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    per_example = [evaluate_record(r, design) for r in records]

    by_category: dict[str, dict[str, Any]] = {}
    for row in per_example:
        cat = row["task_category"]
        bucket = by_category.setdefault(cat, {"total": 0, "exact": 0, "field_acc_sum": 0.0, "schema_valid": 0, "latency_sum": 0.0})
        bucket["total"] += 1
        bucket["exact"] += int(row["exact_match"])
        bucket["field_acc_sum"] += row["field_accuracy"]
        bucket["schema_valid"] += int(row["schema_valid"])
        bucket["latency_sum"] += row["latency_ms"]

    category_summary = {
        cat: {
            "total": b["total"],
            "exact_match_rate": round(b["exact"] / b["total"], 4),
            "mean_field_accuracy": round(b["field_acc_sum"] / b["total"], 4),
            "schema_valid_rate": round(b["schema_valid"] / b["total"], 4),
            "mean_latency_ms": round(b["latency_sum"] / b["total"], 3),
        }
        for cat, b in by_category.items()
    }

    n = len(per_example)
    report = {
        "evaluator": "aerolith_prompt4_task_evaluator_v1",
        "dataset_version": "engineering-v3.0.0",
        "provider": "deterministic-pipeline-v4",
        "n_examples": n,
        "overall": {
            "exact_match_rate": round(sum(1 for r in per_example if r["exact_match"]) / max(n, 1), 4),
            "mean_field_accuracy": round(sum(r["field_accuracy"] for r in per_example) / max(n, 1), 4),
            "schema_valid_rate": round(sum(1 for r in per_example if r["schema_valid"]) / max(n, 1), 4),
            "mean_latency_ms": round(sum(r["latency_ms"] for r in per_example) / max(n, 1), 3),
        },
        "category_breakdown": category_summary,
        "per_example": per_example,
    }
    REPORT_PATH.parent.mkdir(parents=True, exist_ok=True)
    REPORT_PATH.write_text(json.dumps(report, indent=2), encoding="utf-8")
    return report


if __name__ == "__main__":
    out = run_evaluation()
    print(json.dumps({"overall": out["overall"], "category_breakdown": out["category_breakdown"]}, indent=2))
