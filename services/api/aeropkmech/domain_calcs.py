"""Registered domain calculation providers for spur_gear_pair, mechanical_assembly, and electric_vehicle."""
from __future__ import annotations

import math
from typing import Any

from .calc_framework import (
    CalculationResult,
    CalculationStep,
    make_input,
    register_calculation_provider,
)


def _input_source(design: Any, field: str) -> str:
    if getattr(design, "family", None) == "spur_gear_pair":
        return getattr(design, "requirement_sources", {}).get(field, "assumed")
    if getattr(design, "family", None) == "mechanical_assembly":
        return getattr(design, "parameter_sources", {}).get(field, "assumed")
    value = getattr(getattr(design, "requirements", None), field, None)
    return getattr(value, "source", "assumed")


def _material_inputs(design: Any) -> list:
    from .materials import get_material
    ids = {getattr(design, "material_id", None), *(getattr(c, "material_id", None) for c in getattr(design, "components", []))} - {None}
    inputs = []
    for material_id in sorted(ids):
        try:
            material = get_material(material_id)
        except KeyError:
            continue
        source = f"material-reference:{material.property_provenance}:{material.id}"
        inputs.append(make_input(f"{material.id}.density", material.density_kg_m3, "kg/m^3", "kg/m^3", source))
        inputs.append(make_input(f"{material.id}.elastic_modulus", material.elastic_modulus_GPa, "GPa", "Pa", source))
        if material.yield_strength_MPa is not None:
            inputs.append(make_input(f"{material.id}.yield_strength", material.yield_strength_MPa, "MPa", "Pa", source))
    return inputs


