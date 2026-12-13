"""Revision-bound reference drawing for the supported educational gear pair."""
from __future__ import annotations

import json
from io import BytesIO

from reportlab.lib import colors
from reportlab.lib.pagesizes import landscape, letter
from reportlab.pdfgen import canvas

from .domain import Design
from .engineering import derive

GEAR_DRAWING_VERSION = "gear-reference-drawing-0.3"
MECHANICAL_DRAWING_VERSION = "mechanical-assembly-envelope-0.1"


def _arrow(c: canvas.Canvas, x: float, y: float, direction: int) -> None:
    c.line(x, y, x + direction * 5, y + 2)
    c.line(x, y, x + direction * 5, y - 2)


def _horizontal_dimension(c: canvas.Canvas, x1: float, x2: float, y: float, label: str) -> None:
    c.setStrokeColor(colors.HexColor("#536675"))
    c.setLineWidth(0.55)
    c.line(x1, y, x2, y)
    _arrow(c, x1, y, 1)
    _arrow(c, x2, y, -1)
    c.setFillColor(colors.HexColor("#243746"))
    c.setFont("Helvetica", 8)
    c.drawCentredString((x1 + x2) / 2, y + 4, label)


def gear_pair_reference_pdf(design: Design) -> bytes:
    """Create a two-view, dimensioned reference sheet, explicitly not a shop drawing."""
    d = derive(design)
    pinion, gear = design.components
    buffer = BytesIO()
    page_w, page_h = landscape(letter)
    c = canvas.Canvas(buffer, pagesize=(page_w, page_h), pageCompression=0)
    c.setTitle(f"{GEAR_DRAWING_VERSION} · Gear pair reference drawing {design.id} revision {design.revision}")
    c.setAuthor("AeroPKmech Studio")
    parameter_trace = {
        key: {
            "id": record.id,
            "value": record.quantity.value,
            "unit": record.quantity.canonical_unit,
            "source": record.quantity.source,
            "evidence": record.quantity.evidence,
            "source_parameter_ids": record.source_parameter_ids,
        }
        for key, record in sorted(design.parameter_records.items())
    }
    trace_metadata = {
        "project_id": design.id,
        "family_id": design.family,
        "family_schema_version": design.schema_version,
        "source_revision": design.revision,
        "component_ids": [component.id for component in design.components],
        "parameters": parameter_trace,
        "dimension_semantics": {
            "pitch_diameter": "calculated reference circle d = m * z",
            "addendum_diameter": "calculated nominal reference circle d_a = m * (z + 2)",
            "root_diameter": "calculated nominal reference circle d_f = m * (z - 2.5)",
            "base_diameter": "calculated involute base circle d_b = d * cos(alpha)",
            "face_width": "accepted parameter; axial envelope view",
            "bore": "illustrative assumption",
        },
        "engineering_analysis": {
            "tangential_load_N": d.get("tangential_load_N"),
            "pinion_bending_stress_MPa": d.get("pinion_bending_stress_MPa"),
            "gear_bending_stress_MPa": d.get("gear_bending_stress_MPa"),
            "pinion_lewis_form_factor": d.get("pinion_lewis_form_factor"),
            "gear_lewis_form_factor": d.get("gear_lewis_form_factor"),
        },
        "limitations": "NOT FOR MANUFACTURE; sampled involute spline with radial root connector; no contact, interference, strength, fit, tolerance, or manufacturing validation",
    }
    c.setSubject(json.dumps(trace_metadata, ensure_ascii=True, sort_keys=True, separators=(",", ":")))
    c.setKeywords(f"project:{design.id}, family:{design.family}, schema:{design.schema_version}, revision:{design.revision}, components:pinion,gear, units:mm")

    ink = colors.HexColor("#203443")
    muted = colors.HexColor("#536675")
    pitch_color = colors.HexColor("#23827d")
    root_color = colors.HexColor("#9b5448")
    base_color = colors.HexColor("#6c7d8a")
    c.setFillColor(ink)
    c.setFont("Helvetica-Bold", 17)
    c.drawString(34, page_h - 36, "SPUR GEAR PAIR — REFERENCE LAYOUT")
    c.setFont("Helvetica", 8)
    c.setFillColor(muted)
    c.drawString(34, page_h - 51, f"Project {design.id} · {design.family}@{design.schema_version} · revision {design.revision} · units: mm · drawing {GEAR_DRAWING_VERSION}")
    c.setFillColor(colors.HexColor("#8d291e"))
    c.setFont("Helvetica-Bold", 9)
    c.drawRightString(page_w - 34, page_h - 36, "NOT FOR MANUFACTURE")

    # Front view: circles are nominal references. This drawing does not show the
    # phase-dependent sampled CAD tooth silhouette.
    scale = 1.35
    center_y = 337.0
    left_x = 185.0
    right_x = left_x + d["center_distance_mm"] * scale
    c.setLineWidth(0.9)
    for center_x, component, od_key, pd_key, bd_key in (
        (left_x, pinion, "pinion_outer_diameter_mm", "pinion_pitch_diameter_mm", "pinion_base_diameter_mm"),
        (right_x, gear, "gear_outer_diameter_mm", "gear_pitch_diameter_mm", "gear_base_diameter_mm"),
    ):
        outer_r = d[od_key] * scale / 2
        pitch_r = d[pd_key] * scale / 2
        base_r = d[bd_key] * scale / 2
        root_r = design.requirements.module_mm * (component.teeth - 2.5) * scale / 2
        bore_r = d["bore_diameter_mm"] * scale / 2

        # Outer / Addendum circle
        c.setStrokeColor(ink)
        c.setLineWidth(0.9)
        c.setDash()
        c.circle(center_x, center_y, outer_r, stroke=1, fill=0)

        # Pitch circle
        c.setStrokeColor(pitch_color)
        c.setLineWidth(0.8)
        c.setDash(4, 3)
        c.circle(center_x, center_y, pitch_r, stroke=1, fill=0)

        # Base circle
        c.setStrokeColor(base_color)
        c.setLineWidth(0.55)
        c.setDash([3, 2, 1, 2])
        c.circle(center_x, center_y, base_r, stroke=1, fill=0)

        # Root / Dedendum circle
        c.setStrokeColor(root_color)
        c.setLineWidth(0.6)
        c.setDash([1.5, 2.5])
        c.circle(center_x, center_y, root_r, stroke=1, fill=0)

        # Bore circle
        c.setDash()
        c.setStrokeColor(muted)
        c.setLineWidth(0.7)
        c.circle(center_x, center_y, bore_r, stroke=1, fill=0)

        # Center mark
        c.setStrokeColor(muted)
        c.setLineWidth(0.45)
        c.line(center_x - 4, center_y, center_x + 4, center_y)
        c.line(center_x, center_y - 4, center_x, center_y + 4)
        c.setFillColor(ink)
        c.setFont("Helvetica-Bold", 8)
        c.drawCentredString(center_x, center_y + outer_r + 12, component.name.upper())
        c.setFont("Helvetica", 7.5)
        c.setFillColor(muted)
        c.drawCentredString(center_x, center_y - outer_r - 12, f"z = {component.teeth} · d_p = {d[pd_key]:.2f} · d_a(ref) = {d[od_key]:.2f}")

    c.setStrokeColor(muted)
    c.setLineWidth(0.45)
    c.setDash(2, 2)
    c.line(left_x, center_y, right_x, center_y)
    c.setDash()
    _horizontal_dimension(c, left_x, right_x, 219, f"a = {d['center_distance_mm']:.2f} mm  (pitch-center reference)")
    c.setFillColor(ink)
    c.setFont("Helvetica-Bold", 9)
    c.drawString(70, 190, "FRONT REFERENCE VIEW")
    c.setFont("Helvetica", 8)
    c.setFillColor(muted)
    c.drawString(70, 177, "Solid: tip d_a · dashed: pitch d_p · dash-dot: base d_b · dotted: root d_f · center: assumed bore")

    # Axial envelope view: the rectangles communicate specified face width only.
    c.setFillColor(ink)
    c.setFont("Helvetica-Bold", 9)
    c.drawString(522, 448, "AXIAL ENVELOPE VIEW")
    c.setFillColor(muted)
    c.setFont("Helvetica", 8)
    c.drawString(522, 435, f"Specified face width b = {design.requirements.face_width_mm:.2f} mm")
    axial_scale = 2.0
    thickness = design.requirements.face_width_mm * axial_scale
    stress_keys = ("pinion_bending_stress_MPa", "gear_bending_stress_MPa")
    for index, (component, od_key, stress_key) in enumerate(((pinion, "pinion_outer_diameter_mm", stress_keys[0]), (gear, "gear_outer_diameter_mm", stress_keys[1]))):
        x = 545 + index * 112
        height = d[od_key] * 0.72
        y = 325 - height / 2
        c.setStrokeColor(ink)
        c.setLineWidth(0.8)
        c.rect(x, y, thickness, height, stroke=1, fill=0)

        # Bore center line
        c.setStrokeColor(muted)
        c.setLineWidth(0.4)
        c.setDash(3, 2)
        c.line(x - 6, y + height / 2, x + thickness + 6, y + height / 2)
        c.setDash()

        c.setFillColor(muted)
        c.setFont("Helvetica", 7.5)
        c.drawCentredString(x + thickness / 2, y - 13, component.name)
        c.drawCentredString(x + thickness / 2, y - 24, f"b = {design.requirements.face_width_mm:.2f} mm")
        stress_val = d.get(stress_key)
        stress_label = f"\u03c3_b \u2248 {stress_val:.1f} MPa (Lewis)" if stress_val is not None else "\u03c3_b: N/A (non-20\u00b0)"
        c.drawCentredString(x + thickness / 2, y - 35, stress_label)
        c.drawCentredString(x + thickness / 2, y - 46, "envelope only")

    c.setStrokeColor(colors.HexColor("#b8c5cd"))
    c.line(34, 155, page_w - 34, 155)
    c.setFillColor(ink)
    c.setFont("Helvetica-Bold", 8)
    c.drawString(34, 142, "BILL OF MATERIALS & COMPONENT SPECIFICATIONS")

    # Draw structured component table
    col_x = [34, 60, 145, 195, 260, 325, 390, 455, 520, 640]
    headers = ["Item", "Part Name", "Teeth", "Pitch d_p", "Tip d_a", "Root d_f", "Base d_b", "Face b", "Lewis Stress \u03c3_b"]
    c.setFont("Helvetica-Bold", 6.8)
    c.setFillColor(ink)
    for h_idx, header in enumerate(headers):
        c.drawString(col_x[h_idx], 131, header)

    c.setStrokeColor(colors.HexColor("#d5dde2"))
    c.line(34, 127, page_w - 34, 127)

    c.setFont("Helvetica", 6.8)
    c.setFillColor(muted)
    def _fmt_lewis(stress_key: str, y_key: str) -> str:
        s_val, y_val = d.get(stress_key), d.get(y_key)
        if s_val is None or y_val is None:
            return "N/A (20\u00b0 table only)"
        return f"{s_val:.2f} MPa (Y={y_val:.4f})"

    table_rows = [
        ("1", pinion.name, f"{pinion.teeth}", f"{d['pinion_pitch_diameter_mm']:.2f} mm", f"{d['pinion_outer_diameter_mm']:.2f} mm", f"{design.requirements.module_mm * (pinion.teeth - 2.5):.2f} mm", f"{d['pinion_base_diameter_mm']:.2f} mm", f"{design.requirements.face_width_mm:.2f} mm", _fmt_lewis("pinion_bending_stress_MPa", "pinion_lewis_form_factor")),
        ("2", gear.name, f"{gear.teeth}", f"{d['gear_pitch_diameter_mm']:.2f} mm", f"{d['gear_outer_diameter_mm']:.2f} mm", f"{design.requirements.module_mm * (gear.teeth - 2.5):.2f} mm", f"{d['gear_base_diameter_mm']:.2f} mm", f"{design.requirements.face_width_mm:.2f} mm", _fmt_lewis("gear_bending_stress_MPa", "gear_lewis_form_factor")),
    ]
    for row_idx, row_vals in enumerate(table_rows):
        row_y = 117 - row_idx * 11
        for val_idx, val in enumerate(row_vals):
            c.drawString(col_x[val_idx], row_y, val)

    c.line(34, 98, page_w - 34, 98)

    c.setFont("Helvetica", 7.0)
    c.setFillColor(muted)
    c.drawString(34, 88, f"Operating: Module m = {design.requirements.module_mm:.3f} mm · Ratio i = {d['gear_ratio']:.5g}:1 · Bore = {d['bore_diameter_mm']:.2f} mm (assumed) · Tangential Load F_t = {d.get('tangential_load_N', 0):.1f} N · Torque T = {design.requirements.input_torque_Nm:.3f} N\u00b7m · Speed n = {design.requirements.input_speed_rpm:.0f} rpm")
    c.setFont("Helvetica", 6.2)
    c.drawString(34, 76, "Trace IDs: " + " · ".join(f"{record.path}={record.id}" for record in design.parameter_records.values() if record.path in {"pinion_teeth", "gear_teeth", "module_mm", "face_width_mm", "pressure_angle_deg"}))
    c.setFillColor(colors.HexColor("#8d291e"))
    c.setFont("Helvetica-Bold", 7.0)
    c.drawString(34, 64, "REFERENCE ONLY. Sampled involute flanks; straight radial root connector, not a cutter trochoid. No contact, clearance, strength, fit, tolerance or manufacturing validation.")
    title_y = 23
    c.setStrokeColor(colors.HexColor("#536675"))
    c.setLineWidth(0.55)
    c.rect(34, title_y, page_w - 68, 30, stroke=1, fill=0)
    for divider in (page_w * 0.48, page_w * 0.68, page_w * 0.82):
        c.line(divider, title_y, divider, title_y + 30)
    c.setFillColor(ink)
    c.setFont("Helvetica-Bold", 7)
    c.drawString(40, title_y + 18, f"DWG AER-GEAR-{design.id[:16]}")
    c.setFont("Helvetica", 7)
    c.drawString(40, title_y + 7, "SPUR GEAR PAIR REFERENCE LAYOUT")
    c.drawString(page_w * 0.49, title_y + 18, f"REV {design.revision}")
    c.drawString(page_w * 0.49, title_y + 7, "SCALE: NTS (SCHEMATIC)")
    c.drawString(page_w * 0.69, title_y + 18, "UNITS: mm")
    c.drawString(page_w * 0.69, title_y + 7, "SHEET: 1 OF 1")
    c.drawString(page_w * 0.83, title_y + 18, "STATUS: REFERENCE")
    c.drawString(page_w * 0.83, title_y + 7, "NOT FOR MANUFACTURE")
    c.setFillColor(muted)
    c.setFont("Helvetica", 6.5)
    c.drawRightString(page_w - 34, 13, "Calculated reference circles; bore is illustrative; no tolerances or manufacturing validation.")
    c.showPage()
    c.save()
    return buffer.getvalue()


