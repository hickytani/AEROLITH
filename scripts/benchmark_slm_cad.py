"""Run the shared local SLM CAD pathway on 15 distinct requests; no shape templates."""
from __future__ import annotations

import ctypes
import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "services" / "api"))
from aeropkmech.cad_generation import create_tool_plan_draft, export_step, geometry  # noqa: E402
from aeropkmech.cad_engine import validate_export_round_trip  # noqa: E402

CASES = [
    {"id": "l_bracket", "prompt": "Generate one L-shaped mounting bracket, 80 mm long by 70 mm tall, 12 mm wide legs, 10 mm thick, with two 8 mm mounting holes in the base and two in the upright."},
    {"id": "u_bracket", "prompt": "Generate one U-shaped support bracket, outer width 70 mm, outer height 55 mm, depth 40 mm, 8 mm side walls and a 10 mm bottom, open at the top."},
    {"id": "flanged_pipe", "prompt": "Generate a hollow flanged pipe: tube OD 44 mm, ID 32 mm, tube length 45 mm; circular flange OD 70 mm and thickness 8 mm, with four 7 mm bolt holes on a 54 mm bolt circle."},
    {"id": "enclosure", "prompt": "Generate a hollow rectangular enclosure 100 x 70 x 35 mm with 3 mm walls and 3 mm floor, open at the top, plus a separate removable flat lid 3 mm thick."},
    {"id": "perforated_plate", "prompt": "Generate a 120 x 80 x 8 mm plate with eight 6 mm through holes in two evenly spaced rows of four; keep every hole 10 mm from its nearest outer edge."},
    {"id": "stepped_shaft", "prompt": "Generate a stepped shaft 140 mm long: central diameter 20 mm for 80 mm, and diameter 14 mm for 30 mm at each end, with a 5 mm keyway on one end."},
    {"id": "ribbed_pedestal", "prompt": "Generate a ribbed support pedestal with a 65 x 60 x 8 mm base, a centered 25 mm diameter column 50 mm tall, and four 6 mm thick reinforcing ribs around the column."},
    {"id": "pulley", "prompt": "Generate a pulley 80 mm outside diameter and 25 mm wide with a 16 mm through bore, two V belt grooves, and a 5 mm keyway."},
    {"id": "pipe_reducer", "prompt": "Generate a hollow concentric pipe reducer 60 mm long, inlet outside diameter 48 mm, outlet outside diameter 32 mm, 3 mm wall thickness, with both ends open."},
    {"id": "motor_frame", "prompt": "Generate a rectangular motor mounting frame 120 x 90 mm with 8 mm thick rails, 35 mm height, open center, and four 9 mm mounting holes."},
    {"id": "robot_arm", "prompt": "Generate a simple three-component robotic arm assembly: 70 mm diameter base disk 12 mm high, 120 mm long 25 mm diameter first link, and 90 mm long 20 mm diameter second link, placed end to end with revolute-axis holes."},
    {"id": "bearing_housing", "prompt": "Generate a bearing support housing with 70 x 45 x 10 mm foot, 38 mm wide upright block 45 mm high, 25 mm through bore centered 25 mm above the foot, and two 8 mm mounting holes."},
    {"id": "heat_sink", "prompt": "Generate a heat sink with an 80 x 60 x 6 mm base and twelve evenly spaced parallel fins, each 2 mm thick, 25 mm tall and 55 mm long."},
    {"id": "container_lid", "prompt": "Generate a cylindrical container 50 mm outside diameter and 80 mm tall with 3 mm wall and floor, plus a separate removable lid 8 mm tall with matching fit."},
    {"id": "multi_component", "prompt": "Generate a four-component mechanical clamp assembly: 60 x 40 x 10 mm base, 45 x 10 x 35 mm upright jaw, 12 mm diameter by 70 mm long screw, and 20 mm diameter hand knob; place them as a clamp."},
]

UNSEEN_CASES = [
    {"id": "cable_gland_plate_unseen", "prompt": "Make one cable-gland mounting plate, 90 mm long, 55 mm wide and 8 mm thick, with a centered 22 mm through opening and four 6 mm mounting holes, one near each corner."},
    {"id": "spacer_sleeve_unseen", "prompt": "Create one hollow cylindrical spacer sleeve, 48 mm long, 36 mm outside diameter and 24 mm inside diameter, with both ends open."},
    {"id": "column_pedestal_unseen", "prompt": "Create a single support pedestal with a 42 x 42 x 10 mm square base and a centered 18 x 18 mm column rising 40 mm above the base."},
    {"id": "sensor_cover_unseen", "prompt": "Create a two-component sensor enclosure with a 72 x 48 x 24 mm hollow open-top body, 2 mm walls and floor, plus a separate 2 mm flat lid included in the 26 mm assembled height."},
    {"id": "cylindrical_coupler_unseen", "prompt": "Make a two-part coaxial coupler assembly: a 28 mm diameter by 30 mm long plug and a separate 42 mm diameter by 8 mm long collar, placed end to end without overlap."},
]

