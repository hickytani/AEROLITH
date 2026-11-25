"""Project-aware AI Engineering Assistant with typed, schema-validated tool orchestration.

Operates strictly over deterministic engineering engines and registered families.
Read-only queries execute immediately; consequential design mutations return a
structured PendingAction requiring explicit user confirmation before applying.
"""
from __future__ import annotations

import re
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from .costing import estimate_project_cost
from .families import get_family
from .intelligence import propose_parameter_edit
from .materials import find_material_in_text, get_material, list_materials
from .orchestration import orchestrate_prompt


class AssistantToolCall(BaseModel):
    model_config = ConfigDict(extra="forbid")
    tool_name: str
    permission: Literal["read_only", "mutating"]
    status: Literal["executed", "pending_confirmation", "rejected"]
    summary: str


class PendingAction(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action_type: Literal["update_gear_parameters", "update_mechanical_parameters", "set_material"]
    description: str
    parameters: dict[str, Any]
    expected_revision: int


class AssistantResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reply: str
    family_id: str
    revision: int
    tool_calls: list[AssistantToolCall] = Field(default_factory=list)
    data: dict[str, Any] = Field(default_factory=dict)
    pending_action: PendingAction | None = None
    requires_confirmation: bool = False


ASSISTANT_TOOL_REGISTRY: tuple[dict[str, str], ...] = (
    {"name": "get_project_state", "permission": "read_only", "description": "Inspect active project parameters and revision."},
    {"name": "run_calculations", "permission": "read_only", "description": "Execute deterministic engineering calculations for the active family."},
    {"name": "run_verification", "permission": "read_only", "description": "Inspect verification status, checks, and limitations."},
    {"name": "estimate_cost", "permission": "read_only", "description": "Compute BOM-based manufacturing and material cost breakdown."},
    {"name": "list_materials", "permission": "read_only", "description": "Query versioned materials library with property provenance."},
    {"name": "propose_parameter_edit", "permission": "mutating", "description": "Propose a validated parameter change (requires explicit confirmation)."},
    {"name": "set_material", "permission": "mutating", "description": "Assign a material from the materials library (requires explicit confirmation)."},
)


def handle_assistant_query(message: str, design: Any) -> AssistantResponse:
    """Route a natural-language engineering question or change request to deterministic tools."""
    text = message.strip()
    lowered = text.lower()
    family = get_family(design.family, design.schema_version)
    tool_calls: list[AssistantToolCall] = []

    # 1. Material change request (e.g., "use AISI 4140 steel", "change material to 6061 aluminum")
    mat, mat_span = find_material_in_text(text)
    if mat is not None and any(w in lowered for w in ("use ", "change ", "switch ", "set ", "material", "assign ")):
        tool_calls.append(AssistantToolCall(
            tool_name="set_material",
            permission="mutating",
            status="pending_confirmation",
            summary=f"Matched material '{mat.name}' ({mat.id}) from '{mat_span}'.",
        ))
        return AssistantResponse(
            reply=(
                f"Proposed material change to **{mat.name}** (`{mat.id}`): "
                f"E = {mat.elastic_modulus_GPa} GPa, yield = {mat.yield_strength_MPa or 'N/A (brittle)'} MPa, "
                f"density = {mat.density_kg_m3} kg/m³ (source: {mat.source}). "
                "Confirm this action to apply it and recalculate stress, mass, and cost."
            ),
            family_id=design.family,
            revision=design.revision,
            tool_calls=tool_calls,
            data={"material": mat.model_dump(mode="json")},
            pending_action=PendingAction(
                action_type="set_material",
                description=f"Set project material to {mat.name}",
                parameters={"material_id": mat.id},
                expected_revision=design.revision,
            ),
            requires_confirmation=True,
        )

    # 2. Cost / BOM query
    if any(w in lowered for w in ("cost", "price", "bom", "bill of material", "quote", "budget")):
        batch_match = re.search(r"batch\s*(?:size|of)?\s*(\d+)", lowered)
        batch_size = max(1, int(batch_match.group(1))) if batch_match else 1
        cost = estimate_project_cost(design, batch_size=batch_size)
        tool_calls.append(AssistantToolCall(
            tool_name="estimate_cost",
            permission="read_only",
            status="executed",
            summary=f"Computed BOM cost breakdown for batch_size={batch_size}.",
        ))
        return AssistantResponse(
            reply=(
                f"Estimated BOM & manufacturing cost for **{design.id}** (rev {design.revision}, batch={batch_size}): "
                f"**INR {cost.unit_cost_inr:,.2f}/unit** (batch total: INR {cost.batch_total_inr:,.2f}). "
                f"Material: INR {cost.material_subtotal_inr:,.2f}, Machining: INR {cost.machining_subtotal_inr:,.2f}, "
                f"Purchased: INR {cost.purchased_subtotal_inr:,.2f}, Setup: INR {cost.setup_overhead_inr:,.2f}. "
                f"Note: {cost.disclaimer}"
            ),
            family_id=design.family,
            revision=design.revision,
            tool_calls=tool_calls,
            data={"cost_estimate": cost.model_dump(mode="json")},
        )

    # 3. Verification / failure explanation query
    if any(w in lowered for w in ("verify", "verification", "fail", "why", "warning", "unknown", "limit", "safe")):
        ver = family.verify(design)
        ver_dump = {k: (v.model_dump(mode="json") if hasattr(v, "model_dump") else v) for k, v in ver.items()}
        tool_calls.append(AssistantToolCall(
            tool_name="run_verification",
            permission="read_only",
            status="executed",
            summary=f"Evaluated {len(ver_dump)} verification checks at revision {design.revision}.",
        ))
        highlights = [
            f"- **{k}**: `{v['state']}` — {v['summary']}"
            for k, v in ver_dump.items()
            if isinstance(v, dict) and "state" in v
        ]
        return AssistantResponse(
            reply=f"Verification status for **{design.id}** (rev {design.revision}):\n" + "\n".join(highlights),
            family_id=design.family,
            revision=design.revision,
            tool_calls=tool_calls,
            data={"verification": ver_dump},
        )

    # 4. Parameter modification request for spur_gear_pair
    if design.family == "spur_gear_pair" and any(w in lowered for w in ("change ", "set ", "increase ", "decrease ", "modify ", "ratio", "module", "teeth", "torque", "speed", "face width")):
        proposal = propose_parameter_edit(text, design)
        if proposal.can_apply and proposal.proposed_changes:
            tool_calls.append(AssistantToolCall(
                tool_name="propose_parameter_edit",
                permission="mutating",
                status="pending_confirmation",
                summary=f"Proposed edits: {proposal.proposed_changes}.",
            ))
            return AssistantResponse(
                reply=(
                    f"Proposed parameter changes for **{design.id}** (rev {design.revision}): "
                    f"`{proposal.proposed_changes}`. {proposal.explanation} "
                    "Confirm to apply and regenerate CAD + calculations."
                ),
                family_id=design.family,
                revision=design.revision,
                tool_calls=tool_calls,
                data={"edit_proposal": proposal.model_dump(mode="json")},
                pending_action=PendingAction(
                    action_type="update_gear_parameters",
                    description=f"Apply parameter changes: {proposal.proposed_changes}",
                    parameters=proposal.proposed_changes,
                    expected_revision=design.revision,
                ),
                requires_confirmation=True,
            )

    # 5. Parameter modification request for mechanical_assembly
    if design.family == "mechanical_assembly" and any(w in lowered for w in ("change ", "set ", "shaft", "torque", "load", "speed", "baseplate", "coupling")):
        orch = orchestrate_prompt(text, explicit_family="mechanical_assembly")
        if orch.extracted_parameters and not orch.contradictions:
            tool_calls.append(AssistantToolCall(
                tool_name="propose_parameter_edit",
                permission="mutating",
                status="pending_confirmation",
                summary=f"Proposed mechanical edits: {orch.extracted_parameters}.",
            ))
            return AssistantResponse(
                reply=(
                    f"Proposed updates for **{design.id}** (rev {design.revision}): "
                    f"`{orch.extracted_parameters}`. Confirm to apply and regenerate."
                ),
                family_id=design.family,
                revision=design.revision,
                tool_calls=tool_calls,
                data={"extracted_parameters": orch.extracted_parameters},
                pending_action=PendingAction(
                    action_type="update_mechanical_parameters",
                    description=f"Apply mechanical updates: {orch.extracted_parameters}",
                    parameters=orch.extracted_parameters,
                    expected_revision=design.revision,
                ),
                requires_confirmation=True,
            )

    # 6. Default: run calculations and summarize real current project state
    calc = family.calculate(design)
    tool_calls.append(AssistantToolCall(
        tool_name="run_calculations",
        permission="read_only",
        status="executed",
        summary=f"Computed live engineering values for {design.family} rev {design.revision}.",
    ))
    scalar_summary = ", ".join(
        f"{k}={v}" for k, v in calc.items() if isinstance(v, (int, float, str)) and v is not None
    )
    return AssistantResponse(
        reply=(
            f"Active project **{design.id}** (`{design.family}`, rev {design.revision}). "
            f"Calculated engineering quantities: {scalar_summary[:450]}"
        ),
        family_id=design.family,
        revision=design.revision,
        tool_calls=tool_calls,
        data={"calculations": calc, "available_materials": [m.id for m in list_materials()]},
    )
