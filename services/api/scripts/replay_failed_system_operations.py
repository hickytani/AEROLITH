"""Replay preserved SLM component outputs through the typed CAD dependency graph."""
from __future__ import annotations

import json
from pathlib import Path

from aeropkmech.cad_generation import _normalize_component_operation_response
from aeropkmech.cad_operations import CADDocument, execute


ROOT = Path(__file__).resolve().parents[3]
EVIDENCE = ROOT / "docs/evidence/slm-system-generation"
CASES = (
    ("aircraft-constrained-component-ids-live-2026-12-30.json", "engine"),
    ("automobile-live-2026-12-30.json", "wheelbase_component"),
)


def main() -> None:
    report = {"replay": "preserved_raw_slm_operation_attempts", "cases": []}
    for filename, component_id in CASES:
        record = json.loads((EVIDENCE / filename).read_text(encoding="utf-8-sig"))
        expected = next((item for item in record.get("plan", {}).get("components", []) if item.get("id") == component_id), None)
        case = {"source": filename, "component_id": component_id, "attempts": []}
        for attempt in record.get("attempts", []):
            if attempt.get("component_id") != component_id:
                continue
            entry = {"index": attempt.get("index"), "original_error": attempt.get("error")}
            try:
                response, normalized = _normalize_component_operation_response(attempt["raw_output"], component_id)
                document = CADDocument.model_validate({
                    "name": record.get("plan", {}).get("name", component_id),
                    "operations": [operation.model_dump(mode="json") for operation in response.operations],
                    "components": [{"id": component_id, "name": component_id.replace("_", " ").title(), "operation": response.operations[-1].id}],
                })
                result = execute(document)
                shape = result["components"][component_id]
                box = shape.BoundingBox()
                entry.update({
                    "status": "kernel_valid",
                    "stable_operation_ids": [operation.id for operation in response.operations],
                    "normalizations": normalized.get("dependency_normalizations", []),
                    "solid_count": len(shape.Solids()),
                    "bounds_mm": {"x": round(box.xlen, 6), "y": round(box.ylen, 6), "z": round(box.zlen, 6)},
                })
                if expected:
                    entry["planned_dimensions_mm"] = expected.get("outer_dimensions_mm")
            except Exception as exc:
                entry.update({"status": "rejected_before_or_during_kernel", "new_error": f"{type(exc).__name__}: {exc}"})
            case["attempts"].append(entry)
        report["cases"].append(case)
    (EVIDENCE / "typed-operation-graph-replay-2026-12-31.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
