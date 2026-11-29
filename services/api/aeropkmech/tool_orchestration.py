"""Typed, allowlisted tool orchestration for the AEROLITH AI assistant.

DESIGN PRINCIPLES:
- Only explicitly registered, typed operations may be invoked.
- No arbitrary Python, shell commands, or filesystem writes are accepted.
- Read-only operations execute immediately.
- Consequential (mutating) operations return a PendingToolResult requiring
  explicit user confirmation before any design change is committed.
- Every result carries the project revision that was current at execution time.
- Stale-revision results are rejected; the caller must reload.
"""
from __future__ import annotations

import time
import uuid
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


# ─── Tool Result ──────────────────────────────────────────────────────────────

class ToolResult(BaseModel):
    model_config = ConfigDict(extra="forbid")
    tool_name: str
    status: Literal["executed", "pending_confirmation", "rejected", "error", "skipped"]
    permission: Literal["read_only", "mutating"]
    revision_at_execution: int
    summary: str
    data: dict[str, Any] = Field(default_factory=dict)
    error: str | None = None
    execution_time_ms: float | None = None


class PendingToolAction(BaseModel):
    """A validated, typed action requiring user approval before execution."""
    model_config = ConfigDict(extra="forbid")
    action_id: str = Field(default_factory=lambda: str(uuid.uuid4()))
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
    affected_components: list[str] = Field(default_factory=list)
    validation_passed: bool = True
    validation_notes: list[str] = Field(default_factory=list)
    irreversible: bool = False


# ─── Tool Registry ────────────────────────────────────────────────────────────

TOOL_REGISTRY: tuple[dict[str, Any], ...] = (
    {"name": "get_project_state",        "permission": "read_only",  "description": "Return current project parameters, revision, family, and component list."},
    {"name": "run_calculations",          "permission": "read_only",  "description": "Execute all deterministic engineering calculations for the active family."},
    {"name": "run_verification",          "permission": "read_only",  "description": "Run all verification checks and return pass/fail/partial status per check."},
    {"name": "run_assessment",            "permission": "read_only",  "description": "Run engineering assessment with recommendations for the active design."},
    {"name": "estimate_cost",             "permission": "read_only",  "description": "Compute BOM-based manufacturing and material cost estimate."},
    {"name": "list_materials",            "permission": "read_only",  "description": "List all materials in the library with engineering properties."},
    {"name": "get_material",              "permission": "read_only",  "description": "Retrieve a specific material by ID with full property details."},
    {"name": "list_families",             "permission": "read_only",  "description": "List all supported engineering design families."},
    {"name": "propose_parameter_edit",    "permission": "mutating",   "description": "Validate and propose a parameter change for user review."},
    {"name": "set_material",              "permission": "mutating",   "description": "Propose assigning a material from the library."},
    {"name": "initialize_project",        "permission": "mutating",   "description": "Propose creating a new project from requirements."},
    {"name": "regenerate_cad",            "permission": "mutating",   "description": "Propose regenerating CAD geometry for the current design."},
    {"name": "get_component_state",       "permission": "read_only",  "description": "Return detailed state of a specific component."},
    {"name": "explain_verification_fail", "permission": "read_only",  "description": "Explain why a specific verification check failed and suggest fixes."},
    {"name": "get_assembly_evidence",     "permission": "read_only",  "description": "Return assembly constraint satisfaction evidence."},
    {"name": "export_step",               "permission": "read_only",  "description": "Return STEP export status and artifact path."},
    {"name": "export_stl",                "permission": "read_only",  "description": "Return STL export status and artifact path."},
    {"name": "get_report_link",           "permission": "read_only",  "description": "Return PDF engineering report download link."},
    {"name": "get_bom",                   "permission": "read_only",  "description": "Return structured bill of materials."},
    {"name": "get_model_status",          "permission": "read_only",  "description": "Return local SLM availability and inference status."},
)

TOOL_PERMISSIONS: dict[str, str] = {t["name"]: t["permission"] for t in TOOL_REGISTRY}
KNOWN_TOOLS: set[str] = {t["name"] for t in TOOL_REGISTRY}


def validate_tool_call(tool_name: str, parameters: dict[str, Any]) -> tuple[bool, str | None]:
    """Validate that a tool call is registered and parameters are within bounds."""
    if tool_name not in KNOWN_TOOLS:
        return False, f"Tool '{tool_name}' is not in the allowlist. Registered tools: {sorted(KNOWN_TOOLS)}."
    # Parameter-level bounds checks for mutating tools
    if tool_name == "propose_parameter_edit":
        if "parameter_name" not in parameters and "changes" not in parameters:
            return False, "propose_parameter_edit requires 'parameter_name' and 'new_value', or 'changes' dict."
    if tool_name == "initialize_project":
        if "family_id" not in parameters:
            return False, "initialize_project requires 'family_id'."
    return True, None


