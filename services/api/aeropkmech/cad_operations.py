"""Typed, non-executable CAD intermediate representation and CadQuery executor."""
from __future__ import annotations

from dataclasses import dataclass
from heapq import heappop, heappush
import hashlib
from typing import Annotated, Any, Literal, Union
import math
import re

import cadquery as cq
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class ParameterReference(StrictModel):
    parameter: str = Field(pattern=r"^[a-zA-Z][a-zA-Z0-9_]{0,63}$")
    scale: float = 1.0
    offset: float = 0.0


Scalar = Union[float, ParameterReference]
Vec2 = tuple[Scalar, Scalar]
Vec3 = tuple[Scalar, Scalar, Scalar]


class NamedParameter(StrictModel):
    name: str = Field(pattern=r"^[a-zA-Z][a-zA-Z0-9_]{0,63}$")
    value: float
    unit: Literal["mm", "deg", "count"] = "mm"
    description: str = Field(default="", max_length=240)


class CircleProfile(StrictModel):
    kind: Literal["circle"]
    center: Vec2 = (0.0, 0.0)
    radius: Scalar


class RectangleProfile(StrictModel):
    kind: Literal["rectangle"]
    center: Vec2 = (0.0, 0.0)
    width: Scalar
    height: Scalar


class PolygonProfile(StrictModel):
    kind: Literal["polygon"]
    points: list[Vec2] = Field(min_length=3, max_length=128)


class LineSegment(StrictModel):
    kind: Literal["line"]
    end: Vec2


class ArcSegment(StrictModel):
    kind: Literal["arc"]
    midpoint: Vec2
    end: Vec2


PathSegment = Annotated[Union[LineSegment, ArcSegment], Field(discriminator="kind")]


class PathProfile(StrictModel):
    kind: Literal["path"]
    start: Vec2
    segments: list[PathSegment] = Field(min_length=2, max_length=256)
    closed: bool = True


Profile = Annotated[Union[CircleProfile, RectangleProfile, PolygonProfile, PathProfile], Field(discriminator="kind")]


class OperationBase(StrictModel):
    id: str = Field(pattern=r"^[a-z][a-z0-9_-]{1,63}$")


class SketchOp(OperationBase):
    kind: Literal["sketch"]
    plane: Literal["XY", "XZ", "YZ"] = "XY"
    origin: Vec3 = (0.0, 0.0, 0.0)
    profile: Profile


class ExtrudeOp(OperationBase):
    kind: Literal["extrude"]
    profile: str
    distance: Scalar
    symmetric: bool = False


class RevolveOp(OperationBase):
    kind: Literal["revolve"]
    profile: str
    axis_start: Vec3 = (0.0, 0.0, 0.0)
    axis_end: Vec3 = (0.0, 0.0, 1.0)
    angle_deg: Scalar = 360.0


class BoxOp(OperationBase):
    kind: Literal["box"]
    length: Scalar
    width: Scalar
    height: Scalar
    center: Vec3 = (0.0, 0.0, 0.0)


class CylinderOp(OperationBase):
    kind: Literal["cylinder"]
    radius: Scalar
    height: Scalar
    center: Vec3 = (0.0, 0.0, 0.0)
    axis: Vec3 = (0.0, 0.0, 1.0)


class SphereOp(OperationBase):
    kind: Literal["sphere"]
    radius: Scalar
    center: Vec3 = (0.0, 0.0, 0.0)


class BooleanOp(OperationBase):
    kind: Literal["boolean"]
    operation: Literal["union", "subtract", "intersect"]
    target: str
    tool: str


class HoleOp(OperationBase):
    kind: Literal["hole"]
    target: str
    diameter: Scalar
    depth: Scalar
    start: Vec3
    axis: Vec3 = (0.0, 0.0, -1.0)


class FilletOp(OperationBase):
    kind: Literal["fillet"]
    target: str
    radius: Scalar
    edge_selection: Literal["all"] = "all"


