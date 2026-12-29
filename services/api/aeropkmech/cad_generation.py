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
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .cad_operations import CADDocument, CADOperation, BooleanOp, BoxOp, ExtrudeOp, HoleOp, ParameterReference, NamedParameter, execute, operation_references, resolve
from .model_platform import ModelUnavailable, OllamaProvider
from .cad_operations import StrictModel

ROOT = Path(__file__).resolve().parents[3]
DRAFT_DIR = Path(os.environ.get("AEROPKMECH_CAD_DRAFTS_DIR", ROOT / "data" / "cad_drafts"))
LOCK = RLock()
MAX_CORRECTIONS = 5
MAX_DIRECT_CORRECTIONS = 1
MAX_TOOL_PLAN_ATTEMPTS = 2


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


class DirectCADSLMResponse(StrictModel):
    """Raw, typed envelope; document references are compiled before CAD validation."""
    status: Literal["ready", "needs_clarification"]
    questions: list[str] = Field(default_factory=list, max_length=8)
    document: dict[str, Any] | None = None


class BoxTool(StrictModel):
    kind: Literal["box"]
    length_mm: float = Field(gt=0, le=100000)
    width_mm: float = Field(gt=0, le=100000)
    height_mm: float = Field(gt=0, le=100000)


class OpenBoxTool(StrictModel):
    """Reusable open-top shell primitive; bottom and four walls have equal thickness."""
    kind: Literal["open_box"]
    length_mm: float = Field(gt=0, le=100000)
    width_mm: float = Field(gt=0, le=100000)
    height_mm: float = Field(gt=0, le=100000)
    wall_thickness_mm: float = Field(gt=0, le=10000)


class CylinderTool(StrictModel):
    kind: Literal["cylinder"]
    diameter_mm: float = Field(gt=0, le=100000)
    height_mm: float = Field(gt=0, le=100000)


class SphereTool(StrictModel):
    kind: Literal["sphere"]
    diameter_mm: float = Field(gt=0, le=100000)


class HoleTool(StrictModel):
    """One cylindrical cut in component-local coordinates; axis points into material."""
    diameter_mm: float = Field(gt=0, le=10000)
    depth_mm: float = Field(gt=0, le=100000)
    start_mm: tuple[float, float, float]
    axis: tuple[float, float, float] = (0.0, 0.0, -1.0)


class FaceHoleTool(StrictModel):
    """A hole located in 2D coordinates on a named rectangular part face."""
    face: Literal["x_min", "x_max", "y_min", "y_max", "z_min", "z_max"]
    diameter_mm: float = Field(gt=0, le=10000)
    depth_mm: float = Field(gt=0, le=100000)
    position_uv_mm: tuple[float, float]


class GridHolePatternTool(StrictModel):
    pattern: Literal["rectangular_grid"]
    face: Literal["x_min", "x_max", "y_min", "y_max", "z_min", "z_max"]
    diameter_mm: float = Field(gt=0, le=10000)
    depth_mm: float = Field(gt=0, le=100000)
    count_x: int = Field(ge=1, le=128)
    count_y: int = Field(ge=1, le=128)
    edge_margin_mm: float = Field(gt=0, le=10000)

    @model_validator(mode="after")
    def require_multiple_instances(self):
        if self.count_x * self.count_y < 2:
            raise ValueError("A rectangular hole grid must contain at least two holes.")
        return self


CADToolShape = BoxTool | OpenBoxTool | CylinderTool | SphereTool


class CADToolComponent(StrictModel):
    id: str = Field(pattern=r"^[a-z][a-z0-9_-]{1,63}$")
    name: str = Field(min_length=1, max_length=120)
    shape: CADToolShape = Field(discriminator="kind")
    holes: list[HoleTool] = Field(default_factory=list, max_length=128)
    face_holes: list[FaceHoleTool] = Field(default_factory=list, max_length=128)
    hole_patterns: list[GridHolePatternTool] = Field(default_factory=list, max_length=32)
    # Translation locates the local bounding-box minimum corner in assembly coordinates.
    translation_mm: tuple[float, float, float] = (0.0, 0.0, 0.0)


class CADToolPlan(StrictModel):
    name: str = Field(min_length=1, max_length=120)
    coordinate_convention: Literal["X_length_Y_width_Z_height_origin_at_component_minimum"]
    components: list[CADToolComponent] = Field(min_length=1, max_length=64)
    assumptions: list[str] = Field(default_factory=list, max_length=32)


class CADToolPlanResponse(StrictModel):
    status: Literal["ready", "needs_clarification"]
    questions: list[str] = Field(default_factory=list, max_length=8)
    plan: CADToolPlan | None = None


DIRECT_CAD_SYSTEM = """Create editable mechanical CAD using the supplied typed operation vocabulary. Return only JSON matching the schema. Use millimetres. Interpret components and their assembly placement from the engineering request. Coordinate convention: X is length, Y is width/depth, Z is height; XY sketches extrude along +Z; component translations are local-to-assembly and are applied exactly once after local geometry is built. Every component is a real distinct part with its own local geometry; do not use unrelated solids as placeholders. Use sketches with rectangle, circle, polygon, or closed/open path profiles; then extrude, revolve, loft, or sweep as needed. Use boxes, cylinders, spheres, booleans, holes, fillets, chamfers, patterns, and transforms when they fit the intent. For hollow bodies, create an outer solid and a correctly placed inner cutter, then subtract. For holes and other chained features, target the accumulated prior solid. Keep operation IDs unique and use exact earlier operation IDs when you can; the CAD compiler will assign stable IDs and resolve conventional profile/feature labels before validation. Components must reference the intended final solid operation. Preserve explicit dimensions and separate components. Use numeric dimensions; the CAD compiler promotes them to editable named parameters. Do not claim engineering verification."""

