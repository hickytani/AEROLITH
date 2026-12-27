"""Local SLM to validated CAD drafts. Model text is data, never executable code."""
from __future__ import annotations

import json
import os
import re
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from threading import RLock
from typing import Any, Literal

import cadquery as cq
from pydantic import BaseModel, ConfigDict, Field, field_validator

from .cad_operations import CADDocument, CADOperation, BooleanOp, BoxOp, ExtrudeOp, HoleOp, ParameterReference, NamedParameter, execute, resolve
from .model_platform import ModelUnavailable, OllamaProvider
from .cad_operations import StrictModel

ROOT = Path(__file__).resolve().parents[3]
DRAFT_DIR = Path(os.environ.get("AEROPKMECH_CAD_DRAFTS_DIR", ROOT / "data" / "cad_drafts"))
LOCK = RLock()
MAX_CORRECTIONS = 5


class CADPromptRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    prompt: str = Field(min_length=8, max_length=4000)
    draft_id: str | None = Field(default=None, pattern=r"^[a-f0-9-]{36}$")


class CADGenerationJobRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    prompt: str = Field(min_length=8, max_length=4000)
    parent_draft_id: str | None = Field(default=None, pattern=r"^[a-f0-9-]{36}$")
    expected_revision: int | None = Field(default=None, ge=1)


class CADParameterUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    parameters: dict[str, float] = Field(min_length=1, max_length=128)


class CADApprovalRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    proposal_id: str = Field(pattern=r"^[a-f0-9-]{36}$")
    expected_revision: int = Field(ge=1)


class CADModificationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    prompt: str = Field(min_length=8, max_length=4000)
    expected_revision: int = Field(ge=1)


class CADSLMResponse(StrictModel):
    status: Literal["ready", "needs_clarification"]
    questions: list[str] = Field(default_factory=list, max_length=8)
    document: CADDocument | None = None

    @field_validator("document", mode="before")
    @classmethod
    def supply_missing_parameter_values(cls, value: Any, info):
        if not isinstance(value, dict): return value
        context = info.context or {}
        return _recover_omitted_parameters(value, str(context.get("prompt", "")))


class CADPlanComponent(StrictModel):
    id: str = Field(pattern=r"^[a-z][a-z0-9_-]{1,63}$")
    name: str = Field(min_length=1, max_length=120)
    role: str = Field(min_length=2, max_length=120)
    parent_id: str | None = Field(default=None, pattern=r"^[a-z][a-z0-9_-]{1,63}$")
    outer_dimensions_mm: dict[str, float] = Field(max_length=16)
    internal_dimensions_mm: dict[str, float] = Field(max_length=16)
    wall_thickness_mm: float | None
    features: list[str] = Field(max_length=32)
    placement_translation_mm: tuple[float, float, float]

    @field_validator("internal_dimensions_mm", mode="before")
    @classmethod
    def normalize_zero_interior(cls, value: Any) -> Any:
        # A model may encode a solid part's empty interior as an all-zero map.
        # Treat that representation as empty while preserving the raw SLM output.
        if isinstance(value, dict) and value and all(isinstance(item, (int, float)) and item == 0 for item in value.values()):
            return {}
        return value


class CADAssemblyPlan(StrictModel):
    name: str = Field(min_length=1, max_length=120)
    coordinate_convention: Literal["local_component_center_then_one_assembly_translation"]
    overall_dimensions_mm: dict[str, float] = Field(max_length=16)
    components: list[CADPlanComponent] = Field(min_length=1, max_length=64)
    assumptions: list[str] = Field(default_factory=list, max_length=32)


class EngineeringRequirement(StrictModel):
    id: str = Field(pattern=r"^[a-z][a-z0-9_-]{1,63}$")
    category: Literal["function", "dimension", "performance", "material", "constraint", "interface", "other"]
    statement: str = Field(min_length=3, max_length=400)
    value: str | None = Field(default=None, max_length=120)
    source: Literal["explicit", "derived", "assumed", "unknown"]


class EngineeringRequirementsResponse(StrictModel):
    status: Literal["ready", "needs_clarification"]
    intended_function: str = Field(min_length=3, max_length=400)
    requirements: list[EngineeringRequirement] = Field(max_length=64)
    assumptions: list[str] = Field(max_length=32)
    missing_information: list[str] = Field(max_length=32)
    required_analyses: list[str] = Field(max_length=32)
    questions: list[str] = Field(default_factory=list, max_length=8)


class SystemHierarchyNode(StrictModel):
    id: str = Field(pattern=r"^[a-z][a-z0-9_-]{1,63}$")
    name: str = Field(min_length=1, max_length=120)
    kind: Literal["system", "subsystem", "assembly", "component"]
    parent_id: str | None = Field(default=None, pattern=r"^[a-z][a-z0-9_-]{1,63}$")
    responsibility: str = Field(min_length=3, max_length=400)
    required_features: list[str] = Field(max_length=32)
    depends_on: list[str] = Field(max_length=32)
    instance_count: int = Field(default=1, ge=1, le=128)


class SystemRelationship(StrictModel):
    source_id: str = Field(pattern=r"^[a-z][a-z0-9_-]{1,63}$")
    target_id: str = Field(pattern=r"^[a-z][a-z0-9_-]{1,63}$")
    kind: str = Field(min_length=2, max_length=64)
    description: str = Field(min_length=3, max_length=300)


class SystemDecompositionResponse(StrictModel):
    status: Literal["ready", "needs_clarification"]
    root_system_id: str = Field(pattern=r"^[a-z][a-z0-9_-]{1,63}$")
    nodes: list[SystemHierarchyNode] = Field(min_length=1, max_length=128)
    relationships: list[SystemRelationship] = Field(max_length=256)
    questions: list[str] = Field(default_factory=list, max_length=8)


class CADPlanResponse(StrictModel):
    status: Literal["ready", "needs_clarification"]
    questions: list[str] = Field(default_factory=list, max_length=8)
    plan: CADAssemblyPlan | None = None


REQUIREMENTS_SYSTEM = """Interpret the natural-language engineering request into the supplied structured schema. Preserve explicit facts and units exactly. Separate explicit, derived, assumed, and unknown information. Do not invent performance requirements, materials, loads, safety factors, or analyses. Ask a clarification only when missing information prevents a meaningful conceptual geometry; otherwise list it as unknown and proceed with bounded assumptions. Keep at most six concise requirements. Group related dimensions in one requirement and do not repeat arithmetic already supplied as derived constraints. This stage does not generate CAD operations."""

DECOMPOSITION_SYSTEM = """Decompose the requested engineering design into a generic hierarchy: system, subsystem, assembly, and component. Do not use a predefined project family or omit a major requested subsystem. Use stable lowercase IDs. Each component node must correspond to a distinct physical CAD part; use instance_count for repeated equivalent instances and state each component's responsibility and required geometric features. Parent IDs define the tree; depends_on records ordering or interface dependencies. Relationships describe intended packaging or interfaces without claiming they are mechanically solved. The hierarchy must be sufficient to guide independent component geometry generation. Return only schema-conforming JSON."""


def _validate_hierarchy(decomposition: SystemDecompositionResponse) -> list[str]:
    errors: list[str] = []
    by_id = {node.id: node for node in decomposition.nodes}
    if len(by_id) != len(decomposition.nodes):
        return ["System hierarchy node IDs must be unique."]
    roots = [node for node in decomposition.nodes if node.parent_id is None]
    root = by_id.get(decomposition.root_system_id)
    if len(roots) != 1 or root is None or roots[0].id != decomposition.root_system_id or root.kind != "system":
        errors.append("Hierarchy must have exactly one root node matching root_system_id with kind system.")
    for node in decomposition.nodes:
        if node.parent_id is not None:
            parent = by_id.get(node.parent_id)
            if parent is None: errors.append(f"Hierarchy node {node.id} references missing parent {node.parent_id}.")
            elif node.id == node.parent_id: errors.append(f"Hierarchy node {node.id} cannot parent itself.")
            elif node.kind == "system": errors.append("Only the root may have kind system.")
        missing_dependencies = sorted(set(node.depends_on) - set(by_id))
        if missing_dependencies: errors.append(f"Hierarchy node {node.id} has missing dependencies {missing_dependencies}.")
    for relation in decomposition.relationships:
        if relation.source_id not in by_id or relation.target_id not in by_id:
            errors.append(f"Relationship {relation.kind} references an unknown hierarchy node.")
    # Detect parent cycles without relying on model-authored order.
    for node in decomposition.nodes:
        path: set[str] = set()
        current = node
        while current.parent_id is not None and current.parent_id in by_id:
            if current.id in path:
                errors.append(f"Hierarchy contains a parent cycle through {current.id}.")
                break
            path.add(current.id)
            current = by_id[current.parent_id]
    if not any(node.kind == "component" for node in decomposition.nodes):
        errors.append("Hierarchy must contain at least one component node.")
    return list(dict.fromkeys(errors))


