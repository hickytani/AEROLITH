"""
Unit and integration tests for the mechanical assembly domain:
  - Default design construction
  - Component solid generation
  - Calculations (stress, bearing life, mass)
  - Verification states
  - Parametric editing
  - STL/STEP export
"""

import math
import pytest


@pytest.fixture(scope="module")
def default_design():
    from aeropkmech.mechanical import default_mechanical_design
    return default_mechanical_design()


class TestDefaultDesign:
    def test_design_has_six_components(self, default_design):
        assert len(default_design.components) == 6

    def test_design_component_ids_unique(self, default_design):
        ids = [c.id for c in default_design.components]
        assert len(ids) == len(set(ids))

    def test_design_shaft_diameter_positive(self, default_design):
        from aeropkmech.mechanical import MechanicalRequirements
        req = default_design.requirements
        assert isinstance(req, MechanicalRequirements)
        assert req.shaft_diameter_mm > 0

    def test_design_torque_positive(self, default_design):
        req = default_design.requirements
        assert req.transmitted_torque_Nm > 0

    def test_component_manifest_rejects_missing_and_duplicate_ids(self, default_design):
        from pydantic import ValidationError
        payload = default_design.model_dump(mode="json")
        payload["components"] = payload["components"][:-1]
        with pytest.raises(ValidationError, match="manifest mismatch"):
            type(default_design).model_validate(payload)
        payload = default_design.model_dump(mode="json")
        payload["components"][1]["id"] = payload["components"][0]["id"]
        with pytest.raises(ValidationError, match="must be unique"):
            type(default_design).model_validate(payload)


class TestComponentSolids:
    def test_all_components_generate_solids(self, default_design):
        from aeropkmech.mechanical import mechanical_component_solids
        solids = mechanical_component_solids(default_design)
        assert isinstance(solids, dict)
        assert len(solids) == 6

    def test_no_solid_is_none(self, default_design):
        from aeropkmech.mechanical import mechanical_component_solids
        solids = mechanical_component_solids(default_design)
        for key, solid in solids.items():
            assert solid is not None, f"Component {key!r} returned None solid"

    def test_assembly_builds_without_error(self, default_design):
        from aeropkmech.mechanical import build_mechanical_assembly
        assy = build_mechanical_assembly(default_design)
        assert assy is not None

    def test_kernel_validation_checks_four_fastener_solids(self, default_design):
        from aeropkmech.mechanical import mechanical_cad_validation
        report = mechanical_cad_validation(default_design)
        assert report.overall_valid
        fasteners = next(item for item in report.solids if item.component_id == "fasteners")
        assert fasteners.solid_count == fasteners.expected_solid_count == 4
        assert fasteners.finite_bounds


class TestCalculations:
    @pytest.fixture(scope="class")
    def calc(self, default_design):
        from aeropkmech.mechanical import mechanical_calculate
        case = default_design.model_copy(deep=True)
        # Bearing life is only defined when a catalogue/data-sheet rating is supplied.
        case.requirements.bearing_dynamic_load_C_kN = 14.0
        return mechanical_calculate(case)

    def test_torsional_stress_finite_positive(self, calc):
        val = calc.get("shaft_torsional_stress_MPa")
        assert val is not None
        assert math.isfinite(val)
        assert val > 0

    def test_bending_stress_finite_positive(self, calc):
        val = calc.get("shaft_bending_stress_MPa")
        assert val is not None
        assert math.isfinite(val)
        assert val > 0

    def test_von_mises_stress_finite_positive(self, calc):
        val = calc.get("shaft_von_mises_stress_MPa")
        assert val is not None
        assert math.isfinite(val)
        assert val > 0

    def test_bearing_L10_life_positive(self, calc):
        val = calc.get("bearing_l10_life_hours")
        assert val is not None
        assert math.isfinite(val)
        assert val > 0

    def test_mass_positive(self, calc):
        val = calc.get("estimated_mass_kg")
        assert val is not None
        assert math.isfinite(val)
        assert val > 0

    def test_fastener_shear_stress_finite(self, calc):
        val = calc.get("fastener_shear_stress_MPa")
        assert val is not None
        assert math.isfinite(val)