TOOL_PLAN_SYSTEM = """Translate the engineering request and its separately extracted explicit_constraints into the supplied reusable CAD tool plan. Treat explicit_constraints as hard constraints. The requested component_count is the number of physical parts: honor it exactly; features and Boolean cutters stay within a part and are never assembly components. The hole_requirements list gives required cutout counts, diameters and locations. Include those exact holes or bores in component-local face_holes or holes arrays; prefer face_holes because the compiler sets the face normal and converts 2D face coordinates. On rectangular parts x_min/x_max use (u=Y,v=Z), y_min/y_max use (u=X,v=Z), and z_min/z_max use (u=X,v=Y); UV values are measured from the local bounding-box minimum. On cylinders, the base is at z_min and the solid grows along +Z; use z_min or z_max for an axial bore. The circular face center is exactly position_uv_mm=[diameter_mm/2, diameter_mm/2], not [diameter_mm/2, 0]. Use rectangular_grid for evenly spaced rows and columns: choose the physical face, exact count_x columns and count_y rows, hole diameter/depth and edge_margin_mm. Code computes the hole centers, spacing and inward axis from part dimensions. When a requirement names a part, place its features on that physical part. Use exact feature counts; validation feedback includes actual CAD failures and must be corrected. When correcting a plan, preserve the same physical component count and identities, change only fields implicated by validation, and never represent grooves, ribs, keyways, or other features as separate parts unless the request explicitly identifies them as physical components. Return only schema-conforming JSON. Units are mm. Coordinate convention is X=length, Y=width, Z=height. Each component's local bounding-box minimum is at (0,0,0); translation_mm places that corner in assembly coordinates and is applied once. Use one component per distinct physical part. Choose the simplest appropriate shape from box, open_box, cylinder, sphere. open_box is an open-top shell with four walls and a bottom, all equal to wall_thickness_mm; its external dimensions are length_mm, width_mm, height_mm. Use full requested diameter and enough depth to reach the opposite face for through holes. Do not make cutter shapes or duplicate the part as assembly components. A separate flat lid or plate is a box component. When a lid thickness is included in total height, the body height plus lid thickness must equal total height; place the lid with its lower face at the body's top. Verify the sum of component placements and heights mentally before responding. State assumptions including lid thickness explicitly. Preserve every explicit dimension. No benchmark-specific recipes, fabricated features, or claims of analysis. If the request cannot be represented by the available tools, ask a concise clarification."""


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


def _compile_direct_document_payload(raw_document: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """Assign stable IDs and bind common semantic refs before CAD validation."""
    if not isinstance(raw_document, dict):
        raise ValueError("CAD response document must be an object.")
    raw_ops, raw_components = raw_document.get("operations"), raw_document.get("components")
    if not isinstance(raw_ops, list) or not raw_ops or not isinstance(raw_components, list) or not raw_components:
        raise ValueError("CAD response requires non-empty operations and components lists.")
    solid_kinds = {"extrude", "revolve", "box", "cylinder", "sphere", "boolean", "hole", "fillet", "chamfer", "linear_pattern", "circular_pattern", "transform", "loft", "sweep"}
    ref_fields = {"extrude": ("profile",), "revolve": ("profile",), "boolean": ("target", "tool"), "hole": ("target",), "fillet": ("target",), "chamfer": ("target",), "linear_pattern": ("source",), "circular_pattern": ("source",), "transform": ("source",), "loft": ("profiles",), "sweep": ("profile", "path")}
    all_ids = {str(op.get("id", "")) for op in raw_ops if isinstance(op, dict) and op.get("id")}
    aliases: dict[str, str] = {}
    history: list[dict[str, Any]] = []
    compiled_ops: list[dict[str, Any]] = []
    counters: dict[str, int] = {}
    notes: list[str] = []

    def resolve_ref(value: Any, kind: str, field_name: str, prior: list[dict[str, Any]], used_sketches: set[str]) -> str:
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"Operation {kind}.{field_name} must name a prior operation.")
        ref = value.strip()
        if ref in aliases:
            return aliases[ref]
        if ref in all_ids:
            raise ValueError(f"Reference '{ref}' points forward or is duplicated; CAD references must point to earlier operations.")
        solids = [item for item in prior if item["kind"] in solid_kinds]
        sketches = [item for item in prior if item["kind"] == "sketch" and item["id"] not in used_sketches]
        if field_name in {"profile", "profiles", "path"}:
            label = ref.lower().replace("_", " ").replace("-", " ")
            wanted = "path" if field_name == "path" or "path" in label else next((name for name in ("rectangle", "circle", "polygon", "path") if name in label), None)
            matches = [item for item in sketches if wanted is None or item.get("profile_kind") == wanted]
            if matches:
                selected = matches[-1]
                used_sketches.add(selected["id"])
                return selected["id"]
            if field_name == "profile" and sketches:
                selected = sketches[-1]
                used_sketches.add(selected["id"])
                return selected["id"]
            raise ValueError(f"Reference '{ref}' does not identify an earlier compatible sketch for {kind}.{field_name}.")
        if not solids:
            raise ValueError(f"Reference '{ref}' does not identify an earlier solid for {kind}.{field_name}.")
        if kind == "boolean":
            if len(solids) < 2:
                raise ValueError("Boolean operations require two earlier solid-producing operations.")
            return solids[-2]["id"] if field_name == "target" else solids[-1]["id"]
        return solids[-1]["id"]

    for index, raw_op in enumerate(raw_ops, 1):
        if not isinstance(raw_op, dict):
            raise ValueError(f"Operation {index} must be an object.")
        kind = str(raw_op.get("kind", "")).strip().lower()
        if not kind:
            raise ValueError(f"Operation {index} is missing its kind.")
        counters[kind] = counters.get(kind, 0) + 1
        stable_id = f"{kind}_{counters[kind]:03d}"
        item = dict(raw_op)
        old_id = str(item.get("id", ""))
        item["id"] = stable_id
        used_sketches: set[str] = set()
        for field_name in ref_fields.get(kind, ()):
            if field_name == "profiles":
                refs = item.get(field_name)
                if not isinstance(refs, list):
                    raise ValueError("Loft profiles must be an ordered list.")
                item[field_name] = [resolve_ref(ref, kind, "profile", history, used_sketches) for ref in refs]
                if item[field_name] != refs:
                    notes.append(f"Bound loft profile labels to stable sketch ids: {item[field_name]}.")
            elif item.get(field_name) is not None:
                original = item[field_name]
                item[field_name] = resolve_ref(original, kind, field_name, history, used_sketches)
                if item[field_name] != original:
                    notes.append(f"Bound {kind}.{field_name} reference {original!r} to {item[field_name]}.")
        profile_kind = None
        if kind == "sketch" and isinstance(item.get("profile"), dict):
            profile_kind = item["profile"].get("kind")
        compiled_ops.append(item)
        history.append({"id": stable_id, "kind": kind, "old_id": old_id, "profile_kind": profile_kind})
        aliases[stable_id] = stable_id
        if old_id:
            aliases[old_id] = stable_id
            if old_id != stable_id:
                notes.append(f"Assigned stable operation id {stable_id} from model id {old_id}.")

    consumed = {ref for op in compiled_ops for field_name in ref_fields.get(op["kind"], ()) for ref in (op.get(field_name, []) if field_name == "profiles" else [op.get(field_name)]) if isinstance(ref, str)}
    terminals = [op["id"] for op in compiled_ops if op["kind"] in solid_kinds and op["id"] not in consumed]
    component_ids: set[str] = set()
    assigned: set[str] = set()
    compiled_components: list[dict[str, Any]] = []
    for index, raw_component in enumerate(raw_components, 1):
        if not isinstance(raw_component, dict):
            raise ValueError(f"Component {index} must be an object.")
        component = dict(raw_component)
        name = str(component.get("name", "")).strip()
        stable_id = re.sub(r"[^a-z0-9_-]+", "_", name.lower()).strip("_-") or f"component_{index:03d}"
        if not stable_id[0].isalpha():
            stable_id = f"component_{stable_id}"
        stable_id = stable_id[:64]
        base_id, suffix = stable_id, 2
        while stable_id in component_ids:
            tail = f"_{suffix}"
            stable_id = f"{base_id[:64-len(tail)]}{tail}"
            suffix += 1
        component_ids.add(stable_id)
        old_component_id = component.get("id")
        component["id"] = stable_id
        if old_component_id != stable_id:
            notes.append(f"Assigned stable component id {stable_id} from name {name!r}.")
        raw_ref = str(component.get("operation", ""))
        bound = aliases.get(raw_ref)
        if bound is None and raw_ref in {op["id"] for op in compiled_ops}:
            bound = raw_ref
        if bound is None:
            available = [op_id for op_id in terminals if op_id not in assigned]
            if len(raw_components) == 1 and terminals:
                bound = terminals[-1]
            elif available:
                bound = available[0]
            else:
                raise ValueError(f"Component {name!r} reference {raw_ref!r} does not identify a terminal solid operation.")
            notes.append(f"Bound component {name!r} operation reference {raw_ref!r} to terminal solid {bound}.")
        assigned.add(bound)
        component["operation"] = bound
        compiled_components.append(component)
    if terminals and len(compiled_components) > len(terminals):
        raise ValueError("Component count exceeds the number of independently produced terminal solids.")
    compiled = dict(raw_document)
    compiled["operations"] = compiled_ops
    compiled["components"] = compiled_components
    return compiled, notes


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