def _normalize_hierarchy(decomposition: SystemDecompositionResponse) -> tuple[SystemDecompositionResponse, list[str]]:
    """Turn model-authored parent links into one rooted tree without changing node identities."""
    by_id = {node.id: node for node in decomposition.nodes}
    root = by_id.get(decomposition.root_system_id)
    if root is None or root.kind != "system":
        return decomposition, ["root_system_id must identify a node with kind system."]
    changes: list[str] = []
    nodes: list[SystemHierarchyNode] = []
    for node in decomposition.nodes:
        parent_id = node.parent_id
        if node.id == root.id:
            if parent_id is not None:
                changes.append(f"Cleared parent on root node {node.id}.")
            parent_id = None
        elif parent_id is None:
            parent_id = root.id
            changes.append(f"Attached unparented node {node.id} beneath root {root.id}.")
        nodes.append(node.model_copy(update={"parent_id": parent_id}))
    normalized = decomposition.model_copy(update={"nodes": nodes})
    errors = _validate_hierarchy(normalized)
    if errors:
        return normalized, changes + errors
    return normalized, changes


def _explicit_component_count(prompt: str) -> int | None:
    text = prompt.lower()
    if re.search(r"\b(?:separate|removable)\b.{0,50}\b(?:lid|cover)\b|\b(?:lid|cover)\b.{0,50}\bseparate\b", text):
        if re.search(r"\b(?:enclosure|body|container|housing)\b", text):
            return 2
    words = {"one": 1, "single": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10}
    number = r"(?P<count>\d+|one|single|two|three|four|five|six|seven|eight|nine|ten)"
    match = re.search(rf"\b{number}\s*(?:[- ]component|[- ]part|\s+components?\b)", text)
    if match:
        raw = match.group("count")
        return int(raw) if raw.isdigit() else words[raw]
    match = re.search(rf"\b{number}(?:\s+\w+){{0,3}}\s+components?\b", text)
    if match:
        raw = match.group("count")
        return int(raw) if raw.isdigit() else words[raw]
    if not re.search(r"\b(?:assembl(?:y|ies)|system|subsystem|multiple components|separate (?:parts|components)|multi-component)\b", text):
        return 1
    return None


def _validate_decomposition_against_request(decomposition: SystemDecompositionResponse, prompt: str) -> list[str]:
    expected = _explicit_component_count(prompt)
    actual = sum(node.kind == "component" for node in decomposition.nodes)
    if expected is not None and actual != expected:
        return [f"The request specifies {expected} distinct physical component(s); the hierarchy contains {actual}. Assemblies and subsystems are containers, not additional physical CAD components. Preserve one component node per physical part and use geometry features inside each component."]
    return []


def _validate_plan_hierarchy(plan: CADAssemblyPlan, decomposition: SystemDecompositionResponse) -> list[str]:
    expected = {node.id: node for node in decomposition.nodes if node.kind == "component"}
    actual = {component.id: component for component in plan.components}
    errors: list[str] = []
    if set(actual) != set(expected):
        errors.append(f"Planned CAD component ids must exactly match the decomposed component ids; missing={sorted(set(expected)-set(actual))}, unexpected={sorted(set(actual)-set(expected))}.")
    for component_id in set(actual) & set(expected):
        if actual[component_id].parent_id != expected[component_id].parent_id:
            errors.append(f"CAD component {component_id} must retain hierarchy parent {expected[component_id].parent_id!r}.")
    return errors


class CADPartOperationResponse(StrictModel):
    status: Literal["ready"]
    component_id: str
    operations: list[CADOperation] = Field(min_length=1, max_length=64)


class CADOperationGenerationError(ValueError):
    def __init__(self, message: str, attempts: list[dict[str, Any]]):
        super().__init__(message)
        self.attempts = attempts


def _normalize_component_operation_response(raw: str, expected_component_id: str) -> tuple[CADPartOperationResponse, dict[str, Any]]:
    """Repair common SLM reference-label drift using only local sequence context.

    The raw text remains recorded verbatim. An Extrude/Revolve may name its
    sketch as ``sketch.profile`` or ``rectangle profile`` even though it has
    just emitted one unambiguous preceding SketchOp. Resolve that reference to
    the nearest preceding sketch ID; geometry validation still decides whether
    the resulting sequence is acceptable.
    """
    payload = json.loads(raw)
    if not isinstance(payload, dict) or not isinstance(payload.get("operations"), list):
        raise ValueError("Operation response must be an object with an operations list.")
    normalized = json.loads(json.dumps(payload))
    # Generation is requested for exactly one planned component at a time.
    normalized["component_id"] = expected_component_id
    prior_sketch_ids: list[str] = []
    for operation in normalized["operations"]:
        if not isinstance(operation, dict):
            continue
        if operation.get("kind") == "sketch" and isinstance(operation.get("id"), str):
            prior_sketch_ids.append(operation["id"])
        elif operation.get("kind") in {"extrude", "revolve"}:
            reference = operation.get("profile")
            if isinstance(reference, str) and reference not in prior_sketch_ids and prior_sketch_ids:
                cleaned = re.sub(r"(?:\s*\.\s*profile|\s+profile)$", "", reference, flags=re.IGNORECASE).strip()
                exact = next((sketch_id for sketch_id in prior_sketch_ids if sketch_id.casefold() == cleaned.casefold()), None)
                operation["profile"] = exact or prior_sketch_ids[-1]
    response = CADPartOperationResponse.model_validate(normalized)
    return response, normalized


PLAN_SYSTEM = """Return one compact JSON object matching the supplied schema. Use mm and obey derived_request_constraints exactly. Axis convention is X=length, Y=width/depth, Z=height. Make one component record per separate physical part. If the request describes one integrated object, keep its base, legs, ribs, fins, bosses, and similar features inside one CAD component; do not turn features into separate parts. Component geometry is centered at its local origin; placement_translation_mm is applied once. A hollow open-top body has an internal cavity and a floor. A solid plate has empty internal_dimensions_mm, zero wall_thickness_mm, and no hollow feature. A removable lid is a separate solid plate. If lid thickness is an assumption, assumptions MUST contain the string 'lid_thickness_mm=<number>; included_in_overall_height=true'. Never place commentary or repeated instructions inside a dimension value. Do not emit CAD operations or claim engineering verification."""


CAD_SYSTEM = """Build the operation sequence for the supplied validated design plan. Return a CADDocument in the response schema. Use numeric scalar values and mm. Coordinate convention: every primitive center is in that component's local coordinates; for a centered box use center [0,0,0]. CADComponent.translation applies the plan placement exactly once. Never put the assembly placement in an operation center. Make exactly one final CADComponent for each planned physical component, with matching id and name. For every planned hollow part, create a centered outer box, an inner box cutter with the planned internal dimensions and local center from required_operation_targets, then a boolean subtract outer minus cutter and use that boolean as the component's operation. The cutter top face is coplanar with the outer top; it must have no top gap. Do not create hollow cuts for a solid lid. A separate lid is one centered box. Never approximate a box with a sketch/extrude. Do not add other components. Separate parts must not overlap. Preserve all plan dimensions and placements. Add plan assumptions to model_notes verbatim. Use only schema-supported operations and return no prose or code."""


def _operation_constraints(plan: CADAssemblyPlan) -> list[dict[str, Any]]:
    """Translate the SLM-authored component plan into explicit operation-level targets."""
    constraints = []
    for part in plan.components:
        target: dict[str, Any] = {
            "component_id": part.id,
            "component_name": part.name,
            "outer_dimensions_mm": part.outer_dimensions_mm,
            "component_translation_mm": list(part.placement_translation_mm),
            "geometry_origin": "component-local center; translation is applied only on the CAD component",
            "required_component_count": 1,
            "outer_primitive_center_mm": [0, 0, 0],
        }
        if any(abs(float(value)) > 1e-9 for value in part.internal_dimensions_mm.values()):
            outer_h = part.outer_dimensions_mm.get("height", 0)
            inner_h = part.internal_dimensions_mm.get("height", 0)
            floor = part.wall_thickness_mm or 0
            target["required_operations"] = ["box outer", "box cavity cutter", "boolean subtract outer minus cutter"]
            target["cavity_cutter"] = {
                "dimensions_mm": part.internal_dimensions_mm,
                "center_mm": [0, 0, -outer_h / 2 + floor + inner_h / 2],
                "top_face_coplanar_with_outer_top": True,
                "floor_thickness_mm": floor,
            }
        else:
            target["required_operations"] = ["realize all planned external features as one connected component solid"]
            target["simple_solid_primitive_center_mm"] = [0, 0, 0]
        constraints.append(target)
    return constraints


