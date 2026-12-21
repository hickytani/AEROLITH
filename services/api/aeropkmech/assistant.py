"""Project-aware AI Engineering Assistant — Prompt 4 implementation.

Integrates:
- ai_conversation: session management, intent classification, conversation turns
- tool_orchestration: typed allowlisted tools, pending actions
- Existing: calc_framework, assessment, costing, materials, intelligence, families

The assistant routes natural-language requests to real AEROLITH engineering
operations. No operation is fabricated; every result is grounded in the
deterministic engineering backend.
"""
from __future__ import annotations

import re
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from .ai_conversation import (
    ConversationSession,
    ConversationTurn,
    IntentClassification,
    classify_intent,
    get_or_create_session,
    get_session,
    list_sessions,
    save_session,
)
from .costing import estimate_project_cost
from .families import get_family, list_families, IMPLEMENTED_FAMILIES, PLANNED_FAMILY_AREAS
from .intelligence import propose_parameter_edit, propose_specification
from .materials import find_material_in_text, get_material, list_materials
from .orchestration import orchestrate_prompt
from .tool_orchestration import (
    TOOL_REGISTRY,
    PendingToolAction,
    ToolResult,
    build_pending_action,
    execute_read_tool,
    validate_tool_call,
)


# ─── Response Models ──────────────────────────────────────────────────────────

class AssistantToolCall(BaseModel):
    model_config = ConfigDict(extra="forbid")
    tool_name: str
    permission: Literal["read_only", "mutating"]
    status: Literal["executed", "pending_confirmation", "rejected", "error", "skipped"]
    summary: str