def create_direct_draft(prompt: str, draft_id: str | None = None, output_id: str | None = None) -> dict[str, Any]:
    """Generate one complete CAD document through the proven direct workflow.

    The experimental staged planner remains available through ``create_draft``.
    This path intentionally preserves the earlier single-document interaction
    used by the accepted enclosure demo and keeps all low-level CAD references
    inside the model's one validated document response.
    """
    provider = _provider()
    user_prompt = prompt
    parent: dict[str, Any] | None = None
    if draft_id:
        parent = get_draft(draft_id)
        if parent.get("status") != "preview_ready":
            raise ValueError("The source generated design is not a validated preview.")
        prompt = f"Existing editable CAD document:\n{json.dumps(parent.get('document'))}\n\nApply this requested modification while preserving other features: {user_prompt}"
    record: dict[str, Any] = {
        "id": output_id or str(uuid.uuid4()),
        "created_at": datetime.now(timezone.utc).isoformat(),
        "prompt": user_prompt,
        "pipeline": "direct_document",
        "attempts": [],
        "status": "generating",
        "revision": 1,
        "engineering_verification": "not_performed",
    }
    if parent is not None:
        record.update(parent_draft_id=parent["id"], base_revision=parent.get("revision", 1), proposal=True)
    started = time.perf_counter()
    feedback = ""
    _persist_draft(record)
    for index in range(MAX_DIRECT_CORRECTIONS + 1):
        try:
            raw = __import__("asyncio").run(provider.generate(
                json.dumps({"request": prompt, "correction_context": feedback}, ensure_ascii=False),
                system=DIRECT_CAD_SYSTEM,
                max_output_chars=24000,
                format_schema=CADSLMResponse.model_json_schema(),
                max_output_tokens=1800,
            ))
        except (ModelUnavailable, RuntimeError) as exc:
            record.update(status="inference_failed", error=str(exc)[:1800])
            break
        attempt: dict[str, Any] = {"index": index, "raw_output": raw}
        record["attempts"].append(attempt)
        try:
            envelope = DirectCADSLMResponse.model_validate_json(raw)
            output = {"status": envelope.status, "questions": envelope.questions, "document": envelope.document}
            if output.get("status") == "needs_clarification":
                if feedback:
                    raise ValueError("Model returned clarification instead of correcting its invalid CAD output.")
                questions = output.get("questions", [])
                if not isinstance(questions, list) or not all(isinstance(item, str) for item in questions):
                    raise ValueError("Clarification questions must be strings.")
                record.update(status="needs_clarification", questions=questions[:8])
                break
            if output.get("status") != "ready" or not isinstance(output.get("document"), dict):
                raise ValueError("Expected ready CADDocument or needs_clarification response.")
            recovered = _recover_omitted_parameters(output["document"], prompt)
            compiled, compiler_notes = _compile_direct_document_payload(recovered)
            if compiler_notes:
                attempt["normalizations"] = compiler_notes
            document = CADDocument.model_validate(compiled)
            document, normalizations = _normalize_document(document, prompt)
            if normalizations:
                attempt.setdefault("normalizations", []).extend(normalizations)
            _semantic_completeness(prompt, document)
            result = execute(document)
            attempt["validation"] = "passed"
            record.update(
                status="preview_ready",
                document=document.model_dump(mode="json"),
                geometry={
                    "bounds_mm": result["bounds_mm"],
                    "volume_mm3": result["volume_mm3"],
                    "solid_count": result["solid_count"],
                    "overlap_pairs": result.get("overlap_pairs", []),
                },
            )
            break
        except Exception as exc:
            attempt["validation"] = "failed"
            attempt["error"] = str(exc)[:1800]
            feedback = json.dumps({
                "actual_validation_error": str(exc)[:1800],
                "invalid_response": raw[:6000],
                "instruction": "Rebuild the complete corrected document. Every component.operation must be an exact operation id. Operation references must point backward. Preserve all explicit dimensions and component separation. Do not ask for clarification when the request already supplies the needed dimensions.",
            }, ensure_ascii=False)
            if index == MAX_DIRECT_CORRECTIONS:
                record.update(status="unresolved_failure", error=str(exc)[:1800])
    record["elapsed_seconds"] = round(time.perf_counter() - started, 3)
    _persist_draft(record)
    return record


