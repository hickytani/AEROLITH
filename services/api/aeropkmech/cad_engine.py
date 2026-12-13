"""Reusable parametric CAD engine: typed parameters, feature builders, assembly constraints, and OCCT validation."""
from __future__ import annotations

import math
from typing import Any, Literal

import cadquery as cq
from pydantic import BaseModel, ConfigDict, Field


class GeometricParameter(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str
    value: float
    unit: str = "mm"
    minimum: float | None = None
    maximum: float | None = None
    description: str = ""


class CoordinateFrame(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str
    origin_mm: tuple[float, float, float] = (0.0, 0.0, 0.0)
    x_axis: tuple[float, float, float] = (1.0, 0.0, 0.0)
    z_axis: tuple[float, float, float] = (0.0, 0.0, 1.0)


class AssemblyConstraint(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str
    kind: Literal["coaxial", "planar_mate", "gear_mesh", "bolted_joint", "clearance"]
    parent_id: str
    child_id: str
    reference_feature: str
    nominal_value: float | None = None
    unit: str | None = None
    status: str = "SATISFIED"
    notes: str = ""


class SolidValidationResult(BaseModel):
    model_config = ConfigDict(extra="forbid")
    component_id: str
    is_valid: bool
    has_positive_volume: bool
    volume_mm3: float
    bbox_min_mm: tuple[float, float, float]
    bbox_max_mm: tuple[float, float, float]
    dimensions_mm: tuple[float, float, float]
    solid_count: int = 0
    expected_solid_count: int | None = None
    finite_bounds: bool = False
    issues: list[str] = Field(default_factory=list)


class IntersectionCheckResult(BaseModel):
    model_config = ConfigDict(extra="forbid")
    component_a: str
    component_b: str
    bbox_overlaps: bool
    intersection_volume_mm3: float | None = None
    expected_contact: bool = False
    status: Literal["CLEAR", "EXPECTED_MATE", "INTERFERENCE", "NOT_EVALUATED"]
    notes: str = ""


class GearMeshValidationResult(BaseModel):
    model_config = ConfigDict(extra="forbid")
    nominal_center_distance_mm: float
    actual_center_distance_mm: float
    center_distance_error_mm: float
    pressure_angle_deg: float
    transverse_contact_ratio: float
    pinion_undercut_risk: bool
    gear_undercut_risk: bool
    min_teeth_no_undercut: float
    mesh_interference_volume_mm3: float | None = None
    status: Literal["PASSED", "WARNING", "FAILED"]
    notes: list[str] = Field(default_factory=list)


class CADValidationReport(BaseModel):
    model_config = ConfigDict(extra="forbid")
    family_id: str
    revision: int
    overall_valid: bool
    solids: list[SolidValidationResult]
    intersections: list[IntersectionCheckResult] = Field(default_factory=list)
    gear_mesh: GearMeshValidationResult | None = None
    issues: list[str] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Reusable Feature-Based CadQuery Geometry Builders
# ---------------------------------------------------------------------------


def chamfered_plate_with_holes(
    length_mm: float,
    width_mm: float,
    thickness_mm: float,
    hole_positions_xy: list[tuple[float, float]],
    hole_diameter_mm: float,
    corner_chamfer_mm: float = 2.0,
    extra_hole_groups: list[tuple[list[tuple[float, float]], float]] | None = None,
) -> cq.Workplane:
    """Build a rectangular mounting plate with corner chamfers and drilled bolt holes."""
    plate = (
        cq.Workplane("XY")
        .box(length_mm, width_mm, thickness_mm)
        .translate((0.0, 0.0, thickness_mm / 2.0))
    )
    safe_chamfer = min(corner_chamfer_mm, thickness_mm * 0.25, width_mm * 0.1)
    if safe_chamfer >= 0.4:
        try:
            plate = plate.edges("|Z").chamfer(safe_chamfer)
        except Exception:
            pass
    if hole_positions_xy and hole_diameter_mm > 0:
        plate = (
            plate.faces(">Z")
            .workplane()
            .pushPoints(hole_positions_xy)
            .hole(hole_diameter_mm)
        )
    if extra_hole_groups:
        for pts, dia in extra_hole_groups:
            if pts and dia > 0:
                plate = plate.faces(">Z").workplane().pushPoints(pts).hole(dia)
    return plate


def pillow_block_housing(
    shaft_diameter_mm: float,
    housing_center_height_mm: float,
    housing_width_mm: float,
    baseplate_thickness_mm: float,
    fastener_diameter_mm: float,
    x_pos_mm: float,
) -> cq.Workplane:
    """Build a flanged pillow-block bearing housing seated on the baseplate top face."""
    bore_r = shaft_diameter_mm / 2.0
    outer_r = max(shaft_diameter_mm * 0.85, bore_r + 8.0)
    foot_length = outer_r * 2.8
    foot_thick = max(6.0, housing_center_height_mm * 0.22)

    # Base mounting foot
    foot = (
        cq.Workplane("XY")
        .box(housing_width_mm, foot_length, foot_thick)
        .translate((0.0, 0.0, foot_thick / 2.0))
    )
    # Vertical bearing pedestal
    pedestal_w = outer_r * 1.9
    pedestal = (
        cq.Workplane("XY")
        .box(housing_width_mm, pedestal_w, housing_center_height_mm)
        .translate((0.0, 0.0, housing_center_height_mm / 2.0))
    )
    # Cylindrical bearing boss along X
    boss = (
        cq.Workplane("YZ")
        .circle(outer_r)
        .extrude(housing_width_mm / 2.0, both=True)
        .translate((0.0, 0.0, housing_center_height_mm))
    )
    combined = foot.val().fuse(pedestal.val()).fuse(boss.val())
    housing = cq.Workplane("XY").newObject([combined])

    # Bearing bore along X
    bore_cutter = (
        cq.Workplane("YZ")
        .circle(bore_r)
        .extrude(housing_width_mm / 2.0 + 2.0, both=True)
        .translate((0.0, 0.0, housing_center_height_mm))
    )
    housing = cq.Workplane("XY").newObject([housing.val().cut(bore_cutter.val())])

    # Two mounting bolt holes in the foot ears
    ear_y = foot_length * 0.37
    bolt_hole_d = fastener_diameter_mm + 1.0
    if foot_length / 2.0 - ear_y > bolt_hole_d * 0.6:
        for sy in (-ear_y, ear_y):
            hole_cutter = (
                cq.Workplane("XY")
                .circle(bolt_hole_d / 2.0)
                .extrude(foot_thick + 4.0)
                .translate((0.0, sy, -2.0))
            )
            housing = cq.Workplane("XY").newObject([housing.val().cut(hole_cutter.val())])

    return housing.translate((x_pos_mm, 0.0, baseplate_thickness_mm))


def stepped_shaft_with_keyway(
    shaft_diameter_mm: float,
    shaft_length_mm: float,
    center_z_mm: float,
    coupling_length_mm: float = 40.0,
    keyway_width_mm: float | None = None,
    keyway_depth_mm: float | None = None,
) -> cq.Workplane:
    """Build a stepped drive shaft along X with a central collar and DIN 6885 keyway at +X coupling end."""
    r_main = shaft_diameter_mm / 2.0
    r_collar = r_main * 1.18
    collar_len = max(16.0, shaft_length_mm * 0.25)

    # Main journal cylinder along X centered at origin
    main_cyl = (
        cq.Workplane("YZ")
        .circle(r_main)
        .extrude(shaft_length_mm / 2.0, both=True)
    )
    # Central shoulder collar
    collar = (
        cq.Workplane("YZ")
        .circle(r_collar)
        .extrude(collar_len / 2.0, both=True)
    )
    shaft_shape = main_cyl.val().fuse(collar.val())

    # Keyway slot at +X coupling end
    kw_w = keyway_width_mm if keyway_width_mm is not None else max(4.0, round(shaft_diameter_mm * 0.25, 1))
    kw_d = keyway_depth_mm if keyway_depth_mm is not None else max(2.0, round(shaft_diameter_mm * 0.12, 1))
    kw_len = min(coupling_length_mm * 0.9, shaft_length_mm * 0.25)
    if kw_w < shaft_diameter_mm * 0.8 and kw_d < r_main * 0.6 and kw_len > 4.0:
        kw_x_start = shaft_length_mm / 2.0 - kw_len - 2.0
        key_cutter = (
            cq.Workplane("YZ")
            .workplane(offset=kw_x_start)
            .center(0.0, r_main)
            .rect(kw_w, kw_d * 2.0)
            .extrude(kw_len)
        )
        shaft_shape = shaft_shape.cut(key_cutter.val())

    return cq.Workplane("XY").newObject([shaft_shape]).translate((0.0, 0.0, center_z_mm))


def flanged_coupling(
    outer_diameter_mm: float,
    coupling_length_mm: float,
    bore_diameter_mm: float,
    x_pos_mm: float,
    center_z_mm: float,
    bolt_count: int = 4,
) -> cq.Workplane:
    """Build a flanged shaft coupling with hub boss, flange collar, bore, and bolt circle."""
    r_outer = outer_diameter_mm / 2.0
    r_bore = bore_diameter_mm / 2.0
    r_hub = min(r_outer * 0.68, max(r_bore + 6.0, r_outer * 0.55))
    flange_thick = max(6.0, coupling_length_mm * 0.35)
    hub_len = coupling_length_mm - flange_thick

    flange = (
        cq.Workplane("YZ")
        .circle(r_outer)
        .extrude(flange_thick)
        .translate((-coupling_length_mm / 2.0, 0.0, 0.0))
    )
    hub = (
        cq.Workplane("YZ")
        .circle(r_hub)
        .extrude(hub_len)
        .translate((-coupling_length_mm / 2.0 + flange_thick, 0.0, 0.0))
    )
    body = flange.val().fuse(hub.val())

    # Central bore
    bore_cutter = (
        cq.Workplane("YZ")
        .circle(r_bore)
        .extrude(coupling_length_mm + 4.0)
        .translate((-coupling_length_mm / 2.0 - 2.0, 0.0, 0.0))
    )
    body = body.cut(bore_cutter.val())

    # Bolt circle holes in flange when radial clearance permits
    bolt_r_circle = (r_outer + r_hub) / 2.0
    bolt_d = max(3.5, min(8.0, (r_outer - r_hub) * 0.45))
    if (r_outer - r_hub) > bolt_d * 1.4 and bolt_count >= 3:
        for i in range(bolt_count):
            ang = 2.0 * math.pi * i / bolt_count
            by = bolt_r_circle * math.cos(ang)
            bz = bolt_r_circle * math.sin(ang)
            bc = (
                cq.Workplane("YZ")
                .center(by, bz)
                .circle(bolt_d / 2.0)
                .extrude(flange_thick + 4.0)
                .translate((-coupling_length_mm / 2.0 - 2.0, 0.0, 0.0))
            )
            body = body.cut(bc.val())

    return cq.Workplane("XY").newObject([body]).translate((x_pos_mm, 0.0, center_z_mm))


def hex_fastener(
    shank_diameter_mm: float,
    shank_length_mm: float,
    x_mm: float,
    y_mm: float,
    seat_z_mm: float,
) -> cq.Workplane:
    """Build a hex-head bolt with washer seated at seat_z_mm (shank pointing -Z)."""
    head_af = shank_diameter_mm * 1.6
    head_h = max(3.0, shank_diameter_mm * 0.65)
    washer_d = shank_diameter_mm * 2.0
    washer_h = max(1.2, shank_diameter_mm * 0.18)

    shank = (
        cq.Workplane("XY")
        .circle(shank_diameter_mm / 2.0)
        .extrude(-shank_length_mm)
    )
    washer = (
        cq.Workplane("XY")
        .circle(washer_d / 2.0)
        .extrude(washer_h)
    )
    head = (
        cq.Workplane("XY")
        .workplane(offset=washer_h)
        .polygon(6, head_af / math.cos(math.pi / 6.0))
        .extrude(head_h)
    )
    bolt = shank.val().fuse(washer.val()).fuse(head.val())
    return cq.Workplane("XY").newObject([bolt]).translate((x_mm, y_mm, seat_z_mm))


def gusseted_bracket(
    base_length_mm: float,
    wall_height_mm: float,
    width_mm: float,
    thickness_mm: float,
    hole_diameter_mm: float = 8.0,
) -> cq.Workplane:
    """Build an L-bracket with a triangular stiffening gusset and mounting holes."""
    base = (
        cq.Workplane("XY")
        .box(base_length_mm, width_mm, thickness_mm)
        .translate((base_length_mm / 2.0, 0.0, thickness_mm / 2.0))
    )
    wall = (
        cq.Workplane("XY")
        .box(thickness_mm, width_mm, wall_height_mm)
        .translate((thickness_mm / 2.0, 0.0, wall_height_mm / 2.0))
    )
    gusset = (
        cq.Workplane("XZ")
        .polyline([
            (thickness_mm, thickness_mm),
            (base_length_mm * 0.75, thickness_mm),
            (thickness_mm, wall_height_mm * 0.75),
        ])
        .close()
        .extrude(max(4.0, thickness_mm * 0.8), both=True)
    )
    combined = base.val().fuse(wall.val()).fuse(gusset.val())
    bracket = cq.Workplane("XY").newObject([combined])
    if hole_diameter_mm > 0 and base_length_mm > thickness_mm + hole_diameter_mm * 2.0:
        hole_x = base_length_mm * 0.7
        hole_y = width_mm * 0.28
        bracket = (
            bracket.faces(">Z")
            .workplane()
            .pushPoints([(hole_x, -hole_y), (hole_x, hole_y)])
            .hole(hole_diameter_mm)
        )
    return bracket


def brake_rotor_disc(
    outer_diameter_mm: float,
    thickness_mm: float = 24.0,
    inner_hat_diameter_mm: float = 140.0,
    bore_diameter_mm: float = 65.0,
) -> cq.Workplane:
    """Build a vehicle disc-brake rotor oriented on the XZ wheel plane (axis along Y)."""
    r_out = outer_diameter_mm / 2.0
    r_hat = min(r_out * 0.65, inner_hat_diameter_mm / 2.0)
    r_bore = min(r_hat * 0.75, bore_diameter_mm / 2.0)
    disc = (
        cq.Workplane("XZ")
        .circle(r_out)
        .circle(r_bore)
        .extrude(thickness_mm / 2.0, both=True)
    )
    hat = (
        cq.Workplane("XZ")
        .circle(r_hat)
        .circle(r_bore)
        .extrude(thickness_mm * 0.85, both=True)
    )
    return cq.Workplane("XY").newObject([disc.val().fuse(hat.val())])


# ---------------------------------------------------------------------------
# OCCT Geometry & Assembly Validation
# ---------------------------------------------------------------------------


def validate_solid(
    solid: cq.Workplane, component_id: str, expected_solid_count: int | None = 1
) -> SolidValidationResult:
    """Validate a single OCCT solid for topological validity, volume, and non-degeneracy."""
    issues: list[str] = []
    try:
        if solid is None:
            raise ValueError("Builder returned null geometry.")
        shape = solid.val()
        if shape is None or shape.isNull():
            raise ValueError("Builder returned a null OCCT shape.")
        solid_count = len(shape.Solids())
        is_valid = bool(shape.isValid())
        vol = float(shape.Volume())
        bb = shape.BoundingBox()
        bmin = (round(bb.xmin, 3), round(bb.ymin, 3), round(bb.zmin, 3))
        bmax = (round(bb.xmax, 3), round(bb.ymax, 3), round(bb.zmax, 3))
        dims = (round(bb.xlen, 3), round(bb.ylen, 3), round(bb.zlen, 3))
        raw_bounds = (bb.xmin, bb.ymin, bb.zmin, bb.xmax, bb.ymax, bb.zmax)
        finite_bounds = all(math.isfinite(float(v)) for v in raw_bounds)
    except Exception as exc:
        return SolidValidationResult(
            component_id=component_id,
            is_valid=False,
            has_positive_volume=False,
            volume_mm3=0.0,
            bbox_min_mm=(0.0, 0.0, 0.0),
            bbox_max_mm=(0.0, 0.0, 0.0),
            dimensions_mm=(0.0, 0.0, 0.0),
            solid_count=0,
            expected_solid_count=expected_solid_count,
            finite_bounds=False,
            issues=[f"Solid evaluation error: {exc}"],
        )

    has_pos_vol = math.isfinite(vol) and vol > 1e-3
    if not is_valid:
        issues.append("OCCT BRep isValid() returned False.")
    if not has_pos_vol:
        issues.append(f"Degenerate or non-positive solid volume ({vol}).")
    if any(not math.isfinite(v) or v <= 0 for v in dims):
        issues.append(f"Degenerate bounding box dimensions: {dims}.")
    if not finite_bounds:
        issues.append("Bounding box contains non-finite dimensions.")
    if expected_solid_count is not None and solid_count != expected_solid_count:
        issues.append(f"Expected {expected_solid_count} solid(s), found {solid_count}.")

    return SolidValidationResult(
        component_id=component_id,
        is_valid=is_valid,
        has_positive_volume=has_pos_vol,
        volume_mm3=round(vol, 3) if math.isfinite(vol) else 0.0,
        bbox_min_mm=bmin,
        bbox_max_mm=bmax,
        dimensions_mm=dims,
        solid_count=solid_count,
        expected_solid_count=expected_solid_count,
        finite_bounds=finite_bounds,
        issues=issues,
    )


def validate_export_round_trip(path: Any, export_format: Literal["step", "stl"], expected_shape: Any) -> dict[str, Any]:
    """Reopen an exported CAD file with OCCT and compare its measurable geometry."""
    from pathlib import Path
    from OCP.StlAPI import StlAPI_Reader
    from OCP.TopoDS import TopoDS_Shape

    target = Path(path)
    if not target.is_file() or target.stat().st_size == 0:
        raise ValueError(f"{export_format.upper()} export is missing or empty.")
    expected = expected_shape.val() if isinstance(expected_shape, cq.Workplane) else expected_shape
    if expected is None or expected.isNull():
        raise ValueError("Expected export geometry is null.")
    expected_bb = expected.BoundingBox()
    if export_format == "step":
        reopened = cq.importers.importStep(str(target)).val()
        if reopened is None or reopened.isNull() or not reopened.isValid():
            raise ValueError("Reopened STEP geometry is null or invalid according to OCCT.")
        actual_count = len(reopened.Solids())
        expected_count = len(expected.Solids())
        if actual_count != expected_count:
            raise ValueError(f"STEP solid count mismatch: expected {expected_count}, found {actual_count}.")
        actual_bb = reopened.BoundingBox()
        geometry_count = actual_count
    elif export_format == "stl":
        reopened = TopoDS_Shape()
        reader = StlAPI_Reader()
        if not reader.Read(reopened, str(target)) or reopened.IsNull():
            raise ValueError("OCCT could not reopen the STL mesh.")
        actual_bb = cq.Shape.cast(reopened).BoundingBox()
        geometry_count = len(cq.Shape.cast(reopened).Faces())
        if geometry_count == 0:
            raise ValueError("Reopened STL contains no mesh faces.")
        actual_count = geometry_count
        expected_count = len(expected.Solids())
    else:
        raise ValueError(f"Unsupported export format: {export_format}.")
    expected_dims = (expected_bb.xlen, expected_bb.ylen, expected_bb.zlen)
    actual_dims = (actual_bb.xlen, actual_bb.ylen, actual_bb.zlen)
    expected_min = (expected_bb.xmin, expected_bb.ymin, expected_bb.zmin)
    actual_min = (actual_bb.xmin, actual_bb.ymin, actual_bb.zmin)
    expected_max = (expected_bb.xmax, expected_bb.ymax, expected_bb.zmax)
    actual_max = (actual_bb.xmax, actual_bb.ymax, actual_bb.zmax)
    if any(not math.isfinite(float(value)) or value <= 0 for value in actual_dims):
        raise ValueError("Reopened export has non-finite or degenerate dimensions.")
    # OCCT STEP transfer and vehicle tessellation can canonicalize periodic-face
    # extrema. A 1 mm absolute envelope tolerance is small compared with these
    # designs and still detects stale geometry or placement drift.
    tolerance = 1.0
    if any(abs(float(a) - float(e)) > tolerance for actual, expected_values in ((actual_dims, expected_dims), (actual_min, expected_min), (actual_max, expected_max)) for a, e in zip(actual, expected_values)):
        deltas = {
            "dimensions_mm": [round(float(a) - float(e), 6) for a, e in zip(actual_dims, expected_dims)],
            "minimum_mm": [round(float(a) - float(e), 6) for a, e in zip(actual_min, expected_min)],
            "maximum_mm": [round(float(a) - float(e), 6) for a, e in zip(actual_max, expected_max)],
        }
        raise ValueError(f"{export_format.upper()} bounds mismatch: delta_mm={deltas} (allowed {tolerance} mm).")
    return {
        "format": export_format.upper(),
        "valid": True,
        "file_size_bytes": target.stat().st_size,
        "geometry_count": actual_count,
        "geometry_count_kind": "solids" if export_format == "step" else "triangular_faces",
        "expected_solid_count": expected_count,
        "dimensions_mm": [round(float(v), 3) for v in actual_dims],
        "bounds_tolerance_mm": tolerance,
        "reopened_by": "Open CASCADE",
    }


def _bboxes_overlap(
    a_min: tuple[float, float, float],
    a_max: tuple[float, float, float],
    b_min: tuple[float, float, float],
    b_max: tuple[float, float, float],
    tol: float = 0.05,
) -> bool:
    return all(
        a_max[i] > b_min[i] + tol and b_max[i] > a_min[i] + tol
        for i in range(3)
    )


def validate_assembly_intersections(
    solids: dict[str, cq.Workplane],
    expected_mating_pairs: set[frozenset[str]] | None = None,
    run_boolean_on_overlap: bool = True,
) -> list[IntersectionCheckResult]:
    """Check bounding-box overlaps and optional boolean interference between assembly solids."""
    expected = expected_mating_pairs or set()
    names = sorted(solids.keys())
    bboxes: dict[str, tuple[tuple[float, float, float], tuple[float, float, float]]] = {}
    for name in names:
        bb = solids[name].val().BoundingBox()
        bboxes[name] = ((bb.xmin, bb.ymin, bb.zmin), (bb.xmax, bb.ymax, bb.zmax))

    results: list[IntersectionCheckResult] = []
    for i, a in enumerate(names):
        for b in names[i + 1 :]:
            a_min, a_max = bboxes[a]
            b_min, b_max = bboxes[b]
            overlaps = _bboxes_overlap(a_min, a_max, b_min, b_max)
            is_mate = frozenset({a, b}) in expected
            if not overlaps:
                continue
            inter_vol: float | None = None
            if run_boolean_on_overlap and not is_mate:
                try:
                    common = solids[a].val().intersect(solids[b].val())
                    inter_vol = round(float(common.Volume()), 4)
                except Exception:
                    inter_vol = None
            if is_mate:
                status: Literal["CLEAR", "EXPECTED_MATE", "INTERFERENCE", "NOT_EVALUATED"] = "EXPECTED_MATE"
                note = "Mating/coaxial component pair; bounding-box overlap is expected."
            elif inter_vol is not None and inter_vol > 0.5:
                status = "INTERFERENCE"
                note = f"Boolean intersection volume = {inter_vol:.2f} mm^3 between non-mating solids."
            elif inter_vol is not None:
                status = "CLEAR"
                note = "Bounding boxes overlap, but boolean solid intersection is negligible (<= 0.5 mm^3)."
            else:
                status = "NOT_EVALUATED"
                note = "Bounding boxes overlap; boolean intersection could not be evaluated."
            results.append(
                IntersectionCheckResult(
                    component_a=a,
                    component_b=b,
                    bbox_overlaps=True,
                    intersection_volume_mm3=inter_vol,
                    expected_contact=is_mate,
                    status=status,
                    notes=note,
                )
            )
    return results


def validate_gear_mesh(
    pinion_teeth: int,
    gear_teeth: int,
    module_mm: float,
    pressure_angle_deg: float,
    center_distance_mm: float,
    pinion_solid: cq.Workplane | None = None,
    gear_solid: cq.Workplane | None = None,
) -> GearMeshValidationResult:
    """Verify nominal gear mesh conditions, undercut risk, contact ratio, and optional solid clearance."""
    nominal_cd = module_mm * (pinion_teeth + gear_teeth) / 2.0
    cd_err = abs(center_distance_mm - nominal_cd)
    alpha = math.radians(pressure_angle_deg)
    min_teeth = 2.0 / (math.sin(alpha) ** 2)
    p_undercut = pinion_teeth < min_teeth
    g_undercut = gear_teeth < min_teeth

    # Transverse contact ratio for standard full-depth external spur gears (addendum = 1.0 * m)
    rp1 = module_mm * pinion_teeth / 2.0
    rp2 = module_mm * gear_teeth / 2.0
    ra1 = rp1 + module_mm
    ra2 = rp2 + module_mm
    rb1 = rp1 * math.cos(alpha)
    rb2 = rp2 * math.cos(alpha)
    pb = math.pi * module_mm * math.cos(alpha)
    path_of_contact = (
        math.sqrt(max(0.0, ra1 ** 2 - rb1 ** 2))
        + math.sqrt(max(0.0, ra2 ** 2 - rb2 ** 2))
        - nominal_cd * math.sin(alpha)
    )
    contact_ratio = max(0.0, path_of_contact / pb) if pb > 0 else 0.0

    mesh_inter_vol: float | None = None
    if pinion_solid is not None and gear_solid is not None:
        try:
            common = pinion_solid.val().intersect(gear_solid.val())
            mesh_inter_vol = round(float(common.Volume()), 4)
        except Exception:
            mesh_inter_vol = None

    notes: list[str] = []
    status: Literal["PASSED", "WARNING", "FAILED"] = "PASSED"
    if cd_err > 0.05:
        status = "FAILED"
        notes.append(f"Center distance mismatch: {center_distance_mm:.3f} vs nominal {nominal_cd:.3f} mm.")
    if p_undercut:
        status = "WARNING" if status == "PASSED" else status
        notes.append(f"Pinion teeth ({pinion_teeth}) < standard undercut limit ({min_teeth:.1f} at {pressure_angle_deg} deg).")
    if g_undercut:
        status = "WARNING" if status == "PASSED" else status
        notes.append(f"Driven gear teeth ({gear_teeth}) < standard undercut limit ({min_teeth:.1f} at {pressure_angle_deg} deg).")
    if contact_ratio < 1.2:
        status = "WARNING" if status == "PASSED" else status
        notes.append(f"Low transverse contact ratio ({contact_ratio:.2f} < 1.20).")
    if mesh_inter_vol is not None and mesh_inter_vol > 1.0:
        status = "WARNING" if status == "PASSED" else status
        notes.append(f"Nominal zero-backlash solid overlap at mesh = {mesh_inter_vol:.2f} mm^3.")
    if not notes:
        notes.append("Nominal center distance, contact ratio >= 1.2, and no standard undercut risk.")

    return GearMeshValidationResult(
        nominal_center_distance_mm=round(nominal_cd, 4),
        actual_center_distance_mm=round(center_distance_mm, 4),
        center_distance_error_mm=round(cd_err, 4),
        pressure_angle_deg=pressure_angle_deg,
        transverse_contact_ratio=round(contact_ratio, 3),
        pinion_undercut_risk=p_undercut,
        gear_undercut_risk=g_undercut,
        min_teeth_no_undercut=round(min_teeth, 2),
        mesh_interference_volume_mm3=mesh_inter_vol,
        status=status,
        notes=notes,
    )


def compute_affected_components(
    dependency_map: dict[str, set[str]],
    changed_parameters: list[str] | set[str],
) -> list[str]:
    """Deterministically resolve which CAD components require regeneration for changed parameters."""
    affected: set[str] = set()
    for param in changed_parameters:
        affected.update(dependency_map.get(param, set()))
    return sorted(affected)
