"""Run the shared local SLM CAD pathway on 15 distinct requests; no shape templates."""
from __future__ import annotations

import ctypes
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "services" / "api"))
from aeropkmech.cad_generation import create_draft, export_step, export_stl, geometry  # noqa: E402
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

EVIDENCE = ROOT / "docs" / "evidence" / "slm-core"
EVIDENCE.mkdir(parents=True, exist_ok=True)
stamp = datetime.now(timezone.utc).isoformat()
results = []

for index, case in enumerate(CASES, 1):
    started = time.perf_counter()
    row = {"case": case["id"], "prompt": case["prompt"]}
    try:
        draft = create_draft(case["prompt"])
        row.update({"draft_id": draft["id"], "status": draft["status"], "elapsed_seconds": draft["elapsed_seconds"], "attempts": draft["attempts"], "error": draft.get("error"), "questions": draft.get("questions", [])})
        if draft["status"] == "preview_ready":
            document = draft["document"]
            row["document"] = document
            row["geometry"] = draft["geometry"]
            step_path, stl_path = EVIDENCE / f"{case['id']}.step", EVIDENCE / f"{case['id']}.stl"
            step_path.write_bytes(export_step(draft["id"]))
            stl_path.write_bytes(export_stl(draft["id"]))
            _, result = geometry(draft["id"])
            step_check = validate_export_round_trip(step_path, "step", result["assembly"])
            stl_check = validate_export_round_trip(stl_path, "stl", result["assembly"])
            row["exports"] = {"step_bytes": step_path.stat().st_size, "stl_bytes": stl_path.stat().st_size, "step_validation": step_check, "stl_validation": stl_check}
            row["feature_evidence"] = {"operation_kinds": [op["kind"] for op in document["operations"]], "operation_count": len(document["operations"]), "components": len(document["components"]), "editable_parameters": len(document["parameters"]), "volume_mm3": draft["geometry"]["volume_mm3"], "bounds_mm": draft["geometry"]["bounds_mm"]}
        else:
            row["feature_evidence"] = None
    except Exception as exc:
        row.update({"status": "benchmark_error", "error": f"{type(exc).__name__}: {exc}"})
    row["wall_seconds"] = round(time.perf_counter() - started, 3)
    results.append(row)
    output = {"started_at": stamp, "model": "qwen2.5-coder:3b", "runtime": "Ollama local", "cases_completed": len(results), "cases": results}
    (EVIDENCE / "benchmark-2026-12-25.json").write_text(json.dumps(output, indent=2), encoding="utf-8")
    print(json.dumps({"completed": index, "case": case["id"], "status": row["status"], "seconds": row["wall_seconds"], "feature_evidence": row.get("feature_evidence")}, ensure_ascii=False), flush=True)

class MEMORYSTATUSEX(ctypes.Structure):
    _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong), ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong), ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong), ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong), ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]

memory = MEMORYSTATUSEX(); memory.dwLength = ctypes.sizeof(memory)
if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(memory)):
    output["system_memory_bytes"] = {"total": memory.ullTotalPhys, "available_after_benchmark": memory.ullAvailPhys}
output["completed_at"] = datetime.now(timezone.utc).isoformat()
output["preview_ready_count"] = sum(row["status"] == "preview_ready" for row in results)
output["unresolved_count"] = sum(row["status"] != "preview_ready" for row in results)
(EVIDENCE / "benchmark-2026-12-25.json").write_text(json.dumps(output, indent=2), encoding="utf-8")
print(json.dumps({"benchmark_complete": True, "preview_ready": output["preview_ready_count"], "unresolved": output["unresolved_count"], "report_data": str(EVIDENCE / "benchmark-2026-12-25.json")}), flush=True)