class PendingAction(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action_type: Literal[
        "update_gear_parameters",
        "update_mechanical_parameters",
        "update_vehicle_parameters",
        "set_material",
        "initialize_project",
        "regenerate_cad",
        "accept_component_edit",
    ]
    description: str
    parameters: dict[str, Any]
    expected_revision: int


class AssistantResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reply: str
    family_id: str
    revision: int
    session_id: str | None = None
    intent: str | None = None
    intent_confidence: str | None = None
    tool_calls: list[AssistantToolCall] = Field(default_factory=list)
    data: dict[str, Any] = Field(default_factory=dict)
    pending_action: PendingAction | None = None
    requires_confirmation: bool = False
    model_provider: str = "deterministic"
    stale_context_warning: bool = False


ASSISTANT_TOOL_REGISTRY: tuple[dict[str, str], ...] = tuple(
    {"name": t["name"], "permission": t["permission"], "description": t["description"]}
    for t in TOOL_REGISTRY
)


# ─── Engineering Context Builder ──────────────────────────────────────────────

def _build_engineering_context(design: Any) -> dict[str, Any]:
    """Build a compact engineering context dict for a design."""
    context: dict[str, Any] = {
        "family": design.family,
        "revision": design.revision,
        "id": getattr(design, "id", "unknown"),
    }
    if hasattr(design, "requirements"):
        reqs = design.requirements
        if hasattr(reqs, "model_dump"):
            context["requirements"] = {k: v for k, v in reqs.model_dump().items() if v is not None}
    if hasattr(design, "components"):
        context["component_count"] = len(design.components)
    return context


def _verification_summary(design: Any) -> str:
    """Return a one-line verification summary string."""
    try:
        family = get_family(design.family, design.schema_version)
        ver = family.verify(design)
        failed = [k for k, v in ver.items() if hasattr(v, "model_dump") and v.model_dump().get("state") in {"FAIL", "FAIL_HARD"}]
        passed = [k for k, v in ver.items() if hasattr(v, "model_dump") and v.model_dump().get("state") == "PASS"]
        return f"{len(passed)} checks PASS, {len(failed)} FAIL: {', '.join(failed[:3]) or 'none'}"
    except Exception:
        return "verification unavailable"


def _calculations_summary(design: Any) -> str:
    """Return a one-line calculations summary."""
    try:
        family = get_family(design.family, design.schema_version)
        calc = family.calculate(design)
        items = [f"{k}={v}" for k, v in calc.items() if isinstance(v, (int, float)) and v is not None]
        return ", ".join(items[:8])
    except Exception:
        return "calculations unavailable"


# ─── Intent-to-Handler Router ─────────────────────────────────────────────────

def _handle_design_request(text: str, intent: IntentClassification, design: Any) -> AssistantResponse:
    """Handle a design/creation request."""
    family = design.family
    revision = design.revision

    # Check unified orchestrator first so mechanical_assembly, spur_gear_pair, and EV all resolve cleanly
    try:
        orch = orchestrate_prompt(text)
    except Exception:
        orch = None

    if orch is not None and orch.domain.family_id == "mechanical_assembly":
        if orch.can_commit:
            return AssistantResponse(
                reply=(
                    f"I've interpreted your design request as a **Mechanical Shaft & Pillow-Block Assembly** (`mechanical_assembly`). "
                    f"Extracted {len(orch.extracted_parameters)} parameters. "
                    f"Use **New design** or `/api/v1/projects` + `/api/v1/project/mechanical` to create and review this assembly."
                ),
                family_id=family,
                revision=revision,
                intent="design_request",
                intent_confidence=intent.confidence,
                tool_calls=[AssistantToolCall(
                    tool_name="propose_specification",
                    permission="read_only",
                    status="executed",
                    summary="Orchestrated mechanical_assembly proposal",
                )],
                data={"orchestration": orch.model_dump(mode="json")},
            )
        missing = orch.missing_parameters
        issues = orch.contradictions + orch.validation_issues + orch.unsupported_requests
        return AssistantResponse(
            reply=(
                f"I interpreted your request under **mechanical_assembly** (`can_commit=False`). "
                + (f"Missing: {', '.join(missing)}. " if missing else "")
                + (f"Issues: {'; '.join(issues[:2])}" if issues else "")
            ).strip(),
            family_id=family,
            revision=revision,
            intent="design_request",
            intent_confidence=intent.confidence,
            data={"orchestration": orch.model_dump(mode="json"), "missing": missing},
        )

    # Try to propose a specification (gear / EV)
    try:
        spec = propose_specification(text)
    except Exception:
        spec = None

    if spec and spec.can_commit:
        return AssistantResponse(
            reply=(
                f"I've interpreted your design request as: **{spec.system_name}** ({spec.intent}). "
                f"Domain: {spec.domain}. Family: `{spec.family_id}`. "
                f"{len(spec.parameters)} parameters extracted. "
                f"**To create this project**: use the 'Create Project' button or "
                f"the `/api/v1/orchestrate/interpret` endpoint with your prompt. "
                f"Required artifacts: {', '.join(spec.supported_artifacts[:4])}."
                + (f"\n\n⚠️ Unresolved: {'; '.join(spec.unresolved_questions[:2])}" if spec.unresolved_questions else "")
            ),
            family_id=family,
            revision=revision,
            intent="design_request",
            intent_confidence=intent.confidence,
            tool_calls=[AssistantToolCall(
                tool_name="propose_specification",
                permission="read_only",
                status="executed",
                summary=f"Specification proposed: {spec.system_name}",
            )],
            data={"specification": spec.model_dump(mode="json")},
        )
    elif spec and not spec.can_commit:
        missing = spec.unresolved_questions
        return AssistantResponse(
            reply=(
                f"I can partially interpret your request as a **{spec.system_name}**. "
                f"To create a complete project, I need: {'; '.join(missing[:3])}. "
                f"Please provide these values and I'll generate the design."
            ),
            family_id=family,
            revision=revision,
            intent="design_request",
            intent_confidence=intent.confidence,
            data={"specification": spec.model_dump(mode="json"), "missing": missing},
        )
    else:
        supported = [f.id for f in list_families()]
        return AssistantResponse(
            reply=(
                f"I couldn't match your request to a supported design family. "
                f"Currently supported families: {', '.join(supported)}. "
                f"Examples: 'Design a spur gear pair for 15 Nm at 1200 RPM', "
                f"'Create a compact electric vehicle drivetrain', "
                f"'Design a mechanical assembly with shaft and bearings'."
            ),
            family_id=family,
            revision=revision,
            intent="design_request",
            intent_confidence=intent.confidence,
        )


def _handle_modification_request(text: str, intent: IntentClassification, design: Any) -> AssistantResponse:
    """Handle a parameter modification request."""
    family_id = design.family
    revision = design.revision
    tool_calls: list[AssistantToolCall] = []

    if family_id == "spur_gear_pair":
        proposal = propose_parameter_edit(text, design)
        if proposal.matched and proposal.can_commit:
            tool_calls.append(AssistantToolCall(
                tool_name="propose_parameter_edit",
                permission="mutating",
                status="pending_confirmation",
                summary=f"Proposed: {proposal.parameter_name} → {proposal.proposed_value} {proposal.unit or ''}",
            ))
            changes = {}
            if proposal.parameter_name and proposal.proposed_value is not None:
                changes[proposal.parameter_name] = proposal.proposed_value
            return AssistantResponse(
                reply=(
                    f"**Proposed change** for `{design.id}` (rev {revision}): "
                    f"**{proposal.parameter_name}** → **{proposal.proposed_value} {proposal.unit or ''}** "
                    f"(was: {proposal.old_value}). {proposal.explanation} "
                    f"Affected components: {', '.join(proposal.affected_components)}. "
                    f"**Confirm to apply and regenerate CAD + calculations.**"
                ),
                family_id=family_id,
                revision=revision,
                intent="modification_request",
                intent_confidence=intent.confidence,
                tool_calls=tool_calls,
                data={"edit_proposal": proposal.model_dump(mode="json")},
                pending_action=PendingAction(
                    action_type="update_gear_parameters",
                    description=f"Set {proposal.parameter_name} to {proposal.proposed_value}",
                    parameters=changes,
                    expected_revision=revision,
                ),
                requires_confirmation=True,
            )
        elif proposal.matched and not proposal.can_commit:
            return AssistantResponse(
                reply=f"I recognized a change to **{proposal.parameter_name}**, but validation failed: {proposal.validation_error}. {proposal.explanation}",
                family_id=family_id,
                revision=revision,
                intent="modification_request",
                intent_confidence=intent.confidence,
                data={"edit_proposal": proposal.model_dump(mode="json")},
            )

    elif family_id == "mechanical_assembly":
        orch = orchestrate_prompt(text, explicit_family="mechanical_assembly")
        if orch.extracted_parameters and not orch.contradictions and not orch.validation_issues:
            tool_calls.append(AssistantToolCall(
                tool_name="propose_parameter_edit",
                permission="mutating",
                status="pending_confirmation",
                summary=f"Proposed mechanical changes: {list(orch.extracted_parameters.keys())}",
            ))
            return AssistantResponse(
                reply=(
                    f"**Proposed update** for `{design.id}` (rev {revision}): "
                    f"`{orch.extracted_parameters}`. **Confirm to apply and regenerate.**"
                ),
                family_id=family_id,
                revision=revision,
                intent="modification_request",
                intent_confidence=intent.confidence,
                tool_calls=tool_calls,
                data={"extracted_parameters": orch.extracted_parameters},
                pending_action=PendingAction(
                    action_type="update_mechanical_parameters",
                    description=f"Apply mechanical updates: {orch.extracted_parameters}",
                    parameters=orch.extracted_parameters,
                    expected_revision=revision,
                ),
                requires_confirmation=True,
            )
        elif orch.contradictions or orch.validation_issues:
            issues = orch.contradictions + orch.validation_issues
            return AssistantResponse(
                reply=f"I cannot propose this mechanical edit because validation failed: {'; '.join(issues[:2])}. Please clarify.",
                family_id=family_id,
                revision=revision,
                intent="modification_request",
                intent_confidence=intent.confidence,
            )

    elif family_id == "electric_vehicle":
        proposal = propose_parameter_edit(text, design)
        if proposal.matched and proposal.can_commit and proposal.parameter_name and proposal.proposed_value is not None:
            changes = {proposal.parameter_name: proposal.proposed_value}
            tool_calls.append(AssistantToolCall(
                tool_name="propose_parameter_edit",
                permission="mutating",
                status="pending_confirmation",
                summary=f"Proposed: {proposal.parameter_name} → {proposal.proposed_value} {proposal.unit or ''}",
            ))
            return AssistantResponse(
                reply=(
                    f"**Proposed EV change** for `{design.id}` (rev {revision}): "
                    f"**{proposal.parameter_name}** → **{proposal.proposed_value} {proposal.unit or ''}** "
                    f"(was: {proposal.old_value}). {proposal.explanation} "
                    f"Affected components and dependencies: {', '.join(proposal.affected_components)}. "
                    f"**Confirm to apply and regenerate the validated geometry.**"
                ),
                family_id=family_id,
                revision=revision,
                intent="modification_request",
                intent_confidence=intent.confidence,
                tool_calls=tool_calls,
                data={"edit_proposal": proposal.model_dump(mode="json")},
                pending_action=PendingAction(
                    action_type="update_vehicle_parameters",
                    description=f"Set {proposal.parameter_name} from {proposal.old_value} to {proposal.proposed_value} {proposal.unit or ''}; affects {', '.join(proposal.affected_components)}",
                    parameters=changes,
                    expected_revision=revision,
                ),
                requires_confirmation=True,
            )
        if proposal.matched and not proposal.can_commit:
            return AssistantResponse(
                reply=f"I recognized a change to **{proposal.parameter_name}**, but validation failed: {proposal.validation_error or proposal.explanation}",
                family_id=family_id,
                revision=revision,
                intent="modification_request",
                intent_confidence=intent.confidence,
                data={"edit_proposal": proposal.model_dump(mode="json")},
            )

    # Fallback: couldn't parse a specific modification
    return AssistantResponse(
        reply=(
            f"I understood you want to modify the design, but I couldn't identify a specific parameter. "
            f"Try: 'Change module to 2 mm', 'Set shaft diameter to 25 mm', 'Increase battery capacity to 60 kWh'. "
            f"Current family: `{family_id}` at revision {revision}."
        ),
        family_id=family_id,
        revision=revision,
        intent="modification_request",
        intent_confidence=intent.confidence,
    )


def _handle_analysis_request(text: str, intent: IntentClassification, design: Any) -> AssistantResponse:
    """Handle an engineering analysis/calculation request."""
    family_id = design.family
    revision = design.revision
    tool_calls: list[AssistantToolCall] = []

    try:
        family = get_family(design.family, design.schema_version)
        calc = family.calculate(design)
        tool_calls.append(AssistantToolCall(
            tool_name="run_calculations",
            permission="read_only",
            status="executed",
            summary=f"Computed {len(calc)} engineering quantities at revision {revision}.",
        ))
        # Format relevant results
        lowered = text.lower()
        highlights = []
        if "stress" in lowered or "bending" in lowered or "torsion" in lowered or "von mises" in lowered:
            for key in (
                "pinion_bending_stress_MPa", "gear_bending_stress_MPa", "contact_stress_MPa",
                "shaft_von_mises_stress_MPa", "shaft_torsional_stress_MPa", "shaft_bending_stress_MPa",
                "key_shear_stress_MPa", "fastener_combined_stress_MPa",
            ):
                if key in calc and calc[key] is not None:
                    highlights.append(f"**{key.replace('_', ' ')}**: {calc[key]:.2f} MPa")
        if "torque" in lowered:
            for key in ("ideal_output_torque_Nm", "input_torque_Nm", "coupling_torque_capacity_Nm", "assumed_wheel_torque_Nm"):
                if key in calc and calc[key] is not None:
                    highlights.append(f"**{key.replace('_', ' ')}**: {calc[key]:.2f} N·m")
        if "speed" in lowered or "rpm" in lowered:
            for key in ("output_speed_rpm", "input_speed_rpm"):
                if key in calc and calc[key] is not None:
                    highlights.append(f"**{key.replace('_', ' ')}**: {calc[key]:.1f} rpm")
        if "force" in lowered or "load" in lowered:
            for key in ("tangential_load_N", "radial_force_N", "aerodynamic_drag_80kph_N", "rolling_resistance_N", "assumed_peak_tractive_force_N"):
                if key in calc and calc[key] is not None:
                    highlights.append(f"**{key.replace('_', ' ')}**: {calc[key]:.1f} N")
        if "range" in lowered or "battery" in lowered:
            for key in ("estimated_cruise_range_km", "usable_battery_energy_kWh", "energy_consumption_Wh_per_km"):
                if key in calc and calc[key] is not None:
                    highlights.append(f"**{key.replace('_', ' ')}**: {calc[key]:.1f}")

        if not highlights:
            # Show first 8 scalar results
            for k, v in calc.items():
                if isinstance(v, (int, float)) and v is not None:
                    highlights.append(f"**{k}**: {v}")
                if len(highlights) >= 8:
                    break

        reply = (
            f"Engineering analysis for **{design.id}** (`{family_id}`, rev {revision}):\n"
            + ("\n".join(f"- {h}" for h in highlights) if highlights else "No matching calculated values.")
            + f"\n\nNote: Calculations are deterministic engineering estimates."
            f" Fatigue, thermal, crash, and safety analyses are not performed."
        )

        return AssistantResponse(
            reply=reply,
            family_id=family_id,
            revision=revision,
            intent="analysis_request",
            intent_confidence=intent.confidence,
            tool_calls=tool_calls,
            data={"calculations": calc},
        )
    except Exception as exc:
        return AssistantResponse(
            reply=f"Engineering calculations could not be completed: {exc}",
            family_id=family_id,
            revision=revision,
            intent="analysis_request",
            intent_confidence=intent.confidence,
        )


def _handle_verification_request(text: str, intent: IntentClassification, design: Any) -> AssistantResponse:
    """Handle a verification/failure explanation request."""
    family_id = design.family
    revision = design.revision
    tool_calls: list[AssistantToolCall] = []

    try:
        family = get_family(design.family, design.schema_version)
        ver = family.verify(design)
        ver_dict = {k: (v.model_dump(mode="json") if hasattr(v, "model_dump") else v) for k, v in ver.items()}
        tool_calls.append(AssistantToolCall(
            tool_name="run_verification",
            permission="read_only",
            status="executed",
            summary=f"Evaluated {len(ver_dict)} verification checks at revision {revision}.",
        ))

        lines = []
        failed_checks = []
        for k, v in ver_dict.items():
            if not isinstance(v, dict):
                continue
            state = v.get("state", "UNKNOWN")
            summary = v.get("summary", "")
            icon = "✅" if state == "PASS" else "❌" if state in {"FAIL", "FAIL_HARD"} else "⚠️"
            lines.append(f"{icon} **{k}** (`{state}`): {summary}")
            if state in {"FAIL", "FAIL_HARD"}:
                failed_checks.append((k, v))

        # Explain failures if asked "why"
        if "why" in text.lower() or "fail" in text.lower():
            for name, check in failed_checks[:2]:
                ev = check.get("evidence") or []
                detail = check.get("failure_explanation") or check.get("detail") or ("; ".join(ev) if ev else check.get("summary", "No additional detail available."))
                lines.append(f"\n**Why '{name}' failed**: {detail}")

        reply = (
            f"Verification for **{design.id}** (rev {revision}):\n"
            + ("\n".join(f"- {l}" for l in lines) if lines else "No verification checks available.")
        )

        return AssistantResponse(
            reply=reply,
            family_id=family_id,
            revision=revision,
            intent="verification_request",
            intent_confidence=intent.confidence,
            tool_calls=tool_calls,
            data={"verification": ver_dict},
        )
    except Exception as exc:
        return AssistantResponse(
            reply=f"Verification could not be run: {exc}",
            family_id=family_id,
            revision=revision,
            intent="verification_request",
            intent_confidence=intent.confidence,
        )


def _handle_cost_request(text: str, intent: IntentClassification, design: Any) -> AssistantResponse:
    """Handle a cost/BOM request."""
    family_id = design.family
    revision = design.revision
    tool_calls: list[AssistantToolCall] = []

    batch_match = re.search(r"batch\s*(?:size|of)?\s*(\d+)", text, re.IGNORECASE)
    batch_size = max(1, int(batch_match.group(1))) if batch_match else 1

    try:
        cost = estimate_project_cost(design, batch_size=batch_size)
        tool_calls.append(AssistantToolCall(
            tool_name="estimate_cost",
            permission="read_only",
            status="executed",
            summary=f"BOM cost computed for batch={batch_size}.",
        ))
        cost_data = cost.model_dump(mode="json") if hasattr(cost, "model_dump") else cost
        reply = (
            f"**BOM & Cost estimate** for `{design.id}` (rev {revision}, batch={batch_size}):\n"
            f"- Unit cost: **INR {cost.unit_cost_inr:,.2f}**\n"
            f"- Batch total: **INR {cost.batch_total_inr:,.2f}**\n"
            f"- Material: INR {cost.material_subtotal_inr:,.2f} | Machining: INR {cost.machining_subtotal_inr:,.2f} | "
            f"Purchased: INR {cost.purchased_subtotal_inr:,.2f} | Setup: INR {cost.setup_overhead_inr:,.2f}\n"
            f"⚠️ {cost.disclaimer}"
        )
        return AssistantResponse(
            reply=reply,
            family_id=family_id,
            revision=revision,
            intent="cost_request",
            intent_confidence=intent.confidence,
            tool_calls=tool_calls,
            data={"cost_estimate": cost_data},
        )
    except Exception as exc:
        return AssistantResponse(
            reply=f"Cost estimation failed: {exc}",
            family_id=family_id,
            revision=revision,
            intent="cost_request",
            intent_confidence=intent.confidence,
        )


def _handle_material_request(text: str, intent: IntentClassification, design: Any) -> AssistantResponse:
    """Handle a material change or query request."""
    family_id = design.family
    revision = design.revision
    tool_calls: list[AssistantToolCall] = []

    mat, mat_span = find_material_in_text(text)
    lowered = text.lower()

    if mat is not None and any(w in lowered for w in ("use", "change", "switch", "set", "assign", "apply", "material")):
        tool_calls.append(AssistantToolCall(
            tool_name="set_material",
            permission="mutating",
            status="pending_confirmation",
            summary=f"Proposed material: {mat.name} ({mat.id})",
        ))
        return AssistantResponse(
            reply=(
                f"**Proposed material change** to **{mat.name}** (`{mat.id}`):\n"
                f"- E = {mat.elastic_modulus_GPa} GPa | Yield = {mat.yield_strength_MPa or 'N/A (brittle)'} MPa | "
                f"Density = {mat.density_kg_m3} kg/m³\n"
                f"- Source: {mat.source}\n"
                f"**Confirm to apply** and recalculate stress, mass, and cost."
            ),
            family_id=family_id,
            revision=revision,
            intent="material_request",
            intent_confidence=intent.confidence,
            tool_calls=tool_calls,
            data={"material": mat.model_dump(mode="json")},
            pending_action=PendingAction(
                action_type="set_material",
                description=f"Set project material to {mat.name}",
                parameters={"material_id": mat.id},
                expected_revision=revision,
            ),
            requires_confirmation=True,
        )
    else:
        # List materials
        mats = list_materials()
        tool_calls.append(AssistantToolCall(
            tool_name="list_materials",
            permission="read_only",
            status="executed",
            summary=f"Listed {len(mats)} materials.",
        ))
        mat_lines = [f"- **{m.id}**: {m.name} (E={m.elastic_modulus_GPa} GPa, ρ={m.density_kg_m3} kg/m³)" for m in mats[:8]]
        return AssistantResponse(
            reply=f"Available materials ({len(mats)} in library):\n" + "\n".join(mat_lines)
            + "\n\nSay 'Use AISI 4140 steel' or 'Change material to 6061 aluminium' to propose a change.",
            family_id=family_id,
            revision=revision,
            intent="material_request",
            intent_confidence=intent.confidence,
            tool_calls=tool_calls,
            data={"materials": [m.model_dump(mode="json") for m in mats]},
        )


def _handle_export_request(text: str, intent: IntentClassification, design: Any) -> AssistantResponse:
    """Handle an export request (STEP, STL, report, BOM)."""
    family_id = design.family
    revision = design.revision
    lowered = text.lower()

    urls: list[tuple[str, str]] = []
    tool_calls: list[AssistantToolCall] = []

    if "step" in lowered:
        urls.append(("STEP (AP214)", "/api/v1/export/step"))
        tool_calls.append(AssistantToolCall(tool_name="export_step", permission="read_only", status="executed", summary="STEP URL provided."))
    if "stl" in lowered:
        urls.append(("STL (binary)", "/api/v1/export/stl"))
        tool_calls.append(AssistantToolCall(tool_name="export_stl", permission="read_only", status="executed", summary="STL URL provided."))
    if "report" in lowered or "pdf" in lowered:
        urls.append(("Engineering Report PDF", "/api/v1/report.pdf"))
        tool_calls.append(AssistantToolCall(tool_name="get_report_link", permission="read_only", status="executed", summary="Report URL provided."))
    if "bom" in lowered or "bill" in lowered:
        urls.append(("BOM (JSON)", "/api/v1/project/bom"))
        tool_calls.append(AssistantToolCall(tool_name="get_bom", permission="read_only", status="executed", summary="BOM URL provided."))

    if not urls:
        urls = [
            ("STEP (AP214)", "/api/v1/export/step"),
            ("STL (binary)", "/api/v1/export/stl"),
            ("Engineering Report PDF", "/api/v1/report.pdf"),
            ("BOM (JSON)", "/api/v1/project/bom"),
        ]

    lines = [f"- [{name}]({url})" for name, url in urls]
    return AssistantResponse(
        reply=(
            f"**Export links** for `{design.id}` (rev {revision}):\n"
            + "\n".join(lines)
            + "\n\nAll exports reflect the current committed revision."
        ),
        family_id=family_id,
        revision=revision,
        intent="export_request",
        intent_confidence=intent.confidence,
        tool_calls=tool_calls,
        data={"export_urls": {name: url for name, url in urls}},
    )


def _handle_documentation_request(text: str, intent: IntentClassification, design: Any) -> AssistantResponse:
    """Handle a documentation/report request."""
    return _handle_export_request(text, intent, design)


def _handle_explanation_request(text: str, intent: IntentClassification, design: Any) -> AssistantResponse:
    """Handle an explanation/question about the current design."""
    family_id = design.family
    revision = design.revision
    tool_calls: list[AssistantToolCall] = []

    calc_summary = _calculations_summary(design)
    ver_summary = _verification_summary(design)

    tool_calls.append(AssistantToolCall(
        tool_name="run_calculations",
        permission="read_only",
        status="executed",
        summary="Computed engineering values for context.",
    ))

    supported_families = [f.id for f in list_families()]

    reply = (
        f"**Active project**: `{design.id}` — `{family_id}` at revision {revision}.\n\n"
        f"**Calculations**: {calc_summary}\n\n"
        f"**Verification**: {ver_summary}\n\n"
        f"**Supported families**: {', '.join(supported_families)}\n\n"
        f"I can help you with:\n"
        f"- Modifying parameters ('Change module to 2.5 mm')\n"
        f"- Running calculations ('Calculate shaft torsional stress')\n"
        f"- Explaining verification results ('Why did the assembly fail?')\n"
        f"- Generating reports, BOM, STEP/STL exports\n"
        f"- Material selection ('Use 6061 aluminium')\n"
        f"- Cost estimation ('Estimate manufacturing cost for 50 units')"
    )

    try:
        family = get_family(design.family, design.schema_version)
        calc = family.calculate(design)
        return AssistantResponse(
            reply=reply,
            family_id=family_id,
            revision=revision,
            intent="explanation_request",
            intent_confidence=intent.confidence,
            tool_calls=tool_calls,
            data={"calculations": calc},
        )
    except Exception:
        return AssistantResponse(
            reply=reply,
            family_id=family_id,
            revision=revision,
            intent="explanation_request",
            intent_confidence=intent.confidence,
            tool_calls=tool_calls,
        )


# ─── Main Entry Point ─────────────────────────────────────────────────────────

def handle_assistant_query(message: str, design: Any, session_id: str | None = None) -> AssistantResponse:
    """Route a natural-language engineering request to the appropriate handler."""
    text = message.strip()
    if not text:
        return AssistantResponse(
            reply="Please describe what you'd like to do with your engineering design.",
            family_id=design.family,
            revision=design.revision,
            intent="unknown",
        )

    # Classify intent
    intent = classify_intent(text)

    # Build or refresh session context (project-isolated & persistent)
    project_id = getattr(design, "id", "default")
    session: ConversationSession | None = None
    stale_warning = False
    if session_id:
        session = get_session(session_id, project_id=project_id)
    if session is None:
        session = get_or_create_session(
            project_id=project_id,
            family_id=design.family,
            revision=design.revision,
        )
    if session.is_stale(design.revision):
        stale_warning = True
        try:
            family = get_family(design.family, design.schema_version)
            calc = family.calculate(design)
            ver = family.verify(design)
            ver_dict = {k: v.model_dump(mode="json") if hasattr(v, "model_dump") else v for k, v in ver.items()}
            session.refresh_context(design, calc, ver_dict)
        except Exception:
            session.refresh_context(design, {}, {})

    # Record user turn
    session.add_turn(ConversationTurn(
        role="user",
        content=text[:2000],
        intent=intent.intent,
        revision_at_turn=design.revision,
    ))

    # Route to handler
    response: AssistantResponse
    if intent.intent == "design_request":
        response = _handle_design_request(text, intent, design)
    elif intent.intent == "modification_request":
        response = _handle_modification_request(text, intent, design)
    elif intent.intent == "analysis_request":
        response = _handle_analysis_request(text, intent, design)
    elif intent.intent in ("verification_request", "explanation_request") and re.search(r"\bwhy\b|\bfail\b|\bwrong\b|\bwarning\b", text.lower()):
        response = _handle_verification_request(text, intent, design)
    elif intent.intent == "verification_request":
        response = _handle_verification_request(text, intent, design)
    elif intent.intent == "cost_request":
        response = _handle_cost_request(text, intent, design)
    elif intent.intent == "material_request":
        response = _handle_material_request(text, intent, design)
    elif intent.intent in ("export_request", "documentation_request"):
        response = _handle_export_request(text, intent, design)
    elif intent.intent == "explanation_request":
        response = _handle_explanation_request(text, intent, design)
    else:
        # Ambiguous or unknown — provide project context + guidance
        response = _handle_explanation_request(text, intent, design)

    # Inject session context into response
    response.session_id = session.session_id
    response.stale_context_warning = stale_warning

    # Record assistant turn and persist session atomically
    turn = ConversationTurn(
        role="assistant",
        content=response.reply[:2000],
        intent=response.intent,
        tool_calls=[tc.model_dump(mode="json") for tc in response.tool_calls],
        data={k: str(v)[:100] for k, v in response.data.items()},
        pending_action=response.pending_action.model_dump(mode="json") if response.pending_action else None,
        requires_confirmation=response.requires_confirmation,
        revision_at_turn=design.revision,
    )
    session.pending_action = response.pending_action.model_dump(mode="json") if response.pending_action else None
    session.add_turn(turn)
    save_session(session)

    return response