class TestVerification:
    @pytest.fixture(scope="class")
    def verification(self, default_design):
        from aeropkmech.mechanical import mechanical_verification
        return mechanical_verification(default_design)

    def test_verification_returns_dict(self, verification):
        assert isinstance(verification, dict)

    def test_all_items_have_state(self, verification):
        from aeropkmech.verification import VerificationState
        valid_states = {s.value for s in VerificationState}
        for key, item in verification.items():
            state = item.state.value if hasattr(item.state, "value") else str(item.state)
            assert state in valid_states, f"Item {key!r} has invalid state {state!r}"

    def test_shaft_torsion_check_present(self, verification):
        keys_lower = [k.lower() for k in verification.keys()]
        assert any("torsion" in k or "shaft" in k for k in keys_lower), \
            f"No shaft/torsion check in {list(verification.keys())}"


class TestParametricEditing:
    def test_edit_increases_revision(self, default_design):
        from aeropkmech.mechanical import apply_mechanical_edit, default_mechanical_design
        design = default_mechanical_design()
        original_rev = design.revision
        updated = apply_mechanical_edit(design, {"shaft_diameter_mm": 40.0})
        assert updated.revision > original_rev

    def test_edit_applied_correctly(self, default_design):
        from aeropkmech.mechanical import apply_mechanical_edit, default_mechanical_design, mechanical_component_solids
        design = default_mechanical_design()
        original = mechanical_component_solids(design)
        updated = apply_mechanical_edit(design, {"shaft_diameter_mm": 45.0})
        assert updated.requirements.shaft_diameter_mm == pytest.approx(45.0)
        regenerated = mechanical_component_solids(updated)
        assert set(regenerated) == {component.id for component in updated.components}
        assert regenerated["shaft"].val().Volume() != pytest.approx(original["shaft"].val().Volume())
        assert regenerated["coupling"].val().Volume() != pytest.approx(original["coupling"].val().Volume())
        assert updated.revision == design.revision + 1

    def test_updates_input_mapping_without_mutating_callers(self, default_design):
        from aeropkmech.mechanical import apply_mechanical_edit
        updates = {"shaft_diameter_mm": 30.0}
        apply_mechanical_edit(default_design, updates)
        assert updates == {"shaft_diameter_mm": 30.0}

    def test_edit_records_history(self, default_design):
        from aeropkmech.mechanical import apply_mechanical_edit, default_mechanical_design
        design = default_mechanical_design()
        updated = apply_mechanical_edit(design, {"shaft_diameter_mm": 38.0})
        assert len(updated.history) >= 1

    def test_invalid_diameter_raises(self, default_design):
        from aeropkmech.mechanical import apply_mechanical_edit, default_mechanical_design
        design = default_mechanical_design()
        with pytest.raises(Exception):
            apply_mechanical_edit(design, {"shaft_diameter_mm": -5.0})


class TestExports:
    def test_stl_export_produces_bytes(self, default_design, tmp_path):
        from pathlib import Path as PL
        from aeropkmech.mechanical import export_mechanical_stl
        path = tmp_path / "mech.stl"
        export_mechanical_stl(default_design, PL(path))
        assert path.exists()
        assert path.stat().st_size > 0

    def test_step_export_produces_bytes(self, default_design, tmp_path):
        from pathlib import Path as PL
        from aeropkmech.mechanical import export_mechanical_step
        path = tmp_path / "mech.step"
        export_mechanical_step(default_design, PL(path))
        assert path.exists()
        assert path.stat().st_size > 0

    def test_step_and_stl_exports_reopen_in_occt_and_match_assembly(self, default_design, tmp_path):
        from aeropkmech import cad_engine
        from aeropkmech.mechanical import build_mechanical_assembly, export_mechanical_step, export_mechanical_stl
        assembly_shape = build_mechanical_assembly(default_design).toCompound()
        step_path = tmp_path / "mechanical-roundtrip.step"
        stl_path = tmp_path / "mechanical-roundtrip.stl"
        export_mechanical_step(default_design, step_path)
        export_mechanical_stl(default_design, stl_path)
        step = cad_engine.validate_export_round_trip(step_path, "step", assembly_shape)
        stl = cad_engine.validate_export_round_trip(stl_path, "stl", assembly_shape)
        assert step["valid"] and step["geometry_count"] == 9
        assert stl["valid"] and stl["geometry_count"] > 0

    def test_component_stl_export(self, default_design, tmp_path):
        from pathlib import Path as PL
        from aeropkmech.mechanical import export_mechanical_component_stl
        design_copy = default_design
        component_id = design_copy.components[0].id
        path = tmp_path / f"{component_id}.stl"
        export_mechanical_component_stl(design_copy, component_id, PL(path))
        assert path.exists()
        assert path.stat().st_size > 0