class ChamferOp(OperationBase):
    kind: Literal["chamfer"]
    target: str
    distance: Scalar
    edge_selection: Literal["all"] = "all"


class LinearPatternOp(OperationBase):
    kind: Literal["linear_pattern"]
    pattern: Literal["linear"]
    source: str
    count: int = Field(ge=2, le=100)
    vector: Vec3
    spacing: Scalar


class CircularPatternOp(OperationBase):
    kind: Literal["circular_pattern"]
    pattern: Literal["circular"]
    source: str
    count: int = Field(ge=2, le=100)
    axis_start: Vec3 = (0.0, 0.0, 0.0)
    axis_end: Vec3 = (0.0, 0.0, 1.0)
    total_angle_deg: Scalar = 360.0


class TransformOp(OperationBase):
    kind: Literal["transform"]
    source: str
    translation: Vec3 = (0.0, 0.0, 0.0)
    rotation_axis: Vec3 = (0.0, 0.0, 1.0)
    rotation_deg: Scalar = 0.0


class LoftOp(OperationBase):
    kind: Literal["loft"]
    profiles: list[str] = Field(min_length=2, max_length=32)
    ruled: bool = False


class SweepOp(OperationBase):
    kind: Literal["sweep"]
    profile: str
    path: str


CADOperation = Annotated[Union[SketchOp, ExtrudeOp, RevolveOp, BoxOp, CylinderOp, SphereOp, BooleanOp, HoleOp, FilletOp, ChamferOp, LinearPatternOp, CircularPatternOp, TransformOp, LoftOp, SweepOp], Field(discriminator="kind")]


@dataclass(frozen=True)
class OperationDependency:
    consumer_id: str
    field: str
    target_id: str
    expected_type: str


@dataclass(frozen=True)
class OperationGraphNode:
    operation_id: str
    operation_kind: str
    dependencies: tuple[OperationDependency, ...]


@dataclass(frozen=True)
class OperationDependencyGraph:
    nodes: tuple[OperationGraphNode, ...]
    ordered_operations: tuple[CADOperation, ...]
    normalizations: tuple[str, ...]


def _typed_operation_refs(operation: CADOperation) -> list[tuple[str, str, type | None]]:
    """Return references with the type expected at each CAD operation input."""
    if isinstance(operation, (ExtrudeOp, RevolveOp)):
        return [("profile", operation.profile, SketchOp)]
    if isinstance(operation, BooleanOp):
        return [("target", operation.target, "solid"), ("tool", operation.tool, "solid")]
    if isinstance(operation, (HoleOp, FilletOp, ChamferOp)):
        return [("target", operation.target, "solid")]
    if isinstance(operation, (LinearPatternOp, CircularPatternOp, TransformOp)):
        return [("source", operation.source, None)]
    if isinstance(operation, LoftOp):
        return [(f"profiles[{index}]", target, SketchOp) for index, target in enumerate(operation.profiles)]
    if isinstance(operation, SweepOp):
        return [("profile", operation.profile, SketchOp), ("path", operation.path, SketchOp)]
    return []