def _generate_planned_document(provider: OllamaProvider, prompt: str, plan: CADAssemblyPlan) -> tuple[CADDocument, list[dict[str, Any]]]:
    """Ask the SLM for one component's feature sequence at a time, validating each with OCCT."""
    sequences: list[CADOperation] = []
    final_operation_ids: list[str] = []
    attempts: list[dict[str, Any]] = []
    constraints = {item["component_id"]: item for item in _operation_constraints(plan)}
    for part in plan.components:
        component_feedback = ""
        accepted: list[CADOperation] | None = None
        for index in range(MAX_CORRECTIONS + 1):
            request = {
                "user_request": prompt,
                "validated_component_plan": part.model_dump(mode="json"),
                "required_operation_targets": constraints[part.id],
                "coordinate_convention": "all operation centers are component-local; X=length, Y=width/depth, Z=height; XY sketches span X/Y and extrude along Z; XZ sketches span X/Z and extrude along Y; use [0,0,0] for a centered outer primitive; component placement is applied exactly once after all operations",
                "correction_context": component_feedback,
                "instruction": "Generate only this component's operation list. Use numeric values for every scalar; do not use parameter references. Realize every planned feature in one connected component solid. A simple block, plate, or lid uses one centered box. A composite bracket, frame, pedestal, ribbed part, or other multi-feature shape needs a sequence of schema-supported sketches, extrusions, primitives, and boolean unions/cuts as required; do not replace it with a bounding box. Every requested hole group must be modeled with HoleOp, using the exact requested diameter and count; place each start on the surface, point its axis inward, target the accumulated solid, and chain successive hole cuts. For a planned rectangular hollow body, create the outer box, exact cavity cutter and subtractive boolean from required_operation_targets. The first outer primitive is centered at [0,0,0]; later feature primitives may be offset in component-local coordinates. CADComponent.translation applies the assembly placement exactly once. Do not emit the CAD component record. Preserve the exact component_id.",
            }
            raw = __import__("asyncio").run(provider.generate(json.dumps(request, ensure_ascii=False), system="Return only this component's operation list matching the schema. Use numeric scalars, never parameter references. IDs are unique and dependencies point only to earlier operation IDs. Extrude.profile must equal an earlier sketch operation's exact id; create that sketch first with a complete rectangle/circle/polygon/path profile, then reference only its id (never append '.profile'). Boolean target and tool must equal earlier solid operation IDs, never feature labels such as 'box', 'rectangle', or 'cutter' unless those are actual IDs. Axis convention: X=length, Y=width/depth, Z=height; XY sketches extrude along Z and XZ sketches extrude across Y. All primitive centers are component-local; CADComponent.translation is applied only after feature construction. A simple solid or lid can be one centered box. Composite planned features need multiple operations and boolean unions/cuts; do not use one bounding box in place of the requested shape. Every requested hole group must use HoleOp with its exact diameter/count, a start on the solid surface, an inward axis, and a target that chains from the accumulated solid. For a hollow rectangular box use the exact cutter center in required_operation_targets, then subtract.", max_output_chars=10000, format_schema=CADPartOperationResponse.model_json_schema(), max_output_tokens=900))
            attempt = {"component_id": part.id, "index": index, "raw_output": raw}
            attempts.append(attempt)
            try:
                response, normalized_response = _normalize_component_operation_response(raw, part.id)
                attempt["normalized_response"] = normalized_response
                if response.component_id != part.id:
                    raise ValueError(f"Expected component_id {part.id}, got {response.component_id}.")
                part_ops = list(response.operations)
                ids = {op.id for op in part_ops}
                if len(ids) != len(part_ops): raise ValueError("Component operation IDs must be unique.")
                for op in part_ops:
                    if any(isinstance(getattr(op, field), dict) and "parameter" in getattr(op, field) for field in type(op).model_fields if hasattr(op, field)):
                        raise ValueError("Use numeric scalar values in generated operations; do not reference undeclared parameters. The CAD engine will expose validated dimensions as editable parameters.")
                seen: set[str] = set()
                for op in part_ops:
                    dependencies = [getattr(op, field) for field in ("profile", "source", "target", "tool", "path") if isinstance(getattr(op, field, None), str)]
                    missing = [dependency for dependency in dependencies if dependency not in seen]
                    if missing and isinstance(op, ExtrudeOp):
                        raise ValueError(f"Extrude {op.id}.profile={op.profile!r} has no earlier SketchOp with that exact id. Add a SketchOp first with its inline profile object, then set Extrude.profile to only the sketch id; do not use labels or '.profile' suffixes.")
                    if missing and isinstance(op, HoleOp):
                        raise ValueError(f"Hole {op.id}.target={op.target!r} is not an earlier solid operation id. Set target to the accumulated solid operation id immediately before this HoleOp.")
                    if missing and isinstance(op, BooleanOp):
                        raise ValueError(f"Boolean {op.id} must target and tool earlier operation ids; missing/forward id(s): {missing}.")
                    if missing:
                        raise ValueError(f"Operation {op.id} references missing or forward operation id(s) {missing}; dependencies must refer to earlier operations in this component sequence.")
                    seen.add(op.id)
                final = part_ops[-1]
                component = {"id": part.id, "name": part.name, "operation": final.id, "translation": list(part.placement_translation_mm)}
                subdocument = CADDocument.model_validate({"name": plan.name, "operations": [op.model_dump(mode="json") for op in part_ops], "components": [component], "model_notes": plan.assumptions})
                result = execute(subdocument)
                if result["solid_count"] != 1:
                    raise ValueError(f"One physical component must finish as exactly one connected solid; the operation sequence produced {result['solid_count']} solids.")
                subplan = CADAssemblyPlan.model_validate({"name": plan.name, "coordinate_convention": plan.coordinate_convention, "overall_dimensions_mm": part.outer_dimensions_mm, "components": [part.model_dump(mode="json")], "assumptions": []})
                errors = _validate_plan_document(subplan, subdocument, result)
                if errors: raise ValueError("Component OCCT checks failed: " + "; ".join(errors))
                accepted = part_ops
                attempt["validation"] = "passed"
                break
            except Exception as exc:
                attempt["validation"] = "failed"
                attempt["error"] = str(exc)[:1800]
                component_feedback = json.dumps({"actual_occt_or_schema_error": str(exc)[:1800], "validated_component_plan": part.model_dump(mode="json"), "required_operation_targets": constraints[part.id], "instruction": "Correct only the operation list for this component. Return full corrected operations with local centers and exact dimensions. Do not ask clarification."})
                if index == MAX_CORRECTIONS:
                    raise CADOperationGenerationError(f"Component {part.id} failed after {MAX_CORRECTIONS+1} SLM operation attempts: {exc}", attempts) from exc
        if accepted is None: raise ValueError(f"SLM did not generate a validated operation sequence for component {part.id}.")
        final_operation_ids.append(accepted[-1].id)
        sequences.extend(accepted)
    components = [{"id": part.id, "name": part.name, "operation": final_id, "translation": list(part.placement_translation_mm)} for part, final_id in zip(plan.components, final_operation_ids)]
    document = CADDocument.model_validate({"name": plan.name, "operations": [op.model_dump(mode="json") for op in sequences], "components": components, "model_notes": plan.assumptions})
    return document, attempts


