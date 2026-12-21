"""Unified engineering orchestration, domain routing, and multi-project management."""
from __future__ import annotations

import json
import os
import re
import uuid
from pathlib import Path
from threading import RLock
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from . import store
from .automotive import VehicleDesign, propose_electric_vehicle
from .families import get_family, list_families
from .intelligence import extract_local, propose_specification
from .materials import find_material_in_text
from .mechanical import MechanicalDesign, MechanicalRequirements


class DomainRouteResult(BaseModel):
    model_config = ConfigDict(extra="forbid")
    family_id: str
    confidence: float = Field(ge=0.0, le=1.0)
    matched_keywords: list[str]
    reason: str


class OrchestrationProposal(BaseModel):
    model_config = ConfigDict(extra="forbid")
    domain: DomainRouteResult
    material_id: str | None = None
    material_name: str | None = None
    material_evidence: str | None = None
    tolerances_detected: list[str] = Field(default_factory=list)
    extracted_parameters: dict[str, Any] = Field(default_factory=dict)
    missing_parameters: list[str] = Field(default_factory=list)
    contradictions: list[str] = Field(default_factory=list)
    validation_issues: list[str] = Field(default_factory=list)
    unsupported_requests: list[str] = Field(default_factory=list)
    can_commit: bool = False


_DOMAIN_KEYWORDS: dict[str, tuple[str, ...]] = {
    "electric_vehicle": (
        "electric vehicle", "ev ", "ev,", "car", "sedan", "suv", "sports car",
        "wheelbase", "track width", "ground clearance", "battery pack", "range", "chassis", "tire",
    ),
    "mechanical_assembly": (
        "pillow block", "pillow-block", "baseplate", "base plate", "coupling",
        "bearing housing", "shaft assembly", "radial load", "fastener",
    ),
    "spur_gear_pair": (
        "spur gear", "gear pair", "pinion", "driven gear", "teeth", "tooth",
        "module", "gear ratio", "pressure angle", "face width", "gearbox",
    ),
}


def route_prompt_to_domain(text: str) -> DomainRouteResult:
    lowered = f" {text.lower()} "
    scores: dict[str, list[str]] = {}
    for family_id, keywords in _DOMAIN_KEYWORDS.items():
        hits = [kw.strip() for kw in keywords if kw in lowered]
        scores[family_id] = hits

    best_family = max(scores, key=lambda fid: len(scores[fid]))
    best_hits = scores[best_family]
    if not best_hits:
        return DomainRouteResult(
            family_id="spur_gear_pair",
            confidence=0.3,
            matched_keywords=[],
            reason="No domain-specific keywords matched; defaulting to spur_gear_pair.",
        )
    total_hits = sum(len(v) for v in scores.values())
    confidence = round(min(0.98, 0.45 + 0.15 * len(best_hits)) if total_hits == len(best_hits) else len(best_hits) / max(1, total_hits), 3)
    return DomainRouteResult(
        family_id=best_family,
        confidence=confidence,
        matched_keywords=best_hits,
        reason=f"Matched {len(best_hits)} keyword(s) for '{best_family}': {', '.join(best_hits)}.",
    )


def _extract_tolerances(text: str) -> list[str]:
    patterns = [
        r"\+\/-\s*\d+(?:\.\d+)?\s*(?:mm|um|µm|deg|%)?",
        r"±\s*\d+(?:\.\d+)?\s*(?:mm|um|µm|deg|%)?",
        r"\b(?:IT\d+|H\d+|h\d+|g\d+|js\d+)\b",
    ]
    found: list[str] = []
    for pat in patterns:
        for m in re.finditer(pat, text, flags=re.IGNORECASE):
            val = m.group(0).strip()
            if val not in found:
                found.append(val)
    return found


