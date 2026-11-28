"""Unified verification, design assessment, and corrective recommendation engine."""
from __future__ import annotations

from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class AssessmentStatus(StrEnum):
    PASS = "PASS"
    FAIL = "FAIL"
    PARTIAL = "PARTIAL"
    UNKNOWN = "UNKNOWN"
    NOT_IMPLEMENTED = "NOT_IMPLEMENTED"
    NOT_APPLICABLE = "NOT_APPLICABLE"


class AssessmentCheck(BaseModel):
    model_config = ConfigDict(extra="forbid")
    check_id: str
    category: str
    component_id: str
    what_checked: str
    expected_limit: str
    observed_value: str
    units: str = ""
    safety_margin: float | None = None
    status: AssessmentStatus
    calculation_ref: str
    assumptions: list[str] = Field(default_factory=list)
    failure_explanation: str | None = None
    revision: int


class DesignRecommendation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    recommendation_id: str
    component_id: str
    reason: str
    parameter: str
    current_value: float
    suggested_value: float
    unit: str
    predicted_effect: str
    preview_endpoint: str
    preview_payload: dict[str, Any]
    requires_approval: bool = True


class ProjectAssessment(BaseModel):
    model_config = ConfigDict(extra="forbid")
    project_id: str
    family_id: str
    revision: int
    overall_status: AssessmentStatus
    checks: list[AssessmentCheck]
    recommendations: list[DesignRecommendation] = Field(default_factory=list)
    limitations: list[str] = Field(default_factory=list)


def _roll_up_status(checks: list[AssessmentCheck]) -> AssessmentStatus:
    """Never grant unconditional PASS when any check is FAIL, UNKNOWN, PARTIAL, or NOT_IMPLEMENTED."""
    statuses = {c.status for c in checks}
    if AssessmentStatus.FAIL in statuses:
        return AssessmentStatus.FAIL
    if statuses & {AssessmentStatus.UNKNOWN, AssessmentStatus.PARTIAL, AssessmentStatus.NOT_IMPLEMENTED}:
        return AssessmentStatus.PARTIAL
    if AssessmentStatus.PASS in statuses:
        return AssessmentStatus.PASS
    return AssessmentStatus.UNKNOWN


def assess_project(design: Any) -> ProjectAssessment:
    """Run consolidated verification assessment and generate actionable recommendations."""
    family = getattr(design, "family", "unknown")
    if family == "spur_gear_pair":
        return _assess_gear_pair(design)
    if family == "mechanical_assembly":
        return _assess_mechanical(design)
    if family == "electric_vehicle":
        return _assess_ev(design)
    raise ValueError(f"Assessment not implemented for family '{family}'.")