def _validate_plan_document(plan: CADAssemblyPlan, document: CADDocument, result: dict[str, Any]) -> list[str]:
    errors: list[str] = []
    planned = {part.id: part for part in plan.components}
    if set(result["components"]) != set(planned):
        errors.append(f"Plan component IDs {sorted(planned)} do not match generated CAD component IDs {sorted(result['components'])}.")
    for component_id, part in planned.items():
        shape = result["components"].get(component_id)
        if shape is None: continue
        bbox = shape.BoundingBox()
        actual = {"length": bbox.xlen, "width": bbox.ylen, "height": bbox.zlen}
        for dim, expected in part.outer_dimensions_mm.items():
            if dim in actual and abs(actual[dim] - expected) > 0.05:
                errors.append(f"Component {component_id} external {dim} is {actual[dim]:.3f} mm; plan requires {expected:.3f} mm.")
        component = next((item for item in document.components if item.id == component_id), None)
        if component and any(abs(float(a)-float(b)) > 0.05 for a,b in zip(component.translation, part.placement_translation_mm)):
            errors.append(f"Component {component_id} translation must equal plan placement {list(part.placement_translation_mm)} mm; got {list(component.translation)}.")
        if any(abs(float(value)) > 1e-9 for value in part.internal_dimensions_mm.values()):
            operations = {item.id: item for item in document.operations}
            final = operations.get(component.operation) if component else None
            if not isinstance(final, BooleanOp) or final.operation != "subtract":
                errors.append(f"Hollow component {component_id} has no final Boolean subtract; the cavity is not modeled.")
            else:
                cutter = operations.get(final.tool)
                outer = operations.get(final.target)
                if isinstance(outer, BoxOp) and any(abs(float(a)) > 0.05 for a in outer.center):
                    errors.append(f"Component {component_id} outer box center must be component-local [0, 0, 0]; apply assembly placement only on CADComponent.translation.")
                if not isinstance(cutter, BoxOp):
                    errors.append(f"Hollow component {component_id} must use a dimensioned box cutter for its planned rectangular cavity.")
                else:
                    dimensions = {"length": resolve(cutter.length, {p.name:p.value for p in document.parameters}), "width": resolve(cutter.width, {p.name:p.value for p in document.parameters}), "height": resolve(cutter.height, {p.name:p.value for p in document.parameters})}
                    expected_cutter_z = -part.outer_dimensions_mm.get("height", 0)/2 + (part.wall_thickness_mm or 0) + part.internal_dimensions_mm.get("height", 0)/2
                    if any(abs(float(a)-float(b)) > 0.05 for a,b in zip(cutter.center, (0,0,expected_cutter_z))):
                        errors.append(f"Component {component_id} cutter center must be component-local [0, 0, {expected_cutter_z:g}] mm; apply assembly placement only on CADComponent.translation.")
                    for dim, expected in part.internal_dimensions_mm.items():
                        if dim in dimensions and abs(dimensions[dim] - expected) > 0.05:
                            errors.append(f"Component {component_id} interior {dim} is {dimensions[dim]:.3f} mm; plan requires {expected:.3f} mm.")
                    if part.wall_thickness_mm is not None:
                        outer = next((item for item in document.operations if item.id == final.target), None)
                        if isinstance(outer, BoxOp):
                            outer_dims = {"length": resolve(outer.length, {p.name:p.value for p in document.parameters}), "width": resolve(outer.width, {p.name:p.value for p in document.parameters}), "height": resolve(outer.height, {p.name:p.value for p in document.parameters})}
                            for dim in ("length", "width"):
                                wall = (outer_dims[dim] - dimensions[dim]) / 2
                                if abs(wall - part.wall_thickness_mm) > 0.05:
                                    errors.append(f"Component {component_id} {dim}-side wall is {wall:.3f} mm, not the planned {part.wall_thickness_mm:.3f} mm.")
                            parameter_values = {p.name:p.value for p in document.parameters}
                            floor = (resolve(cutter.center[2], parameter_values) - dimensions["height"] / 2) - (resolve(outer.center[2], parameter_values) - outer_dims["height"] / 2)
                            top_gap = (resolve(outer.center[2], parameter_values) + outer_dims["height"] / 2) - (resolve(cutter.center[2], parameter_values) + dimensions["height"] / 2)
                            if abs(floor - part.wall_thickness_mm) > 0.05:
                                errors.append(f"Component {component_id} cavity floor is {floor:.3f} mm, not the planned {part.wall_thickness_mm:.3f} mm.")
                            if abs(top_gap) > 0.05:
                                errors.append(f"Component {component_id} cavity is not open to the top face; top gap is {top_gap:.3f} mm.")
        else:
            operation = next((item for item in document.operations if component and item.id == component.operation), None)
            if isinstance(operation, BoxOp) and any(abs(float(a)) > 0.05 for a in operation.center):
                errors.append(f"Component {component_id} box center must be component-local [0, 0, 0]; apply assembly placement only on CADComponent.translation.")
    for dim, expected in plan.overall_dimensions_mm.items():
        actual = result["bounds_mm"].get({"length":"x", "width":"y", "height":"z"}.get(dim, dim))
        if actual is not None and abs(actual - expected) > 0.05:
            errors.append(f"Assembled external {dim} is {actual:.3f} mm; plan requires {expected:.3f} mm.")
    if result.get("overlap_pairs"):
        errors.append(f"Components overlap: {result['overlap_pairs']}.")
    for assumption in plan.assumptions:
        if assumption not in document.model_notes:
            errors.append(f"Documented design assumption is missing from model_notes: {assumption}")
    return errors


def _validate_plan_against_request(plan: CADAssemblyPlan, prompt: str, baseline: dict[str, Any] | None = None, allow_multiple_components: bool | None = None) -> list[str]:
    text = prompt.lower()
    errors: list[str] = []
    expectations, wall = _extract_request_dimensions(text)
    baseline_dimensions = (baseline or {}).get("overall_dimensions_mm", {})
    for dimension in ("length", "width", "height"):
        if dimension not in expectations and dimension in baseline_dimensions:
            expectations[dimension] = float(baseline_dimensions[dimension])
    for dimension, expected in expectations.items():
        actual = plan.overall_dimensions_mm.get(dimension)
        if actual is None or abs(actual - expected) > 0.05:
            errors.append(f"Plan overall {dimension} must be {expected:g} mm from the request; got {actual!r}.")
    if len(plan.components) > 1 and not (_is_assembly_request(text) if allow_multiple_components is None else allow_multiple_components):
        errors.append("This request describes one integrated physical part. Keep its geometric features in one CAD component and do not split its base, legs, ribs, fins, or bosses into separate components.")
    if len(plan.components) == 1 and not (_is_assembly_request(text) if allow_multiple_components is None else allow_multiple_components):
        component = plan.components[0]
        for dimension in ("length", "width", "height"):
            planned_overall = plan.overall_dimensions_mm.get(dimension)
            planned_component = component.outer_dimensions_mm.get(dimension)
            if planned_overall is not None and planned_component is not None and abs(planned_overall - planned_component) > 0.05:
                errors.append(f"For this one-piece part, component external {dimension} must match overall {dimension} {planned_overall:g} mm; the component plan says {planned_component:g} mm.")
    if "separate" in text and "lid" in text and "removable" in text:
        if len(plan.components) != 2:
            errors.append(f"Request requires exactly two physical components (enclosure body and separate lid); plan contains {len(plan.components)}.")
        bodies = [part for part in plan.components if (part.id.lower() == "body" or re.search(r"\b(enclosure|body)\b", f"{part.name} {part.role}".lower())) and part.id.lower() != "lid" and not re.search(r"\blid\b", part.name.lower())]
        lids = [part for part in plan.components if part.id.lower() == "lid" or re.search(r"\blid\b", f"{part.name} {part.role}".lower())]
        if len(bodies) != 1: errors.append("Plan must contain exactly one enclosure body component.")
        if len(lids) != 1: errors.append("Plan must contain exactly one separate removable lid component.")
        if len(lids) == 1 and any(abs(float(value)) > 1e-9 for value in lids[0].internal_dimensions_mm.values()):
            errors.append("The separate removable lid is a solid plate; its internal_dimensions_mm must be empty.")
        baseline_lid = None
        if baseline:
            old_lid = next((part for part in baseline.get("components", []) if part.get("id", "").lower() == "lid" or re.search(r"\blid\b", f"{part.get('name', '')} {part.get('role', '')}".lower())), None)
            if old_lid: baseline_lid = old_lid.get("outer_dimensions_mm", {}).get("height")
        if wall is None and baseline:
            wall = next((part.get("wall_thickness_mm") for part in baseline.get("components", []) if part.get("wall_thickness_mm") is not None and any(abs(float(value)) > 1e-9 for value in part.get("internal_dimensions_mm", {}).values())), None)
        if wall is not None and len(bodies) == 1 and len(lids) == 1 and "height" in expectations:
            body, lid = bodies[0], lids[0]
            lid_height = lid.outer_dimensions_mm.get("height")
            assumed_lid = baseline_lid if baseline_lid is not None else wall
            if lid_height is None or abs(lid_height - assumed_lid) > 0.05:
                errors.append(f"Lid thickness assumption must remain {assumed_lid:g} mm; planned lid height is {lid_height!r}.")
            body_height = expectations["height"] - assumed_lid
            if abs(body.outer_dimensions_mm.get("height", -1) - body_height) > 0.05:
                errors.append(f"With lid included in total height, body external height must be {body_height:g} mm.")
            required_internal = {"length": expectations.get("length", 0)-2*wall, "width": expectations.get("width", 0)-2*wall, "height": body_height-wall}
            for dimension, expected in required_internal.items():
                actual = body.internal_dimensions_mm.get(dimension)
                if actual is None or abs(actual - expected) > 0.05:
                    errors.append(f"Open body interior {dimension} must be {expected:g} mm for {wall:g} mm wall/floor; got {actual!r}.")
            body_z = body_height / 2
            lid_z = body_height + assumed_lid / 2
            if abs(body.placement_translation_mm[2] - body_z) > 0.05:
                errors.append(f"Centered local body placement z must be {body_z:g} mm to put its bottom at z=0.")
            if abs(lid.placement_translation_mm[2] - lid_z) > 0.05:
                errors.append(f"Centered local lid placement z must be {lid_z:g} mm to sit directly on the body and finish at overall height.")
            combined_assumptions = " ".join(plan.assumptions).lower()
            if not ("lid" in combined_assumptions and f"{assumed_lid:g}" in combined_assumptions and "height" in combined_assumptions):
                errors.append(f"Plan assumptions must explicitly document the {assumed_lid:g} mm lid thickness and that the lid is included in overall height.")
            for match in re.finditer(r"lid[_\s-]*thickness(?:_mm)?\s*(?:=|:|is)\s*(\d+(?:\.\d+)?)", combined_assumptions):
                documented = float(match.group(1))
                if abs(documented - assumed_lid) > 0.05:
                    errors.append(f"Plan assumption contradicts the lid geometry: it documents lid thickness {documented:g} mm but the lid is {assumed_lid:g} mm thick.")
    return errors


