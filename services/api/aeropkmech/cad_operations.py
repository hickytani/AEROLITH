"""Typed, non-executable CAD intermediate representation and CadQuery executor."""
from __future__ import annotations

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
    return {"document": doc, "components": components, "assembly": assembly, "solid_count": solids,
            "bounds_mm": {"x": box.xlen, "y": box.ylen, "z": box.zlen},
            "volume_mm3": sum(shape.Volume() for shape in components.values())}


class CADExecutionError(RuntimeError):
    def __init__(self, operation_id: str, operation_kind: str, detail: str):
        self.operation_id = operation_id
        self.operation_kind = operation_kind
        self.detail = detail[:1200]
        super().__init__(f"CAD operation '{operation_id}' ({operation_kind}) failed: {self.detail}")