def _compile_tool_plan(plan: CADToolPlan) -> CADDocument:
    """Compile high-level reusable shape tools to deterministic, editable CAD operations."""
    operations: list[dict[str, Any]] = []
    components: list[dict[str, Any]] = []
    parameters: list[dict[str, Any]] = []
    used: set[str] = set()

    def param(name: str, value: float, description: str) -> ParameterReference:
        base = re.sub(r"[^a-zA-Z0-9_]", "_", name).strip("_") or "dimension"
        if not base[0].isalpha():
            base = "p_" + base
        candidate = base[:64]
        suffix = 2
        while candidate in used:
            tail = f"_{suffix}"
            candidate = base[:64-len(tail)] + tail
            suffix += 1
        used.add(candidate)
        parameters.append({"name": candidate, "value": float(value), "unit": "mm", "description": description[:240]})
        return ParameterReference(parameter=candidate)

    def op_id(component_id: str, suffix: str) -> str:
        value = f"{component_id}_{suffix}".lower()
        value = re.sub(r"[^a-z0-9_-]", "_", value)
        if len(value) < 2:
            value = "part_" + value
        return value[:64]

    for component in plan.components:
        shape = component.shape
        cid = component.id
        final_id: str
        if isinstance(shape, BoxTool):
            l = param(f"{cid}_length", shape.length_mm, f"{component.name} length")
            w = param(f"{cid}_width", shape.width_mm, f"{component.name} width")
            h = param(f"{cid}_height", shape.height_mm, f"{component.name} height")
            final_id = op_id(cid, "solid")
            operations.append({"kind": "box", "id": final_id, "length": l.model_dump(), "width": w.model_dump(), "height": h.model_dump(),
                               "center": [{"parameter": l.parameter, "scale": 0.5}, {"parameter": w.parameter, "scale": 0.5}, {"parameter": h.parameter, "scale": 0.5}]})
        elif isinstance(shape, OpenBoxTool):
            l = param(f"{cid}_length", shape.length_mm, f"{component.name} external length")
            w = param(f"{cid}_width", shape.width_mm, f"{component.name} external width")
            h = param(f"{cid}_height", shape.height_mm, f"{component.name} external height")
            wall = param(f"{cid}_wall_thickness", shape.wall_thickness_mm, f"{component.name} wall and floor thickness")
            outer_id, inner_id, final_id = op_id(cid, "outer"), op_id(cid, "cavity_tool"), op_id(cid, "shell")
            operations.append({"kind": "box", "id": outer_id, "length": l.model_dump(), "width": w.model_dump(), "height": h.model_dump(),
                               "center": [{"parameter": l.parameter, "scale": 0.5}, {"parameter": w.parameter, "scale": 0.5}, {"parameter": h.parameter, "scale": 0.5}]})
            inner_l = param(f"{cid}_interior_length", shape.length_mm - 2 * shape.wall_thickness_mm, f"{component.name} interior length")
            inner_w = param(f"{cid}_interior_width", shape.width_mm - 2 * shape.wall_thickness_mm, f"{component.name} interior width")
            cavity_h = param(f"{cid}_interior_height", shape.height_mm - shape.wall_thickness_mm, f"{component.name} open cavity height")
            # The cutter extends a fraction of a micron past the top to avoid a coincident Boolean face.
            cutter_h = param(f"{cid}_cutter_height", shape.height_mm - shape.wall_thickness_mm + 0.001, f"{component.name} cavity cutter height")
            operations.append({"kind": "box", "id": inner_id, "length": inner_l.model_dump(), "width": inner_w.model_dump(), "height": cutter_h.model_dump(),
                               "center": [{"parameter": l.parameter, "scale": 0.5}, {"parameter": w.parameter, "scale": 0.5},
                                          {"parameter": wall.parameter, "scale": 0.5, "offset": (shape.height_mm + 0.001) / 2}]})
            operations.append({"kind": "boolean", "id": final_id, "operation": "subtract", "target": outer_id, "tool": inner_id})
        elif isinstance(shape, CylinderTool):
            d = param(f"{cid}_diameter", shape.diameter_mm, f"{component.name} diameter")
            h = param(f"{cid}_height", shape.height_mm, f"{component.name} height")
            final_id = op_id(cid, "solid")
            operations.append({"kind": "cylinder", "id": final_id, "radius": {"parameter": d.parameter, "scale": 0.5}, "height": h.model_dump(),
                               # CAD CylinderOp.center is the base-center point, not the
                               # volume center; z=0 preserves the component-local minimum.
                               "center": [{"parameter": d.parameter, "scale": 0.5}, {"parameter": d.parameter, "scale": 0.5}, 0.0]})
        elif isinstance(shape, SphereTool):
            d = param(f"{cid}_diameter", shape.diameter_mm, f"{component.name} diameter")
            final_id = op_id(cid, "solid")
            operations.append({"kind": "sphere", "id": final_id, "radius": {"parameter": d.parameter, "scale": 0.5},
                               "center": [{"parameter": d.parameter, "scale": 0.5}] * 3})
        else:
            raise ValueError(f"Unsupported CAD tool shape: {type(shape).__name__}.")
        for hole_index, hole in enumerate(component.holes, 1):
            diameter = param(f"{cid}_hole_{hole_index}_diameter", hole.diameter_mm, f"{component.name} hole {hole_index} diameter")
            depth = param(f"{cid}_hole_{hole_index}_depth", hole.depth_mm, f"{component.name} hole {hole_index} depth")
            hole_id = op_id(cid, f"hole_{hole_index:03}")
            operations.append({"kind": "hole", "id": hole_id, "target": final_id,
                               "diameter": diameter.model_dump(), "depth": depth.model_dump(),
                               "start": list(hole.start_mm), "axis": list(hole.axis)})
            final_id = hole_id
        if component.face_holes and isinstance(shape, (BoxTool, OpenBoxTool, CylinderTool)):
            if isinstance(shape, CylinderTool):
                length = width = shape.diameter_mm
                height = shape.height_mm
            else:
                length, width, height = shape.length_mm, shape.width_mm, shape.height_mm
            for hole_index, hole in enumerate(component.face_holes, 1):
                u, v = hole.position_uv_mm
                face_geometry = {
                    "x_min": ((0.0, u, v), (1.0, 0.0, 0.0)),
                    "x_max": ((length, u, v), (-1.0, 0.0, 0.0)),
                    "y_min": ((u, 0.0, v), (0.0, 1.0, 0.0)),
                    "y_max": ((u, width, v), (0.0, -1.0, 0.0)),
                    "z_min": ((u, v, 0.0), (0.0, 0.0, 1.0)),
                    "z_max": ((u, v, height), (0.0, 0.0, -1.0)),
                }
                if isinstance(shape, CylinderTool) and hole.face not in {"z_min", "z_max"}:
                    raise ValueError(f"Cylindrical component '{cid}' only supports face-anchored axial holes on z_min or z_max.")
                start, axis = face_geometry[hole.face]
                if isinstance(shape, CylinderTool) and ((u - length / 2) ** 2 + (v - width / 2) ** 2) ** 0.5 + hole.diameter_mm / 2 > shape.diameter_mm / 2 + 1e-6:
                    raise ValueError(f"Axial hole '{hole_index}' lies outside the flat end face of cylindrical component '{cid}': position_uv_mm={hole.position_uv_mm}, required center=[{shape.diameter_mm / 2:g}, {shape.diameter_mm / 2:g}] for a centered axial bore.")
                diameter = param(f"{cid}_face_hole_{hole_index}_diameter", hole.diameter_mm, f"{component.name} face hole {hole_index} diameter")
                depth = param(f"{cid}_face_hole_{hole_index}_depth", hole.depth_mm, f"{component.name} face hole {hole_index} depth")
                hole_id = op_id(cid, f"face_hole_{hole_index:03}")
                operations.append({"kind": "hole", "id": hole_id, "target": final_id,
                                   "diameter": diameter.model_dump(), "depth": depth.model_dump(),
                                   "start": list(start), "axis": list(axis)})
                final_id = hole_id
        elif component.face_holes:
            raise ValueError(f"Component '{cid}' uses face-anchored holes but its shape does not expose a supported flat face.")
        for pattern_index, pattern in enumerate(component.hole_patterns, 1):
            if not isinstance(shape, (BoxTool, OpenBoxTool)):
                raise ValueError(f"Component '{cid}' uses a face-based hole grid but its shape is not a rectangular box or open box.")
            length, width, height = shape.length_mm, shape.width_mm, shape.height_mm
            face_frames = {
                "x_min": (width, height, (0.0, 1.0, 0.0), (0.0, 0.0, 1.0), (0.0, 0.0, 0.0), (1.0, 0.0, 0.0)),
                "x_max": (width, height, (0.0, 1.0, 0.0), (0.0, 0.0, 1.0), (length, 0.0, 0.0), (-1.0, 0.0, 0.0)),
                "y_min": (length, height, (1.0, 0.0, 0.0), (0.0, 0.0, 1.0), (0.0, 0.0, 0.0), (0.0, 1.0, 0.0)),
                "y_max": (length, height, (1.0, 0.0, 0.0), (0.0, 0.0, 1.0), (0.0, width, 0.0), (0.0, -1.0, 0.0)),
                "z_min": (length, width, (1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 0.0), (0.0, 0.0, 1.0)),
                "z_max": (length, width, (1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, height), (0.0, 0.0, -1.0)),
            }
            span_u, span_v, direction_u, direction_v, face_origin, drill_axis = face_frames[pattern.face]
            margin = pattern.edge_margin_mm
            if 2 * margin > min(span_u, span_v) or pattern.diameter_mm > 2 * margin:
                raise ValueError(f"Component '{cid}' hole grid with {pattern.diameter_mm:g} mm diameter and {margin:g} mm edge margin does not fit face {pattern.face}.")
            start_u = margin if pattern.count_x > 1 else span_u / 2
            start_v = margin if pattern.count_y > 1 else span_v / 2
            spacing_u = (span_u - 2 * margin) / (pattern.count_x - 1) if pattern.count_x > 1 else 0.0
            spacing_v = (span_v - 2 * margin) / (pattern.count_y - 1) if pattern.count_y > 1 else 0.0
            diameter = param(f"{cid}_grid_{pattern_index}_diameter", pattern.diameter_mm, f"{component.name} grid hole diameter")
            depth = param(f"{cid}_grid_{pattern_index}_depth", pattern.depth_mm, f"{component.name} grid hole depth")
            for row in range(pattern.count_y):
                for column in range(pattern.count_x):
                    u = start_u + column * spacing_u
                    v = start_v + row * spacing_v
                    start = tuple(face_origin[axis] + u * direction_u[axis] + v * direction_v[axis] for axis in range(3))
                    hole_index = row * pattern.count_x + column + 1
                    hole_id = op_id(cid, f"grid_{pattern_index:02}_{hole_index:03}")
                    operations.append({"kind": "hole", "id": hole_id, "target": final_id,
                                       "diameter": diameter.model_dump(), "depth": depth.model_dump(),
                                       "start": list(start), "axis": list(drill_axis)})
                    final_id = hole_id
        components.append({"id": cid, "name": component.name, "operation": final_id, "translation": list(component.translation_mm)})

    return CADDocument.model_validate({"name": plan.name, "units": "mm", "parameters": parameters,
                                       "operations": operations, "components": components,
                                       "model_notes": list(plan.assumptions)})