def _derived_request_constraints(prompt: str) -> dict[str, Any]:
    """Expose arithmetic constraints, not geometry, to the planner for cross-checking."""
    text = prompt.lower()
    values, wall = _extract_request_dimensions(text)
    lid_match = re.search(r"(\d+(?:\.\d+)?)\s*mm\s*lid\s*thickness", text)
    lid_thickness = float(lid_match.group(1)) if lid_match else wall if "lid" in text and "included in the overall height" in text else None
    result: dict[str, Any] = {"overall_dimensions_mm": values, "wall_thickness_mm": wall, "assumed_lid_thickness_mm": lid_thickness}
    if lid_thickness is not None and wall is not None and {"length", "width", "height"} <= set(values):
        body_height = values["height"] - lid_thickness
        result["derived_component_constraints"] = {
            "body_external_dimensions_mm": {"length": values["length"], "width": values["width"], "height": body_height},
            "body_internal_dimensions_mm": {"length": values["length"]-2*wall, "width": values["width"]-2*wall, "height": body_height-wall},
            "lid_external_dimensions_mm": {"length": values["length"], "width": values["width"], "height": lid_thickness},
            "body_translation_mm": [0, 0, body_height/2],
            "lid_translation_mm": [0, 0, body_height+lid_thickness/2],
            "assembly_bounds_mm": values,
        }
    return result


def _extract_request_dimensions(text: str) -> tuple[dict[str, float], float | None]:
    values: dict[str, float] = {}
    for dimension, words in (("length", "long|length"), ("width", "wide|width"), ("height", "high|tall|height")):
        forward = re.search(rf"(\d+(?:\.\d+)?)\s*mm\s*(?:{words})\b", text)
        reverse = re.search(rf"\b(?:{words})\b\s*(?:to|of|is|=)?\s*(\d+(?:\.\d+)?)\s*mm\b", text)
        match = forward or reverse
        if dimension == "width" and forward and re.match(r"\s+(?:legs?|rails?|ribs?|fins?|bosses?|flanges?)\b", text[forward.end():]):
            match = reverse
        if match: values[dimension] = float(match.group(1))
    if "width" not in values and "length" in values and "height" in values:
        thickness = re.search(r"(\d+(?:\.\d+)?)\s*mm\s*(?:thick|thickness)\b", text)
        if thickness: values["width"] = float(thickness.group(1))
    wall_forward = re.search(r"(\d+(?:\.\d+)?)\s*mm\s*(?:wall thickness|walls?|wall)\b", text)
    wall_thick_forward = re.search(r"(\d+(?:\.\d+)?)\s*mm\s+thick\s+walls?\b", text)
    wall_reverse = re.search(r"\bwall(?:\s+thickness)?\b\s*(?:to|of|is|=)?\s*(\d+(?:\.\d+)?)\s*mm\b", text)
    wall_match = wall_forward or wall_thick_forward or wall_reverse
    return values, float(wall_match.group(1)) if wall_match else None


def _provider() -> OllamaProvider:
    model = os.environ.get("AEROPKMECH_CAD_MODEL", os.environ.get("AEROPKMECH_OLLAMA_MODEL", "qwen2.5-coder:3b"))
    return OllamaProvider(model, os.environ.get("AEROPKMECH_OLLAMA_URL", "http://127.0.0.1:11434"), timeout=240)


def _persist_draft(record: dict[str, Any]) -> None:
    DRAFT_DIR.mkdir(parents=True, exist_ok=True)
    path = DRAFT_DIR / f"{record['id']}.json"
    with LOCK:
        path.write_text(json.dumps(record, indent=2), encoding="utf-8")


def _generate_stage(provider: OllamaProvider, stage_name: str, request: dict[str, Any], system: str, model_type: type[StrictModel], record: dict[str, Any], max_tokens: int) -> StrictModel:
    stage = record.setdefault("stages", {}).setdefault(stage_name, {"raw_outputs": [], "correction_errors": []})
    schema = model_type.model_json_schema()
    if stage_name == "requirements":
        requirement_schema = schema.get("$defs", {}).get("EngineeringRequirementsResponse", {}).get("properties", {})
        if isinstance(requirement_schema.get("requirements"), dict): requirement_schema["requirements"]["maxItems"] = 6
        for field in ("assumptions", "missing_information", "required_analyses", "questions"):
            if isinstance(requirement_schema.get(field), dict): requirement_schema[field]["maxItems"] = 8
    for attempt_index in range(3):
        staged_request = {"task": request, "previous_validation_error": stage["correction_errors"][-1] if stage["correction_errors"] else None}
        raw = __import__("asyncio").run(provider.generate(json.dumps(staged_request, ensure_ascii=False), system=system, max_output_chars=16000, format_schema=schema, max_output_tokens=max_tokens))
        stage["raw_outputs"].append(raw)
        _persist_draft(record)
        try:
            result = model_type.model_validate_json(raw)
            stage["response"] = result.model_dump(mode="json")
            stage["selected_attempt"] = attempt_index
            _persist_draft(record)
            return result
        except Exception as exc:
            stage["correction_errors"].append(f"Structured stage validation error: {exc}. Return a complete corrected JSON response matching the schema.")
            _persist_draft(record)
    raise ValueError(f"SLM {stage_name} stage failed structured validation: {stage['correction_errors'][-1]}")


SYSTEM = """Create editable mechanical CAD using this typed operation vocabulary. Return JSON matching the supplied response schema. No code or prose. Use units mm. Ask clarification only if essential dimensions are absent; otherwise make reasonable assumptions and list them. IDs must be lowercase snake_case and at least 2 chars. Use numeric scalars for operation dimensions; the CAD system will turn them into editable named parameters. Do not invent parameter references without also defining their exact named parameter and value. 2D profile centers contain exactly [x,y]. A hole axis points inward from its start point. Chain each successive feature from the previous result; final component.operation must be an exact existing operation id. Never invent `create_*` aliases. Usually create exactly one component referring to the final result, not components for sketches or holes. Keep geometry valid. Example references: operation ids `plate_blank`, `hole_one`, `hole_two`; hole_one.target=`plate_blank`; hole_two.target=`hole_one`; component.operation=`hole_two`. For a centered 100x60x8 plate, center=[0,0,0], top face z=4, four holes 10mm from edges at [-40,-20,4], [40,-20,4], [-40,20,4], [40,20,4], with axis [0,0,-1] and depth 8. Use operation kinds: sketch (plane, profile circle/rectangle/polygon/path); extrude (profile,distance); revolve (profile,axis_start,axis_end,angle_deg); box (length,width,height,center); cylinder (radius,height,center,axis); sphere (radius,center); boolean (operation,target,tool); hole (target,diameter,depth,start,axis); fillet (target,radius); chamfer (target,distance); linear_pattern (pattern:'linear',source,count,vector,spacing); circular_pattern (pattern:'circular',source,count,axis_start,axis_end,total_angle_deg); transform (source,translation,rotation_axis,rotation_deg); loft (profiles,ruled); sweep (profile,path). Every operation needs an earlier dependency ID where applicable. Components are {id,name,operation,translation,rotation_axis,rotation_deg}. Scalars are numbers or {parameter,scale,offset}. Parameters are named/editable values with unit mm/deg/count. Do not claim engineering verification."""


