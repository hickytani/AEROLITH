"""Versioned engineering materials library with explicit property & cost provenance
and support for user-defined custom materials.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

MATERIALS_DB_VERSION = "1.1"
PropertyStatus = Literal["verified-reference", "user-provided", "illustrative-estimate", "missing"]


class MaterialSpec(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)
    id: str
    name: str
    category: str
    density_kg_m3: float = Field(gt=0)
    elastic_modulus_GPa: float = Field(gt=0)
    poissons_ratio: float = Field(gt=0, lt=0.5)
    yield_strength_MPa: float | None = Field(default=None, gt=0)
    ultimate_strength_MPa: float = Field(gt=0)
    shear_modulus_GPa: float | None = Field(default=None, gt=0)
    shear_yield_MPa: float | None = Field(default=None, gt=0)
    hardness: str | None = None
    thermal_conductivity_W_mK: float | None = Field(default=None, gt=0)
    specific_heat_J_kgK: float | None = Field(default=None, gt=0)
    thermal_expansion_1e6_K: float | None = Field(default=None, gt=0)
    max_service_temp_C: float = Field(gt=-273.15)
    standard: str
    source: str
    property_provenance: str = "standard-reference"
    property_status: dict[str, PropertyStatus] = Field(default_factory=dict)
    missing_data_notes: tuple[str, ...] = ()
    estimated_cost_inr_per_kg: float | None = Field(default=None, gt=0)
    cost_provenance: str = "missing"
    cost_date: str | None = None
    cost_confidence: str = "medium"


class CustomMaterialRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    id: str = Field(min_length=2, max_length=64, pattern=r"^[a-z0-9_]+$")
    name: str = Field(min_length=2, max_length=120)
    category: str = Field(min_length=2, max_length=60)
    density_kg_m3: float = Field(gt=0, le=30000)
    elastic_modulus_GPa: float = Field(gt=0, le=1200)
    poissons_ratio: float = Field(gt=0, lt=0.5)
    yield_strength_MPa: float | None = Field(default=None, gt=0, le=5000)
    ultimate_strength_MPa: float = Field(gt=0, le=6000)
    shear_modulus_GPa: float | None = Field(default=None, gt=0, le=600)
    shear_yield_MPa: float | None = Field(default=None, gt=0, le=3000)
    hardness: str | None = Field(default=None, max_length=40)
    thermal_conductivity_W_mK: float | None = Field(default=None, gt=0, le=1000)
    specific_heat_J_kgK: float | None = Field(default=None, gt=0, le=10000)
    thermal_expansion_1e6_K: float | None = Field(default=None, gt=0, le=500)
    max_service_temp_C: float = Field(default=150.0, gt=-273.15, le=3500)
    standard: str = Field(default="User-defined", max_length=100)
    source: str = Field(default="User-provided specification", max_length=200)
    estimated_cost_inr_per_kg: float | None = Field(default=None, gt=0, le=1000000)


def _std_status(has_yield: bool = True, has_shear: bool = True, has_thermal: bool = True) -> dict[str, PropertyStatus]:
    return {
        "density_kg_m3": "verified-reference",
        "elastic_modulus_GPa": "verified-reference",
        "poissons_ratio": "verified-reference",
        "yield_strength_MPa": "verified-reference" if has_yield else "missing",
        "ultimate_strength_MPa": "verified-reference",
        "shear_modulus_GPa": "verified-reference" if has_shear else "missing",
        "shear_yield_MPa": "verified-reference" if has_shear else "missing",
        "thermal_conductivity_W_mK": "verified-reference" if has_thermal else "missing",
    }


_MATERIALS: dict[str, MaterialSpec] = {
    "aisi_1045_steel": MaterialSpec(
        id="aisi_1045_steel",
        name="AISI 1045 Medium Carbon Steel (Normalized)",
        category="Carbon Steel",
        density_kg_m3=7850.0,
        elastic_modulus_GPa=205.0,
        poissons_ratio=0.29,
        yield_strength_MPa=310.0,
        ultimate_strength_MPa=565.0,
        shear_modulus_GPa=79.5,
        shear_yield_MPa=179.0,
        hardness="170 HB",
        thermal_conductivity_W_mK=49.8,
        specific_heat_J_kgK=486.0,
        thermal_expansion_1e6_K=11.5,
        max_service_temp_C=400.0,
        standard="ASTM A29 / SAE 1045",
        source="Shigley's Mechanical Engineering Design Table A-20 / ASM MatWeb",
        property_status=_std_status(),
        missing_data_notes=("Endurance limit and surface hardness depend on heat treatment and finish.",),
        estimated_cost_inr_per_kg=120.0,
    ),
    "aisi_4140_alloy_steel": MaterialSpec(
        id="aisi_4140_alloy_steel",
        name="AISI 4140 Cr-Mo Alloy Steel (Q&T 540°C)",
        category="Alloy Steel",
        density_kg_m3=7850.0,
        elastic_modulus_GPa=205.0,
        poissons_ratio=0.29,
        yield_strength_MPa=655.0,
        ultimate_strength_MPa=1020.0,
        shear_modulus_GPa=79.5,
        shear_yield_MPa=378.0,
        hardness="302 HB",
        thermal_conductivity_W_mK=42.6,
        specific_heat_J_kgK=473.0,
        thermal_expansion_1e6_K=12.3,
        max_service_temp_C=450.0,
        standard="ASTM A29 / SAE 4140",
        source="Shigley's Mechanical Engineering Design Table A-21 / ASM MatWeb",
        property_status=_std_status(),
        missing_data_notes=("Case-hardened gear flank contact allowables (S_c) require AGMA grade specification.",),
        estimated_cost_inr_per_kg=210.0,
    ),
    "astm_a36_structural_steel": MaterialSpec(
        id="astm_a36_structural_steel",
        name="ASTM A36 / IS 2062 E250 Structural Steel",
        category="Structural Steel",
        density_kg_m3=7850.0,
        elastic_modulus_GPa=200.0,
        poissons_ratio=0.26,
        yield_strength_MPa=250.0,
        ultimate_strength_MPa=400.0,
        shear_modulus_GPa=79.3,
        shear_yield_MPa=144.0,
        hardness="119-159 HB",
        thermal_conductivity_W_mK=51.9,
        specific_heat_J_kgK=486.0,
        thermal_expansion_1e6_K=11.7,
        max_service_temp_C=370.0,
        standard="ASTM A36 / IS 2062 E250",
        source="ASM MatWeb / Shigley Table A-20",
        property_status=_std_status(),
        missing_data_notes=("Not suitable for surface-hardened gear teeth without carburizing.",),
        estimated_cost_inr_per_kg=78.0,
    ),
    "ss_304_stainless": MaterialSpec(
        id="ss_304_stainless",
        name="AISI 304 Austenitic Stainless Steel",
        category="Stainless Steel",
        density_kg_m3=8000.0,
        elastic_modulus_GPa=193.0,
        poissons_ratio=0.29,
        yield_strength_MPa=215.0,
        ultimate_strength_MPa=505.0,
        shear_modulus_GPa=74.8,
        shear_yield_MPa=124.0,
        hardness="123 HB (max 201 HB)",
        thermal_conductivity_W_mK=16.2,
        specific_heat_J_kgK=500.0,
        thermal_expansion_1e6_K=17.2,
        max_service_temp_C=800.0,
        standard="ASTM A240 / AISI 304",
        source="ASM Aerospace Specification Metals",
        property_status=_std_status(),
        missing_data_notes=("Work-hardens rapidly during machining; galling risk on unlubricated threads.",),
        estimated_cost_inr_per_kg=290.0,
    ),
    "ss_316_stainless": MaterialSpec(
        id="ss_316_stainless",
        name="AISI 316L Marine-Grade Stainless Steel",
        category="Stainless Steel",
        density_kg_m3=8000.0,
        elastic_modulus_GPa=193.0,
        poissons_ratio=0.29,
        yield_strength_MPa=205.0,
        ultimate_strength_MPa=485.0,
        shear_modulus_GPa=74.8,
        shear_yield_MPa=118.0,
        hardness="149 HB",
        thermal_conductivity_W_mK=16.3,
        specific_heat_J_kgK=500.0,
        thermal_expansion_1e6_K=16.0,
        max_service_temp_C=800.0,
        standard="ASTM A240 / AISI 316L",
        source="ASM Aerospace Specification Metals",
        property_status=_std_status(),
        missing_data_notes=("Lower yield strength than 4140; selected for corrosion resistance.",),
        estimated_cost_inr_per_kg=360.0,
    ),
    "al_6061_t6": MaterialSpec(
        id="al_6061_t6",
        name="Aluminum 6061-T6",
        category="Aluminum Alloy",
        density_kg_m3=2700.0,
        elastic_modulus_GPa=68.9,
        poissons_ratio=0.33,
        yield_strength_MPa=276.0,
        ultimate_strength_MPa=310.0,
        shear_modulus_GPa=26.0,
        shear_yield_MPa=159.0,
        hardness="95 HB",
        thermal_conductivity_W_mK=167.0,
        specific_heat_J_kgK=896.0,
        thermal_expansion_1e6_K=23.6,
        max_service_temp_C=150.0,
        standard="ASTM B209 / AMS 4027",
        source="ASM Aerospace Specification Metals",
        property_status=_std_status(),
        missing_data_notes=("No true endurance limit; fatigue strength reported at 5e8 cycles only.",),
        estimated_cost_inr_per_kg=340.0,
    ),
    "al_7075_t6": MaterialSpec(
        id="al_7075_t6",
        name="Aluminum 7075-T6",
        category="Aluminum Alloy",
        density_kg_m3=2810.0,
        elastic_modulus_GPa=71.7,
        poissons_ratio=0.33,
        yield_strength_MPa=503.0,
        ultimate_strength_MPa=572.0,
        shear_modulus_GPa=26.9,
        shear_yield_MPa=290.0,
        hardness="150 HB",
        thermal_conductivity_W_mK=130.0,
        specific_heat_J_kgK=960.0,
        thermal_expansion_1e6_K=23.6,
        max_service_temp_C=120.0,
        standard="ASTM B209 / AMS 4045",
        source="ASM Aerospace Specification Metals",
        property_status=_std_status(),
        missing_data_notes=("Elevated temperature above 120°C causes rapid over-aging strength loss.",),
        estimated_cost_inr_per_kg=520.0,
    ),
    "cast_iron_gg25": MaterialSpec(
        id="cast_iron_gg25",
        name="Grey Cast Iron EN-GJL-250 (GG25)",
        category="Cast Iron",
        density_kg_m3=7200.0,
        elastic_modulus_GPa=105.0,
        poissons_ratio=0.26,
        yield_strength_MPa=None,
        ultimate_strength_MPa=250.0,
        shear_modulus_GPa=41.7,
        shear_yield_MPa=None,
        hardness="180-230 HB",
        thermal_conductivity_W_mK=46.0,
        specific_heat_J_kgK=460.0,
        thermal_expansion_1e6_K=10.5,
        max_service_temp_C=350.0,
        standard="EN 1561 / DIN 1691",
        source="EN 1561 Grey Cast Iron Reference",
        property_status=_std_status(has_yield=False),
        missing_data_notes=("Brittle material: no distinct tensile yield strength; compressive strength exceeds tensile.",),
        estimated_cost_inr_per_kg=95.0,
    ),
    "pom_acetal": MaterialSpec(
        id="pom_acetal",
        name="POM-C Acetal Homopolymer (Delrin)",
        category="Engineering Polymer",
        density_kg_m3=1410.0,
        elastic_modulus_GPa=3.1,
        poissons_ratio=0.35,
        yield_strength_MPa=69.0,
        ultimate_strength_MPa=69.0,
        shear_modulus_GPa=1.15,
        shear_yield_MPa=39.8,
        hardness="85 Shore D",
        thermal_conductivity_W_mK=0.31,
        specific_heat_J_kgK=1465.0,
        thermal_expansion_1e6_K=110.0,
        max_service_temp_C=85.0,
        standard="ISO 29988",
        source="DuPont Delrin Design Guide",
        property_status=_std_status(),
        missing_data_notes=("Polymer creep and moisture/temperature derating are not modeled.",),
        estimated_cost_inr_per_kg=420.0,
    ),
    "pa66_nylon": MaterialSpec(
        id="pa66_nylon",
        name="Polyamide 66 (Nylon 6/6, Dry As Molded)",
        category="Engineering Polymer",
        density_kg_m3=1140.0,
        elastic_modulus_GPa=2.8,
        poissons_ratio=0.39,
        yield_strength_MPa=82.0,
        ultimate_strength_MPa=82.0,
        shear_modulus_GPa=1.01,
        shear_yield_MPa=47.0,
        hardness="120 Rockwell R",
        thermal_conductivity_W_mK=0.25,
        specific_heat_J_kgK=1700.0,
        thermal_expansion_1e6_K=80.0,
        max_service_temp_C=95.0,
        standard="ISO 16396",
        source="MatWeb PA66 Reference",
        property_status=_std_status(),
        missing_data_notes=("Moisture absorption significantly reduces modulus and yield strength.",),
        estimated_cost_inr_per_kg=380.0,
    ),
}

_CUSTOM_MATERIALS: dict[str, MaterialSpec] = {}

_ALIASES: dict[str, str] = {
    "1045": "aisi_1045_steel",
    "aisi 1045": "aisi_1045_steel",
    "carbon steel": "aisi_1045_steel",
    "mild steel": "aisi_1045_steel",
    "steel": "aisi_1045_steel",
    "4140": "aisi_4140_alloy_steel",
    "aisi 4140": "aisi_4140_alloy_steel",
    "alloy steel": "aisi_4140_alloy_steel",
    "a36": "astm_a36_structural_steel",
    "structural steel": "astm_a36_structural_steel",
    "304": "ss_304_stainless",
    "ss304": "ss_304_stainless",
    "stainless": "ss_304_stainless",
    "stainless steel": "ss_304_stainless",
    "316": "ss_316_stainless",
    "316l": "ss_316_stainless",
    "6061": "al_6061_t6",
    "6061-t6": "al_6061_t6",
    "aluminum": "al_6061_t6",
    "aluminium": "al_6061_t6",
    "7075": "al_7075_t6",
    "7075-t6": "al_7075_t6",
    "cast iron": "cast_iron_gg25",
    "gg25": "cast_iron_gg25",
    "delrin": "pom_acetal",
    "acetal": "pom_acetal",
    "pom": "pom_acetal",
    "nylon": "pa66_nylon",
    "pa66": "pa66_nylon",
}


def list_materials() -> list[MaterialSpec]:
    return [*_MATERIALS.values(), *_CUSTOM_MATERIALS.values()]


def get_material(material_id_or_alias: str) -> MaterialSpec:
    key = material_id_or_alias.strip().lower()
    if key in _MATERIALS:
        return _MATERIALS[key]
    if key in _CUSTOM_MATERIALS:
        return _CUSTOM_MATERIALS[key]
    resolved = _ALIASES.get(key)
    if resolved and resolved in _MATERIALS:
        return _MATERIALS[resolved]
    raise KeyError(f"Unknown material '{material_id_or_alias}'. Available: {', '.join([*_MATERIALS, *_CUSTOM_MATERIALS])}")


def register_custom_material(req: CustomMaterialRequest) -> MaterialSpec:
    """Register a user-defined material with explicit user-provided provenance."""
    status: dict[str, PropertyStatus] = {
        "density_kg_m3": "user-provided",
        "elastic_modulus_GPa": "user-provided",
        "poissons_ratio": "user-provided",
        "yield_strength_MPa": "user-provided" if req.yield_strength_MPa is not None else "missing",
        "shear_yield_MPa": "user-provided" if req.shear_yield_MPa is not None else "missing",
        "ultimate_strength_MPa": "user-provided",
        "shear_modulus_GPa": "user-provided" if req.shear_modulus_GPa is not None else "missing",
        "thermal_conductivity_W_mK": "user-provided" if req.thermal_conductivity_W_mK is not None else "missing",
    }
    spec = MaterialSpec(
        id=req.id,
        name=req.name,
        category=req.category,
        density_kg_m3=req.density_kg_m3,
        elastic_modulus_GPa=req.elastic_modulus_GPa,
        poissons_ratio=req.poissons_ratio,
        yield_strength_MPa=req.yield_strength_MPa,
        ultimate_strength_MPa=req.ultimate_strength_MPa,
        shear_modulus_GPa=req.shear_modulus_GPa,
        shear_yield_MPa=req.shear_yield_MPa,
        hardness=req.hardness,
        thermal_conductivity_W_mK=req.thermal_conductivity_W_mK,
        specific_heat_J_kgK=req.specific_heat_J_kgK,
        thermal_expansion_1e6_K=req.thermal_expansion_1e6_K,
        max_service_temp_C=req.max_service_temp_C,
        standard=req.standard,
        source=req.source,
        property_provenance="user-provided",
        property_status=status,
        missing_data_notes=("User-defined material; verify against certified mill/supplier datasheet.",),
        estimated_cost_inr_per_kg=req.estimated_cost_inr_per_kg,
        cost_provenance="user-entered" if req.estimated_cost_inr_per_kg is not None else "missing",
        cost_confidence="user-defined" if req.estimated_cost_inr_per_kg is not None else "unknown",
    )
    _CUSTOM_MATERIALS[spec.id] = spec
    return spec


def find_material_in_text(text: str) -> tuple[MaterialSpec | None, str | None]:
    """Return the most specific matching MaterialSpec and matched text span, if any."""
    lowered = text.lower()
    # Check longest aliases first so 'aisi 4140' beats 'steel'
    for alias in sorted(_ALIASES, key=len, reverse=True):
        idx = lowered.find(alias)
        if idx >= 0:
            return _MATERIALS[_ALIASES[alias]], text[idx : idx + len(alias)]
    return None, None
