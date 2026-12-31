"""Resume the preserved aircraft and automobile staged drafts component-wise."""
from __future__ import annotations

import json
from pathlib import Path

from aeropkmech.cad_generation import retry_failed_component


ROOT = Path(__file__).resolve().parents[3]
EVIDENCE = ROOT / "docs/evidence/slm-system-generation"
JOBS = (
    "b0478cd1-32ef-4d74-bc51-128d5f9da61c",
    "6fdb6bd9-32a6-402a-bda8-5c414985c97a",
)


def main() -> None:
    report = {"resumed_from_existing_drafts": True, "results": []}
    for draft_id in JOBS:
        result = retry_failed_component(draft_id)
        report["results"].append({
            "id": draft_id,
            "status": result.get("status"),
            "current_stage": result.get("current_stage"),
            "failed_component_id": result.get("failed_component_id"),
            "accepted_component_ids": result.get("accepted_component_ids", []),
            "partial_geometry": result.get("partial_geometry"),
            "error": result.get("error"),
            "elapsed_retry_seconds": result.get("elapsed_retry_seconds"),
        })
    (EVIDENCE / "component-wise-system-retries-2026-12-31.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
