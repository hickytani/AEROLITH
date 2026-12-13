"""Prompt 3 regression & engineering validation tests:
unified calculation framework, mechanical & EV calculations, materials DB,
verification assessment & recommendations, configurable costing, and PDF reports.
"""
from __future__ import annotations

import math

import pytest
from fastapi.testclient import TestClient

from aeropkmech import assessment, calc_framework, costing, materials, store
from aeropkmech.automotive import vehicle_calculate
from aeropkmech.engineering import derive
from aeropkmech.families import get_family
from aeropkmech.main import app
from aeropkmech.mechanical import (
    MechanicalDesign,
    MechanicalRequirements,
    default_mechanical_design,
    mechanical_calculate,
)


@pytest.fixture
def isolated_project(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "STATE_FILE", tmp_path / "project.json")
    return tmp_path


class TestCalculationFrameworkAndUnits:
    def test_si_unit_conversion(self):
        assert calc_framework.convert_to_si(100.0, "mm", "m") == pytest.approx(0.1)
        assert calc_framework.convert_to_si(180.0, "deg", "rad") == pytest.approx(math.pi)
        assert calc_framework.convert_to_si(60.0, "rpm", "rad/s") == pytest.approx(2.0 * math.pi)
        with pytest.raises(ValueError):
            calc_framework.convert_to_si(float("nan"), "mm", "m")

    def test_run_calculations_all_families_with_provenance(self):
        for fam in ("spur_gear_pair", "mechanical_assembly", "electric_vehicle"):
            design = get_family(fam, "1.0").default_design()
            rep = calc_framework.run_project_calculations(design)
            assert rep.family_id == fam
            assert rep.revision == design.revision
            assert rep.summary["calculated"] >= 3
            for r in rep.results:
                assert r.revision == design.revision
                assert r.reference
                assert r.formula

    def test_unsupported_pressure_angle_not_extrapolated(self):
        design = get_family("spur_gear_pair", "1.0").default_design()
        design.requirements.pressure_angle_deg = 14.5
        rep = calc_framework.run_project_calculations(design)
        lewis = next(r for r in rep.results if r.key == "pinion_bending_stress_MPa")
        assert lewis.status == "UNSUPPORTED"
        assert lewis.value is None


class TestMechanicalAndGearCalculations:
    def test_prompt5_gear_load_and_lewis_reference_case(self):
        design = get_family("spur_gear_pair", "1.0").default_design()
        assert [component.teeth for component in design.components] == [18, 54]
        assert design.requirements.module_mm == 2.0
        assert design.requirements.face_width_mm == 12.0
        assert design.requirements.input_torque_Nm == 8.0

        calculated = derive(design)
        assert calculated["tangential_load_N"] == pytest.approx(444.444, abs=0.001)
        assert calculated["pinion_bending_stress_MPa"] == pytest.approx(59.930, abs=0.001)
        assert calculated["gear_bending_stress_MPa"] == pytest.approx(44.709, abs=0.001)

    def test_gear_radial_force_contact_ratio_and_roots(self):
        design = get_family("spur_gear_pair", "1.0").default_design()
        d = derive(design)
        expected_fr = d["tangential_load_N"] * math.tan(math.radians(design.requirements.pressure_angle_deg))
        assert d["radial_force_N"] == pytest.approx(expected_fr, rel=1e-3)
        assert d["contact_ratio"] > 1.2
        assert d["pinion_root_diameter_mm"] == pytest.approx(
            design.requirements.module_mm * (design.components[0].teeth - 2.5)
        )

    def test_shaft_twist_deflection_key_coupling_fastener_reference_case(self):
        design = default_mechanical_design()
        design.requirements.bearing_static_load_C0_kN = 7.8
        c = mechanical_calculate(design)
        # Hand calculation: d=24mm, T=35Nm -> tau = 16*35 / (pi * 0.024^3) / 1e6 = 12.8947 MPa
        expected_tau = (16.0 * 35.0) / (math.pi * (0.024 ** 3)) / 1e6
        assert expected_tau == pytest.approx(12.8945, abs=3e-4)
        assert c["shaft_torsional_stress_MPa"] == pytest.approx(expected_tau, rel=1e-6)
        assert c["shaft_angle_of_twist_deg"] > 0
        assert c["shaft_midspan_deflection_mm"] > 0
        assert c["min_recommended_shaft_diameter_mm"] > 0
        assert c["key_shear_stress_MPa"] > 0
        assert c["key_bearing_stress_MPa"] > 0
        assert c["coupling_torque_capacity_Nm"] > 0
        assert c["fastener_tensile_stress_MPa"] > 0
        assert c["fastener_combined_stress_MPa"] > c["fastener_shear_stress_MPa"]
        assert c["bearing_static_safety_factor"] == pytest.approx(7.8 / c["bearing_reaction_kN"], rel=1e-2)

    def test_missing_bearing_static_rating_stays_none(self):
        design = default_mechanical_design()
        design.requirements.bearing_static_load_C0_kN = None
        c = mechanical_calculate(design)
        assert c["bearing_static_safety_factor"] is None


