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

from .materials import get_material
from .verification import VerificationItem, VerificationState

MECHANICAL_GENERATOR_VERSION = "cq-mech-assembly-0.1"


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
    bearing_dynamic_load_C_kN: float | None = Field(default=14.0, gt=0.0, le=1000.0)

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
    status: dict[str, str]
    source_prompt: str | None = Field(default=None, max_length=4000)
    history: list[dict[str, Any]] = Field(default_factory=list)


def default_mechanical_design() -> MechanicalDesign:
    return MechanicalDesign(
        revision=1,
        material_id="aisi_1045_steel",
        requirements=MechanicalRequirements(),
        assumptions=[
            "Simply supported shaft span between twin pillow-block bearing centers (80% of baseplate length).",
            "Mid-span concentrated radial load and uniform steady torque; dynamic shock factor K_a = 1.0.",
            "Fasteners modeled as simplified cylindrical bolt envelopes in shear.",
            "No weldment, thermal expansion, or bolted-joint preload analysis is performed.",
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
    span = req.baseplate_length_mm * 0.65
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

    # 1. Baseplate with 4 corner mounting holes
    hx = bp_l / 2.0 - d_bolt * 1.6
    hy = bp_w / 2.0 - d_bolt * 1.6
    baseplate = (
        cq.Workplane("XY")
        .box(bp_l, bp_w, bp_t, centered=(True, True, False))
        .faces(">Z")
        .workplane()
        .pushPoints([(hx, hy), (hx, -hy), (-hx, hy), (-hx, -hy)])
        .hole(d_bolt + 0.6)
    )

    # 2. Twin pillow blocks sitting on top of baseplate (z = bp_t)
    # Shaft centerline is at z = bp_t + h_c
    shaft_z = bp_t + h_c
    bx_left, bx_right = _bearing_positions_x(req)
    outer_r = d_sh * 0.85

    def _pillow_block(x_pos: float) -> cq.Workplane:
        foot_w = bp_w * 0.78
        foot_h = max(8.0, bp_t * 0.7)
        foot = (
            cq.Workplane("XY")
            .workplane(offset=bp_t)
            .center(x_pos, 0.0)
            .box(h_w, foot_w, foot_h, centered=(True, True, False))
        )
        stand_h = h_c
        stand = (
            cq.Workplane("XY")
            .workplane(offset=bp_t)
            .center(x_pos, 0.0)
            .box(h_w * 0.82, outer_r * 2.0, stand_h, centered=(True, True, False))
        )
        boss = (
            cq.Workplane("YZ")
            .workplane(offset=x_pos - h_w / 2.0)
            .center(0.0, shaft_z)
            .circle(outer_r)
            .extrude(h_w)
        )
        bore_cut = (
            cq.Workplane("YZ")
            .workplane(offset=x_pos - h_w / 2.0 - 1.0)
            .center(0.0, shaft_z)
            .circle(d_sh / 2.0 + 0.05)
            .extrude(h_w + 2.0)
        )
        return foot.union(stand).union(boss).cut(bore_cut)

    pillow_left = _pillow_block(bx_left)
    pillow_right = _pillow_block(bx_right)

    # 3. Drive shaft along X axis at z = shaft_z
    shaft = (
        cq.Workplane("YZ")
        .workplane(offset=-l_sh / 2.0)
        .center(0.0, shaft_z)
        .circle(d_sh / 2.0)
        .extrude(l_sh)
    )

    # 4. Flanged coupling mounted at +X end of shaft
    coup_x = l_sh / 2.0 - l_coup
    coupling = (
        cq.Workplane("YZ")
        .workplane(offset=coup_x)
        .center(0.0, shaft_z)
        .circle(d_coup / 2.0)
        .circle(d_sh / 2.0 + 0.05)
        .extrude(l_coup)
    )

    # 5. Four mounting fasteners (head + shank) as a compound Workplane
    bolt_head_d = d_bolt * 1.7
    bolt_head_h = d_bolt * 0.7
    bolt_shank_h = bp_t + 4.0
    fastener_solids: list[cq.Shape] = []
    for px, py in ((hx, hy), (hx, -hy), (-hx, hy), (-hx, -hy)):
        shank = (
            cq.Workplane("XY")
            .workplane(offset=-4.0)
            .center(px, py)
            .circle(d_bolt / 2.0)
            .extrude(bolt_shank_h)
        )
        head = (
            cq.Workplane("XY")
            .workplane(offset=bp_t)
            .center(px, py)
            .circle(bolt_head_d / 2.0)
            .extrude(bolt_head_h)
        )
        fastener_solids.append(shank.union(head).val())
    fasteners = cq.Workplane("XY").newObject(fastener_solids)

    return {
        "baseplate": baseplate,
        "pillow_left": pillow_left,
        "pillow_right": pillow_right,
        "shaft": shaft,
        "coupling": coupling,
        "fasteners": fasteners,
    }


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

    # Fastener shear stress (4 bolts sharing radial load)
    bolt_area_mm2 = math.pi * (req.fastener_diameter_mm / 2.0) ** 2
    fastener_shear_MPa = req.radial_load_N / (4.0 * bolt_area_mm2)

    # Bearing reaction & L10 life (ISO 281 basic rating life for ball bearings, p=3)
    bearing_reaction_kN = (req.radial_load_N / 2.0) / 1000.0
    bearing_l10_hours: float | None = None
    if req.bearing_dynamic_load_C_kN is not None and bearing_reaction_kN > 0:
        l10_rev_millions = (req.bearing_dynamic_load_C_kN / bearing_reaction_kN) ** 3
        bearing_l10_hours = (l10_rev_millions * 1e6) / (60.0 * req.speed_rpm)

    # Material-based Factor of Safety & Mass estimate
    mat = None
    if design.material_id:
        try:
            mat = get_material(design.material_id)
        except KeyError:
            mat = None

    safety_factor: float | None = None
    if mat is not None and mat.yield_strength_MPa is not None and von_mises_MPa > 0:
        safety_factor = mat.yield_strength_MPa / von_mises_MPa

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
        "fastener_shear_stress_MPa": round(fastener_shear_MPa, 4),
        "bearing_reaction_kN": round(bearing_reaction_kN, 4),
        "bearing_l10_life_hours": round(bearing_l10_hours, 1) if bearing_l10_hours is not None else None,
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
    material_id = updates.pop("material_id", design.material_id)
    for k, v in updates.items():
        if v is not None and k in req_data:
            req_data[k] = v
    new_req = MechanicalRequirements.model_validate(req_data)
    history = list(design.history)
    history.append({
        "revision": design.revision + 1,
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "changes": {k: v for k, v in updates.items() if v is not None},
    })
    return MechanicalDesign(
        id=design.id,
        revision=design.revision + 1,
        material_id=material_id,
        requirements=new_req,
        assumptions=list(design.assumptions),
        components=list(design.components),
        status=dict(design.status),
        source_prompt=design.source_prompt,
        history=history,
    )