def _recover_omitted_parameters(document: dict[str, Any], prompt: str) -> dict[str, Any]:
    """Recover missing model-declared parameter values from nearby prompt dimensions."""
    parameters = document.get("parameters")
    if not isinstance(parameters, list): parameters = []
    existing = {item.get("name") for item in parameters if isinstance(item, dict)}
    references: list[tuple[str, str, float, float]] = []
    def visit(value: Any, field_name: str = "") -> None:
        if isinstance(value, dict):
            if isinstance(value.get("parameter"), str):
                references.append((value["parameter"], field_name, float(value.get("scale", 1)), float(value.get("offset", 0))))
                return
            for key, item in value.items(): visit(item, str(key))
        elif isinstance(value, list):
            for item in value: visit(item, field_name)
    visit(document.get("operations", []))
    visit(document.get("components", []))
    missing = list(dict.fromkeys(item[0] for item in references if item[0] not in existing))
    if not missing: return document
    measurements = [(float(match.group(1)), prompt[max(0, match.start()-24):min(len(prompt), match.end()+28)].lower()) for match in re.finditer(r"(?<![\w.])(\d+(?:\.\d+)?)\s*mm\b", prompt, re.IGNORECASE)]
    fallback_values: list[float] = [value for value, _ in measurements]
    used: set[int] = set()
    aliases = {
        "radius": ("radius", "diameter", "diam"), "diameter": ("diameter", "diam", "radius"),
        "length": ("length", "long", "overall"), "width": ("width", "wide"),
        "height": ("height", "tall", "high"), "depth": ("depth", "deep"),
        "thickness": ("thickness", "thick", "wall"), "spacing": ("spacing", "pitch"),
    }
    for name in missing:
        entry = next(item for item in references if item[0] == name)
        _, field_name, scale, offset = entry
        if field_name in {"center", "origin", "start", "end", "axis", "axis_start", "axis_end", "translation", "rotation_axis", "points", "vector"}:
            return document
        normalized = f"{name} {field_name}".lower().replace("_", " ")
        semantic = next((key for key in aliases if key in normalized), field_name.lower())
        choices = aliases.get(semantic, (semantic,))
        match_index = next((index for index, (_, context) in enumerate(measurements) if index not in used and any(alias in context for alias in choices)), None)
        if match_index is None:
            match_index = next((index for index in range(len(measurements)) if index not in used), None)
        if match_index is None: return document
        target = measurements[match_index][0]
        if semantic == "radius" and not any(term in measurements[match_index][1] for term in ("radius", "radial")): target /= 2
        if abs(scale) < 1e-12: return document
        parameters.append({"name": name, "value": (target - offset) / scale, "unit": "mm", "description": f"Recovered from the user-specified {field_name} dimension."})
        used.add(match_index)
    return document | {"parameters": parameters}


def _is_assembly_request(text: str) -> bool:
    text = text.lower()
    return bool(re.search(r"\b(assembly|multiple components|separate parts|two-part|three-part|four-part)\b|\bseparate\b.{0,30}\b(lid|cover|component|part|bolt|screw)\b", text))


def _semantic_completeness(prompt: str, document: CADDocument) -> None:
    text = prompt.lower()
    operations = document.operations
    if not document.parameters:
        raise ValueError("Named editable parameters are missing; define parameters for primary dimensions and reference them from operation scalars.")
    if len(document.components) > 1 and not _is_assembly_request(text):
        raise ValueError("This request describes one integrated part; return exactly one component for its final operation, not one component per feature.")
    if re.search(r"\bholes?\b", text):
        hole_features = [op for op in operations if getattr(op, "kind", "") == "hole"]
        hole_ops = len(hole_features)
        pattern_counts = sum(getattr(op, "count", 1) for op in operations if getattr(op, "kind", "") in {"linear_pattern", "circular_pattern"})
        count_words = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12}
        count_matches = re.findall(r"\b(\d+|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve)\b(?:\s+\d+(?:\.\d+)?\s*mm)?(?:\s+[a-z-]+){0,2}\s+holes?\b", text)
        inherited_counts = re.findall(r"\b(\d+|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve)\b\s+in\s+(?:the\s+)?[a-z-]+\b", text) if count_matches else []
        all_counts = count_matches + inherited_counts
        requested = sum(count_words.get(token, int(token) if token.isdigit() else 1) for token in all_counts) if all_counts else 1
        if hole_ops == 0:
            raise ValueError("Requested holes are missing: operation sequence contains no hole feature or patterned hole feature.")
        if requested > 1 and hole_ops < requested and pattern_counts < requested:
            raise ValueError(f"Requested approximately {requested} holes, but operation sequence contains only {hole_ops} hole feature(s) and no sufficient pattern.")
        diameter_mentions = [float(value) for value in re.findall(r"(\d+(?:\.\d+)?)\s*mm\s+(?:(?:through|mounting|clearance|bolt|fastener)\s+){0,2}holes?\b", text)]
        if diameter_mentions:
            parameter_values = {parameter.name: parameter.value for parameter in document.parameters}
            actual_diameters = [resolve(operation.diameter, parameter_values) for operation in hole_features]
            for expected in set(diameter_mentions):
                if not any(abs(diameter - expected) <= 0.05 for diameter in actual_diameters):
                    raise ValueError(f"Requested {expected:g} mm hole diameter is missing; generated hole diameters are {actual_diameters} mm.")
        if hole_ops > 1:
            for previous, current in zip(hole_features, hole_features[1:]):
                if current.target != previous.id:
                    raise ValueError(f"Multiple hole cuts must chain into the accumulated solid: operation '{current.id}' currently targets '{current.target}', expected previous hole result '{previous.id}'.")
            if not document.components or any(component.operation != hole_features[-1].id for component in document.components):
                raise ValueError(f"Final component(s) must reference the accumulated final hole result '{hole_features[-1].id}', not the uncut blank.")
    if re.search(r"\bfillet(?:s|ed)?\b|rounded edges", text) and not any(getattr(op, "kind", "") == "fillet" for op in operations):
        raise ValueError("Requested fillet/rounded edges are missing from the operation sequence.")
    if re.search(r"\bchamfer(?:s|ed)?\b", text) and not any(getattr(op, "kind", "") == "chamfer" for op in operations):
        raise ValueError("Requested chamfer is missing from the operation sequence.")


def _normalize_document(document: CADDocument, prompt: str) -> tuple[CADDocument, list[str]]:
    """Normalize independent feature proposals into one editable feature tree."""
    notes: list[str] = []
    operations = list(document.operations)
    assembly_request = _is_assembly_request(prompt)
    holes = [index for index, op in enumerate(operations) if isinstance(op, HoleOp)]
    if len(holes) > 1 and not assembly_request:
        first_hole = operations[holes[0]]
        prior = first_hole.id
        source = first_hole.target
        for index in holes[1:]:
            operation = operations[index]
            if operation.target == source or operation.target in {operations[i].id for i in holes if i < index}:
                operations[index] = operation.model_copy(update={"target": prior})
                notes.append(f"Chained independent hole feature {operation.id} onto accumulated result {prior}.")
            prior = operations[index].id
    component_values = list(document.components)
    if not assembly_request:
        final_hole = next((op for op in reversed(operations) if isinstance(op, HoleOp)), None)
        if final_hole and all(component.operation in {op.id for op in operations} for component in component_values):
            seed = component_values[0]
            hole_ids = {op.id for op in operations if isinstance(op, HoleOp)}
            hole_sources = {op.target for op in operations if isinstance(op, HoleOp)}
            if len(component_values) > 1 or seed.operation in hole_ids | hole_sources:
                component_values = [seed.model_copy(update={"operation": final_hole.id, "translation": (0.0, 0.0, 0.0), "rotation_deg": 0.0})]
                notes.append("Collapsed feature-level component instances into one final part component.")
    used_names = {parameter.name for parameter in document.parameters}
    parameters = list(document.parameters)
    parameterized_operations = []
    for op in operations:
        updates: dict[str, Any] = {}
        for field_name in type(op).model_fields:
            value = getattr(op, field_name)
            if field_name in {"id", "kind"} or not isinstance(value, float):
                continue
            name = re.sub(r"[^a-zA-Z0-9_]", "_", f"{op.id}_{field_name}")[:64]
            if not name[0].isalpha(): name = f"p_{name}"[:64]
            if name in used_names: continue
            used_names.add(name)
            parameters.append(NamedParameter(name=name, value=value, description=f"Editable {field_name} used by {op.id}."))
            updates[field_name] = ParameterReference(parameter=name)
        parameterized_operations.append(op.model_copy(update=updates) if updates else op)
    if len(parameters) > len(document.parameters):
        notes.append(f"Promoted {len(parameters) - len(document.parameters)} generated numeric dimensions to named editable parameters.")
    normalized = CADDocument.model_validate(document.model_dump(mode="python") | {"operations": parameterized_operations, "components": component_values, "parameters": parameters})
    return normalized, notes


def _read(draft_id: str) -> dict[str, Any]:
    path = DRAFT_DIR / f"{draft_id}.json"
    if not path.is_file() or path.parent.resolve() != DRAFT_DIR.resolve():
        raise KeyError("CAD draft not found.")
    return json.loads(path.read_text(encoding="utf-8"))


def get_draft(draft_id: str) -> dict[str, Any]:
    with LOCK:
        return _read(draft_id)