def _extract_mechanical_params(text: str) -> tuple[dict[str, Any], list[str], list[str]]:
    from .quantities import convert_quantity

    params: dict[str, Any] = {}
    missing: list[str] = []
    contradictions: list[str] = []

    def _capture(key: str, pat: str, kind: str, required: bool) -> None:
        matches = list(re.finditer(pat, text, flags=re.IGNORECASE))
        if not matches:
            if required:
                missing.append(key)
            return
        values: list[float] = []
        for m in matches:
            raw_val = float(m.group(1))
            unit_tok = m.group(2) if m.lastindex and m.lastindex >= 2 else None
            try:
                if kind == "length":
                    val, _, _ = convert_quantity(raw_val, unit_tok or "mm", "length")
                elif kind == "torque":
                    val, _, _ = convert_quantity(raw_val, unit_tok or "Nm", "torque")
                elif kind == "speed":
                    val, _, _ = convert_quantity(raw_val, unit_tok or "rpm", "rotational_speed")
                elif kind == "force":
                    factor = 1000.0 if unit_tok and unit_tok.lower() == "kn" else 1.0
                    val = raw_val * factor
                elif kind == "force_kn":
                    factor = 0.001 if unit_tok and unit_tok.lower() == "n" else 1.0
                    val = raw_val * factor
                else:
                    val = raw_val
            except ValueError as exc:
                contradictions.append(f"Unsupported unit for {key}: {m.group(0)} ({exc}).")
                return
            values.append(round(val, 6))
        if any(abs(v - values[0]) > 1e-6 for v in values[1:]):
            contradictions.append(f"Conflicting explicit values for {key}: " + "; ".join(m.group(0) for m in matches))
        params[key] = values[0]

    # 7 required core fields
    _capture("shaft_diameter_mm", r"shaft\s*(?:diameter|dia|d)\s*(?:of|=|:|is|to)?\s*(-?\d+(?:\.\d+)?)\s*(mm|cm|m|in|inch|inches|ft|feet)\b", "length", True)
    _capture("shaft_length_mm", r"shaft\s*(?:length|l)\s*(?:of|=|:|is|to)?\s*(-?\d+(?:\.\d+)?)\s*(mm|cm|m|in|inch|inches|ft|feet)\b", "length", True)
    _capture("baseplate_length_mm", r"(?:baseplate|base\s*plate)\s*(?:length|l)\s*(?:of|=|:|is|to)?\s*(-?\d+(?:\.\d+)?)\s*(mm|cm|m|in|inch|inches|ft|feet)\b", "length", True)
    _capture("baseplate_width_mm", r"(?:baseplate|base\s*plate)\s*(?:width|w)\s*(?:of|=|:|is|to)?\s*(-?\d+(?:\.\d+)?)\s*(mm|cm|m|in|inch|inches|ft|feet)\b", "length", True)
    _capture("transmitted_torque_Nm", r"torque\s*(?:of|=|:|is|to)?\s*(-?\d+(?:\.\d+)?)\s*(kN\s*[·.*]?\s*m|N\s*mm|N\s*[·.*]?\s*m|Nm)\b", "torque", True)
    _capture("radial_load_N", r"(?:radial\s*)?load\s*(?:of|=|:|is|to)?\s*(-?\d+(?:\.\d+)?)\s*(kN|N)\b", "force", True)
    _capture("speed_rpm", r"(-?\d+(?:\.\d+)?)\s*(rpm|rev/min|rad/s)\b", "speed", True)

    # Optional mechanical fields (do not add to missing when absent)
    _capture("baseplate_thickness_mm", r"(?:baseplate|base\s*plate)\s*thickness\s*(?:of|=|:|is|to)?\s*(-?\d+(?:\.\d+)?)\s*(mm|cm|m|in|inch|inches)\b", "length", False)
    _capture("housing_center_height_mm", r"(?:housing|bearing)\s*(?:center\s*)?height\s*(?:of|=|:|is|to)?\s*(-?\d+(?:\.\d+)?)\s*(mm|cm|m|in|inch|inches)\b", "length", False)
    _capture("housing_width_mm", r"housing\s*width\s*(?:of|=|:|is|to)?\s*(-?\d+(?:\.\d+)?)\s*(mm|cm|m|in|inch|inches)\b", "length", False)
    _capture("coupling_outer_diameter_mm", r"coupling\s*(?:outer\s*)?(?:diameter|od)\s*(?:of|=|:|is|to)?\s*(-?\d+(?:\.\d+)?)\s*(mm|cm|m|in|inch|inches)\b", "length", False)
    _capture("coupling_length_mm", r"coupling\s*length\s*(?:of|=|:|is|to)?\s*(-?\d+(?:\.\d+)?)\s*(mm|cm|m|in|inch|inches)\b", "length", False)
    _capture("fastener_diameter_mm", r"(?:fastener|bolt)\s*(?:diameter|size)\s*(?:of|=|:|is|to)?\s*(-?\d+(?:\.\d+)?)\s*(mm|cm|m|in|inch|inches)\b", "length", False)
    _capture("bearing_dynamic_load_C_kN", r"(?:bearing\s*)?(?:dynamic\s*(?:load\s*)?(?:rating\s*)?(?:C)?|C)\s*(?:of|=|:|is|to)\s*(-?\d+(?:\.\d+)?)\s*(kN|N)\b", "force_kn", False)
    _capture("bearing_static_load_C0_kN", r"(?:bearing\s*)?(?:static\s*(?:load\s*)?(?:rating\s*)?(?:C0)?|C0)\s*(?:of|=|:|is|to)\s*(-?\d+(?:\.\d+)?)\s*(kN|N)\b", "force_kn", False)

    if "shaft_diameter_mm" in params and "baseplate_width_mm" in params:
        if params["shaft_diameter_mm"] >= params["baseplate_width_mm"]:
            contradictions.append("shaft_diameter_mm cannot exceed or equal baseplate_width_mm.")
    return params, missing, contradictions