def mechanical_assembly_reference_pdf(design) -> bytes:
    """Draw labeled orthographic CAD-envelope projections for a mechanical assembly."""
    from reportlab.lib.pagesizes import A3, landscape

    from . import mechanical

    if design.family != "mechanical_assembly":
        raise ValueError("Mechanical assembly drawing requires a mechanical_assembly project.")
    solids = mechanical.mechanical_component_solids(design)
    components = {component.id: component for component in design.components}
    bounds = {}
    for component_id, workplane in solids.items():
        shape = workplane.val()
        if shape is None or shape.isNull() or not shape.isValid():
            raise ValueError(f"Component {component_id} has invalid CAD geometry.")
        bounds[component_id] = shape.BoundingBox()

    projections = (
        ("TOP VIEW (X-Y)", "xmin", "xmax", "ymin", "ymax"),
        ("FRONT VIEW (X-Z)", "xmin", "xmax", "zmin", "zmax"),
        ("END VIEW (Y-Z)", "ymin", "ymax", "zmin", "zmax"),
    )
    overall = {}
    for label, amin, amax, bmin, bmax in projections:
        overall[label] = (
            min(getattr(box, amin) for box in bounds.values()),
            max(getattr(box, amax) for box in bounds.values()),
            min(getattr(box, bmin) for box in bounds.values()),
            max(getattr(box, bmax) for box in bounds.values()),
        )

    buffer = BytesIO()
    page_w, page_h = landscape(A3)
    c = canvas.Canvas(buffer, pagesize=(page_w, page_h), pageCompression=0)
    c.setTitle(f"{MECHANICAL_DRAWING_VERSION} Mechanical assembly envelope {design.id} R{design.revision}")
    c.setAuthor("AEROLITH Engineering Studio")
    metadata = {
        "project_id": design.id,
        "family_id": design.family,
        "source_revision": design.revision,
        "units": "mm",
        "drawing_number": f"AER-MECH-{design.id[:16]}",
        "scale": "common fit scale; not a manufacturing scale",
        "projection_semantics": "Orthographic component bounding rectangles projected from current CadQuery/Open CASCADE shape bounds.",
        "dimension_semantics": "All envelope dimensions marked REF are measured from generated CAD component bounds; input parameters are retained separately.",
        "component_bounds_mm": {
            component_id: {
                "minimum": [round(box.xmin, 4), round(box.ymin, 4), round(box.zmin, 4)],
                "maximum": [round(box.xmax, 4), round(box.ymax, 4), round(box.zmax, 4)],
                "dimensions": [round(box.xlen, 4), round(box.ylen, 4), round(box.zlen, 4)],
            }
            for component_id, box in bounds.items()
        },
        "limitations": "SIMPLIFIED ASSEMBLY ENVELOPE ONLY; rectangular bounds are not component silhouettes or manufacturing details. No GD&T, tolerances, material certifications, fits, or standards compliance.",
    }
    c.setSubject(json.dumps(metadata, ensure_ascii=True, sort_keys=True, separators=(",", ":")))
    c.setKeywords(f"project:{design.id}, family:mechanical_assembly, revision:{design.revision}, units:mm, CAD-envelope")
    ink = colors.HexColor("#203443")
    muted = colors.HexColor("#536675")
    c.setFillColor(ink)
    c.setFont("Helvetica-Bold", 17)
    c.drawString(36, page_h - 38, "MECHANICAL DRIVE ASSEMBLY - CAD ENVELOPE DRAWING")
    c.setFont("Helvetica", 9)
    c.setFillColor(muted)
    c.drawString(36, page_h - 55, f"Project {design.id} | revision {design.revision} | generated from current CAD bounds | units: mm")
    c.setFillColor(colors.HexColor("#8d291e"))
    c.setFont("Helvetica-Bold", 10)
    c.drawRightString(page_w - 36, page_h - 38, "REFERENCE ONLY - NOT FOR MANUFACTURE")

    panel_width = 350.0
    panel_height = 260.0
    panel_x = (42.0, 420.0, 798.0)
    panel_bottom = 430.0
    scale = min(
        min((panel_width - 54) / max(1e-9, overall[label][1] - overall[label][0]),
            (panel_height - 56) / max(1e-9, overall[label][3] - overall[label][2]))
        for label, *_ in projections
    )
    palette = [
        colors.HexColor("#167d91"), colors.HexColor("#3a6e9a"), colors.HexColor("#6389a5"),
        colors.HexColor("#b66a31"), colors.HexColor("#8063a1"), colors.HexColor("#58666f"),
    ]
    for panel_index, (label, amin, amax, bmin, bmax) in enumerate(projections):
        x0, x1, y0, y1 = overall[label]
        center_x = panel_x[panel_index] + panel_width / 2
        center_y = panel_bottom + panel_height / 2
        c.setFillColor(ink)
        c.setFont("Helvetica-Bold", 10)
        c.drawString(panel_x[panel_index], panel_bottom + panel_height + 12, label)
        c.setStrokeColor(colors.HexColor("#d5dde2"))
        c.rect(panel_x[panel_index] - 6, panel_bottom - 8, panel_width + 12, panel_height + 40, stroke=1, fill=0)
        for component_index, component_id in enumerate(solids):
            box = bounds[component_id]
            left = center_x + (getattr(box, amin) - x0 - (x1 - x0) / 2) * scale
            right = center_x + (getattr(box, amax) - x0 - (x1 - x0) / 2) * scale
            bottom = center_y + (getattr(box, bmin) - y0 - (y1 - y0) / 2) * scale
            top = center_y + (getattr(box, bmax) - y0 - (y1 - y0) / 2) * scale
            c.setStrokeColor(palette[component_index % len(palette)])
            c.setLineWidth(1.0)
            c.rect(left, bottom, right - left, top - bottom, stroke=1, fill=0)
            if right - left > 22 and top - bottom > 14:
                c.setFillColor(palette[component_index % len(palette)])
                c.setFont("Helvetica", 6)
                c.drawCentredString((left + right) / 2, (bottom + top) / 2 - 2, str(component_index + 1))
        dimension_y = panel_bottom + 14
        c.setStrokeColor(muted)
        c.setLineWidth(0.45)
        c.line(center_x + (x0 - (x0 + x1) / 2) * scale, dimension_y,
               center_x + (x1 - (x0 + x1) / 2) * scale, dimension_y)
        c.line(center_x + (x0 - (x0 + x1) / 2) * scale, dimension_y - 3,
               center_x + (x0 - (x0 + x1) / 2) * scale, dimension_y + 3)
        c.line(center_x + (x1 - (x0 + x1) / 2) * scale, dimension_y - 3,
               center_x + (x1 - (x0 + x1) / 2) * scale, dimension_y + 3)
        c.setFont("Helvetica", 7)
        c.setFillColor(ink)
        c.drawCentredString(center_x, dimension_y - 11, f"REF {(x1 - x0):.1f} mm")
        c.setFillColor(muted)
        c.setFont("Helvetica", 6)
        c.drawCentredString(center_x, panel_bottom - 21, "Component CAD bounding envelopes; dimensions are reference only.")

    c.setFillColor(ink)
    c.setFont("Helvetica-Bold", 9)
    c.drawString(38, 375, "COMPONENT ENVELOPES (CAD-derived; X x Y x Z, reference dimensions)")
    c.setFont("Helvetica-Bold", 7)
    c.drawString(42, 359, "NO.")
    c.drawString(76, 359, "COMPONENT ID / DESCRIPTION")
    c.drawString(410, 359, "CAD BOUNDING DIMENSIONS (mm) - REF")
    c.setStrokeColor(colors.HexColor("#d5dde2"))
    c.line(38, 354, page_w - 38, 354)
    c.setFont("Helvetica", 7)
    for component_index, (component_id, box) in enumerate(bounds.items()):
        row_y = 340 - component_index * 13
        component = components[component_id]
        c.setFillColor(palette[component_index % len(palette)])
        c.drawString(44, row_y, str(component_index + 1))
        c.setFillColor(ink)
        c.drawString(76, row_y, f"{component_id} - {component.name[:44]}")
        c.drawString(410, row_y, f"{box.xlen:.1f} x {box.ylen:.1f} x {box.zlen:.1f}")

    physical_scale = scale * 25.4 / 72
    scale_text = f"1:{1 / physical_scale:.2f}" if physical_scale > 0 else "NTS"
    title_y = 30
    title_h = 56
    c.setStrokeColor(muted)
    c.rect(36, title_y, page_w - 72, title_h, stroke=1, fill=0)
    dividers = (page_w * 0.45, page_w * 0.62, page_w * 0.76, page_w * 0.88)
    for divider in dividers:
        c.line(divider, title_y, divider, title_y + title_h)
    c.setFillColor(ink)
    c.setFont("Helvetica-Bold", 7)
    c.drawString(42, title_y + 39, f"DWG {metadata['drawing_number']}")
    c.setFont("Helvetica", 7)
    c.drawString(42, title_y + 25, "MECHANICAL DRIVE ASSEMBLY")
    c.drawString(42, title_y + 11, "SIMPLIFIED ENVELOPE PROJECTIONS")
    c.drawString(page_w * 0.46, title_y + 39, f"REVISION {design.revision}")
    c.drawString(page_w * 0.46, title_y + 25, f"SCALE {scale_text} (COMMON FIT)")
    c.drawString(page_w * 0.46, title_y + 11, "UNITS mm")
    c.drawString(page_w * 0.63, title_y + 39, "SHEET 1 OF 1")
    c.drawString(page_w * 0.63, title_y + 25, "PROJECTION: ORTHOGRAPHIC")
    c.drawString(page_w * 0.63, title_y + 11, "STATUS: REFERENCE")
    c.drawString(page_w * 0.77, title_y + 39, f"TORQUE {design.requirements.transmitted_torque_Nm:.1f} N.m")
    c.drawString(page_w * 0.77, title_y + 25, f"SHAFT DIA {design.requirements.shaft_diameter_mm:.1f} mm")
    c.drawString(page_w * 0.77, title_y + 11, "INPUT PARAMETERS")
    c.setFillColor(colors.HexColor("#8d291e"))
    c.setFont("Helvetica-Bold", 7)
    c.drawString(page_w * 0.89, title_y + 39, "NOT FOR")
    c.drawString(page_w * 0.89, title_y + 25, "MANUFACTURE")
    c.setFillColor(muted)
    c.setFont("Helvetica", 6)
    c.drawString(page_w * 0.89, title_y + 11, "No GD&T / tolerances")
    c.setFont("Helvetica", 7)
    c.drawCentredString(page_w / 2, 15, f"Envelope projection only; generated from CAD bounds. Common fit scale {scale:.4f} pt/mm; no standards-compliance claim.")
    c.showPage()
    c.save()
    return buffer.getvalue()
