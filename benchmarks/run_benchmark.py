"""Independent Unseen-Input Generalization & Reference Validation Benchmark for AEROLITH Phase 1.

Exercises >=45 scenarios across all supported families, incomplete/ambiguous cases,
invalid inputs, and modification workflows through the live FastAPI TestClient endpoints,
with isolated temporary storage, independent textbook mathematical references, and OCCT export reopening.
"""
from __future__ import annotations

import os

os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
os.environ.setdefault("OMP_NUM_THREADS", "1")
os.environ.setdefault("MKL_NUM_THREADS", "1")

import argparse
import hashlib
import json
import math
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
API_SRC = REPO_ROOT / "services" / "api"
if str(API_SRC) not in sys.path:
    sys.path.insert(0, str(API_SRC))

import cadquery as cq
from fastapi.testclient import TestClient
from OCP.BRep import BRep_Builder
from OCP.Bnd import Bnd_Box
from OCP.BRepBndLib import BRepBndLib
from OCP.StlAPI import StlAPI_Reader
from OCP.TopoDS import TopoDS_Compound

from aeropkmech import ai_conversation, store
from aeropkmech import main as api_main
from aeropkmech.materials import get_material


# ---------------------------------------------------------------------------
# Independent Reference Equations (Shigley / ISO 281 / Vehicle Dynamics)
# ---------------------------------------------------------------------------

SHIGLEY_TABLE_14_2 = [
    (12, 0.245), (13, 0.261), (14, 0.277), (15, 0.290), (16, 0.296),
    (17, 0.303), (18, 0.309), (19, 0.314), (20, 0.322), (22, 0.331),
    (24, 0.338), (26, 0.346), (28, 0.353), (30, 0.359), (34, 0.371),
    (38, 0.384), (43, 0.397), (50, 0.409), (60, 0.422), (75, 0.435),
    (100, 0.447), (120, 0.459), (150, 0.468), (300, 0.478),
]


def ref_lewis_y(teeth: int, alpha_deg: float) -> float | None:
    if abs(alpha_deg - 20.0) > 1e-6 or teeth < 12:
        return None
    if teeth >= SHIGLEY_TABLE_14_2[-1][0]:
        return SHIGLEY_TABLE_14_2[-1][1]
    for i in range(len(SHIGLEY_TABLE_14_2) - 1):
        z1, y1 = SHIGLEY_TABLE_14_2[i]
        z2, y2 = SHIGLEY_TABLE_14_2[i + 1]
        if z1 <= teeth <= z2:
            return round(y1 + (y2 - y1) * (teeth - z1) / (z2 - z1), 4)
    return None


def ref_gear_calculations(params: dict[str, Any], material_id: str | None) -> dict[str, Any]:
    z1 = int(params["pinion_teeth"])
    z2 = int(params["gear_teeth"])
    m = float(params["module_mm"])
    b = float(params["face_width_mm"])
    alpha_deg = float(params.get("pressure_angle_deg", 20.0))
    t1 = float(params["input_torque_Nm"])
    n1 = float(params["input_speed_rpm"])
    alpha = math.radians(alpha_deg)

    ratio = z2 / z1
    d1 = m * z1
    d2 = m * z2
    cd = 0.5 * (d1 + d2)
    ft = 2000.0 * t1 / d1
    fr = ft * math.tan(alpha)
    y1 = ref_lewis_y(z1, alpha_deg)
    y2 = ref_lewis_y(z2, alpha_deg)
    sb1 = ft / (b * m * y1) if y1 is not None else None
    sb2 = ft / (b * m * y2) if y2 is not None else None

    rb1, rb2 = 0.5 * d1 * math.cos(alpha), 0.5 * d2 * math.cos(alpha)
    ra1, ra2 = 0.5 * d1 + m, 0.5 * d2 + m
    pb = math.pi * m * math.cos(alpha)
    contact_ratio = (math.sqrt(ra1**2 - rb1**2) + math.sqrt(ra2**2 - rb2**2) - cd * math.sin(alpha)) / pb

    sf1 = None
    sigma_c = None
    if material_id:
        mat = get_material(material_id)
        if mat.yield_strength_MPa and sb1:
            sf1 = mat.yield_strength_MPa / sb1
        e_mpa = mat.elastic_modulus_GPa * 1000.0
        comp = 2.0 * (1.0 - mat.poissons_ratio**2) / e_mpa
        cp = math.sqrt(1.0 / (math.pi * comp))
        geom_i = (math.sin(alpha) * math.cos(alpha) / 2.0) * (ratio / (ratio + 1.0))
        sigma_c = cp * math.sqrt(ft / (b * d1 * geom_i))

    return {
        "gear_ratio": ratio,
        "center_distance_mm": cd,
        "pinion_pitch_diameter_mm": d1,
        "gear_pitch_diameter_mm": d2,
        "tangential_load_N": ft,
        "radial_force_N": fr,
        "contact_ratio": contact_ratio,
        "pinion_bending_stress_MPa": sb1,
        "gear_bending_stress_MPa": sb2,
        "pinion_static_safety_factor": sf1,
        "contact_stress_MPa": sigma_c,
        "output_speed_rpm": n1 / ratio,
        "ideal_output_torque_Nm": t1 * ratio,
    }


