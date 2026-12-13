"""BOM-based engineering cost estimation with configurable processes, wastage, labour, overheads, and price provenance."""
from __future__ import annotations

import math
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from .materials import get_material

ManufacturingProcess = Literal[
    "cnc_milling",
    "turning",
    "drilling",
    "sheet_metal_cutting",
    "bending",
    "welding",
    "casting",
    "additive_manufacturing",
    "gear_hobbing",
]

PROCESS_DEFAULT_RATES_INR_HR: dict[str, float] = {
    "cnc_milling": 950.0,
    "turning": 750.0,
    "drilling": 550.0,
    "sheet_metal_cutting": 1100.0,
    "bending": 650.0,
    "welding": 700.0,
    "casting": 1200.0,
    "additive_manufacturing": 1400.0,
    "gear_hobbing": 1050.0,
}


class PurchasedOverride(BaseModel):
    model_config = ConfigDict(extra="forbid")
    unit_price_inr: float = Field(gt=0)
    supplier_ref: str = Field(default="User-configured supplier", max_length=120)


class CostingConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    batch_size: int = Field(default=1, ge=1, le=100000)
    currency: Literal["INR"] = "INR"
    wastage_pct: float = Field(default=10.0, ge=0.0, le=60.0)
    overhead_pct: float = Field(default=12.0, ge=0.0, le=100.0)
    assembly_labour_hours: float = Field(default=1.0, ge=0.0, le=1000.0)
    labour_rate_inr_per_hr: float = Field(default=450.0, gt=0.0, le=50000.0)
    process_type: ManufacturingProcess = "cnc_milling"
    custom_material_rate_inr_per_kg: float | None = Field(default=None, gt=0)
    custom_machining_rate_inr_per_hr: float | None = Field(default=None, gt=0)
    purchased_overrides: dict[str, PurchasedOverride] = Field(default_factory=dict)


class CostLineItem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    component_id: str
    component_name: str
    quantity: int = Field(ge=1)
    material_id: str | None = None
    estimated_mass_kg: float | None = None
    manufacturing_category: str = "machined"
    classification: Literal["manufactured", "purchased"] = "manufactured"
    supplier_ref: str | None = None
    material_cost_inr: float
    wastage_cost_inr: float = 0.0
    machining_cost_inr: float
    purchased_cost_inr: float
    setup_amortized_inr: float
    unit_total_inr: float
    line_total_inr: float
    price_provenance: str
    price_date: str | None = None
    confidence: str = "low"
    notes: str
    cost_status: Literal["ESTIMATED", "PARTIAL", "UNPRICED"] = "ESTIMATED"


class CostEstimate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    project_id: str
    family_id: str
    revision: int
    currency: str = "INR"
    process_type: str = "cnc_milling"
    batch_size: int = Field(ge=1)
    line_items: list[CostLineItem]
    material_subtotal_inr: float
    wastage_subtotal_inr: float = 0.0
    machining_subtotal_inr: float
    purchased_subtotal_inr: float
    setup_overhead_inr: float
    labour_cost_inr: float = 0.0
    overhead_cost_inr: float = 0.0
    unit_cost_inr: float
    batch_total_inr: float
    assumptions: list[str]
    disclaimer: str
    estimate_status: Literal["COMPLETE", "PARTIAL"] = "COMPLETE"
    missing_prices: list[str] = Field(default_factory=list)