# Geometry expectations are evaluation metadata only. They never enter generation.
EXPECTATIONS = {
    "l_bracket": {"bounds_sorted_mm": [10, 70, 80], "components": 1, "minimum_holes": 4, "hole_diameter_counts": {"8": 4}},
    # Expected material volume is computed from the prompt's 70x55x40 outer
    # envelope minus its 54x39x30 cavity (8 mm sides, 10 mm floor).
    "u_bracket": {"bounds_sorted_mm": [40, 55, 70], "components": 1, "minimum_operations": 3, "expected_volume_mm3": 90820},
    "flanged_pipe": {"bounds_sorted_mm": [53, 70, 70], "components": 1, "minimum_holes": 4, "hole_diameter_counts": {"7": 4}},
    "enclosure": {"bounds_sorted_mm": [70, 100, 38], "components": 2, "minimum_operations": 4, "minimum_hollow_components": 1},
    "perforated_plate": {"bounds_sorted_mm": [8, 80, 120], "components": 1, "minimum_holes": 8, "hole_diameter_counts": {"6": 8}, "hole_grid_counts": {"columns": 4, "rows": 2}, "hole_grid_edge_margin_mm": 10},
    "stepped_shaft": {"bounds_sorted_mm": [14, 20, 140], "components": 1, "minimum_operations": 3},
    "ribbed_pedestal": {"bounds_sorted_mm": [8, 58, 65], "components": 1, "minimum_operations": 6},
    "pulley": {"bounds_sorted_mm": [25, 80, 80], "components": 1, "minimum_holes": 1, "hole_diameter_counts": {"16": 1}},
    "pipe_reducer": {"bounds_sorted_mm": [48, 48, 60], "components": 1, "minimum_hollow_components": 1},
    "motor_frame": {"bounds_sorted_mm": [35, 90, 120], "components": 1, "minimum_holes": 4, "hole_diameter_counts": {"9": 4}},
    "robot_arm": {"components": 3, "minimum_holes": 2},
    "bearing_housing": {"bounds_sorted_mm": [45, 55, 70], "components": 1, "minimum_holes": 3, "hole_diameter_counts": {"8": 2, "25": 1}},
    "heat_sink": {"bounds_sorted_mm": [31, 60, 80], "components": 1, "minimum_operations": 13},
    "container_lid": {"bounds_sorted_mm": [50, 50, 88], "components": 2, "minimum_hollow_components": 1},
    "multi_component": {"components": 4},
    "cable_gland_plate_unseen": {"bounds_sorted_mm": [8, 55, 90], "components": 1, "minimum_holes": 5, "hole_diameter_counts": {"6": 4, "22": 1}},
    "spacer_sleeve_unseen": {"bounds_sorted_mm": [36, 36, 48], "components": 1, "minimum_hollow_components": 1},
    "column_pedestal_unseen": {"bounds_sorted_mm": [42, 42, 50], "components": 1, "minimum_operations": 2},
    "sensor_cover_unseen": {"bounds_sorted_mm": [48, 72, 26], "components": 2, "minimum_hollow_components": 1},
    "cylindrical_coupler_unseen": {"bounds_sorted_mm": [38, 42, 42], "components": 2},
}


def _resolved(value, parameters):
    if isinstance(value, dict) and "parameter" in value:
        parameter = parameters.get(value["parameter"], 0.0)
        return float(parameter) * float(value.get("scale", 1.0)) + float(value.get("offset", 0.0))
    return float(value) if isinstance(value, (int, float)) else None


