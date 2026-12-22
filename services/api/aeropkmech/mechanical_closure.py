"""Bounded relationship diagnostics and transparent mechanical calculations."""
from __future__ import annotations

import math
from typing import Any

from .mechanical import AssemblyRelationship, MechanicalDesign, _bearing_positions_x
from .materials import get_material


def _vec(value: Any, label: str) -> tuple[float, float, float]:
    if not isinstance(value, (list, tuple)) or len(value) != 3 or any(not isinstance(v, (int, float)) or not math.isfinite(v) for v in value):
        raise ValueError(f"{label} must be a finite three-coordinate vector in millimetres or unitless direction.")
    return tuple(float(v) for v in value)


def relationship_diagnostic(rel: AssemblyRelationship) -> dict[str, Any]:
    a, b = rel.reference_a, rel.reference_b
    if rel.kind == "fixed":
        pa, pb = _vec(a.get("point_mm"), "reference_a.point_mm"), _vec(b.get("point_mm"), "reference_b.point_mm")
        aa, ab = _vec(a.get("axis"), "reference_a.axis"), _vec(b.get("axis"), "reference_b.axis")
        na, nb = math.sqrt(sum(x*x for x in aa)), math.sqrt(sum(x*x for x in ab))
        if min(na, nb) <= 1e-12: raise ValueError("Axis references must have nonzero length.")
        aa, ab = tuple(x/na for x in aa), tuple(x/nb for x in ab)
        point_error = math.dist(pa, pb)
        axis_dot = sum(x*y for x, y in zip(aa, ab))
        axis_ok = abs(abs(axis_dot) - 1.0) <= 1e-5
        passed = point_error <= rel.tolerance_mm and axis_ok
        actual = {"point_error_mm": point_error, "axis_parallel": axis_ok}
        reason = "Fixed references coincide and axes agree." if passed else "Fixed references do not coincide or their declared axes are not parallel."
    elif rel.kind in {"coaxial", "axial_offset"}:
        pa, pb = _vec(a.get("point_mm"), "reference_a.point_mm"), _vec(b.get("point_mm"), "reference_b.point_mm")
        aa, ab = _vec(a.get("axis"), "reference_a.axis"), _vec(b.get("axis"), "reference_b.axis")
        na, nb = math.sqrt(sum(x*x for x in aa)), math.sqrt(sum(x*x for x in ab))
        if min(na, nb) <= 1e-12: raise ValueError("Axis references must have nonzero length.")
        aa, ab = tuple(x/na for x in aa), tuple(x/nb for x in ab)
        parallel = abs(abs(sum(x*y for x,y in zip(aa,ab))) - 1.0) <= 1e-5
        delta = tuple(y-x for x,y in zip(pa,pb))
        projected = sum(x*y for x,y in zip(delta, aa))
        radial = math.sqrt(max(0.0, sum(x*x for x in delta) - projected*projected))
        diameter_ok = True
        clearance = None
        if rel.kind == "coaxial" and rel.interface_diameter_a_mm is not None and rel.interface_diameter_b_mm is not None:
            # For supported shaft/bore pairs, A is the shaft and B is the bore.
            clearance = rel.interface_diameter_b_mm-rel.interface_diameter_a_mm
            diameter_ok = clearance + 1e-9 >= rel.minimum_clearance_mm
        passed = parallel and radial <= rel.tolerance_mm and diameter_ok and (rel.kind == "coaxial" or abs(projected-rel.expected_offset_mm) <= rel.tolerance_mm)
        actual = {"axis_parallel": parallel, "radial_axis_error_mm": radial, "axial_offset_mm": projected, "nominal_diametral_clearance_mm": clearance}
        reason = "Declared axes and offset satisfy the requested relationship." if passed else "Axis direction, radial alignment, interface diameter, or axial offset is outside tolerance."
    else:
        # A face reference is a point and outward normal; normals must oppose and points coincide.
        pa, pb = _vec(a.get("point_mm"), "reference_a.point_mm"), _vec(b.get("point_mm"), "reference_b.point_mm")
        aa, ab = _vec(a.get("normal"), "reference_a.normal"), _vec(b.get("normal"), "reference_b.normal")
        na, nb = math.sqrt(sum(x*x for x in aa)), math.sqrt(sum(x*x for x in ab))
        if min(na, nb) <= 1e-12: raise ValueError("Face normals must have nonzero length.")
        dot = sum(x*y for x,y in zip(aa,ab))/(na*nb)
        distance = math.dist(pa,pb)
        passed = dot <= -1.0 + 1e-5 and distance <= rel.tolerance_mm
        actual = {"face_gap_mm": distance, "normal_dot": dot}
        reason = "Face references are coincident with opposing normals." if passed else "Face references require coincident points and opposing normals."
    return {"relationship_id": rel.id, "kind": rel.kind, "components": [rel.component_a, rel.component_b], "expected": {"tolerance_mm": rel.tolerance_mm, "offset_mm": rel.expected_offset_mm, "minimum_clearance_mm": rel.minimum_clearance_mm}, "actual": actual, "state": "PASSED" if passed else "FAILED", "reason": reason, "reference_source": "caller-declared local references; no CAD face auto-detection"}