class TestEVEngineeringCalculations:
    def test_ev_electrical_performance_and_braking(self):
        design = get_family("electric_vehicle", "1.0").default_design()
        c = vehicle_calculate(design)
        assert c["battery_series_cells"] >= 100
        assert c["battery_parallel_strings"] >= 1
        assert c["aerodynamic_drag_80kph_N"] > 0
        assert c["rolling_resistance_N"] > 0
        assert c["grade_resistance_5pct_N"] > 0
        assert c["energy_consumption_Wh_per_km"] > 0
        assert 1.0 < c["estimated_0_60_kph_s"] < 30.0
        assert c["brake_rotor_swept_area_cm2"] > 0
        assert 1.0 < c["preliminary_braking_decel_mps2"] <= 9.81
        # Must never echo target_range_km as calculated output
        assert c["target_range_km"]["status"] == "UNRESOLVED"
        assert c["estimated_cruise_range_km"] != c["target_range_km"]["value"]


class TestMaterialsDatabase:
    def test_expanded_materials_and_custom_registration(self, isolated_project):
        all_mats = materials.list_materials()
        ids = {m.id for m in all_mats}
        assert {"aisi_1045_steel", "astm_a36_structural_steel", "ss_304_stainless", "ss_316_stainless", "pa66_nylon"} <= ids
        mat = materials.get_material("ss_304_stainless")
        assert mat.shear_modulus_GPa is not None
        assert mat.specific_heat_J_kgK is not None
        assert mat.property_status["density_kg_m3"] == "verified-reference"

        client = TestClient(app)
        res = client.post(
            "/api/v1/materials/custom",
            json={
                "id": "custom_ti_6al4v",
                "name": "Titanium Ti-6Al-4V",
                "category": "Titanium Alloy",
                "density_kg_m3": 4430.0,
                "elastic_modulus_GPa": 113.8,
                "poissons_ratio": 0.342,
                "yield_strength_MPa": 880.0,
                "ultimate_strength_MPa": 950.0,
                "estimated_cost_inr_per_kg": 4200.0,
            },
        )
        assert res.status_code == 201
        body = res.json()
        assert body["property_provenance"] == "user-provided"
        assert body["property_status"]["yield_strength_MPa"] == "user-provided"


class TestUnifiedAssessmentAndRecommendations:
    def test_unconditional_pass_withheld_when_unsupported_checks_remain(self):
        design = default_mechanical_design()
        rep = assessment.assess_project(design)
        assert rep.overall_status in (assessment.AssessmentStatus.PARTIAL, assessment.AssessmentStatus.FAIL)
        incomplete = [c for c in rep.checks if c.observed_value == "NOT_IMPLEMENTED"]
        assert incomplete
        assert all(c.status == assessment.AssessmentStatus.PARTIAL for c in incomplete)

    def test_overloaded_shaft_triggers_fail_and_recommendation(self, isolated_project):
        design = default_mechanical_design()
        design.requirements.shaft_diameter_mm = 10.0
        design.requirements.transmitted_torque_Nm = 200.0
        design = MechanicalDesign.model_validate(design.model_dump(mode="json"))
        rep = assessment.assess_project(design)
        assert rep.overall_status == assessment.AssessmentStatus.FAIL
        assert any(r.parameter == "shaft_diameter_mm" and r.suggested_value > 10.0 for r in rep.recommendations)

    def test_undercut_pinion_triggers_recommendation(self):
        design = get_family("spur_gear_pair", "1.0").default_design()
        design.components[0].teeth = 12
        design.requirements.gear_ratio = design.components[1].teeth / 12
        rep = assessment.assess_project(design)
        assert any(r.parameter == "teeth" and r.suggested_value >= 18 for r in rep.recommendations)


class TestCostingAndReportsEndpoints:
    def test_configurable_costing_recalculation(self, isolated_project):
        client = TestClient(app)
        client.post("/api/v1/project/initialize", json={"family_id": "mechanical_assembly"})
        r1 = client.post(
            "/api/v1/project/costing",
            json={
                "batch_size": 10,
                "wastage_pct": 15.0,
                "overhead_pct": 10.0,
                "assembly_labour_hours": 2.0,
                "labour_rate_inr_per_hr": 500.0,
                "process_type": "turning",
                "purchased_overrides": {
                    "fasteners": {"unit_price_inr": 50.0, "supplier_ref": "FastenerWorld-M10"}
                },
            },
        )
        assert r1.status_code == 200
        body = r1.json()
        assert body["wastage_subtotal_inr"] > 0
        assert body["labour_cost_inr"] == pytest.approx(1000.0)
        assert body["overhead_cost_inr"] > 0
        fast = next(i for i in body["line_items"] if i["component_id"] == "fasteners")
        assert fast["supplier_ref"] == "FastenerWorld-M10"
        assert fast["purchased_cost_inr"] == pytest.approx(200.0)

    def test_calculations_assessment_and_pdf_reports_all_families(self, isolated_project):
        client = TestClient(app)
        for init_call in (
            lambda: client.post("/api/v1/project/demo"),
            lambda: client.post("/api/v1/project/initialize", json={"family_id": "mechanical_assembly"}),
            lambda: client.post("/api/v1/project/initialize", json={"family_id": "electric_vehicle"}),
        ):
            init_res = init_call()
            assert init_res.status_code == 200
            rc = client.get("/api/v1/project/calculations")
            assert rc.status_code == 200
            assert rc.json()["summary"]["calculated"] >= 3
            ra = client.get("/api/v1/project/assessment")
            assert ra.status_code == 200
            assert len(ra.json()["checks"]) >= 3
            rp = client.get("/api/v1/report.pdf")
            assert rp.status_code == 200
            assert rp.content[:4] == b"%PDF"