def _prompt_dimension(prompt: str, terms: tuple[str, ...]) -> float | None:
    number = r"(\d+(?:\.\d+)?)\s*mm"
    for term in terms:
        matches = list(re.finditer(rf"\b{number}\s*(?:{term})\b", prompt, re.IGNORECASE))
        for match in matches:
            # Dimensions stated for each fin, repeated instance, or feature are not overall bounds.
            context = prompt[max(0, match.start() - 48):match.start()]
            if re.search(r"\b(?:each|every|per)\b[^.;]{0,40}$", context, re.IGNORECASE):
                continue
            return float(match.group(1))
        # For label-first forms, require a relation word. Bare "tube length 45 mm" is a feature dimension.
        match = re.search(rf"\b(?:overall\s+|external\s+|assembled\s+)?(?:{term})\s+(?:of|is|to|=|:)\s*{number}\b", prompt, re.IGNORECASE)
        if match:
            return float(match.group(1))
    return None


def _explicit_overall_dimensions(prompt: str) -> dict[str, float | None]:
    """Extract assembly bounds only when the prompt scopes dimensions as global.

    Feature dimensions such as a column height, screw length, or base thickness
    must not silently become an assembly bounding-box constraint.
    """
    if not re.search(r"\b(?:overall|external|assembled|bounding\s+box|measuring|measures?)\b", prompt, re.IGNORECASE) and not re.search(
        r"\b(?:enclosure|housing|body|assembly)\s+(?:length|width|height)\b", prompt, re.IGNORECASE
    ):
        return {}
    return {
        "length_x": _prompt_dimension(prompt, ("long", "length")),
        "width_y": _prompt_dimension(prompt, ("wide", "width")),
        "height_z": _prompt_dimension(prompt, ("high", "tall", "height")),
    }