def _assess_gear_pair(design: Any) -> ProjectAssessment:
    from . import cad_engine
    from .engineering import derive, validate

    d = derive(design)
    req = design.requirements
    p_comp, g_comp = design.components
    rev = design.revision
    checks: list[AssessmentCheck] = []
    recs: list[DesignRecommendation] = []

    schema_issues = validate(design)
    checks.append(AssessmentCheck(
        check_id="gear.schema_consistency",
        category="dimensions_and_tolerances",
        component_id="gear-pair",
        what_checked="Ratio and finite geometric parameters",
        expected_limit="0 schema/ratio inconsistencies",
        observed_value=f"{len(schema_issues)} issues",
        status=AssessmentStatus.FAIL if schema_issues else AssessmentStatus.PASS,
        calculation_ref="engineering.validate",
        failure_explanation="; ".join(schema_issues) if schema_issues else None,
        revision=rev,
    ))

    mesh = cad_engine.validate_gear_mesh(
        p_comp.teeth, g_comp.teeth, req.module_mm, req.pressure_angle_deg, d["center_distance_mm"]
    )
    checks.append(AssessmentCheck(
        check_id="gear.contact_ratio_and_undercut",
        category="gear_geometry",
        component_id="pinion",
        what_checked="Transverse contact ratio >= 1.2 and standard undercut tooth limit",
        expected_limit=f"m_p >= 1.20 and z1 >= {mesh.min_teeth_no_undercut:.1f}",
        observed_value=f"m_p={mesh.transverse_contact_ratio:.3f}, z1={p_comp.teeth}",
        units="ratio, teeth",
        safety_margin=round(mesh.transverse_contact_ratio - 1.2, 3),
        status=(
            AssessmentStatus.FAIL
            if mesh.status == "FAILED" or mesh.transverse_contact_ratio < 1.2
            else (AssessmentStatus.PARTIAL if mesh.pinion_undercut_risk else AssessmentStatus.PASS)
        ),
        calculation_ref="cad_engine.validate_gear_mesh",
        assumptions=["Standard full-depth external spur gear (addendum = 1.0 * m)."],
        failure_explanation="; ".join(mesh.notes) if mesh.notes else None,
        revision=rev,
    ))
    if mesh.pinion_undercut_risk:
        suggested_z1 = max(int(mesh.min_teeth_no_undercut) + 1, 18)
        recs.append(DesignRecommendation(
            recommendation_id="rec.gear.pinion_undercut",
            component_id="pinion",
            reason=f"Pinion has {p_comp.teeth} teeth (< {mesh.min_teeth_no_undercut:.1f} undercut limit at {req.pressure_angle_deg} deg).",
            parameter="teeth",
            current_value=float(p_comp.teeth),
            suggested_value=float(suggested_z1),
            unit="teeth",
            predicted_effect=f"Eliminates standard involute undercut and lowers tooth bending stress.",
            preview_endpoint="/api/v1/project/component-edit/preview",
            preview_payload={"component_id": "pinion", "expected_revision": rev, "parameters": {"teeth": suggested_z1}},
        ))

    sf = d.get("pinion_static_safety_factor")
    sb1 = d.get("pinion_bending_stress_MPa")
    if sf is not None and sb1 is not None:
        passed = sf >= 1.5
        checks.append(AssessmentCheck(
            check_id="gear.pinion_lewis_static_sf",
            category="stress",
            component_id="pinion",
            what_checked="Pinion Lewis bending static safety factor vs material yield",
            expected_limit="SF >= 1.50",
            observed_value=f"{sf:.2f} (sigma_b={sb1:.1f} MPa)",
            units="SF",
            safety_margin=round(sf - 1.5, 3),
            status=AssessmentStatus.PASS if passed else AssessmentStatus.FAIL,
            calculation_ref="engineering.derive.pinion_static_safety_factor",
            assumptions=["Static Lewis bending (K_v=1.0); not a dynamic fatigue rating."],
            failure_explanation=None if passed else f"Pinion Lewis bending stress ({sb1:.1f} MPa) leaves static SF {sf:.2f} < 1.50.",
            revision=rev,
        ))
        if not passed:
            suggested_fw = round(min(60.0, req.face_width_mm * (1.55 / max(0.1, sf))), 1)
            recs.append(DesignRecommendation(
                recommendation_id="rec.gear.increase_face_width",
                component_id="pinion",
                reason=f"Pinion Lewis bending SF is {sf:.2f} (< 1.50).",
                parameter="face_width_mm",
                current_value=float(req.face_width_mm),
                suggested_value=suggested_fw,
                unit="mm",
                predicted_effect=f"Increasing face width from {req.face_width_mm} to {suggested_fw} mm proportionally reduces bending stress.",
                preview_endpoint="/api/v1/project/component-edit/preview",
                preview_payload={"component_id": "pinion", "expected_revision": rev, "parameters": {"face_width_mm": suggested_fw}},
            ))
    else:
        checks.append(AssessmentCheck(
            check_id="gear.pinion_lewis_static_sf",
            category="stress",
            component_id="pinion",
            what_checked="Pinion bending safety factor",
            expected_limit="SF >= 1.50",
            observed_value="UNKNOWN (material yield or 20 deg Lewis Y missing)",
            status=AssessmentStatus.UNKNOWN,
            calculation_ref="engineering.derive",
            failure_explanation="Assign a ductile material and ensure 20 deg / z >= 12 to compute Lewis safety factor.",
            revision=rev,
        ))

    checks.append(AssessmentCheck(
        check_id="gear.dynamic_fatigue_fea",
        category="fatigue_and_fea",
        component_id="gear-pair",
        what_checked="AGMA/ISO dynamic tooth fatigue & FEA contact",
        expected_limit="Not implemented",
        observed_value="NOT_IMPLEMENTED",
        status=AssessmentStatus.NOT_IMPLEMENTED,
        calculation_ref="none",
        revision=rev,
    ))

    return ProjectAssessment(
        project_id=design.id,
        family_id=design.family,
        revision=rev,
        overall_status=_roll_up_status(checks),
        checks=checks,
        recommendations=recs,
        limitations=[
            "Dynamic velocity factor K_v, application factor K_a, and surface fatigue S_c are not fully modeled.",
            "An unconditional PASS is withheld while fatigue/FEA checks remain NOT_IMPLEMENTED.",
        ],
    )


