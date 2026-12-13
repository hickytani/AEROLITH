from __future__ import annotations

import math

from pint import UnitRegistry

from .domain import Design
from .materials import get_material

import os
os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")

CALCULATION_METHOD_VERSION = "spur-gear-involute-dimensions-0.3"

units = UnitRegistry()


def lewis_form_factor(teeth: int, pressure_angle_deg: float = 20.0) -> float | None:
    """Lewis form factor Y (metric, based on module) for 20 deg full-depth involute teeth.

    Uses Shigley's Table 14-2 (20 deg full-depth involute teeth, z = 12..300) with
    linear interpolation. Returns None for non-20 deg pressure angles or z < 12,
    where this table is not applicable without a dedicated pressure-angle table.
    """
    if not math.isfinite(pressure_angle_deg) or not isinstance(teeth, int) or teeth < 1:
        raise ValueError("Lewis form-factor inputs require positive integer teeth and finite pressure angle.")
    if abs(pressure_angle_deg - 20.0) > 1e-6 or teeth < 12:
        return None
    table = [
        (12, 0.245), (13, 0.261), (14, 0.277), (15, 0.290), (16, 0.296),
        (17, 0.303), (18, 0.309), (19, 0.314), (20, 0.322), (22, 0.331),
        (24, 0.338), (26, 0.346), (28, 0.353), (30, 0.359), (34, 0.371),
        (38, 0.384), (43, 0.397), (50, 0.409), (60, 0.422), (75, 0.435),
        (100, 0.447), (120, 0.459), (150, 0.468), (300, 0.478),
    ]
    if teeth >= table[-1][0]:
        return table[-1][1]
    for i in range(len(table) - 1):
        z1, y1 = table[i]
        z2, y2 = table[i + 1]
        if z1 <= teeth <= z2:
            return round(y1 + (y2 - y1) * (teeth - z1) / (z2 - z1), 4)
    return None


def lewis_bending_stress(tangential_load_N: float, face_width_mm: float, module_mm: float, lewis_y: float) -> float:
    """Lewis bending stress at tooth root in MPa (N/mm^2).

    sigma = F_t / (b * m * Y)
    Assumes nominal static load, single-tooth contact at the tip, and zero dynamic factor.
    """
    if not all(math.isfinite(value) for value in (tangential_load_N, face_width_mm, module_mm, lewis_y)):
        raise ValueError("Lewis bending inputs must be finite.")
    if tangential_load_N < 0 or face_width_mm <= 0 or module_mm <= 0 or lewis_y <= 0:
        raise ValueError("Lewis bending requires load >= 0 and positive face width, module, and form factor.")
    return tangential_load_N / (face_width_mm * module_mm * lewis_y)


def bore_diameter_mm(design: Design) -> float:
    req = design.requirements
    if req.bore_diameter_mm is not None:
        return req.bore_diameter_mm
    minimum_teeth = min(component.teeth for component in design.components)
    return min(max(req.module_mm * 2, 4.0), req.module_mm * (minimum_teeth - 2.5) * 0.7)


def component_geometry_specs(design: Design, component_id: str) -> dict[str, float | None]:
    """Resolve bore, hub, and keyway dimensions for a specific component (override or shared)."""
    req = design.requirements
    comp = next(c for c in design.components if c.id == component_id)
    bore = comp.bore_diameter_mm if comp.bore_diameter_mm is not None else bore_diameter_mm(design)
    return {
        "bore_diameter_mm": bore,
        "hub_diameter_mm": comp.hub_diameter_mm if comp.hub_diameter_mm is not None else req.hub_diameter_mm,
        "hub_length_mm": comp.hub_length_mm if comp.hub_length_mm is not None else req.hub_length_mm,
        "keyway_width_mm": comp.keyway_width_mm if comp.keyway_width_mm is not None else req.keyway_width_mm,
        "keyway_depth_mm": comp.keyway_depth_mm if comp.keyway_depth_mm is not None else req.keyway_depth_mm,
    }


