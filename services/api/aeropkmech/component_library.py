"""Typed, standalone parametric parts that can also be installed in a mechanical project."""
from __future__ import annotations

from typing import Literal

import cadquery as cq
from pydantic import BaseModel, ConfigDict, Field, model_validator

from .cad_engine import validate_solid


class KeyedHubParameters(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    bore_diameter_mm: float = Field(gt=3, le=100)
    outer_diameter_mm: float = Field(gt=8, le=200)
    length_mm: float = Field(gt=5, le=200)
    keyway_width_mm: float = Field(gt=1, le=30)
    keyway_depth_mm: float = Field(gt=0.5, le=15)

    @model_validator(mode="after")
    def fits(self):
        if self.outer_diameter_mm <= self.bore_diameter_mm + 2 * self.keyway_depth_mm:
            raise ValueError("outer_diameter_mm must leave material beyond the bore and keyway")
        if self.keyway_width_mm >= self.bore_diameter_mm:
            raise ValueError("keyway_width_mm must be smaller than bore_diameter_mm")
        return self


class SpacerCollarParameters(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    bore_diameter_mm: float = Field(gt=3, le=100)
    outer_diameter_mm: float = Field(gt=8, le=200)
    length_mm: float = Field(gt=2, le=100)

    @model_validator(mode="after")
    def fits(self):
        if self.outer_diameter_mm <= self.bore_diameter_mm + 2:
            raise ValueError("outer_diameter_mm must exceed bore_diameter_mm by at least 2 mm")
        return self


def build_keyed_hub(p: KeyedHubParameters) -> cq.Workplane:
    """Conceptual keyed hub; bore and keyseat are actual through geometry."""
    hub = cq.Workplane("XY").circle(p.outer_diameter_mm / 2).extrude(p.length_mm).faces(">Z").workplane().hole(p.bore_diameter_mm)
    keyseat = cq.Workplane("XY").box(p.keyway_width_mm, p.keyway_depth_mm, p.length_mm + 2).translate(
        (0, p.bore_diameter_mm / 2 + p.keyway_depth_mm / 2, p.length_mm / 2)
    )
    return hub.cut(keyseat)


def build_spacer_collar(p: SpacerCollarParameters) -> cq.Workplane:
    return cq.Workplane("XY").circle(p.outer_diameter_mm / 2).circle(p.bore_diameter_mm / 2).extrude(p.length_mm)


COMPONENT_CATALOG = {
    "keyed_hub": {"parameter_model": KeyedHubParameters, "builder": build_keyed_hub,
                  "description": "Conceptual cylindrical keyed hub with through bore and axial keyseat."},
    "spacer_collar": {"parameter_model": SpacerCollarParameters, "builder": build_spacer_collar,
                      "description": "Annular spacer collar with a through bore."},
}


class CatalogComponent(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(pattern=r"^[a-z][a-z0-9_-]{1,63}$")
    type: Literal["keyed_hub", "spacer_collar"]
    parameters: dict[str, float]
    material_id: str | None = None


def build_catalog_component(component: CatalogComponent) -> cq.Workplane:
    definition = COMPONENT_CATALOG[component.type]
    params = definition["parameter_model"].model_validate(component.parameters)
    return definition["builder"](params)


def validate_catalog_component(component: CatalogComponent) -> dict:
    solid = build_catalog_component(component)
    row = validate_solid(solid, component.id, 1)
    bb = solid.val().BoundingBox()
    return {"component_id": component.id, "type": component.type,
            "valid": row.is_valid and row.has_positive_volume,
            "volume_mm3": row.volume_mm3,
            "bounds_mm": {"length": bb.xlen, "width": bb.ylen, "height": bb.zlen},
            "material_id": component.material_id,
            "engineering_state": "UNKNOWN",
            "limitations": ["Concept geometry only; no strength, tolerance, fit or manufacturing checks are implied."]}