def _gear_calculations(design: Any) -> list[CalculationResult]:
    from .engineering import derive

    d = derive(design)
    req = design.requirements
    pinion, gear = design.components
    rev = design.revision
    common_inputs = [
        make_input("module", req.module_mm, "mm", "m", _input_source(design, "module_mm")),
        make_input("face_width", req.face_width_mm, "mm", "m", _input_source(design, "face_width_mm")),
        make_input("pressure_angle", req.pressure_angle_deg, "deg", "rad", _input_source(design, "pressure_angle_deg")),
        make_input("input_torque", req.input_torque_Nm, "N*m", "N*m", _input_source(design, "input_torque_Nm")),
        make_input("input_speed", req.input_speed_rpm, "rpm", "rad/s", _input_source(design, "input_speed_rpm")),
        *_material_inputs(design),
    ]
    results: list[CalculationResult] = [
        CalculationResult(
            key="gear_ratio",
            name="Gear Transmission Ratio",
            domain="spur_gear_pair",
            method="Kinematic tooth-count ratio",
            formula="i = z_2 / z_1",
            inputs=common_inputs,
            intermediates=[
                CalculationStep(name="Pinion teeth", symbol="z_1", value=float(pinion.teeth), unit="teeth", formula="input"),
                CalculationStep(name="Driven gear teeth", symbol="z_2", value=float(gear.teeth), unit="teeth", formula="input"),
            ],
            value=round(d["gear_ratio"], 6),
            unit="ratio",
            status="CALCULATED",
            assumptions=["Rigid-body external involute spur pair."],
            limitations=["Ideal ratio; slip and backlash excluded."],
            reference="Shigley's Mechanical Engineering Design, Ch. 13",
            revision=rev,
        ),
        CalculationResult(
            key="center_distance_mm",
            name="Nominal Center Distance",
            domain="spur_gear_pair",
            method="Standard pitch-circle tangency",
            formula="a = m * (z_1 + z_2) / 2",
            inputs=common_inputs,
            intermediates=[
                CalculationStep(name="Pinion pitch diameter", symbol="d_1", value=d["pinion_pitch_diameter_mm"], unit="mm", formula="m * z_1"),
                CalculationStep(name="Gear pitch diameter", symbol="d_2", value=d["gear_pitch_diameter_mm"], unit="mm", formula="m * z_2"),
            ],
            value=round(d["center_distance_mm"], 4),
            unit="mm",
            status="CALCULATED",
            assumptions=["Zero profile shift (x1 = x2 = 0)."],
            limitations=["Thermal expansion and bearing clearance excluded."],
            reference="ISO 21771 / Shigley Ch. 13",
            revision=rev,
        ),
        CalculationResult(
            key="tangential_load_N",
            name="Tangential & Radial Tooth Forces",
            domain="spur_gear_pair",
            method="Pitch-circle torque equilibrium",
            formula="F_t = 2000 * T_1 / d_1; F_r = F_t * tan(alpha)",
            inputs=common_inputs,
            intermediates=[
                CalculationStep(name="Radial force", symbol="F_r", value=d["radial_force_N"], unit="N", formula="F_t * tan(alpha)"),
                CalculationStep(name="Contact ratio", symbol="m_p", value=d["contact_ratio"], unit="ratio", formula="L_contact / p_b"),
            ],
            value=round(d["tangential_load_N"], 3),
            unit="N",
            status="CALCULATED",
            assumptions=["Steady nominal torque, K_a = K_v = 1.0."],
            limitations=["Dynamic shock and tooth-load sharing excluded."],
            reference="Shigley Eq. 13-34",
            revision=rev,
        ),
    ]

    if d["pinion_bending_stress_MPa"] is not None:
        results.append(CalculationResult(
            key="pinion_bending_stress_MPa",
            name="Pinion Lewis Tooth Bending Stress",
            domain="spur_gear_pair",
            method="Lewis Bending Equation (Shigley Table 14-2)",
            formula="sigma_b = F_t / (b * m * Y_1)",
            inputs=common_inputs,
            intermediates=[
                CalculationStep(name="Lewis form factor", symbol="Y_1", value=float(d["pinion_lewis_form_factor"]), unit="dimensionless", formula="Table 14-2 interpolation"),
                CalculationStep(name="Gear bending stress", symbol="sigma_b2", value=round(d["gear_bending_stress_MPa"], 3), unit="MPa", formula="F_t / (b * m * Y_2)"),
            ],
            value=round(d["pinion_bending_stress_MPa"], 3),
            unit="MPa",
            status="CALCULATED",
            assumptions=["20 deg full-depth involute teeth, z >= 12, static single-tooth tip load, K_v = 1.0."],
            limitations=["Preliminary Lewis estimate only; not a full AGMA 2001 / ISO 6336 fatigue rating."],
            reference="Shigley Table 14-2 / Eq. 14-2",
            revision=rev,
        ))
    else:
        results.append(CalculationResult(
            key="pinion_bending_stress_MPa",
            name="Pinion Lewis Tooth Bending Stress",
            domain="spur_gear_pair",
            method="Lewis Bending Equation (Shigley Table 14-2)",
            formula="sigma_b = F_t / (b * m * Y_1)",
            inputs=common_inputs,
            value=None,
            unit="MPa",
            status="UNSUPPORTED",
            assumptions=["Requires 20 deg pressure angle and z >= 12."],
            limitations=[d.get("lewis_applicability_note") or "Unsupported pressure angle or tooth count."],
            reference="Shigley Table 14-2",
            revision=rev,
        ))

    if d["contact_stress_MPa"] is not None:
        results.append(CalculationResult(
            key="contact_stress_MPa",
            name="Hertzian Tooth Flank Contact Stress",
            domain="spur_gear_pair",
            method="AGMA Pitting Resistance (unfactored C_p & I)",
            formula="sigma_c = C_p * sqrt(F_t / (b * d_1 * I))",
            inputs=common_inputs,
            value=d["contact_stress_MPa"],
            unit="MPa",
            status="CALCULATED",
            assumptions=["Like material on pinion and gear, K_a = K_v = K_m = 1.0."],
            limitations=["Surface fatigue allowable S_c depends on heat treatment/hardness."],
            reference="AGMA 2001-D04 / Shigley Ch. 14",
            revision=rev,
        ))
    else:
        results.append(CalculationResult(
            key="contact_stress_MPa",
            name="Hertzian Tooth Flank Contact Stress",
            domain="spur_gear_pair",
            method="AGMA Pitting Resistance",
            formula="sigma_c = C_p * sqrt(F_t / (b * d_1 * I))",
            inputs=common_inputs,
            value=None,
            unit="MPa",
            status="MISSING_INPUTS",
            limitations=["Assign a material with elastic modulus E and Poisson's ratio nu to compute contact stress."],
            reference="AGMA 2001-D04",
            revision=rev,
        ))

    return results