def orchestrate_prompt(text: str, explicit_family: str | None = None) -> OrchestrationProposal:
    """Interpret natural language -> domain routing -> structured extraction & validation."""
    route = (
        DomainRouteResult(
            family_id=explicit_family,
            confidence=1.0,
            matched_keywords=[],
            reason=f"Explicitly selected family '{explicit_family}'.",
        )
        if explicit_family
        else route_prompt_to_domain(text)
    )
    # Validate family exists
    get_family(route.family_id)

    mat, mat_span = find_material_in_text(text)
    tolerances = _extract_tolerances(text)

    if route.family_id == "spur_gear_pair":
        ext = extract_local(text)
        spec = propose_specification(text)
        extracted = {p.name: p.value for p in spec.parameters}
        for k, v in ext.proposal.model_dump(exclude_none=True).items():
            extracted.setdefault(k, v)
        missing = [p.name for p in spec.parameters if p.source == "missing"]
        return OrchestrationProposal(
            domain=route,
            material_id=mat.id if mat else None,
            material_name=mat.name if mat else None,
            material_evidence=mat_span,
            tolerances_detected=tolerances,
            extracted_parameters=extracted,
            missing_parameters=missing,
            contradictions=list(spec.conflicts),
            validation_issues=list(spec.validation_issues),
            unsupported_requests=list(spec.unsupported_requests),
            can_commit=spec.can_commit,
        )

    if route.family_id == "electric_vehicle":
        concept = propose_electric_vehicle(text)
        extracted = {p.name: p.value for p in concept.parameters}
        missing = list(concept.unresolved_questions)
        required = {"occupant_capacity", "overall_length_mm", "overall_width_mm", "target_range_km", "propulsion_type"}
        supplied = {item.name for item in concept.parameters if item.source == "user-provided" and item.value is not None}
        return OrchestrationProposal(
            domain=route,
            material_id=mat.id if mat else None,
            material_name=mat.name if mat else None,
            material_evidence=mat_span,
            tolerances_detected=tolerances,
            extracted_parameters=extracted,
            missing_parameters=missing,
            contradictions=list(concept.conflicts),
            validation_issues=list(concept.validation_issues),
            unsupported_requests=list(concept.unsupported_requests),
            can_commit=required.issubset(supplied) and not concept.validation_issues and not concept.conflicts and not concept.unsupported_requests,
        )

    params, missing, contradictions = _extract_mechanical_params(text)
    unsupported_requests = []
    unsupported_scopes = {
        "fatigue life": r"\bfatigue\b",
        "finite-element analysis": r"\b(?:FEA|finite[ -]element)\b",
        "thermal analysis": r"\bthermal\b",
        "manufacturing-ready drawings": r"\b(?:GD&T|manufacturing[ -]ready|production[ -]ready drawing)\b",
        "certification or safety approval": r"\b(?:certif(?:y|ication)|safety approval)\b",
        "standalone bracket geometry": r"\b(?:l-bracket|gusseted\s+bracket|mounting\s+bracket|bracket)\b",
        "welded structure or weldment analysis": r"\bweld(?:ed|ment|ing)?\b",
        "non-spur gearing (helical/bevel/worm/planetary)": r"\b(?:helical|bevel|worm|planetary)\b",
    }
    for label, pattern in unsupported_scopes.items():
        match = re.search(pattern, text, re.IGNORECASE)
        if match:
            unsupported_requests.append(f"Requested {label} is outside the supported mechanical assembly workflow (evidence: {match.group(0)}).")
    parameter_definitions = {item["name"]: item for item in get_family(route.family_id).metadata.parameters}
    validation_issues: list[str] = []
    for name, value in params.items():
        definition = parameter_definitions.get(name, {})
        minimum = definition.get("minimum")
        maximum = definition.get("maximum")
        minimum_exclusive = definition.get("minimum_exclusive")
        if minimum is not None and value < minimum:
            validation_issues.append(f"{name}={value:g} is below the supported minimum {minimum:g} {definition.get('unit', '')}.")
        if maximum is not None and value > maximum:
            validation_issues.append(f"{name}={value:g} exceeds the supported maximum {maximum:g} {definition.get('unit', '')}.")
        if minimum_exclusive is not None and value <= minimum_exclusive:
            validation_issues.append(f"{name}={value:g} must be greater than {minimum_exclusive:g} {definition.get('unit', '')}.")
    if params and not validation_issues:
        try:
            merged = MechanicalRequirements().model_dump()
            merged.update(params)
            MechanicalRequirements.model_validate(merged)
        except Exception as exc:
            validation_issues.append(f"Cross-field mechanical geometry validation failed: {exc}")
    return OrchestrationProposal(
        domain=route,
        material_id=mat.id if mat else None,
        material_name=mat.name if mat else None,
        material_evidence=mat_span,
        tolerances_detected=tolerances,
        extracted_parameters=params,
        missing_parameters=missing,
        contradictions=contradictions,
        validation_issues=validation_issues,
        unsupported_requests=unsupported_requests,
        can_commit=not missing and not contradictions and not validation_issues and not unsupported_requests,
    )


