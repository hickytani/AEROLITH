"""BOM-based engineering cost estimation with explicit price provenance."""
from __future__ import annotations

import math
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from .materials import get_material


class CostLineItem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    component_id: str
    component_name: str
    quantity: int = Field(ge=1)
    material_id: str | None = None
    estimated_mass_kg: float | None = None
    material_cost_inr: float
    machining_cost_inr: float
    purchased_cost_inr: float
    setup_amortized_inr: float
    unit_total_inr: float
    line_total_inr: float
    price_provenance: str
    price_date: str = "2026-11"
    confidence: str = "low"
    notes: str


class CostEstimate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    project_id: str
    family_id: str
    revision: int
    currency: str = "INR"
    batch_size: int = Field(ge=1)
    line_items: list[CostLineItem]
    material_subtotal_inr: float
    machining_subtotal_inr: float
    purchased_subtotal_inr: float
    setup_overhead_inr: float
    unit_cost_inr: float
    batch_total_inr: float
    assumptions: list[str]
    disclaimer: str


def estimate_project_cost(
    design: Any,
    batch_size: int = 1,
    custom_material_rate_inr_per_kg: float | None = None,
    custom_machining_rate_inr_per_hr: float = 850.0,
) -> CostEstimate:
    """Compute a reproducible BOM-based cost breakdown for any implemented family."""
    if batch_size < 1:
        raise ValueError("batch_size must be >= 1.")

    mat_id = getattr(design, "material_id", None) or "aisi_1045_steel"
    try:
        mat = get_material(mat_id)
    except KeyError:
        mat = get_material("aisi_1045_steel")

    rate_per_kg = custom_material_rate_inr_per_kg if custom_material_rate_inr_per_kg is not None else mat.estimated_cost_inr_per_kg
    rate_provenance = "user-entered" if custom_material_rate_inr_per_kg is not None else mat.cost_provenance
    items: list[CostLineItem] = []

    if design.family == "spur_gear_pair":
        req = design.requirements
        for comp in design.components:
            pitch_r_m = (req.module_mm * comp.teeth / 2.0) / 1000.0
            width_m = req.face_width_mm / 1000.0
            # Approximate blank volume (OD cylinder minus bore)
            outer_r_m = (req.module_mm * (comp.teeth + 2) / 2.0) / 1000.0
            bore_mm = comp.bore_diameter_mm or req.bore_diameter_mm or max(4.0, req.module_mm * 2.0)
            bore_r_m = (bore_mm / 2.0) / 1000.0
            vol_m3 = max(1e-7, math.pi * (outer_r_m ** 2 - bore_r_m ** 2) * width_m)
            mass_kg = vol_m3 * mat.density_kg_m3
            # Blank stock allowance 1.25x
            mat_cost = round(mass_kg * 1.25 * rate_per_kg, 2)
            # Turning + gear hobbing time estimate (hours)
            cycle_hr = 0.35 + 0.008 * comp.teeth + 0.003 * req.face_width_mm
            mach_cost = round(cycle_hr * custom_machining_rate_inr_per_hr, 2)
            setup_amort = round(1200.0 / batch_size, 2)
            unit_tot = round(mat_cost + mach_cost + setup_amort, 2)
            items.append(CostLineItem(
                component_id=comp.id,
                component_name=comp.name,
                quantity=1,
                material_id=mat.id,
                estimated_mass_kg=round(mass_kg, 4),
                material_cost_inr=mat_cost,
                machining_cost_inr=mach_cost,
                purchased_cost_inr=0.0,
                setup_amortized_inr=setup_amort,
                unit_total_inr=unit_tot,
                line_total_inr=round(unit_tot * batch_size, 2),
                price_provenance=rate_provenance,
                confidence="medium" if custom_material_rate_inr_per_kg is not None else "low",
                notes=f"Hobbed spur gear blank ({comp.teeth}T, m={req.module_mm}mm); 1.25x stock factor.",
            ))

    elif design.family == "mechanical_assembly":
        req = design.requirements
        specs = [
            ("baseplate", "Mounting Baseplate", 1,
             (req.baseplate_length_mm * req.baseplate_width_mm * req.baseplate_thickness_mm) * 1e-9, 0.45, 0.0, "Milled & drilled plate"),
            ("pillow_left", "Left Pillow Block", 1,
             (req.housing_width_mm * req.housing_center_height_mm * req.shaft_diameter_mm * 1.7) * 1e-9, 0.75, 450.0, "Machined housing + insert bearing allowance"),
            ("pillow_right", "Right Pillow Block", 1,
             (req.housing_width_mm * req.housing_center_height_mm * req.shaft_diameter_mm * 1.7) * 1e-9, 0.75, 450.0, "Machined housing + insert bearing allowance"),
            ("shaft", "Drive Shaft", 1,
             math.pi * (req.shaft_diameter_mm / 2000.0) ** 2 * (req.shaft_length_mm / 1000.0), 0.40, 0.0, "Turned ground shaft"),
            ("coupling", "Flanged Coupling", 1,
             math.pi * ((req.coupling_outer_diameter_mm / 2000.0) ** 2 - (req.shaft_diameter_mm / 2000.0) ** 2) * (req.coupling_length_mm / 1000.0), 0.55, 0.0, "Turned & bored coupling"),
            ("fasteners", "Mounting Fasteners (x4)", 4,
             0.000015, 0.0, 35.0, "Standard M-series hex bolts (purchased hardware)"),
        ]
        for cid, cname, qty, vol_m3, cycle_hr, purchased_unit, note in specs:
            mass_kg = vol_m3 * mat.density_kg_m3
            mat_cost = round(mass_kg * 1.2 * rate_per_kg, 2) if purchased_unit == 0 else 0.0
            mach_cost = round(cycle_hr * custom_machining_rate_inr_per_hr, 2) if cycle_hr > 0 else 0.0
            setup_amort = round((900.0 / batch_size) if cycle_hr > 0 else 0.0, 2)
            unit_tot = round(mat_cost + mach_cost + purchased_unit + setup_amort, 2)
            items.append(CostLineItem(
                component_id=cid,
                component_name=cname,
                quantity=qty,
                material_id=mat.id if purchased_unit == 0 else None,
                estimated_mass_kg=round(mass_kg * qty, 4),
                material_cost_inr=round(mat_cost * qty, 2),
                machining_cost_inr=round(mach_cost * qty, 2),
                purchased_cost_inr=round(purchased_unit * qty, 2),
                setup_amortized_inr=setup_amort,
                unit_total_inr=round(unit_tot * qty, 2),
                line_total_inr=round(unit_tot * qty * batch_size, 2),
                price_provenance=rate_provenance,
                confidence="low",
                notes=note,
            ))

    else:
        # electric_vehicle conceptual packaging BOM cost estimate
        from .automotive import vehicle_calculate
        calc = vehicle_calculate(design)
        pack_kwh = calc.get("estimated_battery_capacity_kWh", 40.0)
        ev_items = [
            ("chassis-frame", "Ladder Chassis & Crossmembers", 1, 85.0, 85.0 * 120.0, 6500.0, 0.0, "Welded steel/aluminum frame estimate"),
            ("battery-pack", f"Battery Pack ({pack_kwh:.1f} kWh est.)", 1, pack_kwh * 6.5, 0.0, 1500.0, round(pack_kwh * 11500.0, 2), "Cell pack estimate (~INR 11,500/kWh illustrative)"),
            ("propulsion-unit", "Traction Motor, Inverter & Reduction Drive", 1, 48.0, 0.0, 1200.0, 68000.0, "Purchased e-axle powertrain subsystem estimate"),
            ("wheels-and-suspension", "4x Wheels, Tires, Hubs & Suspension Links", 4, 22.0, 0.0, 400.0, 11500.0, "Corner module estimate per wheel"),
            ("body-shell", "Conceptual Body Envelope", 1, 140.0, 140.0 * 320.0, 12000.0, 0.0, "Formed/composite shell rough order of magnitude"),
        ]
        for cid, cname, qty, unit_mass, mat_c, mach_c, purch_c, note in ev_items:
            setup_amort = round(3500.0 / batch_size, 2)
            unit_tot = round((mat_c + mach_c + purch_c) * qty + setup_amort, 2)
            items.append(CostLineItem(
                component_id=cid,
                component_name=cname,
                quantity=qty,
                material_id=mat.id if mat_c > 0 else None,
                estimated_mass_kg=round(unit_mass * qty, 2),
                material_cost_inr=round(mat_c * qty, 2),
                machining_cost_inr=round(mach_c * qty, 2),
                purchased_cost_inr=round(purch_c * qty, 2),
                setup_amortized_inr=setup_amort,
                unit_total_inr=unit_tot,
                line_total_inr=round(unit_tot * batch_size, 2),
                price_provenance="illustrative-estimate",
                confidence="low",
                notes=note,
            ))

    mat_sub = round(sum(i.material_cost_inr for i in items), 2)
    mach_sub = round(sum(i.machining_cost_inr for i in items), 2)
    purch_sub = round(sum(i.purchased_cost_inr for i in items), 2)
    setup_sub = round(sum(i.setup_amortized_inr for i in items), 2)
    unit_total = round(sum(i.unit_total_inr for i in items), 2)
    batch_total = round(sum(i.line_total_inr for i in items), 2)

    return CostEstimate(
        project_id=design.id,
        family_id=design.family,
        revision=design.revision,
        batch_size=batch_size,
        line_items=items,
        material_subtotal_inr=mat_sub,
        machining_subtotal_inr=mach_sub,
        purchased_subtotal_inr=purch_sub,
        setup_overhead_inr=setup_sub,
        unit_cost_inr=unit_total,
        batch_total_inr=batch_total,
        assumptions=[
            f"Material rate: INR {rate_per_kg:.2f}/kg ({mat.name}, source: {rate_provenance}).",
            f"Shop machining rate: INR {custom_machining_rate_inr_per_hr:.2f}/hr.",
            f"Batch size: {batch_size} unit(s) for setup amortization.",
        ],
        disclaimer="Estimated manufacturing/ROM cost only. Not a live supplier quote; verify with vendor RFQ before procurement.",
    )