def _structured_hole_requirements(prompt: str) -> list[dict[str, Any]]:
    """Extract explicitly counted hole/bore requirements for constrained planning."""
    number_words = {"one": 1, "single": 1, "two": 2, "three": 3, "four": 4, "five": 5,
                    "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
                    "eleven": 11, "twelve": 12}

    def quantity(token: str) -> int:
        return int(token) if token.isdigit() else number_words.get(token.lower(), 1)

    count_pattern = r"\d+|one|single|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve"
    feature_pattern = re.compile(
        rf"\b(?P<count>{count_pattern})\b\s+(?:(?P<diameter>\d+(?:\.\d+)?)\s*mm\s+)?"
        rf"(?:(?:through|mounting|clearance|bolt|fastener|radial|centered|central)\s+)*"
        rf"(?P<feature>holes?|bores?|openings?)\b",
        re.IGNORECASE,
    )
    requirements: list[dict[str, Any]] = []
    last_diameter: float | None = None
    last_location: str | None = None
    last_through = False
    previous_end = 0
    for match in feature_pattern.finditer(prompt):
        diameter = float(match.group("diameter")) if match.group("diameter") else None
        if diameter is not None:
            last_diameter = diameter
        location_match = re.match(r"\s+in\s+(?:the\s+)?([a-z][a-z0-9_-]*(?:\s+[a-z][a-z0-9_-]*){0,2})", prompt[match.end():], re.IGNORECASE)
        if location_match:
            last_location = re.split(r"\band\b", location_match.group(1), maxsplit=1, flags=re.IGNORECASE)[0].strip().rstrip(".,;")
        context = prompt[max(0, match.start() - 28):match.start()]
        last_through = bool(re.search(r"\bthrough\b", context + " " + match.group(0), re.IGNORECASE))
        requirements.append({"count": quantity(match.group("count")), "diameter_mm": diameter,
                             "location": last_location, "through": last_through})
        previous_end = match.end()

    diameter_pattern = re.compile(
        r"(?P<diameter>\d+(?:\.\d+)?)\s*mm\s+(?:(?:through|mounting|clearance|bolt|fastener|radial|centered|central)\s+)*"
        r"(?P<feature>holes?|bores?|openings?)\b", re.IGNORECASE)
    counted_spans = [match.span() for match in feature_pattern.finditer(prompt)]
    for match in diameter_pattern.finditer(prompt):
        if any(start <= match.start() < end for start, end in counted_spans):
            continue
        location_match = re.match(r"\s+in\s+(?:the\s+)?([a-z][a-z0-9_-]*(?:\s+[a-z][a-z0-9_-]*){0,2})", prompt[match.end():], re.IGNORECASE)
        location = location_match.group(1).strip().rstrip(".,;") if location_match else None
        context = prompt[max(0, match.start() - 28):match.start()]
        last_through = bool(re.search(r"\bthrough\b", context + " " + match.group(0), re.IGNORECASE))
        requirements.append({"count": 1, "diameter_mm": float(match.group("diameter")), "location": location,
                             "through": last_through})
    # Engineering prose often names a hole group once, then gives a matching
    # count on another part: “two ... holes in the base and two in the upright”.
    if requirements and previous_end < len(prompt):
        inherited = re.compile(rf"\band\s+(?P<count>{count_pattern})\s+in\s+(?:the\s+)?([a-z][a-z0-9_-]*(?:\s+[a-z][a-z0-9_-]*){{0,2}})", re.IGNORECASE)
        for match in inherited.finditer(prompt, previous_end):
            location = match.group(2).strip().rstrip(".,;")
            requirements.append({"count": quantity(match.group("count")), "diameter_mm": last_diameter,
                                 "location": location, "through": last_through})
    return requirements


def _explicit_grid_counts(prompt: str) -> dict[str, int] | None:
    words = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
             "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10}
    token = r"\d+|one|two|three|four|five|six|seven|eight|nine|ten"
    match = re.search(rf"\b(?P<rows>{token})\s+(?:evenly\s+spaced\s+)?rows?\s+of\s+(?P<columns>{token})\b", prompt, re.IGNORECASE)
    if not match:
        return None
    def number(value: str) -> int:
        return int(value) if value.isdigit() else words[value.lower()]
    return {"rows": number(match.group("rows")), "columns": number(match.group("columns"))}


def _validate_tool_plan_geometry(prompt: str, plan: CADToolPlan, geometry_result: dict[str, Any]) -> None:
    overall_dimensions = _explicit_overall_dimensions(prompt)
    requested = {"x": overall_dimensions.get("length_x"), "y": overall_dimensions.get("width_y"),
                 "z": overall_dimensions.get("height_z")}
    actual = geometry_result["bounds_mm"]
    errors = [f"assembled {axis.upper()} dimension must be {expected:g} mm, got {actual[axis]:g} mm"
              for axis, expected in requested.items() if expected is not None and abs(actual[axis] - expected) > 0.05]
    wall = _prompt_dimension(prompt, ("wall thickness", "wall"))
    shells = [component.shape for component in plan.components if isinstance(component.shape, OpenBoxTool)]
    expected_parts = _explicit_component_count(prompt)
    if expected_parts is not None and len(plan.components) != expected_parts:
        errors.append(f"request requires {expected_parts} separate physical components, got {len(plan.components)}")
    if wall is not None:
        if not shells:
            errors.append("the requested hollow body with a wall thickness requires an open_box component")
        elif len(shells) != 1 or any(abs(shell.wall_thickness_mm - wall) > 0.05 for shell in shells):
            errors.append(f"one open_box body with {wall:g} mm wall thickness is required")
    if errors:
        raise ValueError("CAD tool plan does not satisfy explicit prompt constraints: " + "; ".join(errors))


