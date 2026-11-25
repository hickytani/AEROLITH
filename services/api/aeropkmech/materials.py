"""Versioned engineering materials library with explicit property & cost provenance."""
from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

MATERIALS_DB_VERSION = "1.0"


class MaterialSpec(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    id: str
    name: str
    category: str
    density_kg_m3: float = Field(gt=0)
    elastic_modulus_GPa: float = Field(gt=0)
    poissons_ratio: float = Field(gt=0, lt=0.5)
    yield_strength_MPa: float | None = Field(default=None, gt=0)
    ultimate_strength_MPa: float = Field(gt=0)
    thermal_conductivity_W_mK: float | None = Field(default=None, gt=0)
    max_service_temp_C: float = Field(gt=-273.15)
    standard: str
    source: str
    property_provenance: str = "standard-reference"
    missing_data_notes: tuple[str, ...] = ()
    estimated_cost_inr_per_kg: float = Field(gt=0)
    cost_provenance: str = "illustrative-estimate"
    cost_date: str = "2026-11"
    cost_confidence: str = "medium"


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
        thermal_conductivity_W_mK=49.8,
        max_service_temp_C=400.0,
        standard="ASTM A29 / SAE 1045",
        source="Shigley's Mechanical Engineering Design Table A-20 / ASM MatWeb",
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
        thermal_conductivity_W_mK=42.6,
        max_service_temp_C=450.0,
        standard="ASTM A29 / SAE 4140",
        source="Shigley's Mechanical Engineering Design Table A-21 / ASM MatWeb",
        missing_data_notes=("Case-hardened gear flank contact allowables (S_c) require AGMA grade specification.",),
        estimated_cost_inr_per_kg=210.0,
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
        thermal_conductivity_W_mK=167.0,
        max_service_temp_C=150.0,
        standard="ASTM B209 / AMS 4027",
        source="ASM Aerospace Specification Metals",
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
        thermal_conductivity_W_mK=130.0,
        max_service_temp_C=120.0,
        standard="ASTM B209 / AMS 4045",
        source="ASM Aerospace Specification Metals",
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
        thermal_conductivity_W_mK=46.0,
        max_service_temp_C=350.0,
        standard="EN 1561 / DIN 1691",
        source="EN 1561 Grey Cast Iron Reference",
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
        thermal_conductivity_W_mK=0.31,
        max_service_temp_C=85.0,
        standard="ISO 29988",
        source="DuPont Delrin Design Guide",
        missing_data_notes=("Polymer creep and moisture/temperature derating are not modeled.",),
        estimated_cost_inr_per_kg=420.0,
    ),
}

_ALIASES: dict[str, str] = {
    "1045": "aisi_1045_steel",
    "aisi 1045": "aisi_1045_steel",
    "carbon steel": "aisi_1045_steel",
    "mild steel": "aisi_1045_steel",
    "steel": "aisi_1045_steel",
    "4140": "aisi_4140_alloy_steel",
    "aisi 4140": "aisi_4140_alloy_steel",
    "alloy steel": "aisi_4140_alloy_steel",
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
}


def list_materials() -> list[MaterialSpec]:
    return list(_MATERIALS.values())


def get_material(material_id: str) -> MaterialSpec:
    key = material_id.strip().lower()
    if key in _MATERIALS:
        return _MATERIALS[key]
    if key in _ALIASES:
        return _MATERIALS[_ALIASES[key]]
    raise KeyError(f"Unknown material '{material_id}'.")


def find_material_in_text(text: str) -> tuple[MaterialSpec | None, str | None]:
    """Return the most specific matching MaterialSpec and matched text span, if any."""
    lowered = text.lower()
    # Check longest aliases first so 'aisi 4140' beats 'steel'
    for alias in sorted(_ALIASES, key=len, reverse=True):
        idx = lowered.find(alias)
        if idx >= 0:
            return _MATERIALS[_ALIASES[alias]], text[idx : idx + len(alias)]
    return None, None
