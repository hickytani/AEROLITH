"""Build versioned engineering dataset v3.0.0 for Prompt 4.

Task categories covered:
- intent_classification
- requirement_extraction
- parameter_modification
- tool_selection
- material_selection
- verification_interpretation
- engineering_explanation
- bom_costing_request

Enforces strict disjoint train/validation/test splits with zero input leakage.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
OUT_DIR = REPO_ROOT / "data" / "learning" / "engineering-v3.0.0"
DATASET_VERSION = "engineering-v3.0.0"


def _rec(
    rid: str,
    split: str,
    task_category: str,
    inp: str,
    expected_output: dict,
    context: dict | None = None,
    quality_notes: str = "deterministic_verified",
) -> dict:
    return {
        "id": rid,
        "split": split,
        "task_category": task_category,
        "input": inp,
        "context": context or {},
        "expected_output": expected_output,
        "schema_version": "1.0",
        "provenance": {
            "origin": "synthetic_hand_authored",
            "license": "CC0-1.0",
            "author": "aerolith-prompt4",
        },
        "review_status": "SYNTHETIC_REVIEWED",
        "dataset_version": DATASET_VERSION,
        "quality_indicators": {
            "deduplicated": True,
            "schema_validated": True,
            "notes": quality_notes,
        },
    }


TRAIN_RECORDS = [
    # intent_classification (train)
    _rec("ic-tr-001", "train", "intent_classification", "Design a spur gear transmission for 12 Nm input torque and 1000 RPM.", {"intent": "design_request", "domain_hint": "mechanical"}),
    _rec("ic-tr-002", "train", "intent_classification", "Change the gear ratio to 4:1.", {"intent": "modification_request", "domain_hint": "mechanical"}),
    _rec("ic-tr-003", "train", "intent_classification", "Calculate the shaft torsional shear stress.", {"intent": "analysis_request", "domain_hint": "mechanical"}),
    _rec("ic-tr-004", "train", "intent_classification", "Why did this assembly fail verification?", {"intent": "verification_request", "domain_hint": "unknown"}),
    _rec("ic-tr-005", "train", "intent_classification", "Estimate the manufacturing cost for a batch of 25 units.", {"intent": "cost_request", "domain_hint": "unknown"}),
    _rec("ic-tr-006", "train", "intent_classification", "Export the complete assembly to STEP.", {"intent": "export_request", "domain_hint": "unknown"}),
    _rec("ic-tr-007", "train", "intent_classification", "Switch material to AISI 4140 alloy steel.", {"intent": "material_request", "domain_hint": "unknown"}),
    _rec("ic-tr-008", "train", "intent_classification", "Create a compact electric vehicle drivetrain with 2500 mm wheelbase.", {"intent": "design_request", "domain_hint": "automotive"}),

    # requirement_extraction (train)
    _rec("re-tr-001", "train", "requirement_extraction", "Spur gear pair with 18 pinion teeth, 54 gear teeth, module 2 mm, face width 20 mm, 15 Nm torque at 1200 rpm.", {"pinion_teeth": 18, "gear_teeth": 54, "module_mm": 2.0, "face_width_mm": 20.0, "input_torque_Nm": 15.0, "input_speed_rpm": 1200.0}),
    _rec("re-tr-002", "train", "requirement_extraction", "Spur gear pair with 20 pinion teeth, 60 gear teeth, module 2.5 mm, face width 2.5 cm, torque 40 Nm at 900 rpm.", {"pinion_teeth": 20, "gear_teeth": 60, "module_mm": 2.5, "face_width_mm": 25.0, "input_torque_Nm": 40.0, "input_speed_rpm": 900.0}),
    _rec("re-tr-003", "train", "requirement_extraction", "Compact spur gear pair: 16 pinion teeth, 48 gear teeth, module 1.5 mm.", {"pinion_teeth": 16, "gear_teeth": 48, "module_mm": 1.5}),
    _rec("re-tr-004", "train", "requirement_extraction", "Spur gear pair 24 pinion teeth, 72 gear teeth, module 3 mm, face width 35 mm, input torque 5000 Nmm, 1500 rpm.", {"pinion_teeth": 24, "gear_teeth": 72, "module_mm": 3.0, "face_width_mm": 35.0, "input_torque_Nm": 5.0, "input_speed_rpm": 1500.0}),

    # parameter_modification (train)
    _rec("pm-tr-001", "train", "parameter_modification", "Set module to 3 mm", {"parameter_name": "module_mm", "proposed_value": 3.0, "unit": "mm"}, {"family": "spur_gear_pair"}),
    _rec("pm-tr-002", "train", "parameter_modification", "Change pinion teeth to 22", {"parameter_name": "pinion_teeth", "proposed_value": 22, "unit": "teeth"}, {"family": "spur_gear_pair"}),
    _rec("pm-tr-003", "train", "parameter_modification", "Set face width to 28 mm", {"parameter_name": "face_width_mm", "proposed_value": 28.0, "unit": "mm"}, {"family": "spur_gear_pair"}),
    _rec("pm-tr-004", "train", "parameter_modification", "Change input torque to 35 Nm", {"parameter_name": "input_torque_Nm", "proposed_value": 35.0, "unit": "N·m"}, {"family": "spur_gear_pair"}),

    # tool_selection (train)
    _rec("ts-tr-001", "train", "tool_selection", "Estimate the cost of this assembly.", {"tool_name": "estimate_cost", "permission": "read_only"}),
    _rec("ts-tr-002", "train", "tool_selection", "Run verification checks on the current design.", {"tool_name": "run_verification", "permission": "read_only"}),
    _rec("ts-tr-003", "train", "tool_selection", "Calculate bending stress and contact ratio.", {"tool_name": "run_calculations", "permission": "read_only"}),
    _rec("ts-tr-004", "train", "tool_selection", "Export the assembly to STEP.", {"tool_name": "export_step", "permission": "read_only"}),

    # material_selection (train)
    _rec("ms-tr-001", "train", "material_selection", "Use AISI 4140 steel for this project.", {"material_id": "aisi_4140_alloy_steel", "requires_confirmation": True}),
    _rec("ms-tr-002", "train", "material_selection", "Change material to 6061 aluminum.", {"material_id": "al_6061_t6", "requires_confirmation": True}),

    # verification_interpretation (train)
    _rec("vi-tr-001", "train", "verification_interpretation", "Why did geometry verification fail?", {"tool_name": "run_verification", "intent": "verification_request"}),
    _rec("vi-tr-002", "train", "verification_interpretation", "Are there any safety or interference warnings?", {"tool_name": "run_verification", "intent": "verification_request"}),

    # engineering_explanation (train)
    _rec("ee-tr-001", "train", "engineering_explanation", "Explain the current project parameters and status.", {"tool_name": "run_calculations", "intent": "explanation_request"}),
    _rec("ee-tr-002", "train", "engineering_explanation", "What are the limitations of the current gear model?", {"tool_name": "run_calculations", "intent": "explanation_request"}),

    # bom_costing_request (train)
    _rec("bc-tr-001", "train", "bom_costing_request", "Generate the BOM and unit cost for batch size 10.", {"tool_name": "estimate_cost", "batch_size": 10}),
    _rec("bc-tr-002", "train", "bom_costing_request", "What is the manufacturing cost per unit?", {"tool_name": "estimate_cost", "batch_size": 1}),
]

VAL_RECORDS = [
    _rec("ic-va-001", "validation", "intent_classification", "Design a spur gear pair with 20 teeth and 2 mm module.", {"intent": "design_request", "domain_hint": "mechanical"}),
    _rec("ic-va-002", "validation", "intent_classification", "Increase the face width to 30 mm.", {"intent": "modification_request", "domain_hint": "unknown"}),
    _rec("ic-va-003", "validation", "intent_classification", "Compute gear bending stress and tangential force.", {"intent": "analysis_request", "domain_hint": "mechanical"}),
    _rec("ic-va-004", "validation", "intent_classification", "Generate an engineering PDF report.", {"intent": "export_request", "domain_hint": "unknown"}),
    _rec("re-va-001", "validation", "requirement_extraction", "Spur gear pair: 15 pinion teeth, 45 gear teeth, module 2 mm, face width 18 mm, 10 Nm torque at 800 rpm.", {"pinion_teeth": 15, "gear_teeth": 45, "module_mm": 2.0, "face_width_mm": 18.0, "input_torque_Nm": 10.0, "input_speed_rpm": 800.0}),
    _rec("re-va-002", "validation", "requirement_extraction", "Spur gear pair with 22 pinion teeth, 66 gear teeth, 0.3 cm module, face width 24 mm.", {"pinion_teeth": 22, "gear_teeth": 66, "module_mm": 3.0, "face_width_mm": 24.0}),
    _rec("pm-va-001", "validation", "parameter_modification", "Set gear teeth to 64", {"parameter_name": "gear_teeth", "proposed_value": 64, "unit": "teeth"}, {"family": "spur_gear_pair"}),
    _rec("pm-va-002", "validation", "parameter_modification", "Change input speed to 1800 rpm", {"parameter_name": "input_speed_rpm", "proposed_value": 1800.0, "unit": "rpm"}, {"family": "spur_gear_pair"}),
    _rec("ts-va-001", "validation", "tool_selection", "Show me the manufacturing cost estimate.", {"tool_name": "estimate_cost", "permission": "read_only"}),
    _rec("ms-va-001", "validation", "material_selection", "Apply AISI 1045 steel to the design.", {"material_id": "aisi_1045_steel", "requires_confirmation": True}),
    _rec("vi-va-001", "validation", "verification_interpretation", "Check if the assembly passes all verification checks.", {"tool_name": "run_verification", "intent": "verification_request"}),
    _rec("bc-va-001", "validation", "bom_costing_request", "Quote manufacturing price for batch of 50 units.", {"tool_name": "estimate_cost", "batch_size": 50}),
]

TEST_RECORDS = [
    _rec("ic-te-001", "test", "intent_classification", "Design a mechanical gear transmission for 8 Nm input torque and 900 RPM.", {"intent": "design_request", "domain_hint": "mechanical"}),
    _rec("ic-te-002", "test", "intent_classification", "Set the module to 3.5 mm.", {"intent": "modification_request", "domain_hint": "unknown"}),
    _rec("ic-te-003", "test", "intent_classification", "Calculate tangential force and contact ratio.", {"intent": "analysis_request", "domain_hint": "unknown"}),
    _rec("ic-te-004", "test", "intent_classification", "Why did the verification check fail?", {"intent": "verification_request", "domain_hint": "unknown"}),
    _rec("ic-te-005", "test", "intent_classification", "Export the model to STL format.", {"intent": "export_request", "domain_hint": "unknown"}),
    _rec("re-te-001", "test", "requirement_extraction", "Spur gear pair with 19 pinion teeth, 57 gear teeth, module 2 mm, face width 22 mm, 25 Nm torque, 1400 rpm.", {"pinion_teeth": 19, "gear_teeth": 57, "module_mm": 2.0, "face_width_mm": 22.0, "input_torque_Nm": 25.0, "input_speed_rpm": 1400.0}),
    _rec("re-te-002", "test", "requirement_extraction", "Spur gear pair: 21 pinion teeth, 63 gear teeth, module 2.5 mm, width 3 cm, torque 60 Nm at 1100 rpm.", {"pinion_teeth": 21, "gear_teeth": 63, "module_mm": 2.5, "face_width_mm": 30.0, "input_torque_Nm": 60.0, "input_speed_rpm": 1100.0}),
    _rec("pm-te-001", "test", "parameter_modification", "Change module to 4 mm", {"parameter_name": "module_mm", "proposed_value": 4.0, "unit": "mm"}, {"family": "spur_gear_pair"}),
    _rec("pm-te-002", "test", "parameter_modification", "Set pressure angle to 25 deg", {"parameter_name": "pressure_angle_deg", "proposed_value": 25.0, "unit": "deg"}, {"family": "spur_gear_pair"}),
    _rec("ts-te-001", "test", "tool_selection", "Download the engineering report PDF.", {"tool_name": "get_report_link", "permission": "read_only"}),
    _rec("ms-te-001", "test", "material_selection", "Switch material to 7075-T6 aluminum alloy.", {"material_id": "al_7075_t6", "requires_confirmation": True}),
    _rec("vi-te-001", "test", "verification_interpretation", "Explain why verification is failing.", {"tool_name": "run_verification", "intent": "verification_request"}),
    _rec("ee-te-001", "test", "engineering_explanation", "Summarize the active design calculations and assumptions.", {"tool_name": "run_calculations", "intent": "explanation_request"}),
    _rec("bc-te-001", "test", "bom_costing_request", "Estimate BOM and manufacturing cost for batch of 20.", {"tool_name": "estimate_cost", "batch_size": 20}),
]


def build() -> dict:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    all_records = {"train": TRAIN_RECORDS, "validation": VAL_RECORDS, "test": TEST_RECORDS}

    # Check zero leakage across splits
    seen_inputs: dict[str, str] = {}
    seen_ids: set[str] = set()
    for split, recs in all_records.items():
        for r in recs:
            assert r["id"] not in seen_ids, f"Duplicate id: {r['id']}"
            seen_ids.add(r["id"])
            norm = r["input"].strip().lower()
            if norm in seen_inputs and seen_inputs[norm] != split:
                raise ValueError(f"Leakage detected for input '{r['input']}' between {seen_inputs[norm]} and {split}")
            seen_inputs[norm] = split

    hashes = {}
    for split, recs in all_records.items():
        p = OUT_DIR / f"{split}.jsonl"
        content = "\n".join(json.dumps(r, ensure_ascii=False) for r in recs) + "\n"
        p.write_text(content, encoding="utf-8")
        hashes[split] = hashlib.sha256(content.encode("utf-8")).hexdigest()

    categories = sorted({r["task_category"] for recs in all_records.values() for r in recs})
    manifest = {
        "schema_version": "2.0",
        "dataset_version": DATASET_VERSION,
        "purpose": "Prompt 4 task-specific engineering intelligence dataset covering intent classification, requirement extraction with unit conversion, parameter modification, tool selection, material selection, verification interpretation, engineering explanation, and BOM/costing.",
        "license": "CC0-1.0",
        "split_policy": "Strict disjoint splits. Zero duplicate IDs or input text across train, validation, and test.",
        "supported_categories": categories,
        "quality_status": "reviewed_engineering_fixtures_v3.0",
        "record_counts": {k: len(v) for k, v in all_records.items()},
        "total_records": sum(len(v) for v in all_records.values()),
        "sha256": hashes,
    }
    (OUT_DIR / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return manifest


if __name__ == "__main__":
    result = build()
    print(json.dumps(result, indent=2))