def _validate_hole_operations(document: CADDocument) -> None:
    """Reject syntactically valid hole tools that remove no material in OCCT."""
    operation_positions = {operation.id: index for index, operation in enumerate(document.operations)}
    for hole in (operation for operation in document.operations if operation.kind == "hole"):
        target_index = operation_positions.get(hole.target)
        if target_index is None:
            raise ValueError(f"Hole operation '{hole.id}' has no executable target '{hole.target}'.")
        if not document.components:
            raise ValueError("Hole validation requires at least one physical component.")
        probe_component = document.components[0].model_copy(update={
            "operation": hole.target, "translation": (0.0, 0.0, 0.0), "rotation_deg": 0.0,
        })
        target_document = document.model_copy(update={
            "operations": document.operations[:target_index + 1], "components": [probe_component],
        })
        after_component = probe_component.model_copy(update={"operation": hole.id})
        cut_document = document.model_copy(update={
            "operations": document.operations[:operation_positions[hole.id] + 1], "components": [after_component],
        })
        before_volume = execute(target_document)["components"][probe_component.id].Volume()
        after_volume = execute(cut_document)["components"][probe_component.id].Volume()
        removed_volume = before_volume - after_volume
        if removed_volume <= 1e-6:
            raise ValueError(
                f"Hole operation '{hole.id}' removed no material from its target. Check that its start lies on the part and its axis points into the material."
            )


def _validate_through_holes(prompt: str, document: CADDocument) -> None:
    if not re.search(r"\bthrough\b", prompt, re.IGNORECASE):
        return
    parameters = {parameter.name: parameter.value for parameter in document.parameters}
    operation_positions = {operation.id: index for index, operation in enumerate(document.operations)}
    for hole in (operation for operation in document.operations if operation.kind == "hole"):
        target_index = operation_positions.get(hole.target)
        if target_index is None or not document.components:
            raise ValueError(f"Through-hole operation '{hole.id}' has no executable solid target.")
        probe_component = document.components[0].model_copy(update={
            "operation": hole.target, "translation": (0.0, 0.0, 0.0), "rotation_deg": 0.0,
        })
        target_document = document.model_copy(update={
            "operations": document.operations[:target_index + 1], "components": [probe_component],
        })
        target_shape = execute(target_document)["components"][probe_component.id]
        bounds = target_shape.BoundingBox()
        axis = cq.Vector(*(resolve(value, parameters) for value in hole.axis))
        if axis.Length <= 1e-9:
            raise ValueError(f"Through-hole operation '{hole.id}' has a zero axis.")
        axis = axis.normalized()
        start = cq.Vector(*(resolve(value, parameters) for value in hole.start))
        coordinates = ((bounds.xmin, bounds.xmax, start.x, axis.x, bounds.xlen),
                       (bounds.ymin, bounds.ymax, start.y, axis.y, bounds.ylen),
                       (bounds.zmin, bounds.zmax, start.z, axis.z, bounds.zlen))
        aligned = [item for item in coordinates if abs(abs(item[3]) - 1.0) <= 1e-5]
        if len(aligned) != 1 or any(abs(value) > 1e-5 for value in (axis.x, axis.y, axis.z) if abs(value) < 1.0 - 1e-5):
            # For non-cardinal axes, use target containment at the entry, middle,
            # and beyond the exit; this checks the actual OCCT body rather than a guessed axis.
            depth = resolve(hole.depth, parameters)
            probes = [start + axis * max(0.01, depth * fraction) for fraction in (0.01, 0.5, 0.99)]
            if not target_shape.isInside(probes[0], 1e-5, True) or not target_shape.isInside(probes[1], 1e-5, True):
                raise ValueError(f"Through-hole operation '{hole.id}' does not enter and cross material in its target body.")
            if target_shape.isInside(start + axis * (depth + 0.01), 1e-5, True):
                raise ValueError(f"Through-hole operation '{hole.id}' ends inside the material; increase depth to exit the opposite face.")
            continue
        minimum, maximum, start_coordinate, direction, span = aligned[0]
        if abs(start_coordinate - minimum) <= 0.05 and direction > 0:
            required_depth = maximum - start_coordinate
        elif abs(start_coordinate - maximum) <= 0.05 and direction < 0:
            required_depth = start_coordinate - minimum
        else:
            raise ValueError(f"Through-hole operation '{hole.id}' must start on an exterior face and point into the target body.")
        depth = resolve(hole.depth, parameters)
        if depth + 0.05 < required_depth:
            raise ValueError(f"Through-hole operation '{hole.id}' depth is {depth:g} mm, but it must cross {required_depth:g} mm of the target body.")


def _structured_prompt_constraints(prompt: str) -> dict[str, Any]:
    constraints = {
        "overall_dimensions_mm": _explicit_overall_dimensions(prompt),
        "wall_thickness_mm": _prompt_dimension(prompt, ("wall thickness",)),
        "lid_thickness_mm": _prompt_dimension(prompt, ("lid thickness",)),
        "component_count": _explicit_component_count(prompt),
        "hole_requirements": _structured_hole_requirements(prompt),
        "hole_grid_counts": _explicit_grid_counts(prompt),
        "separate_components_required": bool(re.search(r"\bseparate\b.{0,60}\b(?:lid|cover|components?|parts?)\b", prompt, re.IGNORECASE)),
    }
    return {key: value for key, value in constraints.items() if value is not None and value is not False and value != [] and
            not (isinstance(value, dict) and (not value or all(item is None for item in value.values())))}


def _tool_plan_response_schema(prompt: str) -> dict[str, Any]:
    """Constrain required single-part hole tooling in JSON Schema itself."""
    schema = CADToolPlanResponse.model_json_schema()
    component_count = _explicit_component_count(prompt)
    requirements = _structured_hole_requirements(prompt)
    if component_count == 1 and requirements:
        count = sum(item["count"] for item in requirements)
        component_schema = schema.get("$defs", {}).get("CADToolComponent")
        if component_schema is not None:
            repeated_grid = bool(re.search(r"\b(?:rows?|columns?|grid|evenly\s+spaced|near\s+each\s+corner)\b", prompt, re.IGNORECASE)) and count > 1
            required_tool = "hole_patterns" if repeated_grid else "face_holes"
            component_schema["required"] = list(dict.fromkeys([*component_schema.get("required", []), required_tool]))
            component_schema["properties"][required_tool]["minItems"] = 1 if repeated_grid else count
            if repeated_grid:
                grid_counts = _explicit_grid_counts(prompt)
                if grid_counts:
                    grid_schema = schema.get("$defs", {}).get("GridHolePatternTool", {}).get("properties", {})
                    grid_schema.get("count_x", {})["const"] = grid_counts["columns"]
                    grid_schema.get("count_y", {})["const"] = grid_counts["rows"]
                triplet = re.search(r"(\d+(?:\.\d+)?)\s*[x×]\s*(\d+(?:\.\d+)?)\s*[x×]\s*(\d+(?:\.\d+)?)\s*mm", prompt, re.IGNORECASE)
                margin_match = re.search(r"(\d+(?:\.\d+)?)\s*mm\s+from\s+(?:(?:the|its)\s+)?(?:nearest\s+)?(?:outer\s+)?edge", prompt, re.IGNORECASE)
                if triplet and margin_match:
                    length, width, height = (float(triplet.group(index)) for index in (1, 2, 3))
                    margin = float(margin_match.group(1))
                    spans_by_face = {"x_min": (width, height), "x_max": (width, height),
                                     "y_min": (length, height), "y_max": (length, height),
                                     "z_min": (length, width), "z_max": (length, width)}
                    allowed_faces = [face for face, spans in spans_by_face.items()
                                     if 2 * margin <= min(spans)]
                    if allowed_faces:
                        schema.get("$defs", {}).get("GridHolePatternTool", {}).get("properties", {}).get("face", {})["enum"] = allowed_faces
    return schema


