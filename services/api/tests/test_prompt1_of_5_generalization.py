"""Phase 1 unseen-input generalization, history/restore, and independent reference tests."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

REPO_ROOT = Path(__file__).resolve().parents[3]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from aeropkmech import ai_conversation, store
from aeropkmech.intelligence import extract_local, propose_parameter_edit, propose_specification
from aeropkmech.main import app
from aeropkmech.orchestration import orchestrate_prompt


def _isolated_client(tmp_path, monkeypatch) -> TestClient:
    monkeypatch.setattr(store, "DATA_DIR", tmp_path / "data")
    monkeypatch.setattr(store, "STATE_FILE", tmp_path / "data" / "project.json")
    monkeypatch.setattr("aeropkmech.main.ARTIFACTS", tmp_path / "artifacts")
    monkeypatch.setattr(ai_conversation, "_SESSION_STORE", {})
    return TestClient(app)


def test_negative_and_unit_variant_inputs_produce_explicit_validation_not_missing():
    gear_neg = propose_specification(
        "External spur gear pair: pinion 18 teeth, driven gear 54 teeth, module -2 mm, face width 12 mm, torque -10 Nm, 900 rpm"
    )
    assert gear_neg.can_commit is False
    assert gear_neg.validation_issues
    status_by_name = {p.name: p.status for p in gear_neg.parameters}
    assert status_by_name["module_mm"] == "INVALID"
    assert status_by_name["input_torque_Nm"] == "INVALID"

    gear_knm = extract_local("External spur gear pair: pinion 20 teeth, gear 60 teeth, module 4 mm, face width 35 mm, torque 0.25 kNm, speed 94.2478 rad/s")
    assert gear_knm.parsed is True
    assert gear_knm.proposal.input_torque_Nm == pytest.approx(250.0, abs=1e-6)
    assert gear_knm.proposal.input_speed_rpm == pytest.approx(900.0, abs=0.05)


def test_spur_gear_shaft_bore_allowed_while_unsupported_gear_types_rejected():
    bore_spec = propose_specification(
        "External spur gear pair with pinion 18 teeth, driven gear 54 teeth, module 2 mm, face width 12 mm, shaft bore 10 mm, torque 8 Nm, 900 rpm"
    )
    assert bore_spec.can_commit is True
    assert bore_spec.intent == "SUPPORTED_SPUR_GEAR_PAIR"

    helical_spec = propose_specification(
        "Design a helical gear pair with pinion 18 teeth, driven gear 54 teeth, module 2 mm, face width 12 mm, torque 8 Nm, 900 rpm"
    )
    assert helical_spec.can_commit is False
    assert helical_spec.unsupported_requests


def test_mechanical_orchestration_converts_units_validates_cross_fields_and_rejects_brackets():
    ok = orchestrate_prompt(
        "Pillow block shaft assembly: shaft diameter 4 cm, shaft length 0.48 m, "
        "baseplate length 40 cm, baseplate width 22 cm, housing center height 75 mm, "
        "coupling outer diameter 90 mm, torque 0.25 kNm, radial load 2.4 kN, 960 rpm, "
        "bearing dynamic rating C = 26 kN",
        explicit_family="mechanical_assembly",
    )
    assert ok.can_commit is True
    assert ok.extracted_parameters["shaft_diameter_mm"] == 40.0
    assert ok.extracted_parameters["shaft_length_mm"] == 480.0
    assert ok.extracted_parameters["transmitted_torque_Nm"] == 250.0
    assert ok.extracted_parameters["radial_load_N"] == 2400.0
    assert ok.extracted_parameters["bearing_dynamic_load_C_kN"] == 26.0

    bad = orchestrate_prompt(
        "Pillow block shaft assembly: shaft diameter 50 mm, coupling outer diameter 40 mm, "
        "shaft length 100 mm, baseplate length 400 mm, baseplate width 160 mm, "
        "torque 40 Nm, radial load 500 N, 1000 rpm",
        explicit_family="mechanical_assembly",
    )
    assert bad.can_commit is False
    assert bad.validation_issues

    bracket = orchestrate_prompt("Design a welded gusseted mounting bracket with 4 bolts")
    assert bracket.can_commit is False


def test_mechanical_history_inspect_and_restore_and_assistant_stress_analysis(tmp_path, monkeypatch):
    client = _isolated_client(tmp_path, monkeypatch)
    created = client.post("/api/v1/projects", json={"project_id": "mech-hist-01", "family_id": "mechanical_assembly"}).json()
    rev1 = created["revision"]
    updated = client.patch(
        "/api/v1/project/mechanical",
        json={"expected_revision": rev1, "shaft_diameter_mm": 32.0, "bearing_static_load_C0_kN": 18.0},
    ).json()
    assert updated["revision"] == rev1 + 1

    hist = client.get(f"/api/v1/project/history/{rev1}")
    assert hist.status_code == 200
    assert hist.json()["family"] == "mechanical_assembly"

    chat = client.post("/api/v1/assistant/chat", json={"message": "Calculate the shaft torsional stress and von Mises stress"}).json()
    assert "shaft torsional stress" in chat["reply"].lower()
    assert "MPa" in chat["reply"]

    restored = client.post(f"/api/v1/project/restore/{rev1}", json={"expected_revision": updated["revision"]})
    assert restored.status_code == 200, restored.text
    assert restored.json()["revision"] == updated["revision"] + 1
    assert restored.json()["requirements"]["shaft_diameter_mm"] == created["requirements"]["shaft_diameter_mm"]


def test_ev_battery_and_brake_generation_and_assistant_edit(tmp_path, monkeypatch):
    client = _isolated_client(tmp_path, monkeypatch)
    proj = client.post("/api/v1/projects", json={"project_id": "ev-pack-01", "family_id": "electric_vehicle"}).json()
    gen = client.post("/api/v1/project/vehicle/generate", json={
        "expected_revision": proj["revision"],
        "overall_length_mm": 4300, "overall_width_mm": 1820, "occupant_capacity": 4, "target_range_km": 320,
        "body_height_mm": 1460, "wheelbase_mm": 2650, "front_track_mm": 1580, "rear_track_mm": 1580,
        "tire_outer_diameter_mm": 660, "tire_width_mm": 225, "ground_clearance_mm": 150,
        "frame_rail_width_mm": 60, "frame_rail_height_mm": 85, "body_width_mm": 1260, "body_length_mm": 4300,
        "battery_pack_length_mm": 1500, "battery_pack_width_mm": 1100, "battery_pack_height_mm": 160,
        "brake_rotor_diameter_mm": 340,
    })
    assert gen.status_code == 200, gen.text
    ev = gen.json()
    assert ev["requirements"]["battery_pack_length_mm"]["value"] == 1500
    assert ev["requirements"]["brake_rotor_diameter_mm"]["value"] == 340

    chat = client.post("/api/v1/assistant/chat", json={"message": "Change brake rotor diameter to 360 mm"}).json()
    assert chat["requires_confirmation"] is True
    assert chat["pending_action"]["action_type"] == "update_vehicle_parameters"
    assert chat["pending_action"]["parameters"] == {"brake_rotor_diameter_mm": 360.0}


def test_independent_benchmark_suite_passes_all_45_scenarios(tmp_path):
    from benchmarks.run_benchmark import run_benchmark
    summary = run_benchmark(tmp_path / "bench-out")
    assert summary["reference_cases_passed"] == summary["reference_cases_total"]
    assert summary["total_scenarios"] >= 45
    assert summary["failed_scenarios"] == 0, [s for s in summary["scenarios"] if not s["passed"]]
    assert Path(tmp_path / "bench-out" / "benchmark_results.json").is_file()
