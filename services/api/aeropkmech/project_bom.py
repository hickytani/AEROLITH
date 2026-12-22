"""Revision-bound normalized BOM for every implemented design family."""
from __future__ import annotations

import math
from typing import Any

from .materials import get_material


def _material(material_id: str | None) -> dict[str, Any]:
    if not material_id:
        return {"material_id": None, "material_name": None, "material_status": "UNKNOWN"}
    try:
        material = get_material(material_id)
    except KeyError:
        return {"material_id": material_id, "material_name": None, "material_status": "UNKNOWN"}
    return {"material_id": material.id, "material_name": material.name, "material_status": "ASSIGNED", "material_source": material.source, "density_kg_m3": material.density_kg_m3}


def project_bom(design: Any) -> dict[str, Any]:
    """Produce one stable BOM envelope, retaining family-specific source references."""
    items: list[dict[str, Any]] = []
    family = design.family
    if family == "spur_gear_pair":
        from .engineering import derive
        derived = derive(design)
        derived_components = {item["id"]: item for item in derived.get("components", [])}
        req = design.requirements
        for part in design.components:
            d = derived_components.get(part.id, {})
            material_id = part.material_id or design.material_id
            mat = _material(material_id)
            bore = part.bore_diameter_mm or req.bore_diameter_mm or derived.get("bore_diameter_mm")
            outer_d, root_d = d.get("outer_diameter_mm"), d.get("root_diameter_mm")
            volume = math.pi * max(0.0, (root_d**2 - bore**2)) / 4 * req.face_width_mm * 1e-9 if outer_d is not None and root_d is not None and bore is not None else None
            density = mat.get("density_kg_m3")
            mass = volume * density if volume is not None and density else None
            items.append({"item_id": f"gear:{part.id}", "component_id": part.id, "part_number": None, "description": part.name, "quantity": 1, "quantity_unit": "each", "source_component_ids": [part.id], "source_reference": f"design.components[{part.id}]", "make_buy": "make", "dimensions": {k: d.get(k) for k in ("pitch_diameter_mm", "outer_diameter_mm", "root_diameter_mm", "bore_diameter_mm")}, "mass_kg": round(mass, 6) if mass is not None else None, "mass_status": "APPROXIMATE_ROOT_CYLINDER" if mass is not None else "UNKNOWN", **mat})
    elif family == "mechanical_assembly":
        req, mat_default = design.requirements, design.material_id
        specs = [("baseplate", 1, req.baseplate_length_mm*req.baseplate_width_mm*req.baseplate_thickness_mm*1e-9, "make"), ("pillow_left", 1, req.housing_width_mm*req.housing_center_height_mm*(req.shaft_diameter_mm*1.7)*1e-9, "make"), ("pillow_right", 1, req.housing_width_mm*req.housing_center_height_mm*(req.shaft_diameter_mm*1.7)*1e-9, "make"), ("shaft", 1, math.pi*(req.shaft_diameter_mm/2)**2*req.shaft_length_mm*1e-9, "make"), ("coupling", 1, math.pi*((req.coupling_outer_diameter_mm/2)**2-(req.shaft_diameter_mm/2)**2)*req.coupling_length_mm*1e-9, "make"), ("fasteners", 4, None, "buy")]
        components = {c.id: c for c in design.components}
        for cid, quantity, volume, make_buy in specs:
            component = components[cid]
            mat = _material(component.material_id or mat_default)
            mass = volume * mat["density_kg_m3"] * quantity if volume is not None and mat.get("density_kg_m3") else None
            items.append({"item_id": f"mechanical:{cid}", "component_id": cid, "part_number": None, "description": component.name, "quantity": quantity, "quantity_unit": "each", "source_component_ids": [cid], "source_reference": f"design.components[{cid}]", "make_buy": make_buy, "mass_kg": round(mass, 6) if mass is not None else None, "mass_status": "APPROXIMATE_ENVELOPE" if mass is not None else "UNKNOWN", **mat})
        for component in design.accessories:
            from .component_library import build_catalog_component
            solid = build_catalog_component(component).val()
            mat = _material(component.material_id or mat_default)
            mass = solid.Volume() * 1e-9 * mat["density_kg_m3"] if mat.get("density_kg_m3") else None
            bb = solid.BoundingBox()
            items.append({"item_id": f"mechanical:{component.id}", "component_id": component.id,
                "part_number": None, "description": f"{component.type.replace('_', ' ').title()} (conceptual local part)",
                "quantity": 1, "quantity_unit": "each", "source_component_ids": [component.id],
                "source_reference": f"design.accessories[{component.id}]", "make_buy": "make",
                "dimensions": {"length_mm": bb.xlen, "width_mm": bb.ylen, "height_mm": bb.zlen},
                "mass_kg": round(mass, 6) if mass is not None else None,
                "mass_status": "CAD_VOLUME_ESTIMATE" if mass is not None else "UNKNOWN", **mat})
    elif family == "electric_vehicle":
        from .automotive import vehicle_manifest
        manifest = vehicle_manifest(design)
        groups: dict[str, list[dict[str, Any]]] = {}
        for component in manifest["components"]:
            cid = component["id"]
            key = cid.rsplit("-", 2)[0] if cid.startswith(("tire-", "rim-", "hub-", "suspension-link-", "brake-disc-")) else cid
            groups.setdefault(key, []).append(component)
        for key, members in groups.items():
            first = members[0]
            items.append({"item_id": f"vehicle:{key}", "component_id": key, "part_number": None, "description": first["name"] if len(members) == 1 else key.replace("-", " ").title(), "quantity": len(members), "quantity_unit": "each", "source_component_ids": [member["id"] for member in members], "source_reference": "vehicle_manifest.components", "make_buy": "UNKNOWN", "mass_kg": None, "mass_status": "UNKNOWN", **_material(None), "dimensions": first.get("dimensions"), "status": "CONCEPTUAL_GEOMETRY"})
    else:
        raise ValueError(f"BOM not implemented for family '{family}'.")
    return {"schema_version": "2.0", "project_id": design.id, "family_id": family, "revision": design.revision, "quantity_unit": "each", "items": items, "unresolved": ["Part numbers are not assigned.", "Mass values are estimates from simplified analytic envelopes where stated; EV mass is unknown."]}