def create_tool_plan_draft(prompt: str, parent_draft_id: str | None = None, output_id: str | None = None) -> dict[str, Any]:
    """Primary Studio path: constrained high-level tools compiled and executed by CAD kernel."""
    provider = _provider()
    user_prompt = prompt
    parent: dict[str, Any] | None = None
    if parent_draft_id:
        parent = get_draft(parent_draft_id)
        if parent.get("status") != "preview_ready":
            raise ValueError("The source generated design is not a validated preview.")
        previous_plan = next((attempt.get("tool_plan") for attempt in parent.get("attempts", [])
                              if isinstance(attempt, dict) and isinstance(attempt.get("tool_plan"), dict)), None)
        existing_design = previous_plan or {
            "name": parent.get("document", {}).get("name"),
            "parameters": parent.get("document", {}).get("parameters", []),
            "components": [{"id": component.get("id"), "name": component.get("name"),
                            "operation": component.get("operation"), "translation": component.get("translation")}
                           for component in parent.get("document", {}).get("components", [])],
        }
        prompt = ("Existing typed editable design summary (retain this physical component count and roles; modify the existing parts):\n" +
                  json.dumps(existing_design, ensure_ascii=False) + "\n\nRequested modification:\n" + user_prompt)
    record: dict[str, Any] = {"id": output_id or str(uuid.uuid4()), "created_at": datetime.now(timezone.utc).isoformat(),
        "prompt": user_prompt, "pipeline": "typed_tool_plan", "attempts": [], "status": "generating", "revision": 1,
        "engineering_verification": "not_performed"}
    if parent:
        record.update(parent_draft_id=parent["id"], base_revision=parent.get("revision", 1), proposal=True)
    _persist_draft(record)
    started = time.perf_counter()
    feedback = ""
    try:
      for index in range(MAX_TOOL_PLAN_ATTEMPTS):
        raw = __import__("asyncio").run(provider.generate(json.dumps({"request": prompt, "explicit_constraints": _structured_prompt_constraints(user_prompt), "validation_feedback": feedback}, ensure_ascii=False),
             system=TOOL_PLAN_SYSTEM, max_output_chars=16000, format_schema=_tool_plan_response_schema(user_prompt), max_output_tokens=1200))
        attempt: dict[str, Any] = {"index": index, "raw_output": raw}
        record["attempts"].append(attempt)
        try:
            envelope = CADToolPlanResponse.model_validate_json(raw)
            if envelope.status == "needs_clarification":
                if index:
                    raise ValueError("Model returned clarification instead of correcting the validated CAD constraints.")
                record.update(status="needs_clarification", questions=envelope.questions)
                break
            if envelope.plan is None:
                raise ValueError("Ready tool plan response must include a plan.")
            attempt["tool_plan"] = envelope.plan.model_dump(mode="json")
            document = _compile_tool_plan(envelope.plan)
            _semantic_completeness(user_prompt, document)
            geometry_result = execute(document)
            _validate_hole_operations(document)
            _validate_through_holes(user_prompt, document)
            _validate_tool_plan_geometry(user_prompt, envelope.plan, geometry_result)
            attempt["validation"] = "passed"
            record.update(status="preview_ready", document=document.model_dump(mode="json"),
                geometry={"bounds_mm": geometry_result["bounds_mm"], "volume_mm3": geometry_result["volume_mm3"],
                          "solid_count": geometry_result["solid_count"], "overlap_pairs": geometry_result["overlap_pairs"]})
            break
        except Exception as exc:
            attempt["validation"] = "failed"
            attempt["error"] = str(exc)[:1800]
            feedback = json.dumps({
                "actual_cad_validation_error": str(exc)[:1200],
                "previous_plan": attempt.get("tool_plan"),
                "correction_instructions": [
                    "Correct the specific invalid coordinates or dimensions named by the actual CAD error.",
                    "Preserve the same physical component count and identities; features are not separate components.",
                    "Preserve all explicit request dimensions and return the complete corrected plan.",
                    "For a centered axial bore on a cylinder of diameter D, circular-face UV is [D/2, D/2].",
                ],
            }, ensure_ascii=False)
            if index == MAX_TOOL_PLAN_ATTEMPTS - 1:
                record.update(status="unresolved_failure", error=str(exc)[:1800])
    except (ModelUnavailable, RuntimeError) as exc:
        record.update(status="inference_failed", error=str(exc)[:1800])
    except Exception as exc:
        if record["attempts"]:
            record["attempts"][-1]["validation"] = "failed"
            record["attempts"][-1]["error"] = str(exc)[:1800]
        record.update(status="unresolved_failure", error=str(exc)[:1800])
    record["elapsed_seconds"] = round(time.perf_counter() - started, 3)
    _persist_draft(record)
    return record


def run_direct_draft_job(prompt: str, draft_id: str, parent_draft_id: str | None = None) -> None:
    try:
        create_direct_draft(prompt, parent_draft_id, output_id=draft_id)
    except Exception as exc:
        _persist_draft({
            "id": draft_id,
            "prompt": prompt,
            "pipeline": "direct_document",
            "status": "unresolved_failure",
            "error": f"{type(exc).__name__}: {exc}"[:1800],
            "engineering_verification": "not_performed",
        })


def run_tool_plan_job(prompt: str, draft_id: str, parent_draft_id: str | None = None) -> None:
    try:
        create_tool_plan_draft(prompt, parent_draft_id, output_id=draft_id)
    except Exception as exc:
        _persist_draft({"id": draft_id, "prompt": prompt, "pipeline": "typed_tool_plan", "status": "unresolved_failure",
                        "error": f"{type(exc).__name__}: {exc}"[:1800], "engineering_verification": "not_performed"})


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
