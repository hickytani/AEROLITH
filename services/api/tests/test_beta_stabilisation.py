"""Sprint 1 Beta Stabilisation regression tests.

Covers the four engineering defects investigated and resolved in Sprint 1:

1. Lewis form-factor pressure-angle applicability — Shigley Table 14-2 is for
   20° full-depth teeth only. Non-20° and z < 12 must return None, not a
   silently wrong scaled value.

2. Per-component bore / hub / keyway dimensions — Component-level fields must
   override the shared Requirements-level defaults, allowing the pinion and
   driven gear to carry independent shaft geometry.

3. Derive handles None stress gracefully — Calling derive() with a pressure
   angle outside the table scope must not raise; it must set bending stress
   keys to None and populate lewis_applicability_note.

4. Domain backward compatibility — Component instances load correctly when
   per-component bore/hub/keyway fields are absent (optional, default None).
"""

import math
import pytest

from aeropkmech.domain import Component, Design, Requirements
from aeropkmech.engineering import (
    component_geometry_specs,
    derive,
    lewis_form_factor,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_design(
    pressure_angle_deg: float = 20.0,
    pinion_teeth: int = 18,
    gear_teeth: int = 54,
    pinion_bore: float | None = None,
    gear_bore: float | None = None,
) -> Design:
    return Design(
        revision=1,
        requirements=Requirements(
            gear_ratio=gear_teeth / pinion_teeth,
            input_torque_Nm=8.0,
            input_speed_rpm=900.0,
            module_mm=2.0,
            face_width_mm=12.0,
            pressure_angle_deg=pressure_angle_deg,
        ),
        assumptions=["Demo design"],
        components=[
            Component(id="pinion", name="Pinion", teeth=pinion_teeth,
                      bore_diameter_mm=pinion_bore),
            Component(id="gear",   name="Gear",   teeth=gear_teeth,
                      bore_diameter_mm=gear_bore),
        ],
        status={},
    )


# ---------------------------------------------------------------------------
# Defect 1: Lewis form-factor pressure-angle applicability
# ---------------------------------------------------------------------------

class TestLewisFormFactor:
    def test_returns_float_at_20deg_z18(self):
        y = lewis_form_factor(18, 20.0)
        assert y == pytest.approx(0.309, abs=1e-4)

    def test_returns_float_at_20deg_z54(self):
        y = lewis_form_factor(54, 20.0)
        # Between table entries 50→60: interpolate 0.409 + (0.422-0.409)*(4/10)
        assert y == pytest.approx(0.4142, abs=1e-4)

    def test_returns_none_for_25deg(self):
        """Non-20° pressure angle — Shigley Table 14-2 not applicable."""
        assert lewis_form_factor(18, 25.0) is None

    def test_returns_none_for_14deg(self):
        assert lewis_form_factor(18, 14.0) is None

    def test_returns_none_for_z_below_12(self):
        """z < 12 is outside the table range."""
        assert lewis_form_factor(8, 20.0) is None
        assert lewis_form_factor(11, 20.0) is None

    def test_returns_float_at_z_exactly_12(self):
        y = lewis_form_factor(12, 20.0)
        assert y == pytest.approx(0.245, abs=1e-4)

    def test_clamps_above_300_to_last_entry(self):
        y = lewis_form_factor(400, 20.0)
        assert y == pytest.approx(0.478, abs=1e-4)


# ---------------------------------------------------------------------------
# Defect 2: Per-component bore / hub / keyway
# ---------------------------------------------------------------------------

class TestComponentGeometrySpecs:
    def test_global_bore_used_when_component_bore_is_none(self):
        design = _make_design()
        p_specs = component_geometry_specs(design, "pinion")
        g_specs = component_geometry_specs(design, "gear")
        # Both should equal the shared derived bore (no component-level override)
        assert p_specs["bore_diameter_mm"] == g_specs["bore_diameter_mm"]
        assert p_specs["bore_diameter_mm"] > 0

    def test_component_bore_overrides_global_for_pinion(self):
        design = _make_design(pinion_bore=6.0)
        p_specs = component_geometry_specs(design, "pinion")
        g_specs = component_geometry_specs(design, "gear")
        assert p_specs["bore_diameter_mm"] == pytest.approx(6.0)
        # Gear still uses global derived bore
        assert g_specs["bore_diameter_mm"] != pytest.approx(6.0)

    def test_component_bore_overrides_global_for_gear(self):
        design = _make_design(gear_bore=10.0)
        p_specs = component_geometry_specs(design, "pinion")
        g_specs = component_geometry_specs(design, "gear")
        assert g_specs["bore_diameter_mm"] == pytest.approx(10.0)
        assert p_specs["bore_diameter_mm"] != pytest.approx(10.0)

    def test_independent_component_bores(self):
        design = _make_design(pinion_bore=5.0, gear_bore=12.0)
        p_specs = component_geometry_specs(design, "pinion")
        g_specs = component_geometry_specs(design, "gear")
        assert p_specs["bore_diameter_mm"] == pytest.approx(5.0)
        assert g_specs["bore_diameter_mm"] == pytest.approx(12.0)

    def test_hub_and_keyway_fallback_to_requirements(self):
        design = _make_design()
        # No component-level hub; requirements also has none → both None
        p_specs = component_geometry_specs(design, "pinion")
        assert p_specs["hub_diameter_mm"] is None
        assert p_specs["hub_length_mm"] is None
        assert p_specs["keyway_width_mm"] is None
        assert p_specs["keyway_depth_mm"] is None


# ---------------------------------------------------------------------------
# Defect 3: derive() handles None stress gracefully
# ---------------------------------------------------------------------------

class TestDeriveNoneStress:
    def test_non_20deg_bending_stress_is_none(self):
        design = _make_design(pressure_angle_deg=25.0)
        d = derive(design)
        assert d["pinion_bending_stress_MPa"] is None
        assert d["gear_bending_stress_MPa"] is None

    def test_non_20deg_lewis_form_factor_is_none(self):
        design = _make_design(pressure_angle_deg=25.0)
        d = derive(design)
        assert d["pinion_lewis_form_factor"] is None
        assert d["gear_lewis_form_factor"] is None

    def test_non_20deg_applicability_note_is_set(self):
        design = _make_design(pressure_angle_deg=25.0)
        d = derive(design)
        assert d["lewis_applicability_note"] is not None
        assert "25" in d["lewis_applicability_note"]

    def test_20deg_applicability_note_is_none(self):
        design = _make_design(pressure_angle_deg=20.0)
        d = derive(design)
        assert d["lewis_applicability_note"] is None

    def test_20deg_bending_stress_is_finite_positive(self):
        design = _make_design(pressure_angle_deg=20.0)
        d = derive(design)
        assert d["pinion_bending_stress_MPa"] is not None
        assert d["pinion_bending_stress_MPa"] > 0
        assert math.isfinite(d["pinion_bending_stress_MPa"])

    def test_derive_does_not_raise_for_non_20deg(self):
        """Regression: must not raise AttributeError or TypeError on None."""
        design = _make_design(pressure_angle_deg=14.5)
        d = derive(design)
        assert isinstance(d, dict)

    def test_z_below_12_gives_none_stress(self):
        """When pinion z < 12 the pinion stress is None; gear z=16 >=12 so gear stress is not None."""
        design = Design(
            revision=1,
            requirements=Requirements(
                gear_ratio=2.0,
                input_torque_Nm=5.0,
                input_speed_rpm=600.0,
                module_mm=2.0,
                face_width_mm=10.0,
                pressure_angle_deg=20.0,
            ),
            assumptions=[],
            components=[
                Component(id="pinion", name="Pinion", teeth=8),
                Component(id="gear",   name="Gear",   teeth=16),
            ],
            status={},
        )
        d = derive(design)
        # z1=8 < 12 → pinion form factor is None → pinion stress is None
        assert d["pinion_bending_stress_MPa"] is None
        # z2=16 >= 12 and α=20° → gear form factor is a valid float
        assert d["gear_bending_stress_MPa"] is not None
        assert d["gear_bending_stress_MPa"] > 0


# ---------------------------------------------------------------------------
# Defect 4: Domain backward compatibility
# ---------------------------------------------------------------------------

class TestComponentDefaults:
    def test_component_per_field_defaults_to_none(self):
        """Component without explicit bore/hub/keyway must load with None fields."""
        c = Component(id="pinion", name="Pinion", teeth=18)
        assert c.bore_diameter_mm is None
        assert c.hub_diameter_mm is None
        assert c.hub_length_mm is None
        assert c.keyway_width_mm is None
        assert c.keyway_depth_mm is None

    def test_component_with_explicit_bore(self):
        c = Component(id="gear", name="Gear", teeth=54, bore_diameter_mm=8.0)
        assert c.bore_diameter_mm == pytest.approx(8.0)

    def test_design_loads_without_per_component_specs(self):
        """Existing project JSON (no per-component fields) must deserialise fine."""
        design = _make_design()
        assert design.components[0].bore_diameter_mm is None
        assert design.components[1].bore_diameter_mm is None