def _assess_mechanical(design: Any) -> ProjectAssessment:
    from .mechanical import mechanical_cad_validation, mechanical_calculate

    c = mechanical_calculate(design)
    req = design.requirements
    rev = design.revision
    checks: list[AssessmentCheck] = []
    recs: list[DesignRecommendation] = []

    cad_rep = mechanical_cad_validation(design)
    checks.append(AssessmentCheck(
        check_id="mech.cad_solids_and_clearance",
        category="cad_geometry",
        component_id="mechanical-assembly",
        what_checked="OCCT solid validity and non-mating interference check",
        expected_limit="All 6 solids valid, 0 non-mating interferences",
        observed_value=f"overall_valid={cad_rep.overall_valid}, issues={len(cad_rep.issues)}",
        status=AssessmentStatus.PASS if cad_rep.overall_valid else AssessmentStatus.FAIL,
        calculation_ref="mechanical.mechanical_cad_validation",
        failure_explanation="; ".join(cad_rep.issues) if cad_rep.issues else None,
        revision=rev,
    ))

    sf = c.get("shaft_yield_safety_factor")
    vm = c["shaft_von_mises_stress_MPa"]
    if sf is not None:
        passed = sf >= 1.5
        checks.append(AssessmentCheck(
            check_id="mech.shaft_static_von_mises",
            category="stress",
            component_id="shaft",
            what_checked="Shaft combined bending + torsion von Mises SF",
            expected_limit="SF >= 1.50",
            observed_value=f"{sf:.2f} (sigma_vm={vm:.2f} MPa)",
            units="SF",
            safety_margin=round(sf - 1.5, 3),
            status=AssessmentStatus.PASS if passed else AssessmentStatus.FAIL,
            calculation_ref="mechanical.mechanical_calculate.shaft_yield_safety_factor",
            assumptions=["Static yield criterion; K_t=1.0."],
            failure_explanation=None if passed else f"Shaft von Mises stress ({vm:.2f} MPa) gives SF={sf:.2f} < 1.50.",
            revision=rev,
        ))
        if not passed and c.get("min_recommended_shaft_diameter_mm"):
            sug_d = round(min(120.0, max(req.shaft_diameter_mm + 2.0, c["min_recommended_shaft_diameter_mm"])), 1)
            recs.append(DesignRecommendation(
                recommendation_id="rec.mech.increase_shaft_diameter",
                component_id="shaft",
                reason=f"Shaft von Mises SF is {sf:.2f} (< 1.50) at d={req.shaft_diameter_mm} mm.",
                parameter="shaft_diameter_mm",
                current_value=req.shaft_diameter_mm,
                suggested_value=sug_d,
                unit="mm",
                predicted_effect=f"Increasing shaft diameter to {sug_d} mm brings static SF >= 1.50.",
                preview_endpoint="/api/v1/project/component-edit/preview",
                preview_payload={"component_id": "shaft", "expected_revision": rev, "parameters": {"shaft_diameter_mm": sug_d}},
            ))
    else:
        checks.append(AssessmentCheck(
            check_id="mech.shaft_static_von_mises",
            category="stress",
            component_id="shaft",
            what_checked="Shaft static yield safety factor",
            expected_limit="SF >= 1.50",
            observed_value=f"UNKNOWN (sigma_vm={vm:.2f} MPa; no ductile yield strength)",
            status=AssessmentStatus.UNKNOWN,
            calculation_ref="mechanical.mechanical_calculate",
            revision=rev,
        ))

    defl = c.get("shaft_midspan_deflection_mm")
    if defl is not None:
        span_mm = c["bearing_span_mm"]
        limit_mm = span_mm / 1000.0  # L/1000 general shaft stiffness rule of thumb
        ok = defl <= limit_mm
        checks.append(AssessmentCheck(
            check_id="mech.shaft_midspan_deflection",
            category="deflection",
            component_id="shaft",
            what_checked="Mid-span shaft bending deflection <= L/1000",
            expected_limit=f"<= {limit_mm:.4f} mm",
            observed_value=f"{defl:.4f} mm",
            units="mm",
            safety_margin=round(limit_mm - defl, 4),
            status=AssessmentStatus.PASS if ok else AssessmentStatus.FAIL,
            calculation_ref="mechanical.mechanical_calculate.shaft_midspan_deflection_mm",
            failure_explanation=None if ok else f"Deflection {defl:.4f} mm exceeds L/1000 ({limit_mm:.4f} mm).",
            revision=rev,
        ))

    l10 = c.get("bearing_l10_life_hours")
    if l10 is not None:
        ok = l10 >= 5000.0
        checks.append(AssessmentCheck(
            check_id="mech.bearing_l10_life",
            category="bearing_and_fastener_limits",
            component_id="pillow_left",
            what_checked="ISO 281 bearing L10 life >= 5000 hours",
            expected_limit=">= 5000 hours",
            observed_value=f"{l10:.1f} hours",
            units="hours",
            safety_margin=round(l10 - 5000.0, 1),
            status=AssessmentStatus.PASS if ok else AssessmentStatus.FAIL,
            calculation_ref="mechanical.mechanical_calculate.bearing_l10_life_hours",
            failure_explanation=None if ok else f"L10 life {l10:.1f} h < 5000 h.",
            revision=rev,
        ))

    checks.append(AssessmentCheck(
        check_id="mech.fatigue_endurance",
        category="fatigue_and_fea",
        component_id="shaft",
        what_checked="High-cycle rotating bending fatigue with K_t",
        expected_limit="Not implemented",
        observed_value="NOT_IMPLEMENTED",
        status=AssessmentStatus.NOT_IMPLEMENTED,
        calculation_ref="none",
        revision=rev,
    ))

    return ProjectAssessment(
        project_id=design.id,
        family_id=design.family,
        revision=rev,
        overall_status=_roll_up_status(checks),
        checks=checks,
        recommendations=recs,
        limitations=[
            "Dynamic fatigue endurance and FEA stress concentration factors are not implemented.",
        ],
    )