def create_draft(prompt: str, draft_id: str | None = None, output_id: str | None = None) -> dict[str, Any]:
    provider = _provider()
    user_prompt = prompt
    parent: dict[str, Any] | None = None
    if draft_id:
        parent = get_draft(draft_id)
        if parent.get("status") != "preview_ready": raise ValueError("The source generated design is not a validated preview.")
        prompt = json.dumps({"current_design_revision": parent.get("revision", 1), "current_design_document": parent.get("document"), "current_validated_plan": parent.get("plan"), "user_requested_change": user_prompt, "instruction": "Modify this same design and preserve every existing constraint not changed by the user."}, ensure_ascii=False)
    record: dict[str, Any] = {"id": output_id or str(uuid.uuid4()), "created_at": datetime.now(timezone.utc).isoformat(), "prompt": user_prompt, "attempts": [], "status": "generating", "current_stage": "requirements", "engineering_verification": "not_performed"}
    if parent is not None:
        record.update(parent_draft_id=parent["id"], base_revision=parent.get("revision", 1), proposal=True)
    start = time.perf_counter()
    request_text = user_prompt if parent else prompt
    derived_constraints = _derived_request_constraints(request_text)
    if parent:
        baseline_plan = parent.get("plan", {})
        overall = dict(baseline_plan.get("overall_dimensions_mm", {}))
        overall.update(derived_constraints.get("overall_dimensions_mm", {}))
        wall = derived_constraints.get("wall_thickness_mm")
        body = next((part for part in baseline_plan.get("components", []) if part.get("internal_dimensions_mm") and part.get("wall_thickness_mm") is not None), None)
        lid = next((part for part in baseline_plan.get("components", []) if part.get("id", "").lower() == "lid" or re.search(r"\blid\b", part.get("name", "").lower())), None)
        if wall is None and body: wall = body["wall_thickness_mm"]
        lid_thickness = (lid or {}).get("outer_dimensions_mm", {}).get("height")
        derived_constraints.update(overall_dimensions_mm=overall, wall_thickness_mm=wall, assumed_lid_thickness_mm=lid_thickness)
        if body and lid and wall is not None and all(key in overall for key in ("length", "width", "height")) and lid_thickness is not None:
            body_height = overall["height"] - lid_thickness
            derived_constraints["derived_component_constraints"] = {"body_external_dimensions_mm":{"length":overall["length"],"width":overall["width"],"height":body_height},"body_internal_dimensions_mm":{"length":overall["length"]-2*wall,"width":overall["width"]-2*wall,"height":body_height-wall},"lid_external_dimensions_mm":{"length":overall["length"],"width":overall["width"],"height":lid_thickness},"body_translation_mm":[0,0,body_height/2],"lid_translation_mm":[0,0,body_height+lid_thickness/2]}
    _persist_draft(record)
    try:
        requirements = _generate_stage(provider, "requirements", {"user_request": request_text, "derived_numeric_constraints": derived_constraints, "existing_requirements": parent.get("requirements") if parent else None}, REQUIREMENTS_SYSTEM, EngineeringRequirementsResponse, record, 500)
        record["requirements"] = requirements.model_dump(mode="json")
        if requirements.status == "needs_clarification":
            record.update(status="needs_clarification", current_stage="clarification", questions=requirements.questions or requirements.missing_information, elapsed_seconds=round(time.perf_counter()-start, 3))
            _persist_draft(record)
            return record
        record["current_stage"] = "system_decomposition"
        decomposition = None
        hierarchy_errors: list[str] = []
        for _ in range(3):
            decomposition = _generate_stage(provider, "system_decomposition", {"user_request": request_text, "requirements": record["requirements"], "existing_hierarchy": parent.get("hierarchy") if parent else None}, DECOMPOSITION_SYSTEM, SystemDecompositionResponse, record, 1000)
            decomposition, hierarchy_normalizations = _normalize_hierarchy(decomposition)
            hierarchy_errors = _validate_hierarchy(decomposition) + _validate_decomposition_against_request(decomposition, request_text)
            if not hierarchy_errors:
                break
            stage = record["stages"]["system_decomposition"]
            stage["correction_errors"].append("Hierarchy must satisfy these deterministic checks: " + " ".join(hierarchy_errors))
            _persist_draft(record)
        if decomposition is None or hierarchy_errors:
            record["status"] = "unresolved_failure"
            record["error"] = "System hierarchy validation failed: " + " ".join(hierarchy_errors)
            if decomposition is not None:
                record["hierarchy"] = decomposition.model_dump(mode="json")
            record["elapsed_seconds"] = round(time.perf_counter()-start, 3)
            _persist_draft(record)
            return record
        record["hierarchy"] = decomposition.model_dump(mode="json")
        if hierarchy_normalizations:
            record["hierarchy_normalizations"] = hierarchy_normalizations
        record["current_stage"] = "component_planning"
    except (ModelUnavailable, RuntimeError) as exc:
        record.update(status="inference_failed", current_stage=record.get("current_stage"), error=str(exc)[:1800], elapsed_seconds=round(time.perf_counter()-start, 3))
        _persist_draft(record)
        return record
    except Exception as exc:
        record.update(status="unresolved_failure", error=f"Structured engineering stage failed: {exc}"[:1800], elapsed_seconds=round(time.perf_counter()-start, 3))
        _persist_draft(record)
        return record
    component_nodes = [node for node in decomposition.nodes if node.kind == "component"]
    if not component_nodes:
        record.update(status="unresolved_failure", error="System decomposition contains no component nodes.", elapsed_seconds=round(time.perf_counter()-start, 3))
        _persist_draft(record)
        return record
    allow_multiple_components = len(component_nodes) > 1
    plan_prompt = json.dumps({"user_request": request_text, "requirements": record["requirements"], "system_hierarchy": record["hierarchy"], "derived_request_constraints": derived_constraints, "existing_design_plan_to_preserve": parent.get("plan") if parent else None, "task": "Plan the editable geometry for every component node in the validated hierarchy. Use each hierarchy component node's exact id and parent_id. Preserve the hierarchy and the user's system scale. Extract dimensions and geometric features. State required assumptions. Do not create operation JSON yet. Treat explicit and derived constraints as mandatory. For a modification, retain every existing design constraint not changed by the user."}, ensure_ascii=False)
    plan_raw = ""
    plan: CADAssemblyPlan | None = None
    planning_errors: list[str] = []
    planning_outputs: list[str] = []
    plan_schema = CADPlanResponse.model_json_schema()
    assembly_schema = plan_schema.get("$defs", {}).get("CADAssemblyPlan", {})
    component_schema = assembly_schema.get("properties", {}).get("components", {})
    component_schema["minItems"] = len(component_nodes)
    component_schema["maxItems"] = len(component_nodes)
    assumed_lid_thickness = derived_constraints.get("assumed_lid_thickness_mm")
    if assumed_lid_thickness is not None:
        lid_node_ids = [node.id for node in component_nodes if re.search(r"\b(lid|cover)\b", f"{node.id} {node.name} {node.responsibility}".lower())]
        component_definition = plan_schema.get("$defs", {}).get("CADPlanComponent", {})
        for lid_node_id in lid_node_ids:
            component_definition.setdefault("allOf", []).append({
                "if": {"properties": {"id": {"const": lid_node_id}}, "required": ["id"]},
                "then": {"properties": {
                    "internal_dimensions_mm": {"type": "object", "maxProperties": 0},
                    "wall_thickness_mm": {"type": ["number", "null"], "const": 0},
                }},
            })
        if lid_node_ids:
            assumption = f"lid_thickness_mm={float(assumed_lid_thickness):g}; included_in_overall_height=true"
            assumption_schema = plan_schema.get("$defs", {}).get("CADAssemblyPlan", {}).get("properties", {}).get("assumptions", {})
            assumption_schema.update({"minItems": 1, "contains": {"const": assumption}, "items": {"type": "string"}})
    schema_dimensions = derived_constraints.get("overall_dimensions_mm", {})
    if isinstance(schema_dimensions, dict) and schema_dimensions:
        assembly_schema = plan_schema.get("$defs", {}).get("CADAssemblyPlan", {})
        overall_schema = assembly_schema.get("properties", {}).get("overall_dimensions_mm", {})
        overall_properties = overall_schema.setdefault("properties", {})
        overall_required = set(overall_schema.get("required", []))
        for key, value in schema_dimensions.items():
            if key in {"length", "width", "height"}:
                overall_properties[key] = {"type": "number", "const": float(value)}
                overall_required.add(key)
        overall_schema["required"] = sorted(overall_required)
        if not allow_multiple_components:
            single_component_schema = plan_schema.get("$defs", {}).get("CADPlanComponent", {})
            outer_schema = single_component_schema.get("properties", {}).get("outer_dimensions_mm", {})
            outer_properties = outer_schema.setdefault("properties", {})
            outer_required = set(outer_schema.get("required", []))
            for key, value in schema_dimensions.items():
                if key in {"length", "width", "height"}:
                    outer_properties[key] = {"type": "number", "const": float(value)}
                    outer_required.add(key)
            outer_schema["required"] = sorted(outer_required)
    for plan_attempt in range(3):
        try:
            plan_context = {"mandatory_derived_request_constraints": derived_constraints, "previous_validation_error": planning_errors[-1] if planning_errors else None}
            record["current_stage"] = "component_planning"
            _persist_draft(record)
            plan_raw = __import__("asyncio").run(provider.generate(json.dumps({"request": plan_prompt, "correction_context": plan_context}, ensure_ascii=False), system=PLAN_SYSTEM, max_output_chars=12000, format_schema=plan_schema, max_output_tokens=1200))
            planning_outputs.append(plan_raw)
            raw_plan_response = json.loads(plan_raw)
            if isinstance(raw_plan_response, dict) and isinstance(raw_plan_response.get("plan"), dict):
                expected_parents = {node.id: node.parent_id for node in component_nodes}
                for planned_component in raw_plan_response["plan"].get("components", []):
                    if isinstance(planned_component, dict) and planned_component.get("id") in expected_parents:
                        planned_component.setdefault("parent_id", expected_parents[planned_component["id"]])
            response = CADPlanResponse.model_validate(raw_plan_response)
            if response.status == "needs_clarification":
                if response.plan is not None:
                    proposed_plan = response.plan
                    request_errors = _validate_plan_against_request(proposed_plan, user_prompt if parent else prompt, parent.get("plan") if parent else None, allow_multiple_components)
                    request_errors.extend(_validate_plan_hierarchy(proposed_plan, decomposition))
                    if not request_errors:
                        plan = proposed_plan
                        break
                    planning_errors.append("Plan disagrees with explicit request constraints: " + " ".join(request_errors))
                    continue
                if planning_errors:
                    planning_errors.append("The request is already numerically specified. Correct the plan using the supplied derived constraints instead of asking for clarification.")
                    continue
                record.update(status="needs_clarification", questions=response.questions, plan_raw=plan_raw)
                break
            if response.plan is None: raise ValueError("Ready plan did not contain an assembly plan.")
            proposed_plan = response.plan
            request_errors = _validate_plan_against_request(proposed_plan, user_prompt if parent else prompt, parent.get("plan") if parent else None, allow_multiple_components)
            request_errors.extend(_validate_plan_hierarchy(proposed_plan, decomposition))
            if request_errors:
                planning_errors.append("Plan disagrees with explicit request constraints: " + " ".join(request_errors) + " Return a corrected plan; keep all requested physical components separate.")
                continue
            plan = proposed_plan
            break
        except Exception as exc:
            planning_errors.append(f"Plan schema/validation error: {exc}. Return a complete corrected plan matching the schema.")
    record["planning"] = {"raw_output": plan_raw, "raw_outputs": planning_outputs, "correction_errors": planning_errors}
    if record.get("status") == "needs_clarification":
        record["elapsed_seconds"] = round(time.perf_counter() - start, 3)
        _persist_draft(record)
        return record
    if plan is None:
        record.update(status="unresolved_failure", error=planning_errors[-1] if planning_errors else "SLM did not return a validated component plan.")
        record["elapsed_seconds"] = round(time.perf_counter() - start, 3)
        _persist_draft(record)
        return record
    record["plan"] = plan.model_dump(mode="json")
    try:
        record["current_stage"] = "component_geometry"
        _persist_draft(record)
        document, operation_attempts = _generate_planned_document(provider, prompt, plan)
        record["attempts"] = operation_attempts
        document, normalizations = _normalize_document(document, prompt)
        if normalizations: record["normalizations"] = normalizations
        _semantic_completeness(prompt, document)
        result = execute(document)
        plan_errors = _validate_plan_document(plan, document, result)
        if plan_errors: raise ValueError("Assembly plan checks failed: " + "; ".join(plan_errors))
        record.update(status="preview_ready", revision=(parent.get("revision", 1) + 1 if parent else 1), approved=False, document=document.model_dump(mode="json"), geometry={"bounds_mm": result["bounds_mm"], "volume_mm3": result["volume_mm3"], "solid_count": result["solid_count"], "overlap_pairs": result["overlap_pairs"]}, elapsed_seconds=round(time.perf_counter()-start, 3))
    except CADOperationGenerationError as exc:
        record.update(attempts=exc.attempts, status="unresolved_failure", error=str(exc)[:1800], elapsed_seconds=round(time.perf_counter()-start, 3))
    except (ModelUnavailable, RuntimeError) as exc:
        record.update(status="inference_failed", error=str(exc)[:1800], elapsed_seconds=round(time.perf_counter()-start, 3))
    except Exception as exc:
        record.update(status="unresolved_failure", error=str(exc)[:1800], elapsed_seconds=round(time.perf_counter()-start, 3))
    record["elapsed_seconds"] = round(time.perf_counter()-start, 3)
    record["current_stage"] = "complete" if record.get("status") == "preview_ready" else record.get("current_stage")
    _persist_draft(record)
    return record


