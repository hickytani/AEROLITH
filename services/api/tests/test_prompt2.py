"""Prompt 2 regression & integration tests: parametric CAD engine, feature builders,
EV brake/battery parameters, mechanical assembly evidence/modifications, and CAD validation endpoints.
"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from aeropkmech import cad_engine, store
from aeropkmech.automotive import vehicle_component_solids
from aeropkmech.families import get_family
from aeropkmech.main import app
from aeropkmech.mechanical import (
    default_mechanical_design,
    mechanical_assembly_constraints,
    mechanical_cad_validation,
)


@pytest.fixture
def isolated_project(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "STATE_FILE", tmp_path / "project.json")
    return tmp_path


class TestCADEngine:
    def test_chamfered_plate_with_holes_valid(self):
        solid = cad_engine.chamfered_plate_with_holes(
            length_mm=220.0,
            width_mm=120.0,
            thickness_mm=14.0,
            hole_positions_xy=[(-90.0, -40.0), (90.0, 40.0)],
            hole_diameter_mm=10.5,
        )
        res = cad_engine.validate_solid(solid, "plate")
        assert res.is_valid
        assert res.has_positive_volume
        assert res.volume_mm3 > 0

    def test_pillow_block_housing_valid(self):
        solid = cad_engine.pillow_block_housing(
            shaft_diameter_mm=24.0,
            housing_center_height_mm=48.0,
            housing_width_mm=36.0,
            baseplate_thickness_mm=14.0,
            fastener_diameter_mm=10.0,
            x_pos_mm=0.0,
        )
        res = cad_engine.validate_solid(solid, "pillow")
        assert res.is_valid
        assert res.has_positive_volume

    def test_stepped_shaft_with_keyway_valid(self):
        solid = cad_engine.stepped_shaft_with_keyway(
            shaft_diameter_mm=24.0,
            shaft_length_mm=240.0,
            center_z_mm=62.0,
        )
        res = cad_engine.validate_solid(solid, "shaft")
        assert res.is_valid
        assert res.has_positive_volume

    def test_flanged_coupling_valid(self):
        solid = cad_engine.flanged_coupling(
            outer_diameter_mm=56.0,
            coupling_length_mm=34.0,
            bore_diameter_mm=24.1,
            x_pos_mm=100.0,
            center_z_mm=62.0,
        )
        res = cad_engine.validate_solid(solid, "coupling")
        assert res.is_valid
        assert res.has_positive_volume

    def test_hex_fastener_valid(self):
        solid = cad_engine.hex_fastener(
            shank_diameter_mm=10.0,
            shank_length_mm=25.0,
            x_mm=0.0,
            y_mm=0.0,
            seat_z_mm=14.0,
        )
        res = cad_engine.validate_solid(solid, "bolt")
        assert res.is_valid
        assert res.has_positive_volume

    def test_gusseted_bracket_valid(self):
        solid = cad_engine.gusseted_bracket(
            base_length_mm=60.0,
            wall_height_mm=70.0,
            width_mm=40.0,
            thickness_mm=8.0,
        )
        res = cad_engine.validate_solid(solid, "bracket")
        assert res.is_valid
        assert res.has_positive_volume

    def test_brake_rotor_disc_valid(self):
        solid = cad_engine.brake_rotor_disc(outer_diameter_mm=310.0, thickness_mm=24.0)
        res = cad_engine.validate_solid(solid, "rotor")
        assert res.is_valid
        assert res.has_positive_volume

    def test_compute_affected_components(self):
        deps = {
            "pinion_teeth": {"pinion"},
            "gear_teeth": {"gear"},
            "module_mm": {"pinion", "gear"},
        }
        affected = cad_engine.compute_affected_components(deps, ["pinion_teeth"])
        assert affected == ["pinion"]
        affected_all = cad_engine.compute_affected_components(deps, ["module_mm"])
        assert affected_all == ["gear", "pinion"]


class TestGearMeshValidation:
    def test_standard_pair_passes(self):
        res = cad_engine.validate_gear_mesh(20, 40, 2.0, 20.0, 60.0)
        assert res.status == "PASSED"
        assert res.nominal_center_distance_mm == pytest.approx(60.0)
        assert res.transverse_contact_ratio > 1.2
        assert not res.pinion_undercut_risk

    def test_undercut_pinion_warns(self):
        res = cad_engine.validate_gear_mesh(12, 40, 2.0, 20.0, 52.0)
        assert res.status == "WARNING"
        assert res.pinion_undercut_risk

    def test_wrong_center_distance_fails(self):
        res = cad_engine.validate_gear_mesh(20, 40, 2.0, 20.0, 75.0)
        assert res.status == "FAILED"
        assert res.center_distance_error_mm == pytest.approx(15.0)


class TestMechanicalCADValidation:
    def test_default_mechanical_cad_validation_passes(self):
        design = default_mechanical_design()
        report = mechanical_cad_validation(design)
        assert report.overall_valid, f"Unexpected validation issues: {report.issues}"
        assert len(report.solids) == 6
        assert all(s.is_valid and s.has_positive_volume for s in report.solids)

    def test_mechanical_assembly_constraints_count_and_kinds(self):
        design = default_mechanical_design()
        constraints = mechanical_assembly_constraints(design)
        assert len(constraints) == 6
        kinds = {c.kind for c in constraints}
        assert kinds == {"planar_mate", "coaxial", "bolted_joint"}


class TestEVBrakeRotorsAndBattery:
    def test_ev_solids_include_four_brake_rotors(self):
        design = get_family("electric_vehicle", "1.0").default_design()
        solids = vehicle_component_solids(design)
        for corner in ("front-left", "front-right", "rear-left", "rear-right"):
            key = f"brake-disc-{corner}"
            assert key in solids
            res = cad_engine.validate_solid(solids[key], key)
            assert res.is_valid
            assert res.has_positive_volume

    def test_ev_battery_pack_and_brake_rotor_editable(self, isolated_project):
        client = TestClient(app)
        init = client.post("/api/v1/project/initialize", json={"family_id": "electric_vehicle"})
        assert init.status_code == 200
        rev = init.json()["revision"]

        res = client.patch(
            "/api/v1/project/vehicle",
            json={
                "expected_revision": rev,
                "battery_pack_length_mm": 1400.0,
                "brake_rotor_diameter_mm": 340.0,
            },
        )
        assert res.status_code == 200
        body = res.json()
        assert body["requirements"]["battery_pack_length_mm"]["value"] == pytest.approx(1400.0)
        assert body["requirements"]["brake_rotor_diameter_mm"]["value"] == pytest.approx(340.0)
        assert "brake-disc-front-left" in body["edit_result"]["regenerated_components"]


class TestMechanicalComponentModificationAndEndpoints:
    def test_mechanical_component_edit_preview_and_apply(self, isolated_project):
        client = TestClient(app)
        init = client.post("/api/v1/project/initialize", json={"family_id": "mechanical_assembly"})
        assert init.status_code == 200
        data = init.json()
        rev = data["revision"]
        assert data["assembly_verification"]["assembly_id"] == "mechanical-assembly"

        preview = client.post(
            "/api/v1/project/component-edit/preview",
            json={"component_id": "shaft", "expected_revision": rev, "parameters": {"shaft_diameter_mm": 30.0}},
        )
        assert preview.status_code == 200
        pjson = preview.json()
        assert pjson["valid"] is True
        assert pjson["design_mutated"] is False
        assert "pillow_left" in pjson["affected_components"]

        applied = client.post(
            "/api/v1/project/component-edit/apply",
            json={"component_id": "shaft", "expected_revision": rev, "parameters": {"shaft_diameter_mm": 30.0}},
        )
        assert applied.status_code == 200
        ajson = applied.json()
        assert ajson["revision"] == rev + 1
        assert ajson["requirements"]["shaft_diameter_mm"] == pytest.approx(30.0)
        assert ajson["modification_summary"]["lifecycle_state"] == "REGENERATED"

    def test_cad_validation_endpoints_all_families(self, isolated_project):
        client = TestClient(app)

        # Spur gear pair
        client.post("/api/v1/project/demo")
        r1 = client.get("/api/v1/project/cad-validation")
        assert r1.status_code == 200
        assert r1.json()["overall_valid"] is True
        assert all(item["finite_bounds"] and item["solid_count"] == 1 for item in r1.json()["solids"])
        assert r1.json()["gear_mesh"]["status"] in ("PASSED", "WARNING")

        rg = client.get("/api/v1/gear/validate")
        assert rg.status_code == 200
        assert rg.json()["status"] in ("PASSED", "WARNING")

        # Mechanical assembly
        r_m = client.post("/api/v1/project/initialize", json={"family_id": "mechanical_assembly"})
        assert r_m.status_code == 200
        r2 = client.get("/api/v1/project/cad-validation")
        assert r2.status_code == 200
        assert r2.json()["overall_valid"] is True
        assert len(r2.json()["solids"]) == 6
        assert next(item for item in r2.json()["solids"] if item["component_id"] == "fasteners")["solid_count"] == 4

        # Electric vehicle
        r_e = client.post("/api/v1/project/initialize", json={"family_id": "electric_vehicle"})
        assert r_e.status_code == 200
        r3 = client.get("/api/v1/project/cad-validation")
        assert r3.status_code == 200
        assert r3.json()["overall_valid"] is True
        assert len(r3.json()["solids"]) == 31
        assert all(item["finite_bounds"] and item["solid_count"] == 1 for item in r3.json()["solids"])