def _assess_ev(design: Any) -> ProjectAssessment:
    from .automotive import vehicle_calculate

    c = vehicle_calculate(design)
    p = design.requirements
    rev = design.revision
    checks: list[AssessmentCheck] = []
    recs: list[DesignRecommendation] = []

    bounds = c["geometry_bounds_mm"]
    within = (
        bounds["length"] <= p.overall_length_mm.value + 0.1
        and bounds["width"] <= p.overall_width_mm.value + 0.1
        and bounds["height"] <= p.body_height_mm.value + 0.1
    )
    checks.append(AssessmentCheck(
        check_id="ev.envelope_containment",
        category="cad_geometry",
        component_id="body-envelope",
        what_checked="31-component CAD bounds within declared overall envelope",
        expected_limit=f"<= {p.overall_length_mm.value:g} x {p.overall_width_mm.value:g} x {p.body_height_mm.value:g} mm",
        observed_value=f"{bounds['length']:.1f} x {bounds['width']:.1f} x {bounds['height']:.1f} mm",
        units="mm",
        status=AssessmentStatus.PASS if within else AssessmentStatus.FAIL,
        calculation_ref="automotive.vehicle_calculate.geometry_bounds_mm",
        revision=rev,
    ))

    est_range = c["estimated_cruise_range_km"]
    target_range = p.target_range_km.value
    range_ok = est_range >= target_range
    checks.append(AssessmentCheck(
        check_id="ev.physics_cruise_range_vs_target",
        category="ev_performance",
        component_id="battery-pack-envelope",
        what_checked="Physics-estimated 80 km/h cruise range vs target_range_km",
        expected_limit=f">= {target_range:.1f} km",
        observed_value=f"{est_range:.1f} km ({c['estimated_battery_capacity_kWh']:.1f} kWh pack)",
        units="km",
        safety_margin=round(est_range - target_range, 1),
        status=AssessmentStatus.PASS if range_ok else AssessmentStatus.FAIL,
        calculation_ref="automotive.vehicle_calculate.estimated_cruise_range_km",
        assumptions=c["ev_calculation_assumptions"],
        failure_explanation=None if range_ok else f"Estimated cruise range ({est_range:.1f} km) is below target ({target_range:.1f} km) for current battery pack volume.",
        revision=rev,
    ))
    if not range_ok:
        scale = target_range / max(10.0, est_range)
        sug_len = round(min(p.wheelbase_mm.value * 0.85, p.battery_pack_length_mm.value * scale), 1)
        if sug_len > p.battery_pack_length_mm.value + 5.0:
            recs.append(DesignRecommendation(
                recommendation_id="rec.ev.expand_battery_pack",
                component_id="battery-pack-envelope",
                reason=f"Estimated cruise range {est_range:.1f} km < target {target_range:.1f} km.",
                parameter="battery_pack_length_mm",
                current_value=p.battery_pack_length_mm.value,
                suggested_value=sug_len,
                unit="mm",
                predicted_effect=f"Expanding pack length to {sug_len} mm increases kWh capacity and cruise range.",
                preview_endpoint="/api/v1/project/vehicle",
                preview_payload={"expected_revision": rev, "battery_pack_length_mm": sug_len},
            ))

    checks.append(AssessmentCheck(
        check_id="ev.crash_and_dynamics",
        category="vehicle_dynamics_and_safety",
        component_id="body-envelope",
        what_checked="Crashworthiness, suspension kinematics, and homologation",
        expected_limit="Not implemented",
        observed_value="NOT_IMPLEMENTED",
        status=AssessmentStatus.NOT_IMPLEMENTED,
        calculation_ref="none",
        revision=rev,
    ))

    return ProjectAssessment(
        project_id=design.id,
        family_id=design.family,
        revision=rev,
        overall_status=_roll_up_status(checks),
        checks=checks,
        recommendations=recs,
        limitations=[
            "EV components are conceptual packaging envelopes; structural crash, thermal, and full drive-cycle simulations are not implemented.",
        ],
    )