def build_operation_dependency_graph(
    operations: list[CADOperation] | tuple[CADOperation, ...],
    *,
    resolve_unique_references: bool = False,
    stable_ids: bool = False,
    stable_id_prefix: str | None = None,
    topological_order: bool = False,
) -> OperationDependencyGraph:
    """Build and validate a typed operation DAG.

    Unknown labels may resolve only when a reference has exactly one compatible
    target in this component. Multiple compatible targets remain ambiguous and
    are rejected. The caller can request deterministic IDs and a stable
    topological ordering after references are resolved.
    """
    source = list(operations)
    ids = [operation.id for operation in source]
    if len(ids) != len(set(ids)):
        raise ValueError("CAD operation IDs must be unique before dependency resolution.")
    by_id = {operation.id: operation for operation in source}
    resolved: list[CADOperation] = []
    normalizations: list[str] = []

    def compatible(target: CADOperation, expected: type | str | None) -> bool:
        if expected is None:
            return True
        if expected == "solid":
            return not isinstance(target, SketchOp)
        return isinstance(target, expected)

    for operation in source:
        updates: dict[str, Any] = {}
        refs = _typed_operation_refs(operation)
        for field_name, reference, expected in refs:
            target = by_id.get(reference)
            if target is not None and not compatible(target, expected):
                expected_name = expected if isinstance(expected, str) else expected.__name__ if expected else "shape-producing operation"
                raise ValueError(f"CAD operation '{operation.id}' reference {field_name}='{reference}' has incompatible target kind '{target.kind}'; expected {expected_name}.")
            if target is None and resolve_unique_references:
                cleaned = re.sub(r"(?:\s*\.\s*profile|\s+profile)$", "", reference, flags=re.IGNORECASE).strip()
                label_match = next((candidate for candidate in source if candidate.id.casefold() == cleaned.casefold() and compatible(candidate, expected)), None)
                if label_match is not None:
                    target = label_match
                else:
                    profile_kind_matches = [candidate for candidate in source if isinstance(candidate, SketchOp) and candidate.profile.kind.casefold() == cleaned.casefold()]
                    if len(profile_kind_matches) == 1:
                        target = profile_kind_matches[0]
                    elif len(profile_kind_matches) > 1:
                        raise ValueError(f"CAD operation '{operation.id}' reference {field_name}='{reference}' is ambiguous: {len(profile_kind_matches)} sketch profiles have the explicitly named profile kind '{cleaned}'. Select a sketch ID explicitly.")
                    candidates = [candidate for candidate in source if compatible(candidate, expected)]
                if target is None and not label_match:
                    candidates = [candidate for candidate in source if compatible(candidate, expected)]
                    if len(candidates) == 1:
                        target = candidates[0]
                    elif len(candidates) > 1:
                        expected_name = expected if isinstance(expected, str) else expected.__name__ if expected else "compatible operation"
                        raise ValueError(f"CAD operation '{operation.id}' reference {field_name}='{reference}' is ambiguous: {len(candidates)} compatible {expected_name} targets exist; select one explicitly.")
                if target is not None:
                    normalizations.append(f"Resolved {operation.id}.{field_name} reference '{reference}' to the unique compatible operation '{target.id}'.")
                    if field_name.startswith("profiles["):
                        index = int(field_name[field_name.find("[") + 1:field_name.find("]")])
                        values = list(operation.profiles)
                        values[index] = target.id
                        updates["profiles"] = values
                    else:
                        updates[field_name] = target.id
                else:
                    expected_name = expected if isinstance(expected, str) else expected.__name__ if expected else "compatible operation"
                    raise ValueError(f"CAD operation '{operation.id}' reference {field_name}='{reference}' has no compatible target; expected one {expected_name} operation already present in this component.")
            elif target is None:
                raise ValueError(f"CAD operation '{operation.id}' references unknown/forward dependency '{reference}' at {field_name}.")
        resolved.append(operation.model_copy(update=updates) if updates else operation)

    if stable_ids:
        counters: dict[str, int] = {}
        id_map: dict[str, str] = {}
        for operation in resolved:
            counters[operation.kind] = counters.get(operation.kind, 0) + 1
            prefix = ""
            if stable_id_prefix:
                raw_prefix = re.sub(r"[^a-z0-9_-]", "_", stable_id_prefix.lower()).strip("_-") or "component"
                if len(raw_prefix) > 40:
                    raw_prefix = raw_prefix[:31] + "_" + hashlib.sha256(raw_prefix.encode("utf-8")).hexdigest()[:8]
                prefix = raw_prefix + "_"
            id_map[operation.id] = f"{prefix}{operation.kind}_{counters[operation.kind]:03d}"[:64]
        canonical: list[CADOperation] = []
        for operation in resolved:
            updates: dict[str, Any] = {"id": id_map[operation.id]}
            for field_name, reference, _expected in _typed_operation_refs(operation):
                if field_name.startswith("profiles["):
                    index = int(field_name[field_name.find("[") + 1:field_name.find("]")])
                    values = list(updates.get("profiles", operation.profiles))
                    values[index] = id_map[reference]
                    updates["profiles"] = values
                else:
                    updates[field_name] = id_map[reference]
            canonical.append(operation.model_copy(update=updates))
        resolved = canonical

    position = {operation.id: index for index, operation in enumerate(resolved)}
    graph_nodes: list[OperationGraphNode] = []
    indegree = {operation.id: 0 for operation in resolved}
    outgoing: dict[str, list[str]] = {operation.id: [] for operation in resolved}
    for operation in resolved:
        dependencies: list[OperationDependency] = []
        for field_name, reference, expected in _typed_operation_refs(operation):
            target = next((candidate for candidate in resolved if candidate.id == reference), None)
            if target is None:
                raise ValueError(f"CAD operation '{operation.id}' has unresolved dependency '{reference}' at {field_name}.")
            if not compatible(target, expected):
                expected_name = expected if isinstance(expected, str) else expected.__name__ if expected else "shape-producing operation"
                raise ValueError(f"CAD operation '{operation.id}' dependency '{reference}' has incompatible target kind '{target.kind}'; expected {expected_name}.")
            if position[target.id] >= position[operation.id] and not topological_order:
                raise ValueError(f"CAD operation '{operation.id}' references forward dependency '{reference}' at {field_name}.")
            expected_name = expected if isinstance(expected, str) else expected.__name__ if expected else "operation"
            dependencies.append(OperationDependency(operation.id, field_name, reference, expected_name))
            indegree[operation.id] += 1
            outgoing[reference].append(operation.id)
        graph_nodes.append(OperationGraphNode(operation.id, operation.kind, tuple(dependencies)))

    ordered = resolved
    if topological_order:
        ready: list[tuple[int, str]] = []
        for operation in resolved:
            if indegree[operation.id] == 0:
                heappush(ready, (position[operation.id], operation.id))
        ordered_ids: list[str] = []
        while ready:
            _index, operation_id = heappop(ready)
            ordered_ids.append(operation_id)
            for child_id in outgoing[operation_id]:
                indegree[child_id] -= 1
                if indegree[child_id] == 0:
                    heappush(ready, (position[child_id], child_id))
        if len(ordered_ids) != len(resolved):
            raise ValueError("CAD operation dependency graph contains a cycle.")
        ordered_by_id = {operation.id: operation for operation in resolved}
        ordered = [ordered_by_id[operation_id] for operation_id in ordered_ids]
    return OperationDependencyGraph(tuple(graph_nodes), tuple(ordered), tuple(normalizations))