def relationship_report(design: MechanicalDesign) -> dict[str, Any]:
    return {"revision": design.revision, "relationships": [relationship_diagnostic(rel) for rel in design.relationships], "solver": "bounded reference diagnostics; no general-purpose CAD solver"}


def dependent_interfaces(design: MechanicalDesign, shaft_diameter_mm: float) -> list[dict[str, Any]]:
    items = []
    for cid in ("pillow_left", "pillow_right", "coupling"):
        bore = shaft_diameter_mm + .1
        items.append({"component_id": cid, "interface": "shaft/bore", "bore_diameter_mm": bore, "required_minimum_mm": shaft_diameter_mm + .1, "state": "PASSED", "reference": "dependent bore regenerated from proposed shaft + 0.1 mm"})
    for part in design.accessories:
        bore = part.parameters.get("bore_diameter_mm")
        items.append({"component_id": part.id, "interface": "shaft/accessory bore", "bore_diameter_mm": bore, "required_minimum_mm": shaft_diameter_mm + .1, "state": "PASSED" if bore is not None and bore + 1e-9 >= shaft_diameter_mm + .1 else "FAILED", "reference": "stored catalog component parameter"})
    return items


def key_stress(torque_Nm: float, shaft_diameter_mm: float, key_width_mm: float, key_height_mm: float, engagement_length_mm: float, material_id: str | None) -> dict[str, Any]:
    force = 2000.0 * torque_Nm / shaft_diameter_mm
    shear = force / (key_width_mm * engagement_length_mm)
    bearing = force / ((key_height_mm / 2.0) * engagement_length_mm)
    mat = None
    if material_id:
        try: mat = get_material(material_id)
        except KeyError: pass
    shear_prop = mat.property_status.get("shear_yield_MPa", "missing") if mat else "missing"
    yield_prop = mat.property_status.get("yield_strength_MPa", "missing") if mat else "missing"
    known = mat is not None and mat.shear_yield_MPa is not None and mat.yield_strength_MPa is not None and shear_prop != "missing" and yield_prop != "missing"
    shear_sf = mat.shear_yield_MPa/shear if known and shear else None
    bearing_sf = mat.yield_strength_MPa/bearing if known and bearing else None
    assess = "UNKNOWN" if mat is None or not known else ("PASSED" if min(shear_sf, bearing_sf) >= 1.5 else "FAILED")
    return {"kind": "parallel_key_static_stress", "status": assess, "values": {"key_shear_MPa": shear, "key_bearing_MPa": bearing, "tangential_force_N": force, "shear_safety_factor": shear_sf, "bearing_safety_factor": bearing_sf}, "formulae": {"force_N": "2000*T_Nm/d_mm", "shear_MPa": "F/(b*L)", "bearing_MPa": "F/((h/2)*L)"}, "inputs": {"torque_Nm": torque_Nm, "shaft_diameter_mm": shaft_diameter_mm, "key_width_mm": key_width_mm, "key_height_mm": key_height_mm, "engagement_length_mm": engagement_length_mm}, "units": {"stress": "MPa", "force": "N", "geometry": "mm", "torque": "N*m"}, "assumptions": ["Uniform load over entered engagement length", "Rectangular parallel key", "Half key height is effective bearing height", "Use 1.5 minimum static safety factor where traceable allowables exist", "No stress concentration or load sharing correction"], "material": None if not mat else {"id": mat.id, "source": mat.source, "confidence": {"shear_yield_MPa": shear_prop, "yield_strength_MPa": yield_prop}, "shear_yield_MPa": mat.shear_yield_MPa, "yield_strength_MPa": mat.yield_strength_MPa}, "limitations": ["Static nominal stress only; no fatigue, fit, keyway concentration, or standard conformity."]}