def run_draft_job(prompt: str, draft_id: str, parent_draft_id: str | None = None) -> None:
    try:
        create_draft(prompt, parent_draft_id, output_id=draft_id)
    except Exception as exc:
        record = {"id": draft_id, "prompt": prompt, "status": "unresolved_failure", "current_stage": "job_start", "error": f"{type(exc).__name__}: {exc}"[:1800], "engineering_verification": "not_performed"}
        _persist_draft(record)


def geometry(draft_id: str) -> tuple[dict[str, Any], dict[str, Any]]:
    record = get_draft(draft_id)
    if record.get("status") != "preview_ready": raise ValueError("Draft has no validated preview geometry.")
    return record, execute(record["document"])


def update_parameters(draft_id: str, values: dict[str, float]) -> dict[str, Any]:
    with LOCK:
        record = _read(draft_id)
        if record.get("status") != "preview_ready": raise ValueError("Only a validated CAD draft can be edited.")
        document = CADDocument.model_validate(record["document"])
        by_name = {item.name: item for item in document.parameters}
        unknown = set(values) - set(by_name)
        if unknown: raise ValueError(f"Unknown editable parameter(s): {', '.join(sorted(unknown))}.")
        params = [item.model_copy(update={"value": values[item.name]}) if item.name in values else item for item in document.parameters]
        candidate = CADDocument.model_validate(document.model_dump(mode="python") | {"parameters": params})
        result = execute(candidate)
        history = record.setdefault("revision_history", [])
        history.append({"revision": record.get("revision", 1), "document": record["document"], "plan": record.get("plan"), "planning": record.get("planning"), "attempts": record.get("attempts", []), "geometry": record.get("geometry"), "updated_at": datetime.now(timezone.utc).isoformat()})
        record.update(revision=record.get("revision", 1) + 1, approved=True, document=candidate.model_dump(mode="json"), geometry={"bounds_mm": result["bounds_mm"], "volume_mm3": result["volume_mm3"], "solid_count": result["solid_count"], "overlap_pairs": result["overlap_pairs"]}, updated_at=datetime.now(timezone.utc).isoformat())
        (DRAFT_DIR / f"{draft_id}.json").write_text(json.dumps(record, indent=2), encoding="utf-8")
        return record


def approve_modification(draft_id: str, proposal_id: str, expected_revision: int) -> dict[str, Any]:
    with LOCK:
        current = _read(draft_id)
        proposal = _read(proposal_id)
        revision = current.get("revision", 1)
        if revision != expected_revision: raise ValueError(f"Revision conflict: expected {expected_revision}, current revision is {revision}.")
        if proposal.get("parent_draft_id") != draft_id or proposal.get("base_revision") != revision:
            raise ValueError("Modification proposal does not target this design at its current revision.")
        if proposal.get("status") != "preview_ready": raise ValueError("Modification proposal has not passed CAD validation.")
        CADDocument.model_validate(proposal["document"])
        execute(proposal["document"])
        history = list(current.get("revision_history", []))
        history.append({"revision": revision, "document": current["document"], "plan": current.get("plan"), "planning": current.get("planning"), "attempts": current.get("attempts", []), "geometry": current.get("geometry"), "updated_at": datetime.now(timezone.utc).isoformat(), "change_prompt": proposal.get("prompt")})
        current.update(revision=revision + 1, approved=True, document=proposal["document"], plan=proposal.get("plan", current.get("plan")), geometry=proposal["geometry"], updated_at=datetime.now(timezone.utc).isoformat(), revision_history=history, last_change_prompt=proposal.get("prompt"))
        proposal["status"] = "approved"
        proposal["approved_into"] = draft_id
        proposal["approved_revision"] = current["revision"]
        (DRAFT_DIR / f"{draft_id}.json").write_text(json.dumps(current, indent=2), encoding="utf-8")
        (DRAFT_DIR / f"{proposal_id}.json").write_text(json.dumps(proposal, indent=2), encoding="utf-8")
        return current


def export_step(draft_id: str) -> bytes:
    _, result = geometry(draft_id)
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "model.step"
        cq.exporters.export(result["assembly"], str(path), exportType="STEP")
        return path.read_bytes()


def export_stl(draft_id: str) -> bytes:
    _, result = geometry(draft_id)
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "model.stl"
        cq.exporters.export(result["assembly"], str(path), exportType="STL", tolerance=0.15, angularTolerance=0.12)
        return path.read_bytes()


def export_component_stl(draft_id: str, component_id: str) -> bytes:
    record, result = geometry(draft_id)
    shape = result["components"].get(component_id)
    if shape is None: raise KeyError(f"Unknown generated CAD component '{component_id}'.")
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "component.stl"
        cq.exporters.export(shape, str(path), exportType="STL", tolerance=0.15, angularTolerance=0.12)
        return path.read_bytes()