def estimate_project_cost(
    design: Any,
    batch_size: int = 1,
    custom_material_rate_inr_per_kg: float | None = None,
    custom_machining_rate_inr_per_hr: float = 850.0,
    config: CostingConfig | None = None,
) -> CostEstimate:
    """Compute a reproducible BOM-based cost breakdown for any implemented family."""
    if config is not None:
        batch_size = config.batch_size
        custom_material_rate_inr_per_kg = config.custom_material_rate_inr_per_kg
        shop_rate = (
            config.custom_machining_rate_inr_per_hr
            if config.custom_machining_rate_inr_per_hr is not None
            else PROCESS_DEFAULT_RATES_INR_HR.get(config.process_type, 850.0)
        )
        wastage_frac = config.wastage_pct / 100.0
        overhead_frac = config.overhead_pct / 100.0
        labour_hrs = config.assembly_labour_hours
        labour_rate = config.labour_rate_inr_per_hr
        currency = config.currency
        process_type = config.process_type
        overrides = config.purchased_overrides
    else:
        if batch_size < 1:
            raise ValueError("batch_size must be >= 1.")
        shop_rate = custom_machining_rate_inr_per_hr
        wastage_frac = 0.0
        overhead_frac = 0.0
        labour_hrs = 0.0
        labour_rate = 450.0
        currency = "INR"
        process_type = "cnc_milling"
        overrides = {}

    mat_id = getattr(design, "material_id", None)
    try:
        mat = get_material(mat_id) if mat_id else None
    except KeyError:
        mat = None

    rate_per_kg = custom_material_rate_inr_per_kg if custom_material_rate_inr_per_kg is not None else (mat.estimated_cost_inr_per_kg if mat else None)
    rate_provenance = "user-entered" if custom_material_rate_inr_per_kg is not None else (mat.cost_provenance if mat else "missing-material-or-price")
    items: list[CostLineItem] = []
    missing_prices: list[str] = []

    if design.family == "spur_gear_pair":
        req = design.requirements
        for comp in design.components:
            component_mat_id = comp.material_id or mat_id
            try:
                component_mat = get_material(component_mat_id) if component_mat_id else None
            except KeyError:
                component_mat = None
            component_rate = custom_material_rate_inr_per_kg if custom_material_rate_inr_per_kg is not None else (component_mat.estimated_cost_inr_per_kg if component_mat else None)
            width_m = req.face_width_mm / 1000.0
            outer_r_m = (req.module_mm * (comp.teeth + 2) / 2.0) / 1000.0
            bore_mm = comp.bore_diameter_mm or req.bore_diameter_mm or max(4.0, req.module_mm * 2.0)
            bore_r_m = (bore_mm / 2.0) / 1000.0
            vol_m3 = max(1e-7, math.pi * (outer_r_m ** 2 - bore_r_m ** 2) * width_m)
            mass_kg = vol_m3 * component_mat.density_kg_m3 if component_mat else None
            base_mat_cost = round(mass_kg * 1.25 * component_rate, 2) if mass_kg is not None and component_rate is not None else 0.0
            line_missing = component_rate is None or mass_kg is None
            if line_missing: missing_prices.append(comp.id)
            wastage_cost = round(base_mat_cost * wastage_frac, 2)
            cycle_hr = 0.35 + 0.008 * comp.teeth + 0.003 * req.face_width_mm
            mach_cost = round(cycle_hr * shop_rate, 2)
            setup_amort = round(1200.0 / batch_size, 2)
            unit_tot = round(base_mat_cost + wastage_cost + mach_cost + setup_amort, 2)
            items.append(CostLineItem(
                component_id=comp.id,
                component_name=comp.name,
                quantity=1,
                material_id=component_mat.id if component_mat else None,
                estimated_mass_kg=round(mass_kg, 4) if mass_kg is not None else None,
                manufacturing_category="gear_hobbing" if process_type == "cnc_milling" else process_type,
                classification="manufactured",
                material_cost_inr=base_mat_cost,
                wastage_cost_inr=wastage_cost,
                machining_cost_inr=mach_cost,
                purchased_cost_inr=0.0,
                setup_amortized_inr=setup_amort,
                unit_total_inr=unit_tot,
                line_total_inr=round(unit_tot * batch_size, 2),
                price_provenance="user-entered" if custom_material_rate_inr_per_kg is not None else (component_mat.cost_provenance if component_mat else "missing-material-or-price"),
                confidence="medium" if custom_material_rate_inr_per_kg is not None else "low",
                notes=f"Gear blank ({comp.teeth}T, m={req.module_mm}mm); 1.25x stock factor.",
                cost_status="PARTIAL" if line_missing else "ESTIMATED",
            ))

    elif design.family == "mechanical_assembly":
        req = design.requirements
        specs = [
            ("baseplate", "Mounting Baseplate", 1, "milling_drilling", "manufactured",
             (req.baseplate_length_mm * req.baseplate_width_mm * req.baseplate_thickness_mm) * 1e-9, 0.45, 0.0, "Milled & drilled plate"),
            ("pillow_left", "Left Pillow Block", 1, "machined_with_insert", "manufactured",
             (req.housing_width_mm * req.housing_center_height_mm * req.shaft_diameter_mm * 1.7) * 1e-9, 0.75, 0.0, "Machined housing; bearing insert price not supplied"),
            ("pillow_right", "Right Pillow Block", 1, "machined_with_insert", "manufactured",
             (req.housing_width_mm * req.housing_center_height_mm * req.shaft_diameter_mm * 1.7) * 1e-9, 0.75, 0.0, "Machined housing; bearing insert price not supplied"),
            ("shaft", "Drive Shaft", 1, "turning", "manufactured",
             math.pi * (req.shaft_diameter_mm / 2000.0) ** 2 * (req.shaft_length_mm / 1000.0), 0.40, 0.0, "Turned ground shaft"),
            ("coupling", "Flanged Coupling", 1, "turning_drilling", "manufactured",
             math.pi * ((req.coupling_outer_diameter_mm / 2000.0) ** 2 - (req.shaft_diameter_mm / 2000.0) ** 2) * (req.coupling_length_mm / 1000.0), 0.55, 0.0, "Turned & bored coupling"),
            ("fasteners", "Mounting Fasteners (x4)", 4, "standard_hardware", "purchased",
             0.000015, 0.0, 0.0, "Standard M-series hex bolts; price not supplied"),
        ]
        components = {component.id: component for component in design.components}
        for cid, cname, qty, mcat, cls, vol_m3, cycle_hr, purchased_unit, note in specs:
            component_mat_id = components[cid].material_id or mat_id
            try:
                component_mat = get_material(component_mat_id) if component_mat_id else None
            except KeyError:
                component_mat = None
            component_rate = custom_material_rate_inr_per_kg if custom_material_rate_inr_per_kg is not None else (component_mat.estimated_cost_inr_per_kg if component_mat else None)
            ov = overrides.get(cid)
            sup_ref = ov.supplier_ref if ov else None
            eff_purch = ov.unit_price_inr if ov else 0.0
            eff_prov = "user-entered" if ov else "missing-purchase-price"

            mass_kg = vol_m3 * component_mat.density_kg_m3 if component_mat and cls == "manufactured" else None
            mat_cost = round(mass_kg * 1.2 * component_rate, 2) if mass_kg is not None and component_rate is not None else 0.0
            line_missing = (cls == "purchased" and ov is None) or (cls == "manufactured" and (component_rate is None or component_mat is None)) or cid in {"pillow_left", "pillow_right"}
            if line_missing: missing_prices.append(cid)
            wastage_cost = round(mat_cost * wastage_frac, 2)
            mach_cost = round(cycle_hr * shop_rate, 2) if cycle_hr > 0 else 0.0
            setup_amort = round((900.0 / batch_size) if cycle_hr > 0 else 0.0, 2)
            unit_tot = round(mat_cost + wastage_cost + mach_cost + eff_purch + setup_amort, 2)
            items.append(CostLineItem(
                component_id=cid,
                component_name=cname,
                quantity=qty,
                material_id=component_mat.id if component_mat and cls == "manufactured" else None,
                estimated_mass_kg=round(mass_kg * qty, 4) if mass_kg is not None else None,
                manufacturing_category=mcat,
                classification=cls,
                supplier_ref=sup_ref,
                material_cost_inr=round(mat_cost * qty, 2),
                wastage_cost_inr=round(wastage_cost * qty, 2),
                machining_cost_inr=round(mach_cost * qty, 2),
                purchased_cost_inr=round(eff_purch * qty, 2),
                setup_amortized_inr=setup_amort,
                unit_total_inr=round(unit_tot * qty, 2),
                line_total_inr=round(unit_tot * qty * batch_size, 2),
                price_provenance=eff_prov,
                confidence="medium" if ov else "low",
                notes=note,
                cost_status="PARTIAL" if line_missing else "ESTIMATED",
            ))

    else:
        from .project_bom import project_bom
        for bom_item in project_bom(design)["items"]:
            cid, qty = bom_item["component_id"], bom_item["quantity"]
            override = overrides.get(cid)
            is_priced = override is not None
            purchased_total = override.unit_price_inr * qty if override else 0.0
            if not is_priced:
                missing_prices.append(cid)
            items.append(CostLineItem(
                component_id=cid,
                component_name=bom_item["description"],
                quantity=qty,
                material_id=bom_item.get("material_id"),
                estimated_mass_kg=bom_item.get("mass_kg"),
                manufacturing_category="unspecified",
                classification="purchased",
                supplier_ref=override.supplier_ref if override else None,
                material_cost_inr=0.0,
                wastage_cost_inr=0.0,
                machining_cost_inr=0.0,
                purchased_cost_inr=round(purchased_total, 2),
                setup_amortized_inr=0.0,
                unit_total_inr=round(purchased_total, 2),
                line_total_inr=round(purchased_total * batch_size, 2),
                price_provenance="user-entered" if override else "missing-price",
                confidence="medium" if override else "low",
                notes="Concept packaging item; no material, manufacturing route, mass, or price is modeled." if not override else "User-entered configured price; not independently verified.",
                cost_status="ESTIMATED" if override else "UNPRICED",
            ))

    mat_sub = round(sum(i.material_cost_inr for i in items), 2)
    wastage_sub = round(sum(i.wastage_cost_inr for i in items), 2)
    mach_sub = round(sum(i.machining_cost_inr for i in items), 2)
    purch_sub = round(sum(i.purchased_cost_inr for i in items), 2)
    setup_sub = round(sum(i.setup_amortized_inr for i in items), 2)
    labour_cost = round(labour_hrs * labour_rate, 2)
    direct_unit = mat_sub + wastage_sub + mach_sub + purch_sub + setup_sub + labour_cost
    overhead_cost = round(direct_unit * overhead_frac, 2)
    unit_total = round(direct_unit + overhead_cost, 2)
    batch_total = round(unit_total * batch_size, 2)

    return CostEstimate(
        project_id=design.id,
        family_id=design.family,
        revision=design.revision,
        currency=currency,
        process_type=process_type,
        batch_size=batch_size,
        line_items=items,
        material_subtotal_inr=mat_sub,
        wastage_subtotal_inr=wastage_sub,
        machining_subtotal_inr=mach_sub,
        purchased_subtotal_inr=purch_sub,
        setup_overhead_inr=setup_sub,
        labour_cost_inr=labour_cost,
        overhead_cost_inr=overhead_cost,
        unit_cost_inr=unit_total,
        batch_total_inr=batch_total,
        assumptions=(
            ["EV package BOM is conceptual; only explicit user-entered purchased overrides contribute cost.", f"Batch size: {batch_size} unit(s); unpriced line items are excluded."]
            if design.family == "electric_vehicle" else
            [
                f"Material rate: {currency} {rate_per_kg:.2f}/kg ({mat.name}, source: {rate_provenance})." if rate_per_kg is not None and mat is not None else (f"Configured global material rate: {currency} {rate_per_kg:.2f}/kg; density still requires assigned material." if rate_per_kg is not None else "Material rates are resolved from each component assignment; any missing assignments/prices are listed by component."),
                f"Shop rate ({process_type}): {currency} {shop_rate:.2f}/hr (configurable estimate).",
                f"Wastage: {wastage_frac*100:.1f}%; Overheads: {overhead_frac*100:.1f}%; Assembly labour: {labour_hrs:.1f}h @ {currency} {labour_rate:.0f}/hr.",
                f"Batch size: {batch_size} unit(s) for setup amortization.",
            ]
        ),
        disclaimer="Configured estimate only; not a supplier quotation or actual manufacturing cost. Unknown prices are excluded from the displayed subtotal.",
        estimate_status="PARTIAL" if missing_prices else "COMPLETE",
        missing_prices=sorted(set(missing_prices)),
    )