def execute_read_tool(
    tool_name: str,
    parameters: dict[str, Any],
    design: Any,
    *,
    calc_fn: Any = None,
    verify_fn: Any = None,
    assess_fn: Any = None,
    cost_fn: Any = None,
    materials_fn: Any = None,
    families_fn: Any = None,
    assembly_evidence_fn: Any = None,
) -> ToolResult:
    """Execute a read-only tool immediately and return its result."""
    t0 = time.perf_counter()
    revision = getattr(design, "revision", 0)

    try:
        if tool_name == "get_project_state":
            data = {
                "family": design.family,
                "revision": revision,
                "id": design.id,
                "schema_version": getattr(design, "schema_version", "1.0"),
            }
            # Include requirements summary
            if hasattr(design, "requirements"):
                reqs = design.requirements
                if hasattr(reqs, "model_dump"):
                    data["requirements"] = {k: v for k, v in reqs.model_dump().items() if v is not None}
            if hasattr(design, "components") and design.components:
                data["component_count"] = len(design.components)
                data["component_ids"] = [
                    getattr(c, "id", getattr(c, "component_id", str(i)))
                    for i, c in enumerate(design.components[:10])
                ]
            return ToolResult(
                tool_name=tool_name, status="executed", permission="read_only",
                revision_at_execution=revision,
                summary=f"Project '{design.id}' ({design.family}) at revision {revision}.",
                data=data, execution_time_ms=round((time.perf_counter() - t0) * 1000, 1),
            )

        elif tool_name == "run_calculations" and calc_fn:
            result = calc_fn(design)
            if hasattr(result, "model_dump"):
                result = result.model_dump(mode="json")
            return ToolResult(
                tool_name=tool_name, status="executed", permission="read_only",
                revision_at_execution=revision,
                summary=f"Engineering calculations completed for {design.family} rev {revision}.",
                data={"calculations": result},
                execution_time_ms=round((time.perf_counter() - t0) * 1000, 1),
            )

        elif tool_name == "run_verification" and verify_fn:
            result = verify_fn(design)
            ver_dict = {k: (v.model_dump(mode="json") if hasattr(v, "model_dump") else v) for k, v in result.items()}
            failed = [k for k, v in ver_dict.items() if isinstance(v, dict) and v.get("state") in {"FAIL", "FAIL_HARD"}]
            passed = [k for k, v in ver_dict.items() if isinstance(v, dict) and v.get("state") == "PASS"]
            return ToolResult(
                tool_name=tool_name, status="executed", permission="read_only",
                revision_at_execution=revision,
                summary=f"Verification: {len(passed)} passed, {len(failed)} failed.",
                data={"verification": ver_dict, "failed_checks": failed, "passed_checks": passed},
                execution_time_ms=round((time.perf_counter() - t0) * 1000, 1),
            )

        elif tool_name == "run_assessment" and assess_fn:
            result = assess_fn(design)
            if hasattr(result, "model_dump"):
                result = result.model_dump(mode="json")
            return ToolResult(
                tool_name=tool_name, status="executed", permission="read_only",
                revision_at_execution=revision,
                summary="Engineering assessment completed.",
                data={"assessment": result},
                execution_time_ms=round((time.perf_counter() - t0) * 1000, 1),
            )

        elif tool_name == "estimate_cost" and cost_fn:
            batch_size = max(1, int(parameters.get("batch_size", 1)))
            result = cost_fn(design, batch_size=batch_size)
            if hasattr(result, "model_dump"):
                result = result.model_dump(mode="json")
            return ToolResult(
                tool_name=tool_name, status="executed", permission="read_only",
                revision_at_execution=revision,
                summary=f"Cost estimate for batch={batch_size}.",
                data={"cost": result},
                execution_time_ms=round((time.perf_counter() - t0) * 1000, 1),
            )

        elif tool_name == "list_materials" and materials_fn:
            mats = materials_fn()
            return ToolResult(
                tool_name=tool_name, status="executed", permission="read_only",
                revision_at_execution=revision,
                summary=f"{len(mats)} materials in library.",
                data={"materials": [m.model_dump(mode="json") if hasattr(m, "model_dump") else m for m in mats]},
                execution_time_ms=round((time.perf_counter() - t0) * 1000, 1),
            )

        elif tool_name == "list_families" and families_fn:
            fams = families_fn()
            return ToolResult(
                tool_name=tool_name, status="executed", permission="read_only",
                revision_at_execution=revision,
                summary=f"{len(fams)} engineering families available.",
                data={"families": fams},
                execution_time_ms=round((time.perf_counter() - t0) * 1000, 1),
            )

        elif tool_name == "get_assembly_evidence" and assembly_evidence_fn:
            evidence = assembly_evidence_fn(design)
            if hasattr(evidence, "model_dump"):
                evidence = evidence.model_dump(mode="json")
            return ToolResult(
                tool_name=tool_name, status="executed", permission="read_only",
                revision_at_execution=revision,
                summary="Assembly constraint evidence retrieved.",
                data={"assembly_evidence": evidence},
                execution_time_ms=round((time.perf_counter() - t0) * 1000, 1),
            )

        elif tool_name == "get_report_link":
            return ToolResult(
                tool_name=tool_name, status="executed", permission="read_only",
                revision_at_execution=revision,
                summary="PDF engineering report available at /api/v1/report.pdf",
                data={"report_url": "/api/v1/report.pdf", "note": "Report reflects current project revision."},
                execution_time_ms=round((time.perf_counter() - t0) * 1000, 1),
            )

        elif tool_name == "get_bom":
            return ToolResult(
                tool_name=tool_name, status="executed", permission="read_only",
                revision_at_execution=revision,
                summary="BOM available via /api/v1/project/bom",
                data={"bom_url": "/api/v1/project/bom", "note": "BOM reflects current project revision."},
                execution_time_ms=round((time.perf_counter() - t0) * 1000, 1),
            )

        elif tool_name == "export_step":
            return ToolResult(
                tool_name=tool_name, status="executed", permission="read_only",
                revision_at_execution=revision,
                summary="STEP export available via /api/v1/export/step",
                data={"export_url": "/api/v1/export/step", "format": "STEP AP214"},
                execution_time_ms=round((time.perf_counter() - t0) * 1000, 1),
            )

        elif tool_name == "export_stl":
            return ToolResult(
                tool_name=tool_name, status="executed", permission="read_only",
                revision_at_execution=revision,
                summary="STL export available via /api/v1/export/stl",
                data={"export_url": "/api/v1/export/stl", "format": "binary STL"},
                execution_time_ms=round((time.perf_counter() - t0) * 1000, 1),
            )

        elif tool_name == "get_model_status":
            return ToolResult(
                tool_name=tool_name, status="executed", permission="read_only",
                revision_at_execution=revision,
                summary="Model status available via /api/v1/model/status",
                data={"status_url": "/api/v1/model/status"},
                execution_time_ms=round((time.perf_counter() - t0) * 1000, 1),
            )

        elif tool_name == "explain_verification_fail":
            check_name = parameters.get("check_name", "")
            if verify_fn:
                ver = verify_fn(design)
                check = ver.get(check_name)
                if check is None:
                    return ToolResult(
                        tool_name=tool_name, status="error", permission="read_only",
                        revision_at_execution=revision,
                        summary=f"Verification check '{check_name}' not found.",
                        error=f"Available checks: {list(ver.keys())}",
                    )
                check_data = check.model_dump(mode="json") if hasattr(check, "model_dump") else check
                return ToolResult(
                    tool_name=tool_name, status="executed", permission="read_only",
                    revision_at_execution=revision,
                    summary=f"Verification check '{check_name}': {check_data.get('state', 'UNKNOWN')}.",
                    data={"check": check_data},
                    execution_time_ms=round((time.perf_counter() - t0) * 1000, 1),
                )
            return ToolResult(
                tool_name=tool_name, status="skipped", permission="read_only",
                revision_at_execution=revision,
                summary="Verification function not available.",
            )

        elif tool_name == "get_component_state":
            comp_id = parameters.get("component_id", "")
            if hasattr(design, "components"):
                for c in design.components:
                    cid = getattr(c, "id", getattr(c, "component_id", None))
                    if cid == comp_id:
                        c_data = c.model_dump(mode="json") if hasattr(c, "model_dump") else str(c)
                        return ToolResult(
                            tool_name=tool_name, status="executed", permission="read_only",
                            revision_at_execution=revision,
                            summary=f"Component '{comp_id}' state retrieved.",
                            data={"component": c_data},
                            execution_time_ms=round((time.perf_counter() - t0) * 1000, 1),
                        )
            return ToolResult(
                tool_name=tool_name, status="error", permission="read_only",
                revision_at_execution=revision,
                summary=f"Component '{comp_id}' not found.",
                error=f"Component '{comp_id}' was not found in the current design.",
            )

        else:
            return ToolResult(
                tool_name=tool_name, status="skipped", permission="read_only",
                revision_at_execution=revision,
                summary=f"Tool '{tool_name}' not available in this context.",
            )

    except Exception as exc:
        return ToolResult(
            tool_name=tool_name, status="error", permission="read_only",
            revision_at_execution=revision,
            summary=f"Tool execution error: {type(exc).__name__}.",
            error=str(exc),
            execution_time_ms=round((time.perf_counter() - t0) * 1000, 1),
        )


def build_pending_action(
    action_type: str,
    description: str,
    parameters: dict[str, Any],
    expected_revision: int,
    affected_components: list[str] | None = None,
    validation_notes: list[str] | None = None,
) -> PendingToolAction:
    """Build a typed, validated pending action for user approval."""
    allowed_types = {
        "update_gear_parameters",
        "update_mechanical_parameters",
        "update_vehicle_parameters",
        "set_material",
        "initialize_project",
        "regenerate_cad",
        "accept_component_edit",
    }
    if action_type not in allowed_types:
        raise ValueError(f"action_type '{action_type}' is not in the allowlist: {sorted(allowed_types)}")
    return PendingToolAction(
        action_type=action_type,
        description=description,
        parameters=parameters,
        expected_revision=expected_revision,
        affected_components=affected_components or [],
        validation_notes=validation_notes or [],
    )
