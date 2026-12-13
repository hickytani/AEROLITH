from __future__ import annotations

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from aeropkmech import assessment, main, mechanical, store
from aeropkmech.families import get_family
from aeropkmech.project_bom import project_bom
from aeropkmech.store import default_design
from aeropkmech.costing import CostingConfig, estimate_project_cost
from aeropkmech.calc_framework import run_project_calculations


@pytest.mark.parametrize("family_id", ["spur_gear_pair", "mechanical_assembly", "electric_vehicle"])
def test_normalized_bom_has_stable_identity_and_revision(family_id):
    design = get_family(family_id).default_design()
    bom = project_bom(design)
    assert bom["project_id"] == design.id
    assert bom["family_id"] == family_id
    assert bom["revision"] == design.revision
    assert bom["items"]
    assert len({item["item_id"] for item in bom["items"]}) == len(bom["items"])
    assert all(item["quantity"] >= 1 and item["quantity_unit"] == "each" for item in bom["items"])
    assert all(item["source_component_ids"] and item["source_reference"] for item in bom["items"])


def test_mechanical_bom_uses_actual_manifest_and_aggregates_fasteners():
    design = mechanical.default_mechanical_design()
    bom = project_bom(design)
    by_id = {item["component_id"]: item for item in bom["items"]}
    assert set(by_id) == {component.id for component in design.components}
    assert by_id["fasteners"]["quantity"] == 4
    assert by_id["fasteners"]["mass_kg"] is None
    assert by_id["baseplate"]["mass_status"] == "APPROXIMATE_ENVELOPE"


def test_ev_bom_aggregates_four_wheel_components_without_inventing_mass():
    design = get_family("electric_vehicle").default_design()
    bom = project_bom(design)
    tires = next(item for item in bom["items"] if item["component_id"] == "tire")
    assert tires["quantity"] == 4
    assert len(tires["source_component_ids"]) == 4
    assert all(item["mass_kg"] is None and item["material_status"] == "UNKNOWN" for item in bom["items"])


def test_gear_bom_marks_mass_unknown_without_material_and_approximate_when_assigned():
    design = default_design()
    bom = project_bom(design)
    assert all(item["mass_kg"] is None for item in bom["items"])
    design.material_id = "aisi_1045_steel"
    bom = project_bom(design)
    assert all(item["mass_kg"] is not None and item["mass_status"] == "APPROXIMATE_ROOT_CYLINDER" for item in bom["items"])


def test_costing_respects_component_level_material_assignments():
    design = default_design()
    design.components[0].material_id = "aisi_1045_steel"
    design.components[1].material_id = "al_6061_t6"
    estimate = estimate_project_cost(design)
    by_id = {item.component_id: item for item in estimate.line_items}
    assert by_id["pinion"].material_id == "aisi_1045_steel"
    assert by_id["gear"].material_id == "al_6061_t6"
    assert by_id["gear"].estimated_mass_kg != by_id["pinion"].estimated_mass_kg
    assert estimate.estimate_status == "COMPLETE"


def test_costing_reports_missing_gear_material_and_price_as_partial():
    estimate = estimate_project_cost(default_design())
    assert estimate.estimate_status == "PARTIAL"
    assert set(estimate.missing_prices) == {"gear", "pinion"}
    assert all(item.cost_status == "PARTIAL" for item in estimate.line_items)


def test_ev_costing_uses_only_explicit_user_prices_and_rejects_currency_mismatch():
    design = get_family("electric_vehicle").default_design()
    estimate = estimate_project_cost(design)
    assert estimate.estimate_status == "PARTIAL"
    assert estimate.unit_cost_inr == 0
    assert estimate.missing_prices
    priced = estimate_project_cost(design, config=CostingConfig(purchased_overrides={"battery-pack-envelope": {"unit_price_inr": 1000, "supplier_ref": "user quote"}}))
    battery = next(item for item in priced.line_items if item.component_id == "battery-pack-envelope")
    assert battery.purchased_cost_inr == 1000
    assert battery.price_provenance == "user-entered"
    with pytest.raises(ValueError):
        CostingConfig(currency="USD")


def test_unified_bom_route_is_revision_locked(monkeypatch):
    design = default_design()
    monkeypatch.setattr(store, "load", lambda: design)
    assert main.project_bom_endpoint(expected_revision=design.revision)["revision"] == design.revision
    with pytest.raises(HTTPException) as conflict:
        main.project_bom_endpoint(expected_revision=design.revision + 1)
    assert conflict.value.status_code == 409