def evaluate_geometry(draft, expected):
    document, geometry = draft["document"], draft["geometry"]
    parameters = {item["name"]: item["value"] for item in document.get("parameters", [])}
    operations = document.get("operations", [])
    holes = [operation for operation in operations if operation.get("kind") == "hole"]
    patterns = [operation for operation in operations if operation.get("kind") in {"linear_pattern", "circular_pattern"}]
    hole_count = len(holes) + sum(max(0, int(pattern.get("count", 1)) - 1) for pattern in patterns)
    hole_diameters = []
    for operation in holes:
        diameter = _resolved(operation.get("diameter"), parameters)
        if diameter is not None:
            hole_diameters.append(round(diameter, 6))
    checks = {}
    if "bounds_sorted_mm" in expected:
        observed = sorted(round(float(value), 3) for value in geometry["bounds_mm"].values())
        target = sorted(float(value) for value in expected["bounds_sorted_mm"])
        checks["external_dimensions"] = {"expected_sorted_mm": target, "observed_sorted_mm": observed, "passed": len(observed) == len(target) and all(abs(a-b) <= 0.1 for a, b in zip(observed, target))}
    if "components" in expected:
        observed = len(document.get("components", []))
        checks["component_count"] = {"expected": expected["components"], "observed": observed, "passed": observed == expected["components"]}
    if "minimum_operations" in expected:
        observed = len(operations)
        checks["operation_count"] = {"minimum": expected["minimum_operations"], "observed": observed, "passed": observed >= expected["minimum_operations"]}
    if "expected_volume_mm3" in expected:
        observed = float(geometry["volume_mm3"])
        target = float(expected["expected_volume_mm3"])
        checks["material_volume"] = {"expected_mm3": target, "observed_mm3": observed, "tolerance_mm3": 0.1, "passed": abs(observed - target) <= 0.1}
    if "minimum_holes" in expected:
        checks["hole_count"] = {"minimum": expected["minimum_holes"], "observed": hole_count, "passed": hole_count >= expected["minimum_holes"]}
    if "hole_diameter_counts" in expected:
        actual = {}
        for diameter in hole_diameters:
            key = f"{diameter:g}"
            actual[key] = actual.get(key, 0) + 1
        wanted = expected["hole_diameter_counts"]
        checks["hole_diameters"] = {"minimum_counts": wanted, "observed_counts": actual, "passed": all(actual.get(key, 0) >= count for key, count in wanted.items())}
    if "hole_grid_counts" in expected:
        points = [[_resolved(value, parameters) for value in operation.get("start", [])]
                  for operation in holes if len(operation.get("start", [])) == 3]
        counts = expected["hole_grid_counts"]
        xs = sorted({round(point[0], 4) for point in points if point[0] is not None})
        ys = sorted({round(point[1], 4) for point in points if point[1] is not None})
        # A rectangular grid is evaluated in local XY; its generated points must
        # span the exact requested row/column counts and have symmetric margins.
        observed_margins = [round(xs[0], 4), round(float(geometry["bounds_mm"]["x"]) - xs[-1], 4),
                            round(ys[0], 4), round(float(geometry["bounds_mm"]["y"]) - ys[-1], 4)] if xs and ys else []
        margin_expected = expected.get("hole_grid_edge_margin_mm")
        checks["hole_grid_layout"] = {
            "expected_columns": counts["columns"], "expected_rows": counts["rows"],
            "observed_columns": len(xs), "observed_rows": len(ys), "observed_centers": points,
            "edge_margins_mm": observed_margins, "expected_edge_margin_mm": margin_expected,
            "passed": len(xs) == counts["columns"] and len(ys) == counts["rows"]
                      and len(points) == counts["columns"] * counts["rows"]
                      and (margin_expected is None or all(abs(value - margin_expected) <= 0.1 for value in observed_margins)),
        }
    if "minimum_hollow_components" in expected:
        operations_by_id = {operation.get("id"): operation for operation in operations}
        observed = sum(1 for component in document.get("components", [])
                       if operations_by_id.get(component.get("operation"), {}).get("kind") == "boolean"
                       and operations_by_id.get(component.get("operation"), {}).get("operation") == "subtract")
        checks["hollow_component_count"] = {"minimum": expected["minimum_hollow_components"], "observed": observed, "passed": observed >= expected["minimum_hollow_components"]}
    checks["valid_nonoverlapping_solids"] = {"solid_count": geometry["solid_count"], "overlap_pairs": geometry.get("overlap_pairs", []), "passed": geometry["solid_count"] == len(document.get("components", [])) and not geometry.get("overlap_pairs")}
    return {"checks": checks, "geometrically_correct": bool(checks) and all(check["passed"] for check in checks.values())}

ALL_CASES = CASES + UNSEEN_CASES
EVIDENCE = ROOT / "docs" / "evidence" / "slm-system-generation"
EVIDENCE.mkdir(parents=True, exist_ok=True)
OUTPUT_PATH = Path(os.environ.get(
    "AEROLITH_BENCHMARK_OUTPUT",
    str(EVIDENCE / "benchmark-recovery-15-plus-5-2026-12-29.json"),
))
stamp = datetime.now(timezone.utc).isoformat()
results = []