def derive(design: Design) -> dict:
    req = design.requirements
    pinion, gear = design.components
    module = req.module_mm * units.mm
    d1 = module * pinion.teeth
    d2 = module * gear.teeth
    d1_val = d1.to(units.mm).magnitude
    d2_val = d2.to(units.mm).magnitude
    pressure = math.radians(req.pressure_angle_deg)
    ratio = gear.teeth / pinion.teeth

    # Tangential & radial tooth load at operating pitch circle (N): F_t = 2000 * T1 / d1, F_r = F_t * tan(alpha)
    tangential_load_N = (2000.0 * req.input_torque_Nm) / d1_val if d1_val > 0 else 0.0
    radial_force_N = tangential_load_N * math.tan(pressure)
    y1 = lewis_form_factor(pinion.teeth, req.pressure_angle_deg)
    y2 = lewis_form_factor(gear.teeth, req.pressure_angle_deg)
    sigma_b1 = lewis_bending_stress(tangential_load_N, req.face_width_mm, req.module_mm, y1) if y1 is not None else None
    sigma_b2 = lewis_bending_stress(tangential_load_N, req.face_width_mm, req.module_mm, y2) if y2 is not None else None
    p_specs = component_geometry_specs(design, "pinion")
    g_specs = component_geometry_specs(design, "gear")

    # Transverse contact ratio & undercut check (standard full-depth external spur pair)
    rp1, rp2 = d1_val / 2.0, d2_val / 2.0
    ra1, ra2 = rp1 + req.module_mm, rp2 + req.module_mm
    rb1, rb2 = rp1 * math.cos(pressure), rp2 * math.cos(pressure)
    cd_mm = ((d1 + d2) / 2).to(units.mm).magnitude
    pb_mm = math.pi * req.module_mm * math.cos(pressure)
    path_of_contact = (
        math.sqrt(max(0.0, ra1 ** 2 - rb1 ** 2))
        + math.sqrt(max(0.0, ra2 ** 2 - rb2 ** 2))
        - cd_mm * math.sin(pressure)
    )
    contact_ratio = round(max(0.0, path_of_contact / pb_mm), 4) if pb_mm > 0 else 0.0
    min_teeth_no_undercut = 2.0 / (math.sin(pressure) ** 2)
    pinion_undercut_risk = pinion.teeth < min_teeth_no_undercut
    gear_undercut_risk = gear.teeth < min_teeth_no_undercut

    # Optional material-dependent calculations: Hertzian contact stress, static yield SF, mass
    component_materials = []
    for component in (pinion, gear):
        material_id = getattr(component, "material_id", None) or getattr(design, "material_id", None)
        try:
            component_materials.append(get_material(material_id) if material_id else None)
        except KeyError:
            component_materials.append(None)
    pinion_mat, gear_mat = component_materials
    # Contact modulus requires both material elastic properties; unlike-material pair
    # compliance is summed explicitly. Unknown properties remain unavailable.
    mat = pinion_mat if pinion_mat is not None and pinion_mat.id == getattr(gear_mat, "id", None) else None

    contact_stress_MPa: float | None = None
    pinion_safety_factor: float | None = None
    gear_safety_factor: float | None = None
    estimated_mass_kg: float | None = None
    if pinion_mat is not None and pinion_mat.yield_strength_MPa is not None and sigma_b1 and sigma_b1 > 0:
        pinion_safety_factor = round(pinion_mat.yield_strength_MPa / sigma_b1, 3)
    if gear_mat is not None and gear_mat.yield_strength_MPa is not None and sigma_b2 and sigma_b2 > 0:
        gear_safety_factor = round(gear_mat.yield_strength_MPa / sigma_b2, 3)
    if pinion_mat is not None and gear_mat is not None:
        e1_mpa, e2_mpa = pinion_mat.elastic_modulus_GPa * 1000.0, gear_mat.elastic_modulus_GPa * 1000.0
        compliance = (1.0 - pinion_mat.poissons_ratio**2) / e1_mpa + (1.0 - gear_mat.poissons_ratio**2) / e2_mpa
        cp = math.sqrt(1.0 / (math.pi * compliance))
        # AGMA geometry factor I = (sin(alpha)*cos(alpha)/2) * (u / (u + 1)) for external spur pair
        geom_i = (math.sin(pressure) * math.cos(pressure) / 2.0) * (ratio / (ratio + 1.0))
        if req.face_width_mm > 0 and d1_val > 0 and geom_i > 0:
            contact_stress_MPa = round(cp * math.sqrt(tangential_load_N / (req.face_width_mm * d1_val * geom_i)), 3)
        # Approximate cylindrical blank mass (pitch cylinder minus bore)
        p_bore = p_specs["bore_diameter_mm"] or 0.0
        g_bore = g_specs["bore_diameter_mm"] or 0.0
        vol_mm3 = (
            math.pi * ((d1_val / 2.0) ** 2 - (p_bore / 2.0) ** 2) * req.face_width_mm
            + math.pi * ((d2_val / 2.0) ** 2 - (g_bore / 2.0) ** 2) * req.face_width_mm
        )
        estimated_mass_kg = round(max(0.0, vol_mm3) * 1e-9 * mat.density_kg_m3, 4) if mat is not None else None

    result = {
        "gear_ratio": ratio,
        "center_distance_mm": ((d1 + d2) / 2).to(units.mm).magnitude,
        "pinion_pitch_diameter_mm": d1_val,
        "gear_pitch_diameter_mm": d2_val,
        "pinion_base_diameter_mm": req.module_mm * pinion.teeth * math.cos(pressure),
        "gear_base_diameter_mm": req.module_mm * gear.teeth * math.cos(pressure),
        "pressure_angle_deg": req.pressure_angle_deg,
        "pinion_outer_diameter_mm": req.module_mm * (pinion.teeth + 2),
        "gear_outer_diameter_mm": req.module_mm * (gear.teeth + 2),
        "pinion_root_diameter_mm": req.module_mm * (pinion.teeth - 2.5),
        "gear_root_diameter_mm": req.module_mm * (gear.teeth - 2.5),
        "output_speed_rpm": req.input_speed_rpm / ratio,
        "ideal_output_torque_Nm": req.input_torque_Nm * ratio,
        "bore_diameter_mm": bore_diameter_mm(design),
        "tangential_load_N": tangential_load_N,
        "radial_force_N": round(radial_force_N, 3),
        "contact_ratio": contact_ratio,
        "pinion_undercut_risk": pinion_undercut_risk,
        "gear_undercut_risk": gear_undercut_risk,
        "min_teeth_no_undercut": round(min_teeth_no_undercut, 2),
        "pinion_lewis_form_factor": y1,
        "gear_lewis_form_factor": y2,
        "pinion_bending_stress_MPa": sigma_b1,
        "gear_bending_stress_MPa": sigma_b2,
        "contact_stress_MPa": contact_stress_MPa,
        "pinion_static_safety_factor": pinion_safety_factor,
        "gear_static_safety_factor": gear_safety_factor,
        "material_id": mat.id if mat is not None else None,
        "material_name": mat.name if mat is not None else None,
        "estimated_mass_kg": estimated_mass_kg,
        "lewis_applicability_note": (
            None
            if (y1 is not None and y2 is not None)
            else f"Lewis bending stress not calculated: Shigley Table 14-2 only applies to 20° full-depth teeth with z >= 12 (current α={req.pressure_angle_deg:g}°, z1={pinion.teeth}, z2={gear.teeth})."
        ),
        "contact_stress_note": (
            f"Hertzian contact stress calculated using {mat.name} (E={mat.elastic_modulus_GPa} GPa, ν={mat.poissons_ratio}); assumes smooth uncrowning external spur pair and K_a=K_v=1.0."
            if contact_stress_MPa is not None
            else (
                "Hertzian contact stress requires material elasticity (Young's modulus E, "
                "Poisson's ratio \u03bd) which are not specified in the project requirements."
            )
        ),
        "geometry_note": (
            "CAD uses a sampled mathematical involute flank for an ordinary unshifted external spur gear, with addendum m, "
            "dedendum 1.25m, zero nominal backlash, and a straight radial root connector below the base circle. "
            "The root connector is not a cutter trochoid; spline interpolation and valid solids do not establish contact, "
            "interference-free operation, standards compliance, or manufacturing suitability."
        ),
        "components": [
            {
                "id": component.id,
                "name": component.name,
                "teeth": component.teeth,
                "pitch_diameter_mm": (module * component.teeth).to(units.mm).magnitude,
                "outer_diameter_mm": req.module_mm * (component.teeth + 2),
                "root_diameter_mm": req.module_mm * (component.teeth - 2.5),
                "face_width_mm": req.face_width_mm,
                **(p_specs if component.id == "pinion" else g_specs),
                "lewis_form_factor": y1 if component.id == "pinion" else y2,
                "bending_stress_MPa": sigma_b1 if component.id == "pinion" else sigma_b2,
            }
            for component in (pinion, gear)
        ],
    }
    # Expose hub geometry when hub extension parameters are committed
    if req.hub_diameter_mm is not None and req.hub_length_mm is not None:
        hub_r = req.hub_diameter_mm / 2
        result["hub_geometry"] = {
            "hub_diameter_mm": req.hub_diameter_mm,
            "hub_length_mm": req.hub_length_mm,
            "bore_diameter_mm": bore_diameter_mm(design),
            "hub_volume_mm3": round(math.pi * hub_r ** 2 * req.hub_length_mm, 3),
            "note": (
                "Cylindrical shaft hub extension; outside diameter must exceed bore for valid OCCT solid. "
                "Hub geometry is an envelope approximation only — no spline, interference-fit, "
                "fatigue, or strength analysis is performed."
            ),
        }
    if req.keyway_width_mm is not None and req.keyway_depth_mm is not None:
        result["keyway_geometry"] = {
            "keyway_width_mm": req.keyway_width_mm,
            "keyway_depth_mm": req.keyway_depth_mm,
            "bore_diameter_mm": bore_diameter_mm(design),
            "standard": "DIN 6885 / ISO 773 parallel drive keyway",
            "note": "Parallel keyway slot cut into shaft bore for positive torque transmission.",
        }
    return result