def test_unified_engineering_summary_carries_one_revision_across_sections(monkeypatch):
    design = default_design()
    monkeypatch.setattr(store, "load", lambda: design)
    summary = main.project_engineering_summary_endpoint()
    assert summary["revision"] == design.revision
    assert summary["calculations"]["revision"] == design.revision
    assert summary["assessment"]["revision"] == design.revision
    assert summary["bom"]["revision"] == design.revision
    assert summary["cost"]["revision"] == design.revision


def test_unknown_allowables_are_not_promoted_to_pass_and_material_assignment_changes_check():
    design = default_design()
    unassigned = assessment.assess_project(design)
    strength = next(item for item in unassigned.checks if item.check_id == "gear.pinion_lewis_static_sf")
    assert strength.status.value == "UNKNOWN"
    design.material_id = "aisi_1045_steel"
    design.revision += 1
    assigned = assessment.assess_project(design)
    strength = next(item for item in assigned.checks if item.check_id == "gear.pinion_lewis_static_sf")
    assert strength.status.value in {"PASS", "FAIL"}
    assert strength.revision == design.revision


def test_mechanical_assessment_marks_unspecified_bearing_capacity_unknown():
    design = mechanical.default_mechanical_design()
    report = assessment.assess_project(design)
    bearing = next(item for item in report.checks if item.check_id == "mech.bearing_l10_life")
    assert bearing.status.value == "UNKNOWN"
    static_bearing = next(item for item in report.checks if item.check_id == "mech.bearing_static_capacity")
    assert static_bearing.status.value == "UNKNOWN"
    assert {item.status.value for item in report.checks} <= {"PASS", "FAIL", "PARTIAL", "UNKNOWN"}


def test_calculation_inputs_retain_load_case_material_and_input_provenance():
    gear = default_design()
    gear.material_id = "aisi_1045_steel"
    gear.requirement_sources = {"module_mm": "user-provided"}
    result = run_project_calculations(gear).results[0]
    assert result.load_case_id == "LC-STATIC-NOMINAL"
    assert result.material_ids == ["aisi_1045_steel"]
    assert next(item for item in result.inputs if item.name == "aisi_1045_steel.density").si_unit == "kg/m^3"
    assert next(item for item in result.inputs if item.name == "module").source == "user-provided"
    mechanical_design = mechanical.default_mechanical_design()
    edited = mechanical.apply_mechanical_edit(mechanical_design, {"radial_load_N": 900})
    result = run_project_calculations(edited).results[0]
    assert next(item for item in result.inputs if item.name == "radial_load").source == "user-provided"


def test_component_material_assignment_is_revision_bound(monkeypatch):
    design = default_design()
    monkeypatch.setattr(store, "load", lambda: design)
    monkeypatch.setattr(main, "save_candidate_at_revision", lambda candidate, expected_revision: None)
    result = main.assign_project_material(main.MaterialAssignRequest(material_id="al_6061_t6", component_id="pinion", expected_revision=1))
    assert result["revision"] == 2
    assert result["components"][0]["material_id"] == "al_6061_t6"
    assert result["components"][1]["material_id"] is None
    assert result["derived"]["pinion_static_safety_factor"] is not None
    assert result["derived"]["gear_static_safety_factor"] is None
    with pytest.raises(HTTPException) as conflict:
        main.assign_project_material(main.MaterialAssignRequest(material_id="al_6061_t6", component_id="pinion", expected_revision=2))
    assert conflict.value.status_code == 409


def test_material_schemas_and_lewis_calculation_reject_nonfinite_values():
    from aeropkmech.engineering import lewis_bending_stress
    from aeropkmech.materials import CustomMaterialRequest, register_custom_material
    with pytest.raises(ValidationError):
        CustomMaterialRequest(id="bad_mat", name="Bad material", category="test", density_kg_m3=7800, elastic_modulus_GPa=200, poissons_ratio=0.3, ultimate_strength_MPa=500, yield_strength_MPa=float("nan"))
    with pytest.raises(ValueError):
        lewis_bending_stress(float("inf"), 10.0, 2.0, 0.3)
    custom = register_custom_material(CustomMaterialRequest(id="uncosted_test_material", name="Uncosted test material", category="test", density_kg_m3=7800, elastic_modulus_GPa=200, poissons_ratio=0.3, ultimate_strength_MPa=500))
    assert custom.estimated_cost_inr_per_kg is None
    assert custom.cost_provenance == "missing"