class CADComponent(StrictModel):
    id: str = Field(pattern=r"^[a-z][a-z0-9_-]{1,63}$")
    name: str = Field(min_length=1, max_length=120)
    operation: str
    translation: Vec3 = (0.0, 0.0, 0.0)
    rotation_axis: Vec3 = (0.0, 0.0, 1.0)
    rotation_deg: Scalar = 0.0


class CADDocument(StrictModel):
    schema_version: Literal["1.0"] = "1.0"
    name: str = Field(min_length=1, max_length=120)
    units: Literal["mm"] = "mm"
    parameters: list[NamedParameter] = Field(default_factory=list, max_length=128)
    operations: list[CADOperation] = Field(min_length=1, max_length=512)
    components: list[CADComponent] = Field(min_length=1, max_length=64)
    model_notes: list[str] = Field(default_factory=list, max_length=32)

    @model_validator(mode="after")
    def references_are_ordered_and_unique(self) -> "CADDocument":
        parameter_names = [item.name for item in self.parameters]
        if len(parameter_names) != len(set(parameter_names)): raise ValueError("Parameter names must be unique.")
        operation_ids: set[str] = set()
        for operation in self.operations:
            if operation.id in operation_ids: raise ValueError(f"Duplicate operation ID '{operation.id}'.")
            refs = operation_references(operation)
            missing = set(refs) - operation_ids
            if missing: raise ValueError(f"Operation '{operation.id}' references unknown or forward operation(s): {sorted(missing)}.")
            operation_ids.add(operation.id)
        build_operation_dependency_graph(self.operations)
        component_ids = [item.id for item in self.components]
        if len(component_ids) != len(set(component_ids)): raise ValueError("Component IDs must be unique.")
        for component in self.components:
            if component.operation not in operation_ids: raise ValueError(f"Component '{component.id}' references an unknown operation.")
        for operation in self.operations:
            for value in operation_scalars(operation):
                if isinstance(value, ParameterReference) and value.parameter not in parameter_names:
                    raise ValueError(f"Operation '{operation.id}' references unknown parameter '{value.parameter}'.")
        for component in self.components:
            for value in (*component.translation, component.rotation_deg):
                if isinstance(value, ParameterReference) and value.parameter not in parameter_names: raise ValueError(f"Component '{component.id}' references unknown parameter '{value.parameter}'.")
        return self