def calculation_details(design: Design) -> dict:
    """Inspectable calculation values and method provenance for this revision."""
    req = design.requirements
    pinion, gear = design.components
    d = derive(design)
    common = ["Ordinary external spur pair with common module; rotation direction is not shown in speed magnitude."]
    specs = [
        ("gear_ratio", "Transmission ratio", "ratio", "z₂ / z₁", f"{gear.teeth} / {pinion.teeth}", ["External-pair speed magnitude; driven gear rotates in the opposite direction."]),
        ("pinion_pitch_diameter_mm", "Pinion pitch diameter", "mm", "m z₁", f"{req.module_mm:g} mm × {pinion.teeth}", common),
        ("gear_pitch_diameter_mm", "Driven gear pitch diameter", "mm", "m z₂", f"{req.module_mm:g} mm × {gear.teeth}", common),
        ("pinion_base_diameter_mm", "Pinion base-circle diameter", "mm", "d_b = d cos α", f"{d['pinion_pitch_diameter_mm']:g} mm × cos({req.pressure_angle_deg:g}°)", ["Ordinary unshifted involute reference geometry."]),
        ("gear_base_diameter_mm", "Driven gear base-circle diameter", "mm", "d_b = d cos α", f"{d['gear_pitch_diameter_mm']:g} mm × cos({req.pressure_angle_deg:g}°)", ["Ordinary unshifted involute reference geometry."]),
        ("center_distance_mm", "Center distance", "mm", "(d₁ + d₂) / 2", f"({d['pinion_pitch_diameter_mm']:g} mm + {d['gear_pitch_diameter_mm']:g} mm) / 2", common),
        ("output_speed_rpm", "Ideal output speed", "rpm", "n₁ / i", f"{req.input_speed_rpm:g} rpm / {d['gear_ratio']:g}", ["Ideal rigid kinematics; speed losses and compliance are excluded."]),
        ("ideal_output_torque_Nm", "Ideal output torque", "N·m", "T₁ × i", f"{req.input_torque_Nm:g} N·m × {d['gear_ratio']:g}", ["Lossless power transmission assumed; not a load rating."]),
        ("tangential_load_N", "Tangential load at pitch circle", "N", "2000 · T₁ / d₁", f"2000 × {req.input_torque_Nm:g} N·m / {d['pinion_pitch_diameter_mm']:g} mm", ["Nominal tangential tooth force at operating pitch diameter; dynamic and overload factors are excluded."]),
    ]
    if d["pinion_bending_stress_MPa"] is not None and d["pinion_lewis_form_factor"] is not None:
        specs.append(("pinion_bending_stress_MPa", "Pinion Lewis bending stress", "MPa", "F_t / (b · m · Y₁)", f"{d['tangential_load_N']:.2f} N / ({req.face_width_mm:g} mm × {req.module_mm:g} mm × {d['pinion_lewis_form_factor']:.4f})", ["Lewis bending equation at tooth root. Assumes full load carried by a single tooth tip, static loading (K_v=1.0), no stress concentration factor. Material allowable stress is not specified."]))
    if d["gear_bending_stress_MPa"] is not None and d["gear_lewis_form_factor"] is not None:
        specs.append(("gear_bending_stress_MPa", "Driven gear Lewis bending stress", "MPa", "F_t / (b · m · Y₂)", f"{d['tangential_load_N']:.2f} N / ({req.face_width_mm:g} mm × {req.module_mm:g} mm × {d['gear_lewis_form_factor']:.4f})", ["Lewis bending equation at tooth root. Assumes full load carried by a single tooth tip, static loading (K_v=1.0), no stress concentration factor. Material allowable stress is not specified."]))
    return {
        "provenance": {"design_revision": design.revision, "family_id": design.family, "schema_version": design.schema_version, "method_version": CALCULATION_METHOD_VERSION},
        "results": [
            {"key": key, "name": name, "value": d[key], "unit": unit, "formula": formula, "substitution": substitution, "assumptions": assumptions, "reference": "See docs/engineering-reference-validation.md; base-circle equations do not establish contact, strength, or manufacturing suitability.", "method_version": CALCULATION_METHOD_VERSION, "status": "CALCULATED", "design_revision": design.revision}
            for key, name, unit, formula, substitution, assumptions in specs
        ],
    }


def validate(design: Design) -> list[str]:
    issues = []
    result = derive(design)
    if result["gear_ratio"] != design.requirements.gear_ratio:
        issues.append("Stored ratio does not agree with the component tooth counts.")
    if not math.isfinite(result["center_distance_mm"]):
        issues.append("Center distance is not finite.")
    return issues