def ref_mechanical_calculations(params: dict[str, Any], material_id: str) -> dict[str, Any]:
    bp_l = float(params.get("baseplate_length_mm", 220.0))
    d_sh = float(params["shaft_diameter_mm"])
    l_sh = float(params["shaft_length_mm"])
    h_w = float(params.get("housing_width_mm", 36.0))
    l_coup = float(params.get("coupling_length_mm", 34.0))
    torque = float(params["transmitted_torque_Nm"])
    radial = float(params["radial_load_N"])
    rpm = float(params["speed_rpm"])
    c_kn = params.get("bearing_dynamic_load_C_kN")

    max_span = max(20.0, l_sh - 2.0 * l_coup - h_w - 6.0)
    span_mm = min(bp_l * 0.55, max_span)
    span_m = span_mm / 1000.0
    d_m = d_sh / 1000.0

    tau_mpa = (16.0 * torque) / (math.pi * d_m**3) / 1e6
    m_bend = radial * span_m / 4.0
    sigma_b_mpa = (32.0 * m_bend) / (math.pi * d_m**3) / 1e6
    vm_mpa = math.sqrt(sigma_b_mpa**2 + 3.0 * tau_mpa**2)

    mat = get_material(material_id)
    e_pa = mat.elastic_modulus_GPa * 1e9
    g_pa = (mat.shear_modulus_GPa if mat.shear_modulus_GPa is not None else mat.elastic_modulus_GPa / (2.0 * (1.0 + mat.poissons_ratio))) * 1e9
    j_m4 = math.pi * d_m**4 / 32.0
    i_m4 = math.pi * d_m**4 / 64.0
    twist_deg = math.degrees(torque * (l_sh / 1000.0) / (g_pa * j_m4))
    deflect_mm = (radial * span_m**3 / (48.0 * e_pa * i_m4)) * 1000.0
    sf = mat.yield_strength_MPa / vm_mpa if mat.yield_strength_MPa else None

    reaction_kn = (radial / 2.0) / 1000.0
    l10_h = ((float(c_kn) / reaction_kn) ** 3 * 1e6 / (60.0 * rpm)) if (c_kn and reaction_kn > 0) else None
    return {
        "bearing_span_mm": span_mm,
        "shaft_torsional_stress_MPa": tau_mpa,
        "shaft_bending_stress_MPa": sigma_b_mpa,
        "shaft_von_mises_stress_MPa": vm_mpa,
        "shaft_angle_of_twist_deg": twist_deg,
        "shaft_midspan_deflection_mm": deflect_mm,
        "shaft_yield_safety_factor": sf,
        "bearing_l10_life_hours": l10_h,
    }


def ref_ev_calculations(params: dict[str, Any]) -> dict[str, Any]:
    bl = float(params.get("battery_pack_length_mm", 1250.0))
    bw = float(params.get("battery_pack_width_mm", 1050.0))
    bh = float(params.get("battery_pack_height_mm", 150.0))
    body_w = float(params.get("body_width_mm", float(params["overall_width_mm"]) * 0.70))
    body_h = float(params.get("body_height_mm", 1400.0))
    vol_l = (bl * bw * bh) / 1e6
    kwh = vol_l * 0.18
    usable = kwh * 0.90
    v_mps = 80.0 / 3.6
    area = (body_w / 1000.0) * (body_h / 1000.0) * 0.82
    f_aero = 0.5 * 1.225 * 0.28 * area * v_mps**2
    f_roll = 0.011 * 1650.0 * 9.81
    p_kw = (f_aero + f_roll) * v_mps / (1000.0 * 0.88)
    est_range = (usable / p_kw) * 80.0
    return {
        "estimated_battery_volume_L": vol_l,
        "estimated_battery_capacity_kWh": kwh,
        "aerodynamic_drag_80kph_N": f_aero,
        "rolling_resistance_N": f_roll,
        "cruise_80kph_power_kW": p_kw,
        "estimated_cruise_range_km": est_range,
    }


# ---------------------------------------------------------------------------
# OCCT STEP / STL Reopen Verification
# ---------------------------------------------------------------------------