def operation_references(op: CADOperation) -> list[str]:
    if isinstance(op, (ExtrudeOp, RevolveOp)): return [op.profile]
    if isinstance(op, BooleanOp): return [op.target, op.tool]
    if isinstance(op, (HoleOp, FilletOp, ChamferOp)): return [op.target]
    if isinstance(op, (LinearPatternOp, CircularPatternOp, TransformOp)): return [op.source]
    if isinstance(op, LoftOp): return list(op.profiles)
    if isinstance(op, SweepOp): return [op.profile, op.path]
    return []


def operation_scalars(op: CADOperation) -> list[Scalar]:
    result: list[Scalar] = []
    for name in getattr(type(op), "model_fields", {}):
        value = getattr(op, name, None)
        if isinstance(value, ParameterReference): result.append(value)
        elif isinstance(value, tuple): result.extend(item for item in value if isinstance(item, ParameterReference))
        elif hasattr(value, "model_dump"):
            result.extend(_find_parameter_refs(value))
    return result


def _find_parameter_refs(value: Any) -> list[ParameterReference]:
    if isinstance(value, ParameterReference): return [value]
    if isinstance(value, (list, tuple)): return [ref for item in value for ref in _find_parameter_refs(item)]
    if hasattr(value, "model_dump"): return _find_parameter_refs(value.model_dump())
    if isinstance(value, dict): return [ref for item in value.values() for ref in _find_parameter_refs(item)]
    return []


def resolve(value: Scalar, parameters: dict[str, float]) -> float:
    result = value if isinstance(value, float) else parameters[value.parameter] * value.scale + value.offset
    if not math.isfinite(result): raise ValueError("Resolved CAD dimension is not finite.")
    return result


def vector(value: Vec3, parameters: dict[str, float]) -> cq.Vector:
    return cq.Vector(*(resolve(item, parameters) for item in value))


def _shape(value: Any) -> cq.Shape:
    if isinstance(value, cq.Workplane): return value.val()
    if isinstance(value, cq.Shape): return value
    raise ValueError("CAD operation did not produce an Open CASCADE shape.")


def _profile(workplane: cq.Workplane, profile: Profile, parameters: dict[str, float]) -> cq.Workplane:
    def v2(item: Vec2) -> tuple[float, float]: return tuple(resolve(value, parameters) for value in item)
    if isinstance(profile, CircleProfile):
        return workplane.center(*v2(profile.center)).circle(resolve(profile.radius, parameters))
    if isinstance(profile, RectangleProfile):
        return workplane.center(*v2(profile.center)).rect(resolve(profile.width, parameters), resolve(profile.height, parameters))
    if isinstance(profile, PolygonProfile):
        return workplane.polyline([v2(point) for point in profile.points]).close()
    wp = workplane.moveTo(*v2(profile.start))
    for segment in profile.segments:
        if isinstance(segment, LineSegment): wp = wp.lineTo(*v2(segment.end))
        else: wp = wp.threePointArc(v2(segment.midpoint), v2(segment.end))
    return wp.close() if profile.closed else wp


