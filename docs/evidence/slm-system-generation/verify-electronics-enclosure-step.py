"""Reimport both Studio STEP files and independently validate solids and cavity probes."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import cadquery as cq

ROOT = Path(__file__).resolve().parent
CASES = {
    "original": {
        "file": "electronics-enclosure-original.step", "overall": (160, 100, 60), "body": (160, 100, 57),
        "lid": (160, 100, 3), "wall": 3, "interior": (154, 94, 54), "body_volume": 130296,
        "probes": [(80, 50, 30, False), (2, 50, 30, True), (3.5, 50, 30, False),
                   (80, 2, 30, True), (80, 3.5, 30, False), (80, 50, 2, True), (80, 50, 3.5, False)],
    },
    "modified": {
        "file": "electronics-enclosure-modified.step", "overall": (180, 100, 60), "body": (180, 100, 57),
        "lid": (180, 100, 3), "wall": 4, "interior": (172, 92, 53), "body_volume": 187328,
        "probes": [(90, 50, 30, False), (2, 50, 30, True), (4.5, 50, 30, False),
                   (90, 2, 30, True), (90, 4.5, 30, False), (90, 50, 3, True), (90, 50, 4.5, False)],
    },
}


def dimensions(shape: cq.Shape) -> tuple[float, float, float]:
    box = shape.BoundingBox()
    return tuple(round(value, 6) for value in (box.xlen, box.ylen, box.zlen))


def validate(name: str, case: dict) -> dict:
    path = ROOT / case["file"]
    data = path.read_bytes()
    assembly = cq.importers.importStep(str(path)).val()
    solids = assembly.Solids()
    solids.sort(key=lambda shape: shape.Volume(), reverse=True)
    if len(solids) != 2:
        raise AssertionError(f"{name}: expected two solids, found {len(solids)}")
    body, lid = solids
    probes = []
    for x, y, z, expected in case["probes"]:
        actual = body.isInside(cq.Vector(x, y, z), 1e-6)
        probes.append({"point_mm": [x, y, z], "expected_material": expected, "actual_material": actual, "passed": actual is expected})
    overlap = abs(body.intersect(lid).Volume())
    result = {
        "file": case["file"], "sha256": hashlib.sha256(data).hexdigest(), "bytes": len(data),
        "step_header": data.startswith(b"ISO-10303-21;"), "solid_count": len(solids),
        "all_solids_valid": all(shape.isValid() for shape in solids), "assembly_bounds_mm": dimensions(assembly),
        "body_bounds_mm": dimensions(body), "lid_bounds_mm": dimensions(lid), "body_volume_mm3": body.Volume(),
        "expected_body_volume_mm3": case["body_volume"], "wall_and_floor_thickness_mm": case["wall"],
        "expected_hollow_interior_mm": case["interior"], "component_overlap_volume_mm3": overlap,
        "material_probe_checks": probes,
    }
    result["passed"] = (
        result["step_header"] and result["all_solids_valid"] and dimensions(assembly) == case["overall"]
        and dimensions(body) == case["body"] and dimensions(lid) == case["lid"]
        and abs(body.Volume() - case["body_volume"]) < 1e-4 and overlap < 1e-5
        and all(probe["passed"] for probe in probes)
    )
    return result


report = {name: validate(name, case) for name, case in CASES.items()}
report["validator"] = "Independent CadQuery/OpenCascade STEP reimport and point-in-solid checks."
report["passed"] = all(report[name]["passed"] for name in CASES)
(ROOT / "electronics-enclosure-independent-occt.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
print(json.dumps(report, indent=2))
if not report["passed"]:
    raise SystemExit(1)