def verify_export_bytes(step_bytes: bytes, stl_bytes: bytes, expected_solids: int, workdir: Path, tag: str) -> dict[str, Any]:
    step_path = workdir / f"{tag}.step"
    stl_path = workdir / f"{tag}.stl"
    step_path.write_bytes(step_bytes)
    stl_path.write_bytes(stl_bytes)

    imported = cq.importers.importStep(str(step_path))
    solids = imported.solids().vals()
    step_valid = len(solids) == expected_solids and all(s.isValid() and s.Volume() > 0 for s in solids)
    bb = imported.val().BoundingBox()

    comp = TopoDS_Compound()
    BRep_Builder().MakeCompound(comp)
    reader = StlAPI_Reader()
    ok_stl = reader.Read(comp, str(stl_path))
    box = Bnd_Box()
    BRepBndLib.Add_s(comp, box)
    xmin, ymin, zmin, xmax, ymax, zmax = box.Get()
    stl_dims = (round(xmax - xmin, 2), round(ymax - ymin, 2), round(zmax - zmin, 2))

    return {
        "step_bytes": len(step_bytes),
        "stl_bytes": len(stl_bytes),
        "step_sha256": hashlib.sha256(step_bytes).hexdigest()[:16],
        "stl_sha256": hashlib.sha256(stl_bytes).hexdigest()[:16],
        "step_solids_actual": len(solids),
        "step_solids_expected": expected_solids,
        "step_valid": step_valid,
        "step_bbox_mm": [round(bb.xlen, 2), round(bb.ylen, 2), round(bb.zlen, 2)],
        "stl_reopen_ok": bool(ok_stl and all(d > 0 for d in stl_dims)),
        "stl_bbox_mm": list(stl_dims),
    }


def _close(a: float | None, b: float | None, rel: float = 1e-3, abs_tol: float = 0.05) -> bool:
    if a is None or b is None:
        return a is None and b is None
    return math.isclose(float(a), float(b), rel_tol=rel, abs_tol=abs_tol)