def execute(document: CADDocument | dict[str, Any]) -> dict[str, Any]:
    doc = document if isinstance(document, CADDocument) else CADDocument.model_validate(document)
    parameters = {item.name: item.value for item in doc.parameters}
    results: dict[str, Any] = {}
    for op in doc.operations:
        try:
            if isinstance(op, SketchOp):
                plane = cq.Workplane(op.plane, origin=tuple(resolve(value, parameters) for value in op.origin))
                results[op.id] = _profile(plane, op.profile, parameters)
            elif isinstance(op, ExtrudeOp):
                depth = resolve(op.distance, parameters)
                if depth <= 0: raise ValueError("Extrusion distance must be positive.")
                results[op.id] = results[op.profile].extrude(depth, both=op.symmetric)
            elif isinstance(op, RevolveOp):
                results[op.id] = results[op.profile].revolve(resolve(op.angle_deg, parameters), tuple(vector(op.axis_start, parameters).toTuple()), tuple(vector(op.axis_end, parameters).toTuple()))
            elif isinstance(op, BoxOp):
                dims = [resolve(value, parameters) for value in (op.length, op.width, op.height)]
                if min(dims) <= 0: raise ValueError("Box dimensions must be positive.")
                results[op.id] = cq.Workplane("XY").box(*dims).translate(vector(op.center, parameters).toTuple())
            elif isinstance(op, CylinderOp):
                radius, height = resolve(op.radius, parameters), resolve(op.height, parameters)
                if radius <= 0 or height <= 0: raise ValueError("Cylinder radius and height must be positive.")
                direction = vector(op.axis, parameters)
                if direction.Length <= 1e-9: raise ValueError("Cylinder axis cannot be zero.")
                results[op.id] = cq.Workplane("XY").newObject([cq.Solid.makeCylinder(radius, height, vector(op.center, parameters), direction.normalized())])
            elif isinstance(op, SphereOp):
                radius = resolve(op.radius, parameters)
                if radius <= 0: raise ValueError("Sphere radius must be positive.")
                results[op.id] = cq.Workplane("XY").sphere(radius).translate(vector(op.center, parameters).toTuple())
            elif isinstance(op, BooleanOp):
                left, right = _shape(results[op.target]), _shape(results[op.tool])
                shape = left.fuse(right) if op.operation == "union" else left.cut(right) if op.operation == "subtract" else left.intersect(right)
                results[op.id] = cq.Workplane("XY").newObject([shape])
            elif isinstance(op, HoleOp):
                diameter, depth = resolve(op.diameter, parameters), resolve(op.depth, parameters)
                axis = vector(op.axis, parameters)
                if diameter <= 0 or depth <= 0 or axis.Length <= 1e-9: raise ValueError("Hole diameter, depth and axis must be valid.")
                tool = cq.Solid.makeCylinder(diameter / 2, depth, vector(op.start, parameters), axis.normalized())
                results[op.id] = cq.Workplane("XY").newObject([_shape(results[op.target]).cut(tool)])
            elif isinstance(op, FilletOp):
                results[op.id] = cq.Workplane("XY").newObject([_shape(results[op.target]).fillet(resolve(op.radius, parameters), _shape(results[op.target]).Edges())])
            elif isinstance(op, ChamferOp):
                results[op.id] = cq.Workplane("XY").newObject([_shape(results[op.target]).chamfer(resolve(op.distance, parameters), None, _shape(results[op.target]).Edges())])
            elif isinstance(op, TransformOp):
                source = _shape(results[op.source]).translate(vector(op.translation, parameters))
                angle = resolve(op.rotation_deg, parameters)
                if abs(angle) > 1e-9:
                    axis = vector(op.rotation_axis, parameters)
                    source = source.rotate((0, 0, 0), axis.toTuple(), angle)
                results[op.id] = cq.Workplane("XY").newObject([source])
            elif isinstance(op, LinearPatternOp):
                source = _shape(results[op.source]); direction = vector(op.vector, parameters)
                if direction.Length <= 1e-9: raise ValueError("Pattern vector cannot be zero.")
                step = resolve(op.spacing, parameters)
                if step <= 0: raise ValueError("Pattern spacing must be positive.")
                copies = [source.translate(direction.normalized() * step * index) for index in range(op.count)]
                results[op.id] = cq.Workplane("XY").newObject([cq.Compound.makeCompound(copies)])
            elif isinstance(op, CircularPatternOp):
                source = _shape(results[op.source]); start = vector(op.axis_start, parameters); end = vector(op.axis_end, parameters)
                if (end - start).Length <= 1e-9: raise ValueError("Pattern axis cannot be zero.")
                total = resolve(op.total_angle_deg, parameters)
                copies = [source.rotate(start.toTuple(), end.toTuple(), total * index / op.count) for index in range(op.count)]
                results[op.id] = cq.Workplane("XY").newObject([cq.Compound.makeCompound(copies)])
            elif isinstance(op, LoftOp):
                loft_wp = cq.Workplane("XY")
                for ref in op.profiles: loft_wp = loft_wp.add(results[ref].val())
                results[op.id] = loft_wp.loft(ruled=op.ruled)
            elif isinstance(op, SweepOp):
                profile, path = results[op.profile], results[op.path].val()
                results[op.id] = profile.sweep(path)
            else: raise ValueError(f"Unsupported operation class {type(op).__name__}.")
            shape = _shape(results[op.id])
            if shape.isNull() or not shape.isValid(): raise ValueError("Operation produced an invalid Open CASCADE shape.")
        except Exception as exc:
            raise CADExecutionError(op.id, op.kind, str(exc)) from exc
    components = {}
    for component in doc.components:
        try:
            shape = _shape(results[component.operation])
            shape = shape.translate(vector(component.translation, parameters))
            angle = resolve(component.rotation_deg, parameters)
            if abs(angle) > 1e-9: shape = shape.rotate((0, 0, 0), vector(component.rotation_axis, parameters).toTuple(), angle)
            if not shape.isValid() or shape.isNull(): raise ValueError("Placed component is invalid.")
            components[component.id] = shape
        except Exception as exc:
            raise CADExecutionError(component.id, "component_placement", str(exc)) from exc
    compound = cq.Compound.makeCompound(list(components.values()))
    assembly = cq.Workplane("XY").newObject([compound])
    solids = sum(len(shape.Solids()) for shape in components.values())
    if solids <= 0: raise ValueError("CAD document produced no solid bodies.")
    box = compound.BoundingBox()
    overlap_pairs: list[dict[str, Any]] = []
    component_items = list(components.items())
    for index, (left_id, left_shape) in enumerate(component_items):
        for right_id, right_shape in component_items[index + 1:]:
            intersection = left_shape.intersect(right_shape)
            overlap_volume = intersection.Volume() if not intersection.isNull() else 0.0
            if overlap_volume > 1e-6:
                overlap_pairs.append({"component_a": left_id, "component_b": right_id, "volume_mm3": overlap_volume})
    return {"document": doc, "components": components, "assembly": assembly, "solid_count": solids,
            "bounds_mm": {"x": box.xlen, "y": box.ylen, "z": box.zlen},
            "volume_mm3": sum(shape.Volume() for shape in components.values()), "overlap_pairs": overlap_pairs}


class CADExecutionError(RuntimeError):
    def __init__(self, operation_id: str, operation_kind: str, detail: str):
        self.operation_id = operation_id
        self.operation_kind = operation_kind
        self.detail = detail[:1200]
        super().__init__(f"CAD operation '{operation_id}' ({operation_kind}) failed: {self.detail}")
