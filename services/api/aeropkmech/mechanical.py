"""Parametric General Mechanical & Power Transmission Assembly Family.

Models a multi-component mechanical support & drive assembly:
- Baseplate with 4 corner mounting holes
- Twin pillow-block bearing housings (left & right, independent center height / width)
- Stepped drive shaft spanning both pillow blocks
- Flanged shaft coupling at the drive end
- 4 M-series mounting fasteners (envelope fasteners)

All geometry is built parametrically with CadQuery / Open CASCADE, with explicit
distinction between implemented geometry, calculated mechanics, and unverified
properties (e.g. fatigue, weldments, GD&T).
"""
from __future__ import annotations

import math
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

import cadquery as cq
from pydantic import BaseModel, ConfigDict, Field, model_validator

from . import cad_engine
from .materials import get_material
from .component_library import CatalogComponent, build_catalog_component
from .verification import VerificationItem, VerificationState

MECHANICAL_GENERATOR_VERSION = "cq-mech-assembly-0.2"
COUPLING_BOLT_ASSUMED_SHEAR_ALLOWABLE_MPA = 120.0


class MechanicalRequirements(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    baseplate_length_mm: float = Field(default=220.0, ge=80.0, le=1000.0)
    baseplate_width_mm: float = Field(default=120.0, ge=50.0, le=600.0)
    baseplate_thickness_mm: float = Field(default=14.0, ge=4.0, le=80.0)
    shaft_diameter_mm: float = Field(default=24.0, ge=8.0, le=120.0)
    shaft_length_mm: float = Field(default=240.0, ge=80.0, le=1200.0)
    housing_center_height_mm: float = Field(default=48.0, ge=20.0, le=300.0)
    housing_width_mm: float = Field(default=36.0, ge=16.0, le=200.0)
    coupling_outer_diameter_mm: float = Field(default=56.0, ge=20.0, le=250.0)
    coupling_length_mm: float = Field(default=34.0, ge=12.0, le=150.0)
    fastener_diameter_mm: float = Field(default=10.0, ge=4.0, le=30.0)
    transmitted_torque_Nm: float = Field(default=35.0, gt=0.0, le=50000.0)
    radial_load_N: float = Field(default=650.0, ge=0.0, le=500000.0)
    speed_rpm: float = Field(default=1200.0, gt=0.0, le=30000.0)
    bearing_dynamic_load_C_kN: float | None = Field(default=None, gt=0.0, le=1000.0)
    bearing_static_load_C0_kN: float | None = Field(default=None, gt=0.0, le=2000.0)

    @model_validator(mode="after")
    def geometric_consistency(self) -> "MechanicalRequirements":
        if self.housing_center_height_mm <= self.shaft_diameter_mm * 0.75:
            raise ValueError("housing_center_height_mm must exceed 0.75 * shaft_diameter_mm for wall thickness.")
        if self.coupling_outer_diameter_mm <= self.shaft_diameter_mm + 6.0:
            raise ValueError("coupling_outer_diameter_mm must exceed shaft_diameter_mm + 6 mm.")
        if self.shaft_length_mm < self.baseplate_length_mm * 0.7:
            raise ValueError("shaft_length_mm must span at least 70% of baseplate_length_mm.")
        if self.housing_width_mm * 2 + 20.0 > self.baseplate_length_mm:
            raise ValueError("Twin housings exceed baseplate_length_mm clearance.")
        if self.fastener_diameter_mm * 3.0 > self.baseplate_width_mm:
            raise ValueError("fastener_diameter_mm is too large for baseplate_width_mm.")
        return self


class MechanicalComponent(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: Literal["baseplate", "pillow_left", "pillow_right", "shaft", "coupling", "fasteners"]
    name: str
    visible: bool = True
    material_id: str | None = None


class AssemblyRelationship(BaseModel):
    """Persisted relationship definition using caller-declared local references."""
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    id: str = Field(min_length=2, max_length=64, pattern=r"^[a-z][a-z0-9_-]+$")
    kind: Literal["fixed", "coaxial", "axial_offset", "face_alignment"]
    component_a: str = Field(min_length=1, max_length=64)
    component_b: str = Field(min_length=1, max_length=64)
    reference_a: dict[str, Any]
    reference_b: dict[str, Any]
    expected_offset_mm: float = 0.0
    tolerance_mm: float = Field(default=0.1, ge=0.0, le=5.0)
    interface_diameter_a_mm: float | None = Field(default=None, gt=0.0)
    interface_diameter_b_mm: float | None = Field(default=None, gt=0.0)
    minimum_clearance_mm: float = Field(default=0.0, ge=0.0, le=5.0)


class MechanicalDesign(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = "mech-pillow-block-assembly"
    family: Literal["mechanical_assembly"] = "mechanical_assembly"
    schema_version: Literal["1.0"] = "1.0"
    revision: int = Field(ge=1)
    updated_at: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    material_id: str | None = "aisi_1045_steel"
    requirements: MechanicalRequirements
    assumptions: list[str]
    components: list[MechanicalComponent]
    accessories: list[CatalogComponent] = Field(default_factory=list)
    relationships: list[AssemblyRelationship] = Field(default_factory=list)
    status: dict[str, str]
    source_prompt: str | None = Field(default=None, max_length=4000)
    history: list[dict[str, Any]] = Field(default_factory=list)
    parameter_sources: dict[str, Literal["user-provided", "assumed"]] = Field(default_factory=dict)

    @model_validator(mode="after")
    def stable_component_manifest(self) -> "MechanicalDesign":
        allowed_parameters = set(MechanicalRequirements.model_fields)
        if not self.parameter_sources:
            self.parameter_sources = {key: "assumed" for key in allowed_parameters}
        if not set(self.parameter_sources) <= allowed_parameters:
            raise ValueError("Mechanical parameter provenance contains an unsupported field.")
        expected = {"baseplate", "pillow_left", "pillow_right", "shaft", "coupling", "fasteners"}
        ids = [component.id for component in self.components]
        if len(ids) != len(set(ids)):
            raise ValueError("Mechanical component IDs must be unique.")
        if set(ids) != expected or len(ids) != len(expected):
            missing = sorted(expected - set(ids))
            extra = sorted(set(ids) - expected)
            raise ValueError(f"Mechanical component manifest mismatch; missing={missing}, extra={extra}.")
        accessory_ids = [item.id for item in self.accessories]
        if len(accessory_ids) != len(set(accessory_ids)) or set(accessory_ids) & expected:
            raise ValueError("Accessory IDs must be unique and distinct from core component IDs.")
        for accessory in self.accessories:
            build_catalog_component(accessory)
        rel_ids = [rel.id for rel in self.relationships]
        if len(rel_ids) != len(set(rel_ids)):
            raise ValueError("Assembly relationship IDs must be unique.")
        if any(rel.component_a not in (expected | set(accessory_ids)) or rel.component_b not in (expected | set(accessory_ids)) for rel in self.relationships):
            raise ValueError("Assembly relationships must reference current component instances.")
        return self


def default_mechanical_design() -> MechanicalDesign:
    return MechanicalDesign(
        revision=1,
        material_id="aisi_1045_steel",
        requirements=MechanicalRequirements(),
        assumptions=[
            "AISI 1045 normalized steel is assigned as an example material; replace it with the certified component material before design use.",
            "Simply supported shaft span between twin pillow-block bearing centers (80% of baseplate length).",
            "Mid-span concentrated radial load and uniform steady torque; dynamic shock factor K_a = 1.0.",
            "Fasteners modeled as simplified cylindrical bolt envelopes in shear.",
            "No weldment, thermal expansion, or bolted-joint preload analysis is performed.",
            "Bearing dynamic rating C and static rating C0 are unspecified unless supplied by the user or bearing datasheet.",
            "Key proportions and coupling 120 MPa shear allowable are illustrative assumptions, not a DIN/ISO conformity claim or verified rating.",
        ],
        components=[
            MechanicalComponent(id="baseplate", name="Mounting Baseplate"),
            MechanicalComponent(id="pillow_left", name="Left Pillow Block"),
            MechanicalComponent(id="pillow_right", name="Right Pillow Block"),
            MechanicalComponent(id="shaft", name="Drive Shaft"),
            MechanicalComponent(id="coupling", name="Flanged Coupling"),
            MechanicalComponent(id="fasteners", name="Mounting Fasteners (x4)"),
        ],
        status={"geometry": "CALCULATED", "mechanics": "CALCULATED", "fatigue": "UNKNOWN"},
    )


def _bearing_positions_x(req: MechanicalRequirements) -> tuple[float, float]:
    max_span = max(20.0, req.shaft_length_mm - 2.0 * req.coupling_length_mm - req.housing_width_mm - 6.0)
    span = min(req.baseplate_length_mm * 0.55, max_span)
    return -span / 2.0, span / 2.0


def mechanical_component_solids(design: MechanicalDesign) -> dict[str, cq.Workplane]:
    req = design.requirements
    bp_l = req.baseplate_length_mm
    bp_w = req.baseplate_width_mm
    bp_t = req.baseplate_thickness_mm
    d_sh = req.shaft_diameter_mm
    l_sh = req.shaft_length_mm
    h_c = req.housing_center_height_mm
    h_w = req.housing_width_mm
    d_coup = req.coupling_outer_diameter_mm
    l_coup = req.coupling_length_mm
    d_bolt = req.fastener_diameter_mm

    shaft_z = bp_t + h_c
    bx_left, bx_right = _bearing_positions_x(req)

    # 1. Chamfered baseplate with 4 corner mounting holes + aligned pillow-block mounting holes
    hx = bp_l / 2.0 - d_bolt * 1.6
    hy = bp_w / 2.0 - d_bolt * 1.6
    outer_r = max(d_sh * 0.85, d_sh / 2.0 + 8.0)
    ear_y = outer_r * 2.8 * 0.37
    pillow_holes = [
        (bx_left, -ear_y), (bx_left, ear_y),
        (bx_right, -ear_y), (bx_right, ear_y),
    ]
    baseplate = cad_engine.chamfered_plate_with_holes(
        length_mm=bp_l,
        width_mm=bp_w,
        thickness_mm=bp_t,
        hole_positions_xy=[(hx, hy), (hx, -hy), (-hx, hy), (-hx, -hy)],
        hole_diameter_mm=d_bolt + 0.6,
        corner_chamfer_mm=2.5,
        extra_hole_groups=[(pillow_holes, d_bolt + 1.0)],
    )

    # 2. Twin flanged pillow blocks with mounting ears and bearing bore
    pillow_left = cad_engine.pillow_block_housing(
        shaft_diameter_mm=d_sh + 0.1,
        housing_center_height_mm=h_c,
        housing_width_mm=h_w,
        baseplate_thickness_mm=bp_t,
        fastener_diameter_mm=d_bolt,
        x_pos_mm=bx_left,
    )
    pillow_right = cad_engine.pillow_block_housing(
        shaft_diameter_mm=d_sh + 0.1,
        housing_center_height_mm=h_c,
        housing_width_mm=h_w,
        baseplate_thickness_mm=bp_t,
        fastener_diameter_mm=d_bolt,
        x_pos_mm=bx_right,
    )

    # 3. Stepped drive shaft with central collar and DIN 6885 keyway at coupling end
    shaft = cad_engine.stepped_shaft_with_keyway(
        shaft_diameter_mm=d_sh,
        shaft_length_mm=l_sh,
        center_z_mm=shaft_z,
        coupling_length_mm=l_coup,
    )

    # 4. Flanged coupling with hub, bore, and 4-bolt circle mounted at +X end of shaft
    coup_x = l_sh / 2.0 - l_coup / 2.0
    coupling = cad_engine.flanged_coupling(
        outer_diameter_mm=d_coup,
        coupling_length_mm=l_coup,
        bore_diameter_mm=d_sh + 0.1,
        x_pos_mm=coup_x,
        center_z_mm=shaft_z,
    )

    # 5. Four hex-head mounting fasteners with washers at baseplate corners
    bolt_shapes = [
        cad_engine.hex_fastener(
            shank_diameter_mm=d_bolt,
            shank_length_mm=bp_t + 4.0,
            x_mm=px,
            y_mm=py,
            seat_z_mm=bp_t,
        ).val()
        for px, py in ((hx, hy), (hx, -hy), (-hx, hy), (-hx, -hy))
    ]
    fasteners = cq.Workplane("XY").newObject([cq.Compound.makeCompound(bolt_shapes)])

    result = {
        "baseplate": baseplate,
        "pillow_left": pillow_left,
        "pillow_right": pillow_right,
        "shaft": shaft,
        "coupling": coupling,
        "fasteners": fasteners,
    }
    for accessory in design.accessories:
        result[accessory.id] = build_catalog_component(accessory)
    return result


def mechanical_assembly_constraints(design: MechanicalDesign) -> list[cad_engine.AssemblyConstraint]:
    req = design.requirements
    bx_left, bx_right = _bearing_positions_x(req)
    shaft_z = req.baseplate_thickness_mm + req.housing_center_height_mm
    return [
        cad_engine.AssemblyConstraint(
            id="mate_baseplate_pillow_left",
            kind="planar_mate",
            parent_id="baseplate",
            child_id="pillow_left",
            reference_feature=f"top_face_z={req.baseplate_thickness_mm:.2f}mm",
            nominal_value=req.baseplate_thickness_mm,
            unit="mm",
        ),
        cad_engine.AssemblyConstraint(
            id="mate_baseplate_pillow_right",
            kind="planar_mate",
            parent_id="baseplate",
            child_id="pillow_right",
            reference_feature=f"top_face_z={req.baseplate_thickness_mm:.2f}mm",
            nominal_value=req.baseplate_thickness_mm,
            unit="mm",
        ),
        cad_engine.AssemblyConstraint(
            id="coaxial_shaft_pillow_left",
            kind="coaxial",
            parent_id="pillow_left",
            child_id="shaft",
            reference_feature=f"bearing_axis_x={bx_left:.1f}_z={shaft_z:.1f}",
            nominal_value=req.shaft_diameter_mm,
            unit="mm",
        ),
        cad_engine.AssemblyConstraint(
            id="coaxial_shaft_pillow_right",
            kind="coaxial",
            parent_id="pillow_right",
            child_id="shaft",
            reference_feature=f"bearing_axis_x={bx_right:.1f}_z={shaft_z:.1f}",
            nominal_value=req.shaft_diameter_mm,
            unit="mm",
        ),
        cad_engine.AssemblyConstraint(
            id="coaxial_shaft_coupling",
            kind="coaxial",
            parent_id="shaft",
            child_id="coupling",
            reference_feature=f"drive_end_z={shaft_z:.1f}",
            nominal_value=req.shaft_diameter_mm,
            unit="mm",
        ),
        cad_engine.AssemblyConstraint(
            id="bolted_baseplate_fasteners",
            kind="bolted_joint",
            parent_id="baseplate",
            child_id="fasteners",
            reference_feature="4x_corner_mounting_holes",
            nominal_value=req.fastener_diameter_mm,
            unit="mm",
        ),
    ]


def mechanical_cad_validation(design: MechanicalDesign) -> cad_engine.CADValidationReport:
    solids = mechanical_component_solids(design)
    expected_ids = {component.id for component in design.components} | {component.id for component in design.accessories}
    generated_ids = set(solids)
    membership_issues = []
    if generated_ids != expected_ids:
        membership_issues.append(
            f"Component/geometry membership mismatch; missing geometry={sorted(expected_ids - generated_ids)}, "
            f"unreferenced geometry={sorted(generated_ids - expected_ids)}."
        )
    expected_solids = {"baseplate": 1, "pillow_left": 1, "pillow_right": 1, "shaft": 1, "coupling": 1, "fasteners": 4}
    solid_results = [
        cad_engine.validate_solid(solids[cid], cid, expected_solids.get(cid))
        for cid in sorted(generated_ids)
    ]
    req = design.requirements
    left_x, right_x = _bearing_positions_x(req)
    shaft_z = req.baseplate_thickness_mm + req.housing_center_height_mm
    placement_expectations = {
        "baseplate": (0.0, 0.0, req.baseplate_thickness_mm / 2.0),
        # A pillow housing's overall BBox center is above the bearing axis because
        # the pedestal rises from its foot. Verify the x/y datum here and its
        # seating plane separately below.
        "pillow_left": (left_x, 0.0, None),
        "pillow_right": (right_x, 0.0, None),
        "shaft": (0.0, 0.0, shaft_z),
        "coupling": (req.shaft_length_mm / 2.0 - req.coupling_length_mm / 2.0, 0.0, shaft_z),
    }
    placement_issues = []
    for component_id, expected_center in placement_expectations.items():
        if component_id not in solids:
            continue
        bb = solids[component_id].val().BoundingBox()
        actual_center = ((bb.xmin + bb.xmax) / 2.0, (bb.ymin + bb.ymax) / 2.0, (bb.zmin + bb.zmax) / 2.0)
        if any(expected is not None and abs(actual - expected) > 0.1 for actual, expected in zip(actual_center, expected_center)):
            placement_issues.append(
                f"{component_id} placement mismatch: expected center {expected_center}, observed {tuple(round(v, 3) for v in actual_center)} mm."
            )
        if component_id in {"pillow_left", "pillow_right"} and abs(bb.zmin - req.baseplate_thickness_mm) > 0.1:
            placement_issues.append(
                f"{component_id} seating plane mismatch: expected z={req.baseplate_thickness_mm} mm, observed z={bb.zmin} mm."
            )
    if "baseplate" in solids:
        plate_bb = solids["baseplate"].val().BoundingBox()
        expected_plate_dims = (req.baseplate_length_mm, req.baseplate_width_mm, req.baseplate_thickness_mm)
        actual_plate_dims = (plate_bb.xlen, plate_bb.ylen, plate_bb.zlen)
        if any(abs(actual - expected) > 0.1 for actual, expected in zip(actual_plate_dims, expected_plate_dims)):
            placement_issues.append(f"baseplate dimensions do not match requirements: expected {expected_plate_dims}, observed {actual_plate_dims} mm.")
    if "shaft" in solids:
        shaft_bb = solids["shaft"].val().BoundingBox()
        if abs(shaft_bb.xlen - req.shaft_length_mm) > 0.1:
            placement_issues.append(f"shaft length mismatch: expected {req.shaft_length_mm} mm, observed {shaft_bb.xlen} mm.")
    if "coupling" in solids:
        coupling_bb = solids["coupling"].val().BoundingBox()
        if abs(coupling_bb.xlen - req.coupling_length_mm) > 0.1:
            placement_issues.append(f"coupling length mismatch: expected {req.coupling_length_mm} mm, observed {coupling_bb.xlen} mm.")
    expected_mates = {
        frozenset({"baseplate", "pillow_left"}),
        frozenset({"baseplate", "pillow_right"}),
        frozenset({"baseplate", "fasteners"}),
        frozenset({"pillow_left", "shaft"}),
        frozenset({"pillow_right", "shaft"}),
        frozenset({"shaft", "coupling"}),
    }
    intersections = cad_engine.validate_assembly_intersections(solids, expected_mating_pairs=expected_mates)
    issues = membership_issues + placement_issues + [iss for sr in solid_results for iss in sr.issues]
    for inter in intersections:
        if inter.status == "INTERFERENCE":
            issues.append(f"{inter.component_a} vs {inter.component_b}: {inter.notes}")
    overall = not membership_issues and not placement_issues and all(sr.is_valid and sr.has_positive_volume and sr.finite_bounds and not sr.issues for sr in solid_results) and not any(
        inter.status == "INTERFERENCE" for inter in intersections
    )
    return cad_engine.CADValidationReport(
        family_id=design.family,
        revision=design.revision,
        overall_valid=overall,
        solids=solid_results,
        intersections=intersections,
        issues=issues,
    )


def build_mechanical_assembly(design: MechanicalDesign) -> cq.Assembly:
    solids = mechanical_component_solids(design)
    palette = {
        "baseplate": cq.Color(0.32, 0.38, 0.44),
        "pillow_left": cq.Color(0.16, 0.45, 0.62),
        "pillow_right": cq.Color(0.16, 0.45, 0.62),
        "shaft": cq.Color(0.76, 0.80, 0.84),
        "coupling": cq.Color(0.85, 0.52, 0.18),
        "fasteners": cq.Color(0.22, 0.24, 0.27),
    }
    asm = cq.Assembly(name=f"mechanical_assembly_r{design.revision}")
    for comp in design.components:
        if comp.id in solids:
            asm.add(solids[comp.id], name=comp.id, color=palette.get(comp.id))
    for comp in design.accessories:
        if comp.id in solids:
            asm.add(solids[comp.id], name=comp.id)
    return asm


def export_mechanical_stl(design: MechanicalDesign, target: Path) -> None:
    build_mechanical_assembly(design).toCompound().exportStl(
        str(target), tolerance=0.08, angularTolerance=0.15, ascii=False, relative=True, parallel=False
    )


def export_mechanical_step(design: MechanicalDesign, target: Path) -> None:
    build_mechanical_assembly(design).export(str(target), exportType="STEP")


def export_mechanical_component_stl(design: MechanicalDesign, component_id: str, target: Path) -> None:
    solids = mechanical_component_solids(design)
    if component_id not in solids:
        raise KeyError(f"Unknown mechanical component '{component_id}'.")
    solids[component_id].toCompound() if hasattr(solids[component_id], "toCompound") else None
    compound = cq.Compound.makeCompound([s for s in solids[component_id].vals()]) if len(solids[component_id].vals()) > 1 else solids[component_id].val()
    compound.exportStl(str(target), tolerance=0.08, angularTolerance=0.15, ascii=False, relative=True, parallel=False)


def export_mechanical_component_step(design: MechanicalDesign, component_id: str, target: Path) -> None:
    solids = mechanical_component_solids(design)
    if component_id not in solids:
        raise KeyError(f"Unknown mechanical component '{component_id}'.")
    asm = cq.Assembly(name=component_id)
    asm.add(solids[component_id], name=component_id)
    asm.export(str(target), exportType="STEP")


def mechanical_calculate(design: MechanicalDesign) -> dict[str, Any]:
    req = design.requirements
    d_m = req.shaft_diameter_mm / 1000.0
    bx_left, bx_right = _bearing_positions_x(req)
    span_m = (bx_right - bx_left) / 1000.0

    # Shaft torsion: tau = 16 * T / (pi * d^3)
    tau_MPa = (16.0 * req.transmitted_torque_Nm) / (math.pi * d_m ** 3) / 1e6
    # Mid-span bending moment: M = F * L / 4
    bending_moment_Nm = req.radial_load_N * span_m / 4.0
    sigma_b_MPa = (32.0 * bending_moment_Nm) / (math.pi * d_m ** 3) / 1e6
    # Von Mises combined shaft stress
    von_mises_MPa = math.sqrt(sigma_b_MPa ** 2 + 3.0 * tau_MPa ** 2)
    # Transmitted power: P = T * omega
    omega = 2.0 * math.pi * req.speed_rpm / 60.0
    transmitted_power_kW = (req.transmitted_torque_Nm * omega) / 1000.0

    # Fastener shear, tensile (overturning), and von Mises combined stress (4 bolts)
    bolt_area_mm2 = math.pi * (req.fastener_diameter_mm / 2.0) ** 2
    fastener_shear_MPa = req.radial_load_N / (4.0 * bolt_area_mm2)
    fastener_tensile_MPa = (req.transmitted_torque_Nm * 1000.0) / (2.0 * req.baseplate_width_mm * 0.7 * bolt_area_mm2)
    fastener_combined_MPa = math.sqrt(fastener_tensile_MPa ** 2 + 3.0 * fastener_shear_MPa ** 2)

    # DIN 6885 proportional parallel key check at coupling end (b ~ d/4, h ~ d/6, L_key = 0.8 * l_coup)
    key_b_mm = max(2.0, req.shaft_diameter_mm / 4.0)
    key_h_mm = max(2.0, req.shaft_diameter_mm / 6.0)
    key_len_mm = max(8.0, req.coupling_length_mm * 0.8)
    f_key_N = (2000.0 * req.transmitted_torque_Nm) / req.shaft_diameter_mm
    key_shear_MPa = f_key_N / (key_b_mm * key_len_mm)
    key_bearing_MPa = f_key_N / ((key_h_mm / 2.0) * key_len_mm)

    # Coupling torque capacity (conservative 4-bolt flange shear at pitch radius 0.7 * D_coup/2)
    bolt_circle_r_m = (0.7 * req.coupling_outer_diameter_mm / 2.0) / 1000.0
    coupling_bolt_area_mm2 = math.pi * (max(4.0, req.fastener_diameter_mm * 0.6) / 2.0) ** 2
    coupling_torque_capacity_Nm = 4.0 * COUPLING_BOLT_ASSUMED_SHEAR_ALLOWABLE_MPA * coupling_bolt_area_mm2 * bolt_circle_r_m

    # Bearing reaction & L10 life (ISO 281 basic rating life for ball bearings, p=3) & static safety (ISO 76)
    bearing_reaction_kN = (req.radial_load_N / 2.0) / 1000.0
    bearing_l10_hours: float | None = None
    if req.bearing_dynamic_load_C_kN is not None and bearing_reaction_kN > 0:
        l10_rev_millions = (req.bearing_dynamic_load_C_kN / bearing_reaction_kN) ** 3
        bearing_l10_hours = (l10_rev_millions * 1e6) / (60.0 * req.speed_rpm)
    bearing_static_sf: float | None = None
    if req.bearing_static_load_C0_kN is not None and bearing_reaction_kN > 0:
        bearing_static_sf = req.bearing_static_load_C0_kN / bearing_reaction_kN

    # Material-based Factor of Safety, Twist, Deflection, Sizing & Mass
    mat = None
    if design.material_id:
        try:
            mat = get_material(design.material_id)
        except KeyError:
            mat = None

    safety_factor: float | None = None
    min_rec_shaft_d_mm: float | None = None
    if mat is not None and mat.yield_strength_MPa is not None and von_mises_MPa > 0:
        safety_factor = mat.yield_strength_MPa / von_mises_MPa
        # Basic shaft sizing for target static SF = 1.5 (d_req = d * (1.5 / SF)^(1/3))
        min_rec_shaft_d_mm = req.shaft_diameter_mm * ((1.5 / safety_factor) ** (1.0 / 3.0))

    angle_of_twist_deg: float | None = None
    midspan_deflection_mm: float | None = None
    if mat is not None:
        j_m4 = math.pi * (d_m ** 4) / 32.0
        i_m4 = math.pi * (d_m ** 4) / 64.0
        g_pa = (mat.shear_modulus_GPa if mat.shear_modulus_GPa is not None else mat.elastic_modulus_GPa / (2.0 * (1.0 + mat.poissons_ratio))) * 1e9
        e_pa = mat.elastic_modulus_GPa * 1e9
        shaft_len_m = req.shaft_length_mm / 1000.0
        if g_pa > 0 and j_m4 > 0:
            angle_of_twist_deg = math.degrees((req.transmitted_torque_Nm * shaft_len_m) / (g_pa * j_m4))
        if e_pa > 0 and i_m4 > 0:
            midspan_deflection_mm = ((req.radial_load_N * (span_m ** 3)) / (48.0 * e_pa * i_m4)) * 1000.0

    # Analytical volume estimate (cm^3) for baseplate + shaft + 2 housings + coupling
    vol_base_mm3 = req.baseplate_length_mm * req.baseplate_width_mm * req.baseplate_thickness_mm
    vol_shaft_mm3 = math.pi * (req.shaft_diameter_mm / 2.0) ** 2 * req.shaft_length_mm
    vol_coup_mm3 = math.pi * ((req.coupling_outer_diameter_mm / 2.0) ** 2 - (req.shaft_diameter_mm / 2.0) ** 2) * req.coupling_length_mm
    vol_pillows_mm3 = 2.0 * req.housing_width_mm * req.housing_center_height_mm * (req.shaft_diameter_mm * 1.7)
    total_volume_cm3 = (vol_base_mm3 + vol_shaft_mm3 + vol_coup_mm3 + vol_pillows_mm3) / 1000.0
    estimated_mass_kg = (total_volume_cm3 * 1e-6 * mat.density_kg_m3) if mat is not None else None

    return {
        "bearing_span_mm": round(span_m * 1000.0, 3),
        "transmitted_power_kW": round(transmitted_power_kW, 4),
        "shaft_torsional_stress_MPa": round(tau_MPa, 4),
        "shaft_bending_stress_MPa": round(sigma_b_MPa, 4),
        "shaft_von_mises_stress_MPa": round(von_mises_MPa, 4),
        "shaft_angle_of_twist_deg": round(angle_of_twist_deg, 4) if angle_of_twist_deg is not None else None,
        "shaft_midspan_deflection_mm": round(midspan_deflection_mm, 5) if midspan_deflection_mm is not None else None,
        "min_recommended_shaft_diameter_mm": round(min_rec_shaft_d_mm, 2) if min_rec_shaft_d_mm is not None else None,
        "key_shear_stress_MPa": round(key_shear_MPa, 4),
        "key_bearing_stress_MPa": round(key_bearing_MPa, 4),
        "coupling_torque_capacity_Nm": round(coupling_torque_capacity_Nm, 2),
        "coupling_capacity_assumption": f"Illustrative bolt shear allowable {COUPLING_BOLT_ASSUMED_SHEAR_ALLOWABLE_MPA:g} MPa; fastener grade and joint preload are unspecified, so this is not a verified rating.",
        "shear_modulus_assumption": "Where material G is absent, G = E/[2(1+nu)] is derived under isotropic linear-elastic material assumption.",
        "fastener_shear_stress_MPa": round(fastener_shear_MPa, 4),
        "fastener_tensile_stress_MPa": round(fastener_tensile_MPa, 4),
        "fastener_combined_stress_MPa": round(fastener_combined_MPa, 4),
        "bearing_reaction_kN": round(bearing_reaction_kN, 4),
        "bearing_l10_life_hours": round(bearing_l10_hours, 1) if bearing_l10_hours is not None else None,
        "bearing_static_safety_factor": round(bearing_static_sf, 3) if bearing_static_sf is not None else None,
        "shaft_yield_safety_factor": round(safety_factor, 3) if safety_factor is not None else None,
        "material_id": mat.id if mat is not None else None,
        "material_name": mat.name if mat is not None else None,
        "estimated_volume_cm3": round(total_volume_cm3, 2),
        "estimated_mass_kg": round(estimated_mass_kg, 3) if estimated_mass_kg is not None else None,
    }


def mechanical_verification(design: MechanicalDesign) -> dict[str, VerificationItem]:
    calc = mechanical_calculate(design)
    sf = calc["shaft_yield_safety_factor"]
    if sf is None:
        strength_item = VerificationItem(
            state=VerificationState.UNKNOWN,
            summary="Yield safety factor is unknown because no ductile material yield strength is selected.",
            evidence=[f"Shaft von Mises stress = {calc['shaft_von_mises_stress_MPa']:.2f} MPa."],
        )
    elif sf >= 1.5:
        strength_item = VerificationItem(
            state=VerificationState.PASSED,
            summary=f"Static shaft von Mises safety factor {sf:.2f} >= 1.50 against {calc['material_name']} yield strength.",
            evidence=[f"von Mises = {calc['shaft_von_mises_stress_MPa']:.2f} MPa; torsion = {calc['shaft_torsional_stress_MPa']:.2f} MPa; bending = {calc['shaft_bending_stress_MPa']:.2f} MPa."],
        )
    else:
        strength_item = VerificationItem(
            state=VerificationState.FAILED,
            summary=f"Static shaft von Mises safety factor {sf:.2f} < 1.50 threshold.",
            evidence=[f"von Mises = {calc['shaft_von_mises_stress_MPa']:.2f} MPa exceeds safe static margin for {calc['material_name']}."],
        )

    l10 = calc["bearing_l10_life_hours"]
    bearing_item = (
        VerificationItem(
            state=VerificationState.PASSED if l10 >= 5000.0 else VerificationState.WARNING,
            summary=f"ISO 281 basic bearing L10 life = {l10:.0f} hours at {design.requirements.speed_rpm:.0f} rpm.",
            evidence=[f"Radial reaction per bearing = {calc['bearing_reaction_kN']:.3f} kN; C = {design.requirements.bearing_dynamic_load_C_kN:.2f} kN."],
        )
        if l10 is not None
        else VerificationItem(
            state=VerificationState.UNKNOWN,
            summary="Bearing L10 life requires dynamic load rating C (kN) and nonzero radial load.",
        )
    )

    return {
        "overall": VerificationItem(
            state=strength_item.state if strength_item.state == VerificationState.FAILED else VerificationState.PARTIAL,
            summary="Parametric mechanical support assembly with static shaft stress, fastener shear, and ISO 281 bearing life checks; fatigue and FEA are excluded.",
            evidence=strength_item.evidence + bearing_item.evidence,
        ),
        "shaft_static_strength": strength_item,
        "bearing_life": bearing_item,
        "fatigue_and_fea": VerificationItem(
            state=VerificationState.UNTESTED,
            summary="Dynamic fatigue endurance, stress concentration (K_t), and FEA deflection are not implemented.",
        ),
    }


def apply_mechanical_edit(design: MechanicalDesign, updates: dict[str, Any]) -> MechanicalDesign:
    req_data = design.requirements.model_dump()
    edits = dict(updates)
    material_id = edits.pop("material_id", design.material_id)
    for k, v in edits.items():
        if v is not None and k in req_data:
            req_data[k] = v
    new_req = MechanicalRequirements.model_validate(req_data)
    history = list(design.history)
    history.append({
        "revision": design.revision,
        "changed_at": design.updated_at,
        "changes": {k: v for k, v in edits.items() if v is not None},
        "design": design.model_dump(mode="json", exclude={"history"}),
    })
    return MechanicalDesign(
        id=design.id,
        revision=design.revision + 1,
        material_id=material_id,
        requirements=new_req,
        assumptions=list(design.assumptions),
        components=list(design.components),
        accessories=list(design.accessories),
        relationships=list(design.relationships),
        status=dict(design.status),
        source_prompt=design.source_prompt,
        history=history,
        parameter_sources={**design.parameter_sources, **{key: "user-provided" for key, value in edits.items() if value is not None and key in req_data}},
    )