def combined_shaft_stress(design: MechanicalDesign, stress_concentration_factor: float = 1.0) -> dict[str, Any]:
    req = design.requirements
    left, right = _bearing_positions_x(req)
    span = right-left
    d = req.shaft_diameter_mm
    moment = req.radial_load_N * span / 4.0
    sigma_nominal = 32.0*moment/(math.pi*d**3)
    tau_nominal = 16.0*(req.transmitted_torque_Nm*1000.0)/(math.pi*d**3)
    sigma = stress_concentration_factor*sigma_nominal
    tau = stress_concentration_factor*tau_nominal
    vm = math.sqrt(sigma*sigma+3*tau*tau)
    try: mat = get_material(design.material_id) if design.material_id else None
    except KeyError: mat = None
    allow = mat.yield_strength_MPa if mat else None
    status = "UNKNOWN" if allow is None or not mat or mat.property_status.get("yield_strength_MPa") in {None, "missing"} else ("PASSED" if allow/vm >= 1.5 else "FAILED")
    return {"kind":"shaft_bending_torsion_von_mises", "status":status, "values":{"nominal_bending_stress_MPa":sigma_nominal,"nominal_torsional_shear_MPa":tau_nominal,"bending_stress_MPa":sigma,"torsional_shear_MPa":tau,"von_mises_MPa":vm,"safety_factor":allow/vm if allow else None}, "formulae":{"M_Nmm":"F_N * span_mm / 4", "sigma_nominal_MPa":"32*M/(pi*d^3)", "tau_nominal_MPa":"16*T_Nmm/(pi*d^3)", "sigma_local_MPa":"Kt * sigma_nominal", "tau_local_MPa":"Kt * tau_nominal", "von_mises_MPa":"sqrt(sigma_local^2 + 3*tau_local^2)"}, "inputs":{"radial_load_N":req.radial_load_N,"bearing_span_mm":span,"torque_Nm":req.transmitted_torque_Nm,"shaft_diameter_mm":d,"stress_concentration_factor":stress_concentration_factor}, "units":{"stress":"MPa","moment":"N*mm","torque":"N*m","length":"mm","stress_concentration_factor":"dimensionless"}, "assumptions":["Simply supported shaft", "Central point radial load", "Uniform steady torque", "Solid circular shaft", "One user-declared scalar Kt is applied to bending and torsion as a conservative screening approximation"], "material":None if not mat else {"id":mat.id,"source":mat.source,"confidence":mat.property_status.get("yield_strength_MPa","missing"),"yield_strength_MPa":allow}, "limitations":["Kt does not replace a shoulder/keyseat geometry-specific concentration solution; no fatigue, deflection acceptance, shock factor, or bearing-seat geometry." ]}