def _mechanical_calculations(design: Any) -> list[CalculationResult]:
    from .mechanical import mechanical_calculate

    c = mechanical_calculate(design)
    req = design.requirements
    rev = design.revision
    inputs = [
        make_input("shaft_diameter", req.shaft_diameter_mm, "mm", "m", _input_source(design, "shaft_diameter_mm")),
        make_input("shaft_length", req.shaft_length_mm, "mm", "m", _input_source(design, "shaft_length_mm")),
        make_input("transmitted_torque", req.transmitted_torque_Nm, "N*m", "N*m", _input_source(design, "transmitted_torque_Nm")),
        make_input("radial_load", req.radial_load_N, "N", "N", _input_source(design, "radial_load_N")),
        make_input("speed", req.speed_rpm, "rpm", "rad/s", _input_source(design, "speed_rpm")),
        *_material_inputs(design),
    ]
    results = [
        CalculationResult(
            key="shaft_von_mises_stress_MPa",
            name="Shaft Combined von Mises Stress",
            domain="mechanical_assembly",
            method="Distortion Energy Criterion (Bending + Torsion)",
            formula="sigma_vm = sqrt(sigma_b^2 + 3 * tau^2)",
            inputs=inputs,
            intermediates=[
                CalculationStep(name="Torsional shear stress", symbol="tau", value=c["shaft_torsional_stress_MPa"], unit="MPa", formula="16*T / (pi*d^3)"),
                CalculationStep(name="Bending stress", symbol="sigma_b", value=c["shaft_bending_stress_MPa"], unit="MPa", formula="32*M / (pi*d^3)"),
            ],
            value=c["shaft_von_mises_stress_MPa"],
            unit="MPa",
            status="CALCULATED",
            assumptions=["Simply supported shaft between pillow blocks; steady mid-span load; K_t = 1.0."],
            limitations=["Stress concentration at shoulders/keyway and dynamic fatigue are excluded."],
            reference="Shigley Ch. 5 & Ch. 7",
            revision=rev,
        ),
        CalculationResult(
            key="shaft_angle_of_twist_deg",
            name="Shaft Angle of Twist & Mid-Span Deflection",
            domain="mechanical_assembly",
            method="Euler-Bernoulli Beam & Saint-Venant Torsion",
            formula="theta = T*L / (G*J); delta = F*L_span^3 / (48*E*I)",
            inputs=inputs,
            intermediates=[
                CalculationStep(name="Mid-span deflection", symbol="delta", value=c["shaft_midspan_deflection_mm"] or 0.0, unit="mm", formula="F*L^3 / (48*E*I)"),
            ],
            value=c["shaft_angle_of_twist_deg"],
            unit="deg",
            status="CALCULATED" if c["shaft_angle_of_twist_deg"] is not None else "MISSING_INPUTS",
            assumptions=["Uniform circular cross-section of nominal shaft diameter."],
            limitations=["Stepped collar stiffening and bearing compliance are excluded."],
            reference="Beer & Johnston, Mechanics of Materials",
            revision=rev,
        ),
        CalculationResult(
            key="key_shear_stress_MPa",
            name="Parallel Key Shear & Bearing Stress",
            domain="mechanical_assembly",
            method="DIN 6885 Proportional Key Check",
            formula="tau_key = F_k / (b * L_k); sigma_c = F_k / ((h/2) * L_k)",
            inputs=inputs,
            intermediates=[
                CalculationStep(name="Key crushing/bearing stress", symbol="sigma_c", value=c["key_bearing_stress_MPa"], unit="MPa", formula="F_k / ((h/2)*L_k)"),
                CalculationStep(name="Coupling torque capacity", symbol="T_cap", value=c["coupling_torque_capacity_Nm"], unit="N*m", formula="4 * tau_allow * A_b * r_bc"),
            ],
            value=c["key_shear_stress_MPa"],
            unit="MPa",
            status="CALCULATED",
            assumptions=["Proportional key b=d/4, h=d/6, engaged length 0.8*coupling_length."],
            limitations=["Uniform pressure distribution along key length assumed."],
            reference="DIN 6885 / Shigley Ch. 7-7",
            revision=rev,
        ),
        CalculationResult(
            key="fastener_combined_stress_MPa",
            name="Mounting Fastener Combined Shear + Tension",
            domain="mechanical_assembly",
            method="4-Bolt Equal Shear + Overturning Tension",
            formula="sigma_comb = sqrt(sigma_t^2 + 3 * tau_s^2)",
            inputs=inputs,
            intermediates=[
                CalculationStep(name="Bolt shear stress", symbol="tau_s", value=c["fastener_shear_stress_MPa"], unit="MPa", formula="F_r / (4 * A_b)"),
                CalculationStep(name="Bolt tensile stress", symbol="sigma_t", value=c["fastener_tensile_stress_MPa"], unit="MPa", formula="T / (2 * W_eff * A_b)"),
            ],
            value=c["fastener_combined_stress_MPa"],
            unit="MPa",
            status="CALCULATED",
            assumptions=["Nominal shank area used; bolt preload not modeled."],
            limitations=["Thread root tensile stress area A_t and friction grip omitted."],
            reference="Shigley Ch. 8",
            revision=rev,
        ),
        CalculationResult(
            key="bearing_l10_life_hours",
            name="ISO 281 Basic Bearing L10 Life",
            domain="mechanical_assembly",
            method="Lundberg-Palmgren Ball Bearing Formula (p=3)",
            formula="L_10h = (10^6 / (60 * n)) * (C / P)^3",
            inputs=inputs,
            intermediates=[
                CalculationStep(name="Bearing radial reaction", symbol="P", value=c["bearing_reaction_kN"], unit="kN", formula="F_r / 2"),
            ],
            value=c["bearing_l10_life_hours"],
            unit="hours",
            status="CALCULATED" if c["bearing_l10_life_hours"] is not None else "MISSING_INPUTS",
            assumptions=["Pure radial load, ball bearing exponent p=3, clean lubrication a_ISO=1."],
            limitations=["Requires valid manufacturer dynamic load rating C."],
            reference="ISO 281:2007",
            revision=rev,
        ),
    ]
    return results