for index, case in enumerate(ALL_CASES, 1):
    started = time.perf_counter()
    row = {"case": case["id"], "cohort": "original_15" if index <= len(CASES) else "additional_unseen_5", "prompt": case["prompt"], "acceptance_expectations": EXPECTATIONS[case["id"]]}
    try:
        draft = create_tool_plan_draft(case["prompt"])
        row.update({"draft_id": draft["id"], "status": draft["status"], "elapsed_seconds": draft["elapsed_seconds"], "attempts": draft["attempts"], "error": draft.get("error"), "questions": draft.get("questions", [])})
        if draft["status"] == "preview_ready":
            document = draft["document"]
            row["document"] = document
            row["tool_plan"] = draft.get("attempts", [{}])[-1].get("tool_plan") if draft.get("attempts") else None
            row["geometry"] = draft["geometry"]
            _, result = geometry(draft["id"])
            import tempfile
            with tempfile.TemporaryDirectory(prefix="aerolith-benchmark-") as temporary_dir:
                step_path = Path(temporary_dir) / f"{case['id']}.step"
                step_bytes = export_step(draft["id"])
                step_path.write_bytes(step_bytes)
                step_check = validate_export_round_trip(step_path, "step", result["assembly"])
            row["exports"] = {"step_bytes": len(step_bytes), "step_validation": step_check}
            row["feature_evidence"] = {"operation_kinds": [op["kind"] for op in document["operations"]], "operation_count": len(document["operations"]), "components": len(document["components"]), "editable_parameters": len(document["parameters"]), "volume_mm3": draft["geometry"]["volume_mm3"], "bounds_mm": draft["geometry"]["bounds_mm"]}
            row["geometric_acceptance"] = evaluate_geometry(draft, EXPECTATIONS[case["id"]])
        else:
            row["feature_evidence"] = None
            row["geometric_acceptance"] = {"checks": {}, "geometrically_correct": False}
    except Exception as exc:
        row.update({"status": "benchmark_error", "error": f"{type(exc).__name__}: {exc}"})
    row["wall_seconds"] = round(time.perf_counter() - started, 3)
    results.append(row)
    output = {"started_at": stamp, "model": os.environ.get("AEROPKMECH_CAD_MODEL", "qwen2.5-coder:3b"), "runtime": "Ollama local; constrained typed tool-plan Studio path", "cases_completed": len(results), "original_cases": len(CASES), "additional_unseen_cases": len(UNSEEN_CASES), "cases": results}
    OUTPUT_PATH.write_text(json.dumps(output, indent=2), encoding="utf-8")
    print(json.dumps({"completed": index, "case": case["id"], "cohort": row["cohort"], "status": row["status"], "geometrically_correct": row["geometric_acceptance"]["geometrically_correct"], "seconds": row["wall_seconds"], "feature_evidence": row.get("feature_evidence")}, ensure_ascii=False), flush=True)

class MEMORYSTATUSEX(ctypes.Structure):
    _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong), ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong), ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong), ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong), ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]

memory = MEMORYSTATUSEX(); memory.dwLength = ctypes.sizeof(memory)
if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(memory)):
    output["system_memory_bytes"] = {"total": memory.ullTotalPhys, "available_after_benchmark": memory.ullAvailPhys}
output["completed_at"] = datetime.now(timezone.utc).isoformat()
output["preview_ready_count"] = sum(row["status"] == "preview_ready" for row in results)
output["geometrically_correct_count"] = sum(row.get("geometric_acceptance", {}).get("geometrically_correct", False) for row in results)
output["unresolved_count"] = sum(row["status"] != "preview_ready" for row in results)
output["geometrically_incorrect_preview_count"] = sum(row["status"] == "preview_ready" and not row.get("geometric_acceptance", {}).get("geometrically_correct", False) for row in results)
OUTPUT_PATH.write_text(json.dumps(output, indent=2), encoding="utf-8")
print(json.dumps({"benchmark_complete": True, "original_15_geometrically_correct": sum(row.get("geometric_acceptance", {}).get("geometrically_correct", False) for row in results if row["cohort"] == "original_15"), "additional_5_geometrically_correct": sum(row.get("geometric_acceptance", {}).get("geometrically_correct", False) for row in results if row["cohort"] == "additional_unseen_5"), "preview_ready": output["preview_ready_count"], "geometrically_incorrect_previews_not_counted": output["geometrically_incorrect_preview_count"], "report_data": str(EVIDENCE / "benchmark-recovery-15-plus-5-2026-12-29.json")}), flush=True)