def run_benchmark(output_dir: Path) -> dict[str, Any]:
    raw_spec = json.loads((Path(__file__).resolve().parent / "unseen_input_scenarios.json").read_text(encoding="utf-8"))
    output_dir.mkdir(parents=True, exist_ok=True)
    results: list[dict[str, Any]] = []
    ref_results: list[dict[str, Any]] = []

    with tempfile.TemporaryDirectory(prefix="aerolith-bench-") as tmp_root:
        tmp = Path(tmp_root)
        store.DATA_DIR = tmp / "data"
        store.STATE_FILE = store.DATA_DIR / "project.json"
        api_main.ARTIFACTS = tmp / "artifacts"
        ai_conversation.CONV_DIR = tmp / "conversations"

        client = TestClient(api_main.app)

        # ---- Reference Cases ----
        for idx, rc in enumerate(raw_spec["reference_cases"]):
            pid = f"ref-case-{idx}"
            if rc["family"] == "spur_gear_pair":
                proj = client.post("/api/v1/projects", json={"project_id": pid, "family_id": "spur_gear_pair"}).json()
                patched = client.patch("/api/v1/project", json={
                    "expected_revision": proj["revision"],
                    "pinion_teeth": rc["pinion_teeth"],
                    "gear_teeth": rc["gear_teeth"],
                    "module_mm": rc["module_mm"],
                    "face_width_mm": rc["face_width_mm"],
                    "pressure_angle_deg": rc["pressure_angle_deg"],
                    "input_torque_Nm": rc["input_torque_Nm"],
                    "input_speed_rpm": rc["input_speed_rpm"],
                }).json()
                d = patched["derived"]
                ok = (
                    _close(d["tangential_load_N"], rc["expected_tangential_force_N"], rel=1e-6, abs_tol=1e-4)
                    and _close(d["pinion_bending_stress_MPa"], rc["expected_pinion_lewis_MPa"], rel=1e-3, abs_tol=0.05)
                    and _close(d["gear_bending_stress_MPa"], rc["expected_gear_lewis_MPa"], rel=1e-3, abs_tol=0.05)
                )
                ref_results.append({
                    "id": rc["id"], "passed": ok,
                    "observed": {"tangential_load_N": d["tangential_load_N"], "pinion_bending_stress_MPa": d["pinion_bending_stress_MPa"], "gear_bending_stress_MPa": d["gear_bending_stress_MPa"]},
                    "expected": {k: v for k, v in rc.items() if k.startswith("expected_")},
                })
            elif rc["family"] == "mechanical_assembly":
                proj = client.post("/api/v1/projects", json={"project_id": pid, "family_id": "mechanical_assembly"}).json()
                patched = client.patch("/api/v1/project/mechanical", json={
                    "expected_revision": proj["revision"],
                    "shaft_diameter_mm": rc["shaft_diameter_mm"],
                    "transmitted_torque_Nm": rc["transmitted_torque_Nm"],
                }).json()
                tau = patched["derived"]["shaft_torsional_stress_MPa"]
                ok = _close(tau, rc["expected_shaft_torsional_stress_MPa"], rel=1e-4, abs_tol=1e-3)
                ref_results.append({
                    "id": rc["id"], "passed": ok,
                    "observed": {"shaft_torsional_stress_MPa": tau},
                    "expected": {"expected_shaft_torsional_stress_MPa": rc["expected_shaft_torsional_stress_MPa"]},
                })

        # ---- 45 Unseen Scenarios ----
        for s_idx, sc in enumerate(raw_spec["scenarios"]):
            sid = sc["id"]
            cat = sc["category"]
            entry: dict[str, Any] = {
                "scenario_id": sid,
                "category": cat,
                "expected_behavior": sc["expected_behavior"],
                "passed": False,
                "failure_reason": None,
                "artifacts": {},
            }
            try:
                if cat == "gear":
                    if sc["input_mode"] == "nl_prompt":
                        orch = client.post("/api/v1/orchestrate/interpret", json={"text": sc["prompt"], "family_id": "spur_gear_pair"}).json()
                        spec = client.post("/api/v1/specifications/propose", json={"text": sc["prompt"]}).json()
                        if sc["expected_behavior"] == "unsupported_scope_rejected":
                            ok = (not orch["can_commit"]) and (not spec["can_commit"]) and bool(spec["unsupported_requests"])
                            entry.update(passed=ok, status="REJECTED_UNSUPPORTED", detail=spec["unsupported_requests"])
                            results.append(entry)
                            continue
                        assert orch["can_commit"] and spec["can_commit"], f"Interpret failed: {orch}"
                        for k, v in sc["expected_params"].items():
                            assert _close(orch["extracted_parameters"].get(k), v, rel=1e-4, abs_tol=1e-3), f"Mismatch {k}: {orch['extracted_parameters'].get(k)} != {v}"
                        params = {k: orch["extracted_parameters"][k] for k in ("pinion_teeth", "gear_teeth", "module_mm", "face_width_mm", "pressure_angle_deg", "input_torque_Nm", "input_speed_rpm")}
                        for opt in ("bore_diameter_mm", "hub_diameter_mm", "hub_length_mm"):
                            if orch["extracted_parameters"].get(opt) is not None:
                                params[opt] = orch["extracted_parameters"][opt]
                    else:
                        params = dict(sc["params"])

                    pid = f"bench-{sid.lower()}"
                    proj = client.post("/api/v1/projects", json={"project_id": pid, "family_id": "spur_gear_pair", "material_id": sc.get("material_id")}).json()
                    patched = client.patch("/api/v1/project", json={"expected_revision": proj["revision"], **params}).json()
                    d = patched["derived"]
                    ref = ref_gear_calculations(params, sc.get("material_id"))
                    assert _close(d["gear_ratio"], ref["gear_ratio"], rel=1e-6, abs_tol=1e-6)
                    assert _close(d["center_distance_mm"], ref["center_distance_mm"], rel=1e-6, abs_tol=1e-5)
                    assert _close(d["tangential_load_N"], ref["tangential_load_N"], rel=1e-4, abs_tol=0.05)
                    assert _close(d["radial_force_N"], ref["radial_force_N"], rel=1e-3, abs_tol=0.05)
                    assert _close(d["contact_ratio"], ref["contact_ratio"], rel=1e-3, abs_tol=0.005)
                    assert _close(d["pinion_bending_stress_MPa"], ref["pinion_bending_stress_MPa"], rel=1e-3, abs_tol=0.1)
                    assert _close(d["contact_stress_MPa"], ref["contact_stress_MPa"], rel=1e-3, abs_tol=0.5)
                    assert _close(d["pinion_static_safety_factor"], ref["pinion_static_safety_factor"], rel=1e-2, abs_tol=0.05)

                    assess = client.get("/api/v1/project/assessment").json()
                    assert assess["overall_status"] in {"PARTIAL", "FAIL"}  # never unconditional PASS
                    bom = client.get(f"/api/v1/project/bom?expected_revision={patched['revision']}").json()
                    assert bom["revision"] == patched["revision"] and len(bom["items"]) == 2
                    cad_val = client.get("/api/v1/project/cad-validation").json()
                    assert cad_val["overall_valid"], f"CAD invalid: {cad_val['issues']}"

                    step_res = client.get(f"/api/v1/export/step?expected_revision={patched['revision']}")
                    stl_res = client.get(f"/api/v1/export/stl?expected_revision={patched['revision']}")
                    assert step_res.status_code == 200 and stl_res.status_code == 200
                    exp_info = verify_export_bytes(step_res.content, stl_res.content, 2, tmp, pid)
                    assert exp_info["step_valid"] and exp_info["stl_reopen_ok"]
                    if sid == "GEAR-01":
                        rep_dir = output_dir / "representative_exports"
                        rep_dir.mkdir(parents=True, exist_ok=True)
                        (rep_dir / "gear_01.step").write_bytes(step_res.content)
                        (rep_dir / "gear_01.stl").write_bytes(stl_res.content)
                    entry.update(passed=True, status=assess["overall_status"], artifacts=exp_info)

                elif cat == "mechanical":
                    if sc["input_mode"] == "nl_prompt":
                        orch = client.post("/api/v1/orchestrate/interpret", json={"text": sc["prompt"], "family_id": "mechanical_assembly"}).json()
                        if sc["expected_behavior"] == "unsupported_scope_rejected":
                            ok = (not orch["can_commit"]) and bool(orch["unsupported_requests"])
                            entry.update(passed=ok, status="REJECTED_UNSUPPORTED", detail=orch["unsupported_requests"])
                            results.append(entry)
                            continue
                        assert orch["can_commit"], f"Mechanical interpret failed: {orch}"
                        for k, v in sc["expected_params"].items():
                            assert _close(orch["extracted_parameters"].get(k), v, rel=1e-4, abs_tol=1e-2), f"{k}: {orch['extracted_parameters'].get(k)} != {v}"
                        params = dict(orch["extracted_parameters"])
                    else:
                        params = dict(sc["params"])

                    pid = f"bench-{sid.lower()}"
                    proj = client.post("/api/v1/projects", json={"project_id": pid, "family_id": "mechanical_assembly", "material_id": sc.get("material_id", "aisi_1045_steel")}).json()
                    patched = client.patch("/api/v1/project/mechanical", json={"expected_revision": proj["revision"], **params}).json()
                    d = patched["derived"]
                    ref = ref_mechanical_calculations(params, sc.get("material_id", "aisi_1045_steel"))
                    assert _close(d["bearing_span_mm"], ref["bearing_span_mm"], rel=1e-4, abs_tol=0.05)
                    assert _close(d["shaft_torsional_stress_MPa"], ref["shaft_torsional_stress_MPa"], rel=1e-4, abs_tol=0.01)
                    assert _close(d["shaft_bending_stress_MPa"], ref["shaft_bending_stress_MPa"], rel=1e-4, abs_tol=0.05)
                    assert _close(d["shaft_von_mises_stress_MPa"], ref["shaft_von_mises_stress_MPa"], rel=1e-4, abs_tol=0.05)
                    assert _close(d["shaft_angle_of_twist_deg"], ref["shaft_angle_of_twist_deg"], rel=1e-3, abs_tol=0.005)
                    assert _close(d["shaft_midspan_deflection_mm"], ref["shaft_midspan_deflection_mm"], rel=1e-3, abs_tol=0.002)
                    assert _close(d["bearing_l10_life_hours"], ref["bearing_l10_life_hours"], rel=1e-3, abs_tol=1.0)

                    assess = client.get("/api/v1/project/assessment").json()
                    if sc["expected_behavior"] == "valid_project_high_stress_fails_with_recommendation":
                        assert assess["overall_status"] == "FAIL" and len(assess["recommendations"]) >= 1
                    elif sc["expected_behavior"] == "valid_project_unknown_bearing_l10":
                        l10_chk = next(c for c in assess["checks"] if c["check_id"] == "mech.bearing_l10_life")
                        assert l10_chk["status"] == "UNKNOWN"
                    else:
                        assert assess["overall_status"] in {"PARTIAL", "FAIL"}

                    cad_val = client.get("/api/v1/project/cad-validation").json()
                    assert cad_val["overall_valid"], f"Mechanical CAD invalid: {cad_val['issues']}"
                    step_res = client.get(f"/api/v1/export/step?expected_revision={patched['revision']}")
                    stl_res = client.get(f"/api/v1/export/stl?expected_revision={patched['revision']}")
                    assert step_res.status_code == 200 and stl_res.status_code == 200
                    expected_solids = {"baseplate": 1, "pillow_left": 1, "pillow_right": 1, "shaft": 1, "coupling": 1, "fasteners": 4}
                    exp_info = verify_export_bytes(step_res.content, stl_res.content, sum(expected_solids.values()), tmp, pid)
                    assert exp_info["step_valid"] and exp_info["stl_reopen_ok"]
                    if sid == "MECH-01":
                        rep_dir = output_dir / "representative_exports"
                        rep_dir.mkdir(parents=True, exist_ok=True)
                        (rep_dir / "mech_01.step").write_bytes(step_res.content)
                        (rep_dir / "mech_01.stl").write_bytes(stl_res.content)
                    entry.update(passed=True, status=assess["overall_status"], artifacts=exp_info)

                elif cat == "ev":
                    if sc["input_mode"] == "nl_prompt":
                        orch = client.post("/api/v1/orchestrate/interpret", json={"text": sc["prompt"], "family_id": "electric_vehicle"}).json()
                        spec = client.post("/api/v1/specifications/propose", json={"text": sc["prompt"]}).json()
                        if sc["expected_behavior"] == "partial_with_unsupported_requests_blocked":
                            ok = (not orch["can_commit"]) and bool(spec["unsupported_requests"])
                            entry.update(passed=ok, status="PARTIAL_UNSUPPORTED", detail=spec["unsupported_requests"])
                            results.append(entry)
                            continue
                        assert orch["can_commit"] and spec["can_commit"], f"EV interpret failed: {orch}"
                        for k, v in sc["expected_params"].items():
                            assert _close(orch["extracted_parameters"].get(k), v, rel=1e-4, abs_tol=1e-2)
                        params_map = {item["name"]: item for item in spec["parameters"]}
                        all_fields = (
                            "overall_length_mm", "overall_width_mm", "occupant_capacity", "target_range_km",
                            "body_height_mm", "wheelbase_mm", "front_track_mm", "rear_track_mm",
                            "tire_outer_diameter_mm", "tire_width_mm", "ground_clearance_mm",
                            "frame_rail_width_mm", "frame_rail_height_mm", "body_width_mm", "body_length_mm",
                            "battery_pack_length_mm", "battery_pack_width_mm", "battery_pack_height_mm", "brake_rotor_diameter_mm",
                        )
                        gen_body: dict[str, Any] = {f: params_map[f]["value"] for f in all_fields}
                        prov = {f: ("USER_PROVIDED" if params_map[f]["source"] == "user-provided" else "ASSUMED") for f in all_fields}
                        prov["propulsion_type"] = "USER_PROVIDED"
                        evid = {f: params_map[f]["evidence"] for f in all_fields if params_map[f].get("evidence")}
                    else:
                        gen_body = dict(sc["params"])
                        prov = {k: "ASSUMED" for k in gen_body}
                        evid = {}

                    pid = f"bench-{sid.lower()}"
                    proj = client.post("/api/v1/projects", json={"project_id": pid, "family_id": "electric_vehicle"}).json()
                    committed = client.post("/api/v1/project/vehicle/generate", json={
                        **gen_body,
                        "expected_revision": proj["revision"],
                        "provenance": prov,
                        "evidence": evid,
                        "source_prompt": sc.get("prompt"),
                    })
                    assert committed.status_code == 200, committed.text
                    ev_proj = committed.json()
                    d = ev_proj["derived"]
                    ref = ref_ev_calculations(gen_body)
                    assert d["component_count"] == 31
                    assert _close(d["estimated_battery_capacity_kWh"], ref["estimated_battery_capacity_kWh"], rel=1e-3, abs_tol=0.05)
                    assert _close(d["estimated_cruise_range_km"], ref["estimated_cruise_range_km"], rel=1e-3, abs_tol=0.2)
                    assert d["calculation_status"]["safety"] == "UNSUPPORTED"
                    cad_val = client.get("/api/v1/project/cad-validation").json()
                    assert cad_val["overall_valid"] and len(cad_val["solids"]) == 31
                    step_res = client.get(f"/api/v1/export/step?expected_revision={ev_proj['revision']}")
                    stl_res = client.get(f"/api/v1/export/stl?expected_revision={ev_proj['revision']}")
                    assert step_res.status_code == 200 and stl_res.status_code == 200
                    exp_info = verify_export_bytes(step_res.content, stl_res.content, 31, tmp, pid)
                    assert exp_info["step_valid"] and exp_info["stl_reopen_ok"]
                    if sid == "EV-01":
                        rep_dir = output_dir / "representative_exports"
                        rep_dir.mkdir(parents=True, exist_ok=True)
                        (rep_dir / "ev_01.step").write_bytes(step_res.content)
                        (rep_dir / "ev_01.stl").write_bytes(stl_res.content)
                    entry.update(passed=True, status="CONCEPTUAL_VALID", artifacts=exp_info)

                elif cat == "ambiguous":
                    body = {"text": sc["prompt"]}
                    if "family_hint" in sc:
                        body["family_id"] = sc["family_hint"]
                    orch = client.post("/api/v1/orchestrate/interpret", json=body).json()
                    ok = (not orch["can_commit"]) and bool(orch["missing_parameters"] or orch["contradictions"] or orch["unsupported_requests"])
                    entry.update(passed=ok, status="CLARIFICATION_OR_REJECTED", detail={
                        "can_commit": orch["can_commit"],
                        "missing": orch["missing_parameters"],
                        "contradictions": orch["contradictions"],
                        "unsupported": orch["unsupported_requests"],
                    })

                elif cat == "invalid":
                    orch = client.post("/api/v1/orchestrate/interpret", json={"text": sc["prompt"], "family_id": sc["family_hint"]}).json()
                    ok = not orch["can_commit"] and bool(orch["validation_issues"] or orch["contradictions"] or orch["unsupported_requests"])
                    # Also test direct invalid API payload rejection where applicable
                    if sid == "INV-04":
                        proj = client.post("/api/v1/projects", json={"project_id": "bench-inv04", "family_id": "mechanical_assembly"}).json()
                        bad = client.patch("/api/v1/project/mechanical", json={"expected_revision": proj["revision"], "shaft_diameter_mm": 50.0, "coupling_outer_diameter_mm": 40.0})
                        ok = ok and bad.status_code == 422
                    elif sid == "INV-05":
                        proj = client.post("/api/v1/projects", json={"project_id": "bench-inv05", "family_id": "electric_vehicle"}).json()
                        bad = client.patch("/api/v1/project/vehicle", json={"expected_revision": proj["revision"], "wheelbase_mm": 3600.0, "tire_outer_diameter_mm": 900.0})
                        ok = ok and bad.status_code == 422
                    entry.update(passed=ok, status="INVALID_REJECTED", detail={"validation_issues": orch["validation_issues"], "contradictions": orch["contradictions"]})

                elif cat == "modification":
                    if sid == "MOD-01":
                        p = client.post("/api/v1/projects", json={"project_id": "bench-mod01", "family_id": "spur_gear_pair"}).json()
                        step1 = client.get(f"/api/v1/export/step?expected_revision={p['revision']}").content
                        chat = client.post("/api/v1/assistant/chat", json={"message": "Change module to 3 mm"}).json()
                        assert chat["requires_confirmation"] and chat["pending_action"]["action_type"] == "update_gear_parameters"
                        p2 = client.post("/api/v1/assistant/confirm", json={**chat["pending_action"], "session_id": chat["session_id"]}).json()
                        assert p2["revision"] == p["revision"] + 1 and p2["derived"]["center_distance_mm"] == 108.0
                        stale_exp = client.get(f"/api/v1/export/step?expected_revision={p['revision']}")
                        assert stale_exp.status_code == 409
                        step2 = client.get(f"/api/v1/export/step?expected_revision={p2['revision']}").content
                        bom2 = client.get(f"/api/v1/project/bom?expected_revision={p2['revision']}").json()
                        assert step1 != step2 and bom2["revision"] == p2["revision"]
                        entry.update(passed=True, status="PASS", detail={"rev_before": p["revision"], "rev_after": p2["revision"]})

                    elif sid == "MOD-02":
                        p = client.post("/api/v1/projects", json={"project_id": "bench-mod02", "family_id": "spur_gear_pair"}).json()
                        a1 = client.get("/api/v1/project/assessment").json()
                        sf1 = next(c for c in a1["checks"] if c["check_id"] == "gear.pinion_lewis_static_sf")
                        assert sf1["status"] == "UNKNOWN"
                        p2 = client.post("/api/v1/project/material", json={"material_id": "aisi_1045_steel", "expected_revision": p["revision"]}).json()
                        p3 = client.patch("/api/v1/project", json={"expected_revision": p2["revision"], "input_torque_Nm": 65.0}).json()
                        a3 = client.get("/api/v1/project/assessment").json()
                        sf3 = next(c for c in a3["checks"] if c["check_id"] == "gear.pinion_lewis_static_sf")
                        cost3 = client.get("/api/v1/project/costing").json()
                        assert sf3["status"] == "FAIL" and a3["recommendations"] and cost3["material_subtotal_inr"] > 0
                        entry.update(passed=True, status="PASS", detail={"sf_after": sf3["observed_value"]})

                    elif sid == "MOD-03":
                        p = client.post("/api/v1/projects", json={"project_id": "bench-mod03", "family_id": "mechanical_assembly"}).json()
                        chat = client.post("/api/v1/assistant/chat", json={"message": "Set shaft diameter to 32 mm and radial load to 900 N"}).json()
                        assert chat["requires_confirmation"] and chat["pending_action"]["action_type"] == "update_mechanical_parameters"
                        p2 = client.post("/api/v1/assistant/confirm", json={**chat["pending_action"], "session_id": chat["session_id"]}).json()
                        assert p2["revision"] == p["revision"] + 1 and p2["requirements"]["shaft_diameter_mm"] == 32.0
                        restored = client.post(f"/api/v1/project/restore/{p['revision']}", json={"expected_revision": p2["revision"]}).json()
                        assert restored["revision"] == p2["revision"] + 1 and restored["requirements"]["shaft_diameter_mm"] == p["requirements"]["shaft_diameter_mm"]
                        entry.update(passed=True, status="PASS", detail={"restored_rev": restored["revision"]})

                    elif sid == "MOD-04":
                        p = client.post("/api/v1/projects", json={"project_id": "bench-mod04", "family_id": "electric_vehicle"}).json()
                        chat = client.post("/api/v1/assistant/chat", json={"message": "Change battery pack length to 1500 mm"}).json()
                        assert chat["requires_confirmation"] and chat["pending_action"]["action_type"] == "update_vehicle_parameters"
                        p2 = client.post("/api/v1/assistant/confirm", json={**chat["pending_action"], "session_id": chat["session_id"]}).json()
                        p3 = client.patch("/api/v1/project/vehicle", json={"expected_revision": p2["revision"], "brake_rotor_diameter_mm": 350.0, "wheelbase_mm": 2650.0}).json()
                        assert p3["revision"] == p["revision"] + 2
                        assert p3["derived"]["estimated_battery_capacity_kWh"] > p["derived"]["estimated_battery_capacity_kWh"]
                        assert p3["derived"]["brake_rotor_swept_area_cm2"] > p["derived"]["brake_rotor_swept_area_cm2"]
                        cad_val = client.get("/api/v1/project/cad-validation").json()
                        assert cad_val["overall_valid"] and len(cad_val["solids"]) == 31
                        entry.update(passed=True, status="PASS", detail={"kwh_before": p["derived"]["estimated_battery_capacity_kWh"], "kwh_after": p3["derived"]["estimated_battery_capacity_kWh"]})

                    elif sid == "MOD-05":
                        p = client.post("/api/v1/projects", json={"project_id": "bench-mod05", "family_id": "spur_gear_pair"}).json()
                        p2 = client.patch("/api/v1/project", json={"expected_revision": p["revision"], "module_mm": 2.5}).json()
                        stale_patch = client.patch("/api/v1/project", json={"expected_revision": p["revision"], "module_mm": 3.0})
                        stale_pdf = client.get(f"/api/v1/project/drawing.pdf?expected_revision={p['revision']}")
                        stale_confirm = client.post("/api/v1/assistant/confirm", json={"action_type": "update_gear_parameters", "parameters": {"module_mm": 3.0}, "expected_revision": p["revision"]})
                        assert stale_patch.status_code == 409 and stale_pdf.status_code == 409 and stale_confirm.status_code == 409
                        assert client.get("/api/v1/project").json()["revision"] == p2["revision"]
                        entry.update(passed=True, status="PASS")

            except Exception as exc:
                entry["passed"] = False
                entry["failure_reason"] = f"{type(exc).__name__}: {exc}"
            results.append(entry)

    passed_count = sum(1 for r in results if r["passed"])
    ref_passed = sum(1 for r in ref_results if r["passed"])
    summary = {
        "schema_version": "1.0",
        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "total_scenarios": len(results),
        "passed_scenarios": passed_count,
        "failed_scenarios": len(results) - passed_count,
        "reference_cases_total": len(ref_results),
        "reference_cases_passed": ref_passed,
        "by_category": {
            cat: {
                "total": sum(1 for r in results if r["category"] == cat),
                "passed": sum(1 for r in results if r["category"] == cat and r["passed"]),
            }
            for cat in ("gear", "mechanical", "ev", "ambiguous", "invalid", "modification")
        },
        "reference_results": ref_results,
        "scenarios": results,
        "limitations": [
            "Deterministic engineering suite benchmark; experimental local SLM remains disabled.",
            "EV outputs measure conceptual packaging envelopes and simplified steady cruise equations only.",
            "CAD export validation checks OCCT solid validity, counts, and bounding envelope roundtrip rather than tolerance-stack manufacturing readiness.",
        ],
    }

    (output_dir / "benchmark_results.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")

    md = [
        "# AEROLITH Phase 1 Unseen-Input Benchmark Report",
        "",
        f"**Run UTC:** `{summary['timestamp_utc']}`",
        f"**Reference Cases:** `{ref_passed}/{len(ref_results)}` passed",
        f"**Unseen Scenarios:** `{passed_count}/{len(results)}` passed",
        "",
        "## Category Breakdown",
        "",
        "| Category | Passed | Total |",
        "|---|---:|---:|",
    ]
    for cat, stats in summary["by_category"].items():
        md.append(f"| {cat} | {stats['passed']} | {stats['total']} |")
    md.extend(["", "## Scenario Outcomes", "", "| ID | Category | Expected | Result | Notes |", "|---|---|---|---|---|"])
    for r in results:
        status = "PASS" if r["passed"] else "FAIL"
        note = r["failure_reason"] or (f"STEP solids={r['artifacts']['step_solids_actual']}, STL ok={r['artifacts']['stl_reopen_ok']}" if r.get("artifacts") else str(r.get("status", "")))
        md.append(f"| {r['scenario_id']} | {r['category']} | {r['expected_behavior']} | **{status}** | {note} |")
    (output_dir / "benchmark_report.md").write_text("\n".join(md) + "\n", encoding="utf-8")
    return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", default=str(REPO_ROOT / "docs" / "evidence" / "prompt1-of-5"))
    args = parser.parse_args()
    report = run_benchmark(Path(args.out))
    print(json.dumps({
        "passed": report["passed_scenarios"],
        "total": report["total_scenarios"],
        "ref_passed": report["reference_cases_passed"],
        "ref_total": report["reference_cases_total"],
        "by_category": report["by_category"],
    }, indent=2))
    if report["failed_scenarios"] > 0 or report["reference_cases_passed"] != report["reference_cases_total"]:
        sys.exit(1)