def _ev_calculations(design: Any) -> list[CalculationResult]:
    from .automotive import vehicle_calculate

    c = vehicle_calculate(design)
    p = design.requirements
    rev = design.revision
    inputs = [
        make_input("battery_pack_length", p.battery_pack_length_mm.value, "mm", "m", _input_source(design, "battery_pack_length_mm")),
        make_input("battery_pack_width", p.battery_pack_width_mm.value, "mm", "m", _input_source(design, "battery_pack_width_mm")),
        make_input("battery_pack_height", p.battery_pack_height_mm.value, "mm", "m", _input_source(design, "battery_pack_height_mm")),
        make_input("tire_outer_diameter", p.tire_outer_diameter_mm.value, "mm", "m", _input_source(design, "tire_outer_diameter_mm")),
        make_input("brake_rotor_diameter", p.brake_rotor_diameter_mm.value, "mm", "m", _input_source(design, "brake_rotor_diameter_mm")),
    ]
    return [
        CalculationResult(
            key="estimated_battery_capacity_kWh",
            name="Battery Pack Energy & Cell Configuration",
            domain="electric_vehicle",
            method="Volumetric Pack Packaging (180 Wh/L, 400 V nominal)",
            formula="E_kWh = V_L * 0.18; Q_Ah = E_Wh / 400 V",
            inputs=inputs,
            intermediates=[
                CalculationStep(name="Pack volume", symbol="V_pack", value=c["estimated_battery_volume_L"], unit="L", formula="L * W * H / 1e6"),
                CalculationStep(name="Series cells (3.7V NMC)", symbol="N_s", value=float(c["battery_series_cells"]), unit="cells", formula="400 / 3.7"),
                CalculationStep(name="Parallel strings (50Ah)", symbol="N_p", value=float(c["battery_parallel_strings"]), unit="strings", formula="Q_Ah / 50"),
            ],
            value=c["estimated_battery_capacity_kWh"],
            unit="kWh",
            status="CALCULATED",
            assumptions=c["ev_calculation_assumptions"],
            limitations=["Volumetric envelope estimate only; thermal management and BMS cell balancing excluded."],
            reference="SAE J1715 / Pack Packaging Baseline",
            revision=rev,
        ),
        CalculationResult(
            key="cruise_80kph_power_kW",
            name="80 km/h Cruise Road-Load Power & Consumption",
            domain="electric_vehicle",
            method="Steady-State Aerodynamic + Rolling Resistance Balance",
            formula="P_elec = ((0.5*rho*Cd*A*v^2) + Crr*m*g) * v / eta",
            inputs=inputs,
            intermediates=[
                CalculationStep(name="Aerodynamic drag", symbol="F_aero", value=c["aerodynamic_drag_80kph_N"], unit="N", formula="0.5*rho*Cd*A*v^2"),
                CalculationStep(name="Rolling resistance", symbol="F_roll", value=c["rolling_resistance_N"], unit="N", formula="Crr*m*g"),
                CalculationStep(name="5% Grade resistance", symbol="F_grade", value=c["grade_resistance_5pct_N"], unit="N", formula="m*g*sin(atan(0.05))"),
                CalculationStep(name="Energy consumption", symbol="E_km", value=c["energy_consumption_Wh_per_km"], unit="Wh/km", formula="P_W / v_kmh"),
            ],
            value=c["cruise_80kph_power_kW"],
            unit="kW",
            status="CALCULATED",
            assumptions=c["ev_calculation_assumptions"],
            limitations=["Steady 80 km/h flat-road cruise; not a WLTP/EPA drive-cycle simulation."],
            reference="Gillespie, Fundamentals of Vehicle Dynamics",
            revision=rev,
        ),
        CalculationResult(
            key="estimated_cruise_range_km",
            name="Estimated Steady-Cruise Range (Physics-Based)",
            domain="electric_vehicle",
            method="Usable Pack Energy / Cruise Power",
            formula="R_km = (E_usable_kWh / P_cruise_kW) * 80",
            inputs=inputs,
            intermediates=[
                CalculationStep(name="Usable energy (90% SOC)", symbol="E_use", value=c["usable_battery_energy_kWh"], unit="kWh", formula="0.9 * E_gross"),
                CalculationStep(name="0-60 km/h est. time", symbol="t_60", value=c["estimated_0_60_kph_s"], unit="s", formula="v_60 / a_est"),
            ],
            value=c["estimated_cruise_range_km"],
            unit="km",
            status="CALCULATED",
            assumptions=["90% usable SOC, steady 80 km/h cruise; independent of user target_range_km."],
            limitations=["Target range is not echoed; HVAC auxiliary loads and regen braking excluded."],
            reference="Physics-based energy balance",
            revision=rev,
        ),
        CalculationResult(
            key="preliminary_braking_decel_mps2",
            name="Preliminary Rotor Braking Deceleration",
            domain="electric_vehicle",
            method="Effective Rotor Friction Radius Estimate",
            formula="a_brake = min(0.95*g, T_brake / (r_tire * m))",
            inputs=inputs,
            intermediates=[
                CalculationStep(name="4-rotor swept area", symbol="A_swept", value=c["brake_rotor_swept_area_cm2"], unit="cm^2", formula="4*pi*(R_o^2 - R_i^2)"),
            ],
            value=c["preliminary_braking_decel_mps2"],
            unit="m/s^2",
            status="CALCULATED",
            assumptions=["Assumed 4 MPa pad pressure, mu=0.40, tire-road friction cap 0.95g."],
            limitations=["Preliminary sizing only; brake thermal fade and ABS modulation excluded."],
            reference="Limpert, Brake Design and Safety",
            revision=rev,
        ),
    ]


def register_all_providers() -> None:
    register_calculation_provider("spur_gear_pair", _gear_calculations)
    register_calculation_provider("mechanical_assembly", _mechanical_calculations)
    register_calculation_provider("electric_vehicle", _ev_calculations)


register_all_providers()