_PROJECTS_LOCK = RLock()


def _write_text_atomic(path: Path, content: str) -> None:
    tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        tmp.write_text(content, encoding="utf-8")
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            tmp.unlink(missing_ok=True)


def _projects_dir() -> Path:
    d = store.DATA_DIR / "projects"
    d.mkdir(parents=True, exist_ok=True)
    return d


def list_saved_projects() -> list[dict[str, Any]]:
    """List the active project plus any saved named projects in DATA_DIR/projects."""
    with _PROJECTS_LOCK:
        active = store.load()
        projects_dir = _projects_dir()
        # Ensure active project is also mirrored in projects_dir for switching
        active_mirror = projects_dir / f"{active.id}.json"
        if not active_mirror.exists():
            _write_text_atomic(active_mirror, active.model_dump_json(indent=2))
        items: list[dict[str, Any]] = []
        for path in sorted(projects_dir.glob("*.json")):
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
                items.append({
                    "id": raw.get("id", path.stem),
                    "family": raw.get("family", "spur_gear_pair"),
                    "revision": raw.get("revision", 1),
                    "updated_at": raw.get("updated_at"),
                    "active": raw.get("id", path.stem) == active.id,
                })
            except Exception:
                continue
        return items


def create_named_project(project_id: str, family_id: str, material_id: str | None = None) -> Any:
    """Create a new project for any registered family, save it to projects/, and activate it."""
    clean_id = re.sub(r"[^a-zA-Z0-9_-]", "-", project_id.strip()).strip("-")
    if not clean_id:
        raise ValueError("Project ID must contain alphanumeric characters.")
    family = get_family(family_id)
    with _PROJECTS_LOCK:
        # Save current active project snapshot first
        current = store.load()
        target_path = _projects_dir() / f"{clean_id}.json"
        if clean_id == current.id or target_path.exists():
            raise ValueError(f"Project '{clean_id}' already exists. Choose a new project ID to protect its saved design.")
        _write_text_atomic(_projects_dir() / f"{current.id}.json", current.model_dump_json(indent=2))

        design = family.default_design()
        data = design.model_dump(mode="json")
        data["id"] = clean_id
        if "parameter_records" in data:
            data["parameter_records"] = {}
        if material_id is not None and "material_id" in type(design).model_fields:
            data["material_id"] = material_id
        new_design = type(design).model_validate(data)
        _write_text_atomic(target_path, new_design.model_dump_json(indent=2))
        store.save(new_design)
        return new_design


def switch_active_project(project_id: str) -> Any:
    """Persist current active project snapshot and load the requested project_id."""
    with _PROJECTS_LOCK:
        projects_dir = _projects_dir()
        target = projects_dir / f"{project_id}.json"
        if not target.exists():
            raise FileNotFoundError(f"Saved project '{project_id}' not found.")
        current = store.load()
        _write_text_atomic(projects_dir / f"{current.id}.json", current.model_dump_json(indent=2))

        raw = json.loads(target.read_text(encoding="utf-8"))
        fam = raw.get("family", "spur_gear_pair")
        if fam == "electric_vehicle":
            loaded = VehicleDesign.model_validate(raw)
        elif fam == "mechanical_assembly":
            loaded = MechanicalDesign.model_validate(raw)
        else:
            from .domain import Design
            loaded = Design.model_validate(raw)
        store.save(loaded)
        return loaded
