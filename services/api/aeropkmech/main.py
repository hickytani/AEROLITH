from __future__ import annotations

import os
import html
import hashlib
import json
import uuid
import re
import math
import tempfile
from threading import RLock
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal
from zipfile import ZIP_DEFLATED, ZipFile

from fastapi import BackgroundTasks, FastAPI, HTTPException, Query, UploadFile, File
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.responses import JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator
from reportlab.lib import colors
from reportlab.lib.pagesizes import letter
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
from io import BytesIO

from . import cad, cad_engine, store
from . import artifacts as artifact_store
from . import assessment as assessment_engine
from . import assistant as assistant_engine
from . import ai_conversation as ai_conv_engine
from . import tool_orchestration as tool_orch_engine
from . import calc_framework
from . import costing as costing_engine
from . import project_bom as project_bom_engine
from . import domain_calcs as _domain_calcs  # registers calculation providers
from . import materials as materials_lib
from . import mechanical as mech_domain
from . import mechanical_closure as mech_closure
from . import engineering_inputs as input_engine
from . import cad_generation as cad_generation_engine
from . import component_library
from . import orchestration as orch_engine
from .assemblies import build_assembly_evidence
from .domain import Design, EditRequest, InterpretRequest
from .automotive import (COMPONENT_INFO, VEHICLE_DRAWING_VERSION, VEHICLE_EDITABLE_PARAMETERS, VEHICLE_GENERATOR_VERSION, VehicleDesign, VehicleGenerationRequest, VehicleParameterEditRequest, make_vehicle_design, propagate_vehicle_edits, vehicle_bom, vehicle_manifest, vehicle_verification, vehicle_component_solids, build_vehicle_assembly, export_vehicle_drawing_pdf, export_vehicle_component_stl, export_vehicle_step, export_vehicle_stl)
from .engineering import calculation_details, derive, validate
from .drawings import GEAR_DRAWING_VERSION, MECHANICAL_DRAWING_VERSION, gear_pair_reference_pdf, mechanical_assembly_reference_pdf
from .modifications import (
    GEAR_COMPONENT_PARAMETER_MAP,
    MECHANICAL_COMPONENT_PARAMETER_MAP,
    ComponentEditApplyRequest,
    ComponentEditPreviewRequest,
    gear_bom,
    preview_component_edit,
)
from .families import (
    IMPLEMENTED_FAMILIES,
    PLANNED_FAMILY_AREAS,
    FamilyInitializationRequest,
    GearExperimentRequest,
    UnsupportedDesignFamily,
    get_family,
    list_families,
)
from .intelligence import ParameterEditProposal, extract, propose_parameter_edit, propose_specification, assess_field_grounding, GroundingVerdict
from .model_platform import (
    ComponentAnswer, InferenceStatus, ModelRegistry, ModelState, ModelUnavailable, OllamaProvider,
    OllamaRequirementProvider, component_context, configured_runtime_model, redact_sensitive, validate_split_files, validate_tool_proposal,
)
from .verification import VerificationState, summarize

app = FastAPI(title="AeroPKmech API", version="0.2.0", description="Versioned educational spur gear design workflow")
app.add_middleware(CORSMiddleware, allow_origins=["http://127.0.0.1:3000", "http://localhost:3000"], allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"], allow_headers=["*"])
ROOT = Path(__file__).resolve().parents[3]
ARTIFACTS = Path(os.environ.get("AEROPKMECH_ARTIFACTS_DIR", ROOT / "artifacts"))
PUBLIC = ROOT / "public"
LEARNING = Path(os.environ.get("AEROPKMECH_LEARNING_DIR", ROOT / "data" / "learning"))
MODEL_REGISTRY = ModelRegistry(Path(os.environ.get("AEROPKMECH_MODEL_REGISTRY", ROOT / "data" / "models" / "registry.json")))
_LEARNING_LOCK = RLock()
_CAD_EXPORT_LOCK = RLock()
THREE_VENDOR = ROOT / "node_modules" / "three"
if THREE_VENDOR.is_dir():
    app.mount("/vendor", StaticFiles(directory=THREE_VENDOR), name="three-vendor")


class ArtifactExecutionError(RuntimeError):
    pass


def require_current_revision(design):
    latest = store.load()
    if (latest.id, latest.family, latest.revision, latest.model_dump(mode="json")) != (design.id, design.family, design.revision, design.model_dump(mode="json")):
        raise HTTPException(status_code=409, detail=f"Design changed while generating revision {design.revision}; export was discarded.", headers={"X-Design-Revision":str(latest.revision)})


def publish_current_revision_artifact(data: bytes, design, kind: str, extension: str, generator_version: str):
    with store.PROJECT_WRITE_LOCK:
        require_current_revision(design)
        return artifact_store.publish(data, ARTIFACTS, design, kind, extension, generator_version)


def _export_reference_shape(design):
    if design.family == "electric_vehicle":
        return build_vehicle_assembly(design).toCompound()
    if design.family == "mechanical_assembly":
        return mech_domain.build_mechanical_assembly(design).toCompound()
    return cad.build_assembly(design).toCompound()


def _component_reference_shape(design, component_id: str):
    if design.family == "electric_vehicle":
        return vehicle_component_solids(design)[component_id]
    if design.family == "mechanical_assembly":
        return mech_domain.mechanical_component_solids(design)[component_id]
    component = next(item for item in design.components if item.id == component_id)
    specs = cad.component_geometry_specs(design, component_id)
    solid = cad.gear_solid(
        component.teeth, design.requirements.module_mm, design.requirements.face_width_mm,
        specs["bore_diameter_mm"], design.requirements.pressure_angle_deg,
        specs["hub_diameter_mm"], specs["hub_length_mm"],
        specs["keyway_width_mm"], specs["keyway_depth_mm"],
    )
    return cad.gear_placement_transforms(design)[component_id].apply(solid)


def _build_assembly_evidence(design):
    with _CAD_EXPORT_LOCK:
        return build_assembly_evidence(design)


def _require_requested_revision(design, expected_revision: int | None) -> None:
    if expected_revision is not None and expected_revision != design.revision:
        raise HTTPException(
            status_code=409,
            detail=f"Requested revision {expected_revision} is not current; project revision is {design.revision}.",
            headers={"X-Design-Revision": str(design.revision)},
        )


def _project_component_ids(design) -> list[str]:
    if design.family == "electric_vehicle":
        return [component["id"] for component in vehicle_manifest(design)["components"]]
    ids = [component.id for component in design.components]
    if design.family == "mechanical_assembly":
        ids.extend(component.id for component in design.accessories)
        ids.extend(component["id"] for component in getattr(design, "reconstructed_components", []))
    return ids


def _project_drawing_bytes(design, target: Path | None = None) -> tuple[bytes, str]:
    if design.family == "spur_gear_pair":
        return gear_pair_reference_pdf(design), GEAR_DRAWING_VERSION
    if design.family == "mechanical_assembly":
        return mechanical_assembly_reference_pdf(design), MECHANICAL_DRAWING_VERSION
    if design.family == "electric_vehicle":
        if target is None:
            raise ValueError("A temporary output path is required for the EV layout drawing.")
        export_vehicle_drawing_pdf(design, target)
        return target.read_bytes(), VEHICLE_DRAWING_VERSION
    raise ValueError(f"Drawing generation is not supported for family '{design.family}'.")


def response(design: Design | VehicleDesign, assembly_evidence=None) -> dict:
    family = get_family(design.family, design.schema_version)
    family.validate_state(design)
    verification = {key: item.model_dump(mode="json") if hasattr(item, "model_dump") else item for key, item in family.verify(design).items()}
    result = {**design.model_dump(mode="json"), "derived": family.calculate(design), "verification": verification,
              "assembly_verification": assembly_evidence if assembly_evidence is not None else (
                  _build_assembly_evidence(design) if design.family in {"spur_gear_pair", "electric_vehicle", "mechanical_assembly"}
                  else {"family_id": design.family, "revision": design.revision, "overall_state": "PARTIAL", "checks": []}
              )}
    if design.family == "spur_gear_pair":
        hub_refs = ["hub_diameter_mm", "hub_length_mm"] if getattr(design.requirements, "hub_diameter_mm", None) is not None else []
        bore_refs = (["bore_diameter_mm"] if getattr(design.requirements, "bore_diameter_mm", None) is not None else []) + (["keyway_width_mm", "keyway_depth_mm"] if getattr(design.requirements, "keyway_width_mm", None) is not None else [])
        component_refs = {
            "pinion": ["pinion_teeth", "module_mm", "face_width_mm", "pressure_angle_deg"] + hub_refs + bore_refs,
            "gear": ["gear_teeth", "module_mm", "face_width_mm", "pressure_angle_deg"] + bore_refs,
            "gear-pair": ["input_torque_Nm", "input_speed_rpm", "gear_ratio"],
        }
        values = {**design.requirements.model_dump(exclude_none=True), "pinion_teeth": design.components[0].teeth, "gear_teeth": design.components[1].teeth}
        units = {"pinion_teeth":"teeth","gear_teeth":"teeth","gear_ratio":"ratio","module_mm":"mm","face_width_mm":"mm","pressure_angle_deg":"deg","input_torque_Nm":"N·m","input_speed_rpm":"rpm","hub_diameter_mm":"mm","hub_length_mm":"mm","bore_diameter_mm":"mm","keyway_width_mm":"mm","keyway_depth_mm":"mm"}
        trace = {name:{"canonical_target":f"requirements.{name}" if name not in {"pinion_teeth","gear_teeth"} else f"components.{name.removesuffix('_teeth')}.teeth","value":value,"unit":units.get(name, "mm"),"source":design.requirement_sources.get(name,"derived" if name=="gear_ratio" else "assumed"),"evidence":design.requirement_evidence.get(name),"quantity":design.parameter_quantities[name].model_dump(mode="json")} for name,value in values.items() if name in design.parameter_quantities}
        for item in trace.values():
            evidence=item["evidence"]
            if evidence and design.source_prompt:
                offset=design.source_prompt.find(evidence)
                if offset>=0: item["source_span"]={"start":offset,"end":offset+len(evidence),"text":evidence}
        return {**result, "requirement_traceability":{"source_prompt":design.source_prompt,"components":{key:refs for key,refs in component_refs.items()},"parameters":trace}, "calculations": calculation_details(design), "validation": validate(design)}
    if design.family == "mechanical_assembly":
        return {**result, "calculations": {"provenance": {"method_version": mech_domain.MECHANICAL_GENERATOR_VERSION, "design_revision": design.revision}, "results": []}, "validation": []}
    result["editable_parameters"]={name:{**metadata,"value":getattr(design.requirements,name).value,"source":getattr(design.requirements,name).source,"evidence":getattr(design.requirements,name).evidence} for name,metadata in VEHICLE_EDITABLE_PARAMETERS.items()}
    return {**result, "calculations":{"provenance":{"method_version":VEHICLE_GENERATOR_VERSION,"design_revision":design.revision},"results":[]}, "validation":{"state":"PARTIAL","issues":["Conceptual packaging geometry only; range and safety remain unresolved."]}}


def save_candidate_at_revision(candidate: Design | VehicleDesign, expected_revision: int) -> None:
    """Commit only if the canonical snapshot used to build this candidate is current."""
    try:
        store.save_if_revision(candidate, expected_revision)
    except store.ProjectRevisionConflict as exc:
        raise HTTPException(
            status_code=409,
            detail=f"Project revision advanced from {exc.expected_revision} to {exc.current_revision}. Reload and review before committing.",
            headers={"X-Design-Revision": str(exc.current_revision)},
        ) from exc


@app.exception_handler(store.ProjectStateError)
async def project_state_error(_, exc: store.ProjectStateError):
    return JSONResponse(status_code=503, content={"detail": str(exc), "verification": {"state": VerificationState.EXECUTION_ERROR.value}})


@app.exception_handler(store.ProjectPersistenceError)
async def project_persistence_error(_, exc: store.ProjectPersistenceError):
    return JSONResponse(status_code=500, content={"detail": str(exc), "verification": {"state": VerificationState.EXECUTION_ERROR.value}})


@app.exception_handler(ArtifactExecutionError)
async def artifact_execution_error(_, exc: ArtifactExecutionError):
    return JSONResponse(status_code=500, content={"detail": str(exc), "verification": {"state": VerificationState.EXECUTION_ERROR.value}})


@app.get("/api/v1/health")
def health():
    return {"ok": True, "service": "AeroPKmech API", "kernel": "CadQuery / Open CASCADE", "state": "local-file"}


@app.get("/api/v1/model/status")
async def model_status():
    model_name, model_id = configured_runtime_model(MODEL_REGISTRY, os.environ.get("AEROPKMECH_OLLAMA_MODEL", ""))
    if not model_name:
        return {"provider": "deterministic-fallback", "configured": False, "available": False,
                "status": "DISABLED", "model_id": None, "note": "No local model is selected. Deterministic workflows remain active."}
    try:
        provider = OllamaProvider(model_name, os.environ.get("AEROPKMECH_OLLAMA_URL", "http://127.0.0.1:11434"))
    except ValueError:
        return {"provider": "ollama-local", "model": model_name, "model_id": model_id, "configured": True,
                "available": False, "service_reachable": False, "model_installed": False,
                "status": "INVALID_CONFIGURATION", "endpoint": "loopback-only"}
    probe = await provider.probe()
    return {"provider": "ollama-local", "model": model_name, "model_id": model_id, "configured": True,
            "available": probe["service_reachable"] and probe["model_installed"], **probe,
            "endpoint": "loopback-only", "inference_tested": False}


class ComponentQuestion(BaseModel):
    model_config = ConfigDict(extra="forbid")
    component_id: str = Field(min_length=1, max_length=100, pattern=r"^[A-Za-z0-9_-]+$")
    question: str = Field(min_length=3, max_length=2000)


@app.post("/api/v1/components/explain")
async def explain_component(request: ComponentQuestion):
    design = store.load()
    try:
        context = component_context(design, request.component_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    deterministic = ComponentAnswer(
        answer=(f"{context['component'].get('name', context['component'].get('id'))} is a {context['component'].get('role', context['component'].get('family', 'component'))} in revision {design.revision}. "
                "The values below come from the committed project; conceptual envelope geometry does not establish structural or safety performance."),
        evidence=[f"Current family: {design.family}", f"Canonical project revision: {design.revision}"],
        limitations=["This response is grounded in stored project metadata; no independent strength, safety, or performance analysis is implied."],
    )
    model_name, model_id = configured_runtime_model(MODEL_REGISTRY, os.environ.get("AEROPKMECH_OLLAMA_MODEL", ""))
    if not model_name:
        return {**deterministic.model_dump(), "provider": "deterministic-context", "model_available": False, "model_status": "DISABLED", "inference_succeeded": False, "revision": design.revision}
    try:
        provider = OllamaProvider(model_name, os.environ.get("AEROPKMECH_OLLAMA_URL", "http://127.0.0.1:11434"))
    except ValueError:
        return {**deterministic.model_dump(), "provider": "deterministic-context", "model_available": False, "model_status": "INVALID_CONFIGURATION", "inference_succeeded": False, "revision": design.revision}
    probe = await provider.probe()
    if not probe["service_reachable"] or not probe["model_installed"]:
        return {**deterministic.model_dump(), "provider": "deterministic-context", "model_available": probe["model_installed"], "model_status": probe["status"], "inference_succeeded": False, "revision": design.revision}
    system = ("Answer a question about the selected engineering component using only supplied JSON context. "
              "Do not infer ratings, materials, safety, achieved range, or missing specifications. Return JSON with answer, evidence, limitations. "
              "The result is advisory and cannot change the design.")
    prompt = json.dumps({"question": request.question, "context": context}, ensure_ascii=False)[:12000]
    try:
        raw = await provider.generate(prompt, system=system)
        answer = ComponentAnswer.model_validate_json(raw)
        current = store.load()
        if current.revision != design.revision:
            raise HTTPException(status_code=409, detail="Project changed while the component explanation was being generated.", headers={"X-Design-Revision": str(current.revision)})
        return {**answer.model_dump(), "provider": "ollama-local", "model": model_name, "model_id": model_id, "model_available": True, "model_status": "INFERENCE_SUCCEEDED", "inference_succeeded": True, "revision": design.revision}
    except ModelUnavailable as exc:
        return {**deterministic.model_dump(), "provider": "deterministic-context", "model_available": True, "revision": design.revision, "model_status": exc.code, "inference_succeeded": False}
    except (ValueError, json.JSONDecodeError):
        return {**deterministic.model_dump(), "provider": "deterministic-context", "model_available": True, "revision": design.revision, "model_status": "INVALID_MODEL_OUTPUT", "inference_succeeded": False}


class TraceCapture(BaseModel):
    model_config = ConfigDict(extra="forbid")
    opt_in: Literal[True]
    input_text: str = Field(min_length=1, max_length=20000)
    structured_output: dict = Field(default_factory=dict)
    tool_results: list[dict] = Field(default_factory=list, max_length=50)
    correction: str | None = Field(default=None, max_length=10000)
    final_revision: int | None = Field(default=None, ge=1)


class ModelCandidateMetadata(BaseModel):
    model_config = ConfigDict(extra="forbid")
    model_id: str = Field(min_length=1, max_length=120)
    runtime_model: str = Field(min_length=1, max_length=120, pattern=r"^[A-Za-z0-9_.:-]+$")
    base_model: str = Field(min_length=1, max_length=200)
    base_revision: str = Field(pattern=r"^[0-9a-f]{40}$")
    dataset_version: str = Field(min_length=1, max_length=100)
    dataset_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    training_config_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    adapter_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    evaluation_suite: str = Field(min_length=1, max_length=100)
    metrics: dict
    environment: dict


class ModelTransitionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    state: Literal["EVALUATED", "APPROVED", "REJECTED", "ACTIVE"]
    metrics: dict | None = None
    decision: str | None = Field(default=None, max_length=1000)


@app.post("/api/v1/learning/traces")
def capture_learning_trace(request: TraceCapture):
    if os.environ.get("AEROPKMECH_ENABLE_TRAINING_CAPTURE", "false").lower() != "true":
        raise HTTPException(status_code=403, detail="Training data capture is disabled. Enable it explicitly in local configuration first.")
    trace_id = f"trace-{uuid.uuid4().hex}"
    record = {"id": trace_id, "captured_at": datetime.now(timezone.utc).isoformat(),
              "origin": "opt_in_execution_trace", "review_status": "UNREVIEWED",
              "input_text": redact_sensitive(request.input_text),
              "structured_output": json.loads(redact_sensitive(json.dumps(request.structured_output, ensure_ascii=False))),
              "tool_results": json.loads(redact_sensitive(json.dumps(request.tool_results, ensure_ascii=False))),
              "correction": redact_sensitive(request.correction) if request.correction else None,
              "final_revision": request.final_revision, "curation": "raw_only"}
    directory = LEARNING / "raw-traces"
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{trace_id}.json"
    with _LEARNING_LOCK:
        path.write_text(json.dumps(record, indent=2, ensure_ascii=False), encoding="utf-8")
    return {"id": trace_id, "stored": True, "review_status": "UNREVIEWED", "curation": "raw_only"}


@app.delete("/api/v1/learning/traces/{trace_id}")
def delete_learning_trace(trace_id: str):
    if not re.fullmatch(r"trace-[0-9a-f]{32}", trace_id):
        raise HTTPException(status_code=404, detail="Trace not found.")
    path = LEARNING / "raw-traces" / f"{trace_id}.json"
    if not path.is_file():
        raise HTTPException(status_code=404, detail="Trace not found.")
    quarantine = LEARNING / "quarantine"
    quarantine.mkdir(parents=True, exist_ok=True)
    with _LEARNING_LOCK:
        os.replace(path, quarantine / f"{trace_id}.json")
    return {"id": trace_id, "deleted": True, "quarantined": True}


class TraceCuration(BaseModel):
    model_config = ConfigDict(extra="forbid")
    human_reviewed: Literal[True]
    reviewer: str = Field(min_length=1, max_length=100)
    source_license: str = Field(min_length=1, max_length=200)
    task_category: Literal["requirement_extraction", "constraint_interpretation", "assembly_planning", "engineering_tool_use", "component_understanding", "change_impact", "failure_handling", "engineering_explanation"]
    expected_output: dict


class TraceReview(BaseModel):
    model_config = ConfigDict(extra="forbid")
    decision: Literal["APPROVED", "REJECTED"]
    reviewer: str = Field(min_length=1, max_length=100)
    review_note: str = Field(min_length=1, max_length=2000)


@app.post("/api/v1/learning/traces/{trace_id}/review")
def review_learning_trace(trace_id: str, request: TraceReview):
    if not re.fullmatch(r"trace-[0-9a-f]{32}", trace_id):
        raise HTTPException(status_code=404, detail="Trace not found.")
    path = LEARNING / "raw-traces" / f"{trace_id}.json"
    if not path.is_file():
        raise HTTPException(status_code=404, detail="Trace not found.")
    with _LEARNING_LOCK:
        record = json.loads(path.read_text(encoding="utf-8"))
        record["review_status"] = request.decision
        record["review"] = {"reviewer": request.reviewer, "note": redact_sensitive(request.review_note), "reviewed_at": datetime.now(timezone.utc).isoformat()}
        path.write_text(json.dumps(record, indent=2, ensure_ascii=False), encoding="utf-8")
    return {"id": trace_id, "review_status": request.decision}


@app.post("/api/v1/learning/traces/{trace_id}/curate")
def curate_learning_trace(trace_id: str, request: TraceCuration):
    if not re.fullmatch(r"trace-[0-9a-f]{32}", trace_id):
        raise HTTPException(status_code=404, detail="Trace not found.")
    raw_path = LEARNING / "raw-traces" / f"{trace_id}.json"
    if not raw_path.is_file():
        raise HTTPException(status_code=404, detail="Trace not found.")
    raw = json.loads(raw_path.read_text(encoding="utf-8"))
    if raw.get("review_status") != "APPROVED":
        raise HTTPException(status_code=409, detail="Only explicitly approved traces can be curated.")
    example = {"id": trace_id, "task_category": request.task_category, "input": raw["input_text"],
               "context": {"tool_results": raw["tool_results"], "final_revision": raw["final_revision"]},
               "expected_output": request.expected_output, "schema_version": "1.0",
               "provenance": {"origin": "reviewed_execution_trace", "reviewer": request.reviewer,
                              "source_license": request.source_license, "review_status": "APPROVED"},
               "dataset_version": "engineering-v2.0.0", "validation": {"secrets_redacted": True, "human_reviewed": True}}
    target = LEARNING / "curated" / "engineering-v2.jsonl"
    target.parent.mkdir(parents=True, exist_ok=True)
    with _LEARNING_LOCK:
        existing = target.read_text(encoding="utf-8").splitlines() if target.exists() else []
        if any(json.loads(line).get("id") == trace_id for line in existing if line.strip()):
            raise HTTPException(status_code=409, detail="Trace is already in the curated dataset.")
        with target.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(example, ensure_ascii=False) + "\n")
            stream.flush()
            os.fsync(stream.fileno())
    return {"id": trace_id, "curated": True, "dataset_version": "engineering-v2", "review_status": "APPROVED"}


@app.get("/api/v1/learning/dataset/status")
def learning_dataset_status(version: Literal["1.0.0", "engineering-v2.0.0"] = "1.0.0"):
    try:
        directory = LEARNING if version == "1.0.0" else LEARNING / "engineering-v2"
        return validate_split_files(directory)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        raise HTTPException(status_code=422, detail=f"Dataset validation failed: {exc}") from exc


@app.post("/api/v1/engineering/tools/validate-proposal")
def validate_engineering_tool_proposal(payload: dict):
    try:
        return validate_tool_proposal(payload)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.get("/api/v1/models/registry")
def get_model_registry():
    try:
        return MODEL_REGISTRY.read()
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        raise HTTPException(status_code=503, detail=f"Model registry is unavailable: {exc}") from exc


@app.post("/api/v1/models/registry/candidates", status_code=201)
def register_model_candidate(request: ModelCandidateMetadata):
    try:
        return MODEL_REGISTRY.register(request.model_dump())
    except (OSError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.patch("/api/v1/models/registry/{model_id}")
def transition_model_candidate(model_id: str, request: ModelTransitionRequest):
    try:
        return MODEL_REGISTRY.transition(model_id, ModelState(request.state), metrics=request.metrics, decision=request.decision)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (OSError, ValueError) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@app.post("/api/v1/models/registry/rollback")
def rollback_active_model():
    try:
        model_id = MODEL_REGISTRY.rollback()
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        raise HTTPException(status_code=503, detail=f"Model registry is unavailable: {exc}") from exc
    if model_id is None:
        raise HTTPException(status_code=409, detail="No approved rollback model is recorded.")
    return {"active_model_id": model_id, "rolled_back": True}


@app.get("/api/v1/platform/openapi", include_in_schema=False)
def platform_openapi():
    """Live API contract used by the local developer portal."""
    return app.openapi()


@app.get("/api/v1/design-families")
def design_families():
    return {
        "families": [item.__dict__ for item in list_families()],
        "planned_areas": list(PLANNED_FAMILY_AREAS),
        "persistence": "Named local projects are saved independently and can be reopened from the Studio project switcher.",
    }


@app.get("/api/v1/project")
def get_project():
    return response(store.load())


@app.post("/api/v1/project/initialize")
def initialize_project(request: FamilyInitializationRequest):
    try:
        family = get_family(request.family_id, request.schema_version)
    except UnsupportedDesignFamily as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    current = store.load()
    candidate = family.default_design()
    candidate.id = f"local-{uuid.uuid4().hex[:12]}"
    if hasattr(candidate, "parameter_records"):
        candidate.parameter_records = {}
    candidate.revision = current.revision + 1
    candidate.history = [*current.history, {"revision": current.revision, "changed_at": current.updated_at, "design": current.model_dump(mode="json", exclude={"history"})}]
    candidate.updated_at = datetime.now(timezone.utc).isoformat()
    if candidate.family == "electric_vehicle":
        from .automotive import VehicleDesign
        candidate = VehicleDesign.model_validate(candidate.model_dump(mode="json"))
    elif candidate.family == "mechanical_assembly":
        candidate = mech_domain.MechanicalDesign.model_validate(candidate.model_dump(mode="json"))
    else:
        candidate = Design.model_validate(candidate.model_dump(mode="json"))
    family.validate_state(candidate)
    store.save(candidate)
    return response(candidate)


@app.post("/api/v1/project/demo")
def restore_demo_project():
    current = store.load()
    candidate = store.default_design()
    candidate.parameter_records = {}
    candidate.revision = current.revision + 1
    candidate.history = [*current.history, {"revision": current.revision, "changed_at": current.updated_at, "design": current.model_dump(mode="json", exclude={"history"})}]
    candidate.updated_at = datetime.now(timezone.utc).isoformat()
    candidate = Design.model_validate(candidate.model_dump(mode="json"))
    store.save(candidate)
    return response(candidate)


class RestoreRevisionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_revision: int | None = None


@app.get("/api/v1/project/history")
def get_project_history():
    """Return the sequential, bounded audit history of all committed design revisions."""
    current = store.load()
    revisions = []
    for entry in current.history:
        rev = entry.get("revision")
        d = entry.get("design", {})
        revisions.append({
            "revision": rev,
            "changed_at": entry.get("changed_at"),
            "family": d.get("family"),
            "requirements": d.get("requirements", {}),
            "restored_from_revision": entry.get("restored_from_revision"),
            "is_active": False,
        })
    revisions.append({
        "revision": current.revision,
        "changed_at": current.updated_at,
        "family": current.family,
        "requirements": current.requirements.model_dump(exclude_none=True) if hasattr(current.requirements, "model_dump") else {},
        "is_active": True,
    })
    return {
        "current_revision": current.revision,
        "total_revisions": len(revisions),
        "history": revisions,
    }


@app.get("/api/v1/project/history/{revision}")
def get_historical_revision(revision: int):
    """Inspect the full design snapshot and derived parameters for any past revision."""
    current = store.load()
    if revision == current.revision:
        return response(current)
    for entry in current.history:
        if entry.get("revision") == revision:
            raw = entry.get("design")
            if not raw:
                break
            if raw.get("family") == "electric_vehicle":
                from .automotive import VehicleDesign
                hist_design = VehicleDesign.model_validate(raw)
            elif raw.get("family") == "mechanical_assembly":
                hist_design = mech_domain.MechanicalDesign.model_validate(raw)
            else:
                hist_design = Design.model_validate(raw)
            return response(hist_design)
    raise HTTPException(status_code=404, detail=f"Revision {revision} not found in project history.")


@app.post("/api/v1/project/restore/{revision}")
def restore_historical_revision(revision: int, request: RestoreRevisionRequest | None = None):
    """Explicitly restore a past revision as a new canonical revision, preserving history."""
    current = store.load()
    if request and request.expected_revision is not None and request.expected_revision != current.revision:
        raise HTTPException(
            status_code=409,
            detail=f"Project revision advanced from {request.expected_revision} to {current.revision}.",
            headers={"X-Design-Revision": str(current.revision)},
        )
    if revision == current.revision:
        raise HTTPException(status_code=400, detail=f"Revision {revision} is already the active revision.")
    target_entry = None
    for entry in current.history:
        if entry.get("revision") == revision:
            target_entry = entry
            break
    if not target_entry or "design" not in target_entry:
        raise HTTPException(status_code=404, detail=f"Revision {revision} not found in project history.")

    historical_raw = target_entry["design"]
    new_revision = current.revision + 1
    new_history = [*current.history, {
        "revision": current.revision,
        "changed_at": current.updated_at,
        "design": current.model_dump(mode="json", exclude={"history"}),
        "restored_from_revision": revision,
    }]
    if historical_raw.get("family") == "electric_vehicle":
        from .automotive import VehicleDesign
        candidate = VehicleDesign.model_validate(historical_raw)
    elif historical_raw.get("family") == "mechanical_assembly":
        candidate = mech_domain.MechanicalDesign.model_validate(historical_raw)
    else:
        candidate = Design.model_validate(historical_raw)
    candidate.revision = new_revision
    candidate.history = new_history
    candidate.updated_at = datetime.now(timezone.utc).isoformat()
    # Gear and EV snapshots carry quantity provenance that must be rebuilt
    # from the restored requirements. MechanicalDesign has neither field.
    if hasattr(candidate, "parameter_quantities"):
        candidate.parameter_quantities = {}
    if hasattr(candidate, "parameter_records"):
        candidate.parameter_records = {}

    family = get_family(candidate.family, candidate.schema_version)
    family.validate_state(candidate)
    save_candidate_at_revision(candidate, current.revision)
    return response(candidate)


@app.post("/api/v1/learn/spur-gear/experiment")
def gear_experiment(parameters: GearExperimentRequest):
    """Evaluate lesson inputs with the real deterministic gear equations, without persistence."""
    current = store.load()
    design = IMPLEMENTED_FAMILIES["spur_gear_pair"].default_design()
    values = parameters.model_dump()
    design.components[0].teeth = values["pinion_teeth"]
    design.components[1].teeth = values["gear_teeth"]
    for key in ("module_mm", "face_width_mm", "pressure_angle_deg", "input_torque_Nm", "input_speed_rpm"):
        setattr(design.requirements, key, values[key])
    design.requirements.gear_ratio = values["gear_teeth"] / values["pinion_teeth"]
    design.revision = current.revision
    design.parameter_quantities = {}
    design.parameter_records = {}
    design = Design.model_validate(design.model_dump(mode="json"))
    details = calculation_details(design)
    details["provenance"].update({"design_revision": None, "source_revision": current.revision, "context": "uncommitted learning experiment"})
    for item in details["results"]:
        item["design_revision"] = None
        item["source_revision"] = current.revision
    return {"parameters": values, "derived": derive(design), "calculations": details}


@app.patch("/api/v1/project")
def edit_project(edit: EditRequest):
    current = store.load()
    if current.family != "spur_gear_pair":
        endpoint = "/api/v1/project/mechanical" if current.family == "mechanical_assembly" else "/api/v1/project/vehicle/generate"
        raise HTTPException(status_code=422, detail=f"This project belongs to the {current.family} family. Submit reviewed parameters to {endpoint}.")
    values = edit.model_dump(exclude_none=True)
    expected_revision = values.pop("expected_revision", None)
    source_prompt = values.pop("source_prompt", None)
    requirement_sources = values.pop("requirement_sources", {})
    requirement_evidence = values.pop("requirement_evidence", {})
    changed_names = set(values)
    if expected_revision is not None and expected_revision != current.revision:
        raise HTTPException(
            status_code=409,
            detail=f"Project revision advanced from {expected_revision} to {current.revision}. Reload and review the current design before applying edits.",
            headers={"X-Design-Revision": str(current.revision)},
        )
    candidate = current.model_copy(deep=True)
    candidate.history.append({"revision": current.revision, "changed_at": current.updated_at, "design": current.model_dump(mode="json", exclude={"history"})})
    if "pinion_teeth" in values:
        candidate.components[0].teeth = values.pop("pinion_teeth")
    if "gear_teeth" in values:
        candidate.components[1].teeth = values.pop("gear_teeth")
    for key, value in values.items():
        setattr(candidate.requirements, key, value)
    angle_assumption = (
        "Ordinary unshifted external spur gears; sampled involute flanks at "
        f"{candidate.requirements.pressure_angle_deg:g}° pressure angle."
    )
    candidate.assumptions = [angle_assumption, *(
        item for item in candidate.assumptions
        if not item.startswith("Ordinary unshifted external spur gears; sampled involute flanks at ")
    )]
    candidate.requirements.gear_ratio = candidate.components[1].teeth / candidate.components[0].teeth
    if source_prompt is not None:
        candidate.source_prompt = source_prompt
        candidate.requirement_sources = dict(requirement_sources)
        candidate.requirement_evidence = dict(requirement_evidence)
    else:
        candidate.requirement_sources.update(requirement_sources)
        candidate.requirement_evidence.update(requirement_evidence)
    for name in changed_names:
        if name not in requirement_sources:
            candidate.requirement_sources[name] = "user-provided"
        if name not in requirement_evidence:
            candidate.requirement_evidence.pop(name, None)
    if changed_names.intersection({"pinion_teeth", "gear_teeth"}):
        candidate.requirement_sources["gear_ratio"] = "derived"
        candidate.requirement_evidence.pop("gear_ratio", None)
    candidate.revision += 1
    candidate.updated_at = datetime.now(timezone.utc).isoformat()
    # Canonical numeric fields remain API-compatible; rebuild their additive
    # versioned quantity envelopes for this candidate revision.
    candidate.parameter_quantities = {}
    candidate.parameter_records = {}
    # Validate the complete candidate (including cross-field invariants) before persistence.
    try:
        candidate = Design.model_validate(candidate.model_dump(mode="json"))
        # Generate and verify the full candidate geometry before persistence. If
        # profile construction or a geometry-backed check fails, the old revision
        # and its artifacts remain canonical.
        assembly_evidence = _build_assembly_evidence(candidate)
    except (ValueError, ValidationError) as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    save_candidate_at_revision(candidate, current.revision)
    return response(candidate, assembly_evidence)


@app.post("/api/v1/project/interpret")
async def interpret(request: InterpretRequest):
    model_name, _ = configured_runtime_model(MODEL_REGISTRY, os.environ.get("AEROPKMECH_OLLAMA_MODEL", ""))
    use_model = os.environ.get("AEROPKMECH_ENABLE_MODEL_EXTRACTION", "false").lower() == "true"
    extracted_obj = None
    if model_name and use_model:
        provider = OllamaRequirementProvider(model_name, os.environ.get("AEROPKMECH_OLLAMA_URL", "http://127.0.0.1:11434"))
        try:
            result = await extract(request.text, provider)
            extracted_obj = result
            result_dict = result.model_dump(mode="json")
            result_dict["model_status"] = "PROPOSED_REQUIRES_REVIEW" if result.inference_path == "local_slm" else "FALLBACK_TO_DETERMINISTIC"
            result_dict["inference_succeeded"] = result.inference_path == "local_slm"
            result_dict["inference_path"] = result.inference_path
        except ModelUnavailable as exc:
            extracted_obj = await extract(request.text)
            fallback = extracted_obj.model_dump(mode="json")
            fallback["model_status"] = exc.code
            fallback["inference_succeeded"] = False
            fallback["inference_path"] = "deterministic_fallback"
            result_dict = fallback
        except ValueError:
            extracted_obj = await extract(request.text)
            fallback = extracted_obj.model_dump(mode="json")
            fallback["model_status"] = "INVALID_MODEL_OUTPUT"
            fallback["inference_succeeded"] = False
            fallback["inference_path"] = "deterministic_fallback"
            result_dict = fallback
    else:
        result = await extract(request.text)
        extracted_obj = result
        result_dict = result.model_dump(mode="json")
        result_dict["inference_path"] = "deterministic"

    proposal_data = result_dict.get("proposal", {})
    grounding = {}
    for field, val in proposal_data.items():
        verdict = assess_field_grounding(field, val, request.text, extraction=extracted_obj)
        grounding[field] = verdict.as_dict()
    result_dict["field_grounding"] = grounding
    return result_dict


class ChangeImpactRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_revision: int = Field(ge=1)
    changed_parameters: list[str] = Field(min_length=1, max_length=30)


@app.post("/api/v1/project/change-impact")
def project_change_impact(request: ChangeImpactRequest):
    design = store.load()
    if request.expected_revision != design.revision:
        raise HTTPException(status_code=409, detail="Project revision changed; reload before previewing change impact.", headers={"X-Design-Revision": str(design.revision)})
    if design.family == "electric_vehicle":
        allowed = set(type(design.requirements).model_fields) - {"propulsion_layout"}
        affected = ["vehicle component geometry", "assembly STEP/STL", "layout drawing PDF", "manifest JSON", "BOM JSON", "calculations and dimensional checks"]
    else:
        allowed = set(type(design.requirements).model_fields) | {"pinion_teeth", "gear_teeth"}
        affected = ["affected gear component meshes", "assembly STEP/STL", "engineering report", "kinematic calculations", "verification summary"]
    unknown = sorted(set(request.changed_parameters) - allowed)
    if unknown:
        raise HTTPException(status_code=422, detail=f"Unsupported parameter(s) for {design.family}: {', '.join(unknown)}")
    try:
        artifacts = artifact_store.list_artifacts(ARTIFACTS, design)
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail="Artifact state is unavailable for change-impact analysis.") from exc
    return {"family": design.family, "source_revision": design.revision, "changed_parameters": sorted(set(request.changed_parameters)),
            "affected_outputs": affected, "currently_stale_artifacts": [item["artifact_id"] for item in artifacts if item["stale"]],
            "outputs_will_become_stale_after_commit": True, "design_mutated": False,
            "note": "Dependency mapping is conservative and family-level; each listed output must be regenerated or recalculated after the reviewed edit."}


@app.post("/api/v1/project/component-edit/preview")
def preview_component_modification(request: ComponentEditPreviewRequest):
    """Preview the downstream impact of editing a component parameter before committing."""
    design = store.load()
    if request.expected_revision != design.revision:
        raise HTTPException(
            status_code=409,
            detail=f"Project revision advanced from {request.expected_revision} to {design.revision}. Reload before previewing edits.",
            headers={"X-Design-Revision": str(design.revision)},
        )
    try:
        result = preview_component_edit(design, request.component_id, request.parameters, ARTIFACTS)
        if design.family == "mechanical_assembly" and request.component_id == "shaft" and "shaft_diameter_mm" in request.parameters:
            diagnostics = mech_closure.dependent_interfaces(design, float(request.parameters["shaft_diameter_mm"]))
            result["dependent_interface_diagnostics"] = diagnostics
            result["dependent_interfaces_compatible"] = all(item["state"] == "PASSED" for item in diagnostics)
            result["affected_components"] = ["shaft", "pillow_left", "pillow_right", "coupling", *[part.id for part in design.accessories]]
            result["regeneration_on_approval"] = ["shaft and dependent bores", "assembly evidence", "revision-bound BOM and calculations"]
            if not result["dependent_interfaces_compatible"]:
                result["valid"] = False
                result.setdefault("errors", []).append("Shaft diameter conflicts with one or more dependent bore interfaces.")
        return result
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.post("/api/v1/project/component-edit/apply")
def apply_component_modification(request: ComponentEditApplyRequest):
    """Explicitly commit a validated component parameter edit, regenerating CAD and advancing revision."""
    current = store.load()
    if current.family not in {"spur_gear_pair", "mechanical_assembly"}:
        raise HTTPException(
            status_code=422,
            detail="Component-level editing currently supports spur_gear_pair and mechanical_assembly families.",
        )
    if request.expected_revision != current.revision:
        raise HTTPException(
            status_code=409,
            detail=f"Project revision advanced from {request.expected_revision} to {current.revision}. Reload and review before modifying.",
            headers={"X-Design-Revision": str(current.revision)},
        )

    param_map = (
        MECHANICAL_COMPONENT_PARAMETER_MAP
        if current.family == "mechanical_assembly"
        else GEAR_COMPONENT_PARAMETER_MAP
    )
    if request.component_id not in param_map:
        raise HTTPException(status_code=422, detail=f"Unknown component '{request.component_id}'.")

    # Run preview to validate inputs and calculate impact
    try:
        preview = preview_component_edit(current, request.component_id, request.parameters, ARTIFACTS)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if not preview["valid"]:
        raise HTTPException(status_code=422, detail=f"Modification rejected: {'; '.join(preview['errors'])}")

    # Map parameters to canonical fields
    allowed_params = param_map[request.component_id]
    canonical_edits = {}
    for param_name, val in request.parameters.items():
        canonical_name, unit, _, _, _ = allowed_params[param_name]
        canonical_edits[canonical_name] = int(val) if unit == "count" else val

    if current.family == "mechanical_assembly" and "shaft_diameter_mm" in canonical_edits:
        diagnostics = mech_closure.dependent_interfaces(current, float(canonical_edits["shaft_diameter_mm"]))
        failed = [item for item in diagnostics if item["state"] != "PASSED"]
        if failed:
            raise HTTPException(status_code=422, detail={"message":"Shaft edit is incompatible with dependent interfaces.","interfaces":failed})

    # Build candidate with audit history
    candidate = current.model_copy(deep=True)
    candidate.history.append({
        "revision": current.revision,
        "changed_at": current.updated_at,
        "component_id": request.component_id,
        "changed_parameters": list(request.parameters.keys()),
        "design": current.model_dump(mode="json", exclude={"history"}),
    })

    if current.family == "mechanical_assembly":
        for key, value in canonical_edits.items():
            setattr(candidate.requirements, key, value)
        candidate.revision += 1
        candidate.updated_at = datetime.now(timezone.utc).isoformat()
        try:
            candidate = mech_domain.MechanicalDesign.model_validate(candidate.model_dump(mode="json"))
            assembly_evidence = _build_assembly_evidence(candidate)
        except (ValueError, ValidationError) as exc:
            raise HTTPException(status_code=422, detail=f"Geometry validation failed: {exc}") from exc
        except Exception as exc:
            raise HTTPException(status_code=500, detail=f"CAD assembly regeneration failed: {exc}") from exc
    else:
        changed_canonical_names = set(canonical_edits)
        if "pinion_teeth" in canonical_edits:
            candidate.components[0].teeth = int(canonical_edits.pop("pinion_teeth"))
        if "gear_teeth" in canonical_edits:
            candidate.components[1].teeth = int(canonical_edits.pop("gear_teeth"))
        for key, value in canonical_edits.items():
            setattr(candidate.requirements, key, value)

        candidate.requirements.gear_ratio = candidate.components[1].teeth / candidate.components[0].teeth
        for name in changed_canonical_names:
            candidate.requirement_sources[name] = "user-provided"
            candidate.requirement_evidence.pop(name, None)
        if {"pinion_teeth", "gear_teeth"}.intersection(changed_canonical_names):
            candidate.requirement_sources["gear_ratio"] = "derived"
            candidate.requirement_evidence.pop("gear_ratio", None)

        candidate.revision += 1
        candidate.updated_at = datetime.now(timezone.utc).isoformat()
        candidate.parameter_quantities = {}
        candidate.parameter_records = {}

        try:
            candidate = Design.model_validate(candidate.model_dump(mode="json"))
            assembly_evidence = _build_assembly_evidence(candidate)
        except (ValueError, ValidationError) as exc:
            raise HTTPException(status_code=422, detail=f"Geometry validation failed: {exc}") from exc
        except Exception as exc:
            raise HTTPException(status_code=500, detail=f"CAD assembly regeneration failed: {exc}") from exc

    previous_artifacts = artifact_store.list_artifacts(ARTIFACTS, current)
    save_candidate_at_revision(candidate, current.revision)

    res = response(candidate, assembly_evidence)
    res["modification_summary"] = {
        "lifecycle_state": "REGENERATED",
        "component_id": request.component_id,
        "previous_revision": current.revision,
        "new_revision": candidate.revision,
        "changed_parameters": request.parameters,
        "regenerated_components": preview["affected_components"],
        "dependent_changes": preview["dependent_changes"],
        "stale_artifacts": [item["artifact_id"] for item in previous_artifacts if item["available"]],
        "message": f"Component '{request.component_id}' updated. Assembly regenerated at revision {candidate.revision}.",
    }
    return res


class ProposeEditRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str | None = Field(default=None, max_length=2000)
    prompt: str | None = Field(default=None, max_length=2000)
    expected_revision: int | None = None

    @model_validator(mode="after")
    def resolve_text(self):
        query = (self.text or self.prompt or "").strip()
        if not query:
            raise ValueError("Edit request must provide a non-empty text or prompt.")
        if self.text is None:
            self.text = query
        return self


@app.post("/api/v1/project/propose-edit")
def propose_project_edit(request: ProposeEditRequest):
    """Parse a natural-language parameter edit into a reviewable, revision-safe proposal."""
    design = store.load()
    if request.expected_revision is not None and request.expected_revision != design.revision:
        raise HTTPException(
            status_code=409,
            detail=f"Project revision advanced from {request.expected_revision} to {design.revision}. Reload and review before proposing edits.",
            headers={"X-Design-Revision": str(design.revision)},
        )
    proposal = propose_parameter_edit(request.text, design)
    return proposal.model_dump(mode="json")


@app.post("/api/v1/specifications/propose")
def propose_project_specification(request: InterpretRequest):
    """Return a schema-validated, uncommitted prompt-to-system proposal."""
    return propose_specification(request.text).model_dump(mode="json")


@app.post("/api/v1/project/vehicle/generate")
def generate_vehicle_project(request: VehicleGenerationRequest):
    """Commit a reviewed EV envelope spec through the shared project file/revision history."""
    current = store.load()
    if request.expected_revision != current.revision:
        raise HTTPException(status_code=409, detail=f"Project revision advanced from {request.expected_revision} to {current.revision}.", headers={"X-Design-Revision": str(current.revision)})
    history = [*current.history, {"revision":current.revision,"changed_at":current.updated_at,"design":current.model_dump(mode="json", exclude={"history"})}]
    try:
        candidate = make_vehicle_design(request, current.revision + 1, history)
    except Exception as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    candidate.id = current.id
    candidate.parameter_records = {}
    if candidate.family == "electric_vehicle":
        candidate = VehicleDesign.model_validate(candidate.model_dump(mode="json"))
    save_candidate_at_revision(candidate, current.revision)
    return response(candidate)


@app.patch("/api/v1/project/vehicle")
def edit_vehicle_project(edit: VehicleParameterEditRequest):
    """Regenerate and validate an allowlisted EV geometry edit before revision commit."""
    current=store.load()
    if current.family!="electric_vehicle":
        raise HTTPException(status_code=422,detail="EV parameter edits require the electric_vehicle family.")
    if edit.expected_revision!=current.revision:
        raise HTTPException(status_code=409,detail=f"Project revision advanced from {edit.expected_revision} to {current.revision}. Reload and review before editing.",headers={"X-Design-Revision":str(current.revision)})
    changes=edit.model_dump(exclude={"expected_revision"},exclude_none=True)
    try:
        candidate,propagated=propagate_vehicle_edits(current,changes)
        family=IMPLEMENTED_FAMILIES["electric_vehicle"]
        family.validate_state(candidate)
        solids=vehicle_component_solids(candidate)
        expected_ids=set(COMPONENT_INFO)
        if set(solids)!=expected_ids or len(solids)!=len(expected_ids):
            raise ValueError("Regenerated CAD component identities do not match the EV assembly contract.")
        if any(not solid.val().isValid() or not math.isfinite(solid.val().Volume()) or solid.val().Volume()<=0 for solid in solids.values()):
            raise ValueError("Regenerated CAD contains an invalid or zero-volume solid.")
        checks=vehicle_verification(candidate)
        required_checks=("schema_validation","component_geometry","wheel_axle_placement","frame_dimensions","overall_envelope_containment")
        failed=[name for name in required_checks if checks[name].state.value!="PASSED"]
        if failed:
            raise ValueError("Generated candidate failed required checks: "+", ".join(failed))
    except (ValueError,ValidationError) as exc:
        raise HTTPException(status_code=422,detail=f"EV edit rejected; canonical revision {current.revision} was preserved. {exc}") from exc
    except Exception as exc:
        raise HTTPException(status_code=500,detail="EV geometry regeneration failed; canonical project was not changed.",headers={"X-Verification-State":"EXECUTION_ERROR"}) from exc
    previous_artifacts=artifact_store.list_artifacts(ARTIFACTS,current)
    try:
        store.save_if_revision(candidate,current.revision)
    except store.ProjectRevisionConflict as exc:
        raise HTTPException(status_code=409,detail=str(exc),headers={"X-Design-Revision":str(exc.current_revision)}) from exc
    result=response(candidate)
    result["edit_result"]={
        "changed_parameters":list(changes),
        "propagated_parameters":propagated,
        "regenerated_components":sorted(solids),
        "artifacts_regenerated":[],
        "artifacts_stale":[item["artifact_id"] for item in previous_artifacts],
        "artifact_note":"CAD solids were regenerated and validated before commit. Export files are generated on request; this edit did not publish artifact files.",
    }
    return result


@app.get("/api/v1/project/cad-validation")
def get_cad_validation():
    """Return a CAD validation report for the current project design family."""
    from . import cad_engine
    design = store.load()
    if design.family == "mechanical_assembly":
        report = mech_domain.mechanical_cad_validation(design)
        return report.model_dump(mode="json")
    if design.family == "spur_gear_pair":
        solids_list = []
        assembly = cad.build_assembly(design)
        for child in assembly.children:
            sv = cad_engine.validate_solid(child.obj, child.name, expected_solid_count=1)
            solids_list.append(sv.model_dump(mode="json"))
        p_comp, g_comp = design.components
        center_distance = design.requirements.module_mm * (p_comp.teeth + g_comp.teeth) / 2.0
        mesh_result = cad_engine.validate_gear_mesh(
            p_comp.teeth,
            g_comp.teeth,
            design.requirements.module_mm,
            design.requirements.pressure_angle_deg,
            center_distance,
        )
        issues = [issue for solid_result in solids_list for issue in solid_result["issues"]]
        if len(solids_list) != len(design.components):
            issues.append(f"Expected {len(design.components)} gear components, generated {len(solids_list)}.")
        overall_valid = len(solids_list) == len(design.components) and all(
            s["is_valid"] and s["has_positive_volume"] and s["finite_bounds"]
            and s["solid_count"] == 1 and not s["issues"] for s in solids_list
        )
        return {
            "family_id": design.family,
            "revision": design.revision,
            "overall_valid": overall_valid and mesh_result.status in ("PASSED", "WARNING"),
            "solids": solids_list,
            "gear_mesh": mesh_result.model_dump(mode="json"),
            "issues": issues,
        }
    if design.family == "electric_vehicle":
        solids = vehicle_component_solids(design)
        expected_ids = set(COMPONENT_INFO)
        solids_list = []
        for cid, solid in solids.items():
            sv = cad_engine.validate_solid(solid, cid, expected_solid_count=1)
            solids_list.append(sv.model_dump(mode="json"))
        actual_ids = {item["component_id"] for item in solids_list}
        issues = [issue for solid_result in solids_list for issue in solid_result["issues"]]
        if actual_ids != expected_ids:
            issues.append(f"EV component membership mismatch; missing={sorted(expected_ids - actual_ids)}, unexpected={sorted(actual_ids - expected_ids)}.")
        overall_valid = actual_ids == expected_ids and all(
            s["is_valid"] and s["has_positive_volume"] and s["finite_bounds"]
            and s["solid_count"] == 1 and not s["issues"] for s in solids_list
        )
        return {
            "family_id": design.family,
            "revision": design.revision,
            "overall_valid": overall_valid,
            "solids": solids_list,
            "issues": issues,
        }
    raise HTTPException(status_code=422, detail=f"CAD validation not implemented for family: {design.family}")


@app.get("/api/v1/gear/validate")
def validate_gear_pair():
    """Validate the gear mesh for a spur_gear_pair project."""
    from . import cad_engine
    design = store.load()
    if design.family != "spur_gear_pair":
        raise HTTPException(status_code=422, detail="Gear validation requires spur_gear_pair family.")
    p_comp, g_comp = design.components
    center_distance = design.requirements.module_mm * (p_comp.teeth + g_comp.teeth) / 2.0
    result = cad_engine.validate_gear_mesh(
        p_comp.teeth,
        g_comp.teeth,
        design.requirements.module_mm,
        design.requirements.pressure_angle_deg,
        center_distance,
    )
    return result.model_dump(mode="json")


@app.get("/api/v1/export/stl")
def export_stl(expected_revision: int | None = Query(default=None, ge=1)):
    design = store.load()
    _require_requested_revision(design, expected_revision)
    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    temporary = ARTIFACTS / f".generating-{uuid.uuid4().hex}.stl"
    try:
        if design.family == "electric_vehicle":
            export_vehicle_stl(design, temporary)
            generator_version = VEHICLE_GENERATOR_VERSION
        elif design.family == "mechanical_assembly":
            mech_domain.export_mechanical_stl(design, temporary)
            generator_version = mech_domain.MECHANICAL_GENERATOR_VERSION
        else:
            cad.export_stl(design, temporary)
            generator_version = cad.GENERATOR_VERSION
        validation = cad_engine.validate_export_round_trip(temporary, "stl", _export_reference_shape(design))
        path, metadata = publish_current_revision_artifact(temporary.read_bytes(), design, "assembly", "stl", generator_version)
    except HTTPException:
        raise
    except Exception as exc:
        raise ArtifactExecutionError(f"CadQuery STL export failed: {exc}") from exc
    finally:
        temporary.unlink(missing_ok=True)
    return FileResponse(path, media_type="model/stl", filename=path.name, headers=artifact_headers(metadata, design.revision, validation=validation))


@app.get("/api/v1/export/step")
def export_step(expected_revision: int | None = Query(default=None, ge=1)):
    design = store.load()
    _require_requested_revision(design, expected_revision)
    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    temporary = ARTIFACTS / f".generating-{uuid.uuid4().hex}.step"
    try:
        if design.family == "electric_vehicle":
            export_vehicle_step(design, temporary)
            generator_version = VEHICLE_GENERATOR_VERSION
        elif design.family == "mechanical_assembly":
            mech_domain.export_mechanical_step(design, temporary)
            generator_version = mech_domain.MECHANICAL_GENERATOR_VERSION
        else:
            cad.export_step(design, temporary)
            generator_version = cad.GENERATOR_VERSION
        validation = cad_engine.validate_export_round_trip(temporary, "step", _export_reference_shape(design))
        path, metadata = publish_current_revision_artifact(temporary.read_bytes(), design, "assembly", "step", generator_version)
    except HTTPException:
        raise
    except Exception as exc:
        raise ArtifactExecutionError(f"CadQuery STEP export failed: {exc}") from exc
    finally:
        temporary.unlink(missing_ok=True)
    return FileResponse(path, media_type="model/step", filename=path.name, headers=artifact_headers(metadata, design.revision, validation=validation))


@app.get("/api/v1/geometry/{component_id}.stl")
def component_geometry(component_id: str, revision: int | None = Query(default=None, ge=1)):
    design = store.load()
    if component_id not in _project_component_ids(design):
        raise HTTPException(status_code=404, detail=f"Unknown {design.family} component '{component_id}'.")
    if revision is not None and revision != design.revision:
        raise HTTPException(
            status_code=409,
            detail=f"Requested geometry revision {revision} is not current; project revision is {design.revision}.",
            headers={"X-Design-Revision": str(design.revision)},
        )
    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    temporary = ARTIFACTS / f".generating-{uuid.uuid4().hex}.stl"
    try:
        if design.family == "electric_vehicle":
            export_vehicle_component_stl(design, component_id, temporary)
        elif design.family == "mechanical_assembly":
            mech_domain.export_mechanical_component_stl(design, component_id, temporary)
        else:
            cad.export_component_stl(design, component_id, temporary)
        validation = cad_engine.validate_export_round_trip(temporary, "stl", _component_reference_shape(design, component_id))
        generator_version = (
            VEHICLE_GENERATOR_VERSION if design.family == "electric_vehicle"
            else (mech_domain.MECHANICAL_GENERATOR_VERSION if design.family == "mechanical_assembly" else cad.GENERATOR_VERSION)
        )
        path, metadata = publish_current_revision_artifact(temporary.read_bytes(), design, component_id, "stl", generator_version)
    except HTTPException:
        raise
    except Exception as exc:
        raise ArtifactExecutionError(f"CadQuery component tessellation failed for {component_id}: {exc}") from exc
    finally:
        temporary.unlink(missing_ok=True)
    return FileResponse(
        path,
        media_type="model/stl",
        filename=path.name,
        headers={
            **artifact_headers(metadata, design.revision, validation=validation),
            "Cache-Control": "no-store",
            "X-Geometry-Component-ID": component_id,
            "X-Geometry-Revision": str(design.revision),
            "X-Geometry-Units": "mm",
            "X-Geometry-Format": "stl",
        },
    )


@app.get("/api/v1/geometry/{component_id}.step")
def component_step_geometry(component_id: str, revision: int | None = Query(default=None, ge=1)):
    design = store.load()
    if component_id not in _project_component_ids(design):
        raise HTTPException(status_code=404, detail=f"Unknown {design.family} component '{component_id}'.")
    _require_requested_revision(design, revision)
    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    temporary = ARTIFACTS / f".generating-{uuid.uuid4().hex}.step"
    try:
        with _CAD_EXPORT_LOCK:
            shape = _component_reference_shape(design, component_id)
            assembly = cad.cq.Assembly(name=f"{component_id}_assembly")
            assembly.add(shape, name=component_id)
            assembly.export(str(temporary), exportType="STEP")
            validation = cad_engine.validate_export_round_trip(temporary, "step", shape)
        generator_version = (
            VEHICLE_GENERATOR_VERSION if design.family == "electric_vehicle"
            else (mech_domain.MECHANICAL_GENERATOR_VERSION if design.family == "mechanical_assembly" else cad.GENERATOR_VERSION)
        )
        path, metadata = publish_current_revision_artifact(temporary.read_bytes(), design, component_id, "step", generator_version)
    except HTTPException:
        raise
    except Exception as exc:
        raise ArtifactExecutionError(f"CadQuery component STEP export failed for {component_id}: {exc}") from exc
    finally:
        temporary.unlink(missing_ok=True)
    return FileResponse(
        path,
        media_type="model/step",
        filename=path.name,
        headers={
            **artifact_headers(metadata, design.revision, validation=validation),
            "Cache-Control": "no-store",
            "X-Geometry-Component-ID": component_id,
            "X-Geometry-Revision": str(design.revision),
            "X-Geometry-Units": "mm",
            "X-Geometry-Format": "step",
        },
    )


@app.get("/api/v1/project/drawing.pdf")
def project_drawing_export(expected_revision: int | None = Query(default=None, ge=1)):
    design = store.load()
    _require_requested_revision(design, expected_revision)
    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    temporary = ARTIFACTS / f".generating-{uuid.uuid4().hex}.pdf"
    try:
        with _CAD_EXPORT_LOCK:
            payload, generator_version = _project_drawing_bytes(design, temporary)
        if not payload.startswith(b"%PDF-"):
            raise ValueError("Drawing generator did not produce a valid PDF signature.")
        path, metadata = publish_current_revision_artifact(payload, design, "project-drawing", "pdf", generator_version)
    except HTTPException:
        raise
    except Exception as exc:
        raise ArtifactExecutionError(f"Drawing generation failed for revision {design.revision}: {exc}") from exc
    finally:
        temporary.unlink(missing_ok=True)
    return FileResponse(path, media_type="application/pdf", filename=path.name, headers=artifact_headers(metadata, design.revision))


@app.get("/api/v1/project/deliverables.zip")
def project_deliverables_export(expected_revision: int | None = Query(default=None, ge=1)):
    design = store.load()
    _require_requested_revision(design, expected_revision)
    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    component_ids = _project_component_ids(design)
    manifest = {
        "schema_version": "1.0",
        "project_id": design.id,
        "family_id": design.family,
        "revision": design.revision,
        "units": "mm",
        "component_ids": component_ids,
        "formats": ["step", "stl", "pdf", "json"],
        "validation_status": "IN_PROGRESS",
        "files": [],
        "limitations": (
            ["EV drawing and exported solids are conceptual packaging envelopes only."]
            if design.family == "electric_vehicle"
            else ["Reference dimensions do not establish tolerances, material certification, or manufacturing suitability."]
        ),
    }
    try:
        with _CAD_EXPORT_LOCK:
            with tempfile.TemporaryDirectory(prefix=".deliverables-", dir=ARTIFACTS) as work_dir:
                work = Path(work_dir)
                assembly_step = work / "assembly.step"
                assembly_stl = work / "assembly.stl"
                if design.family == "electric_vehicle":
                    export_vehicle_step(design, assembly_step)
                    export_vehicle_stl(design, assembly_stl)
                    component_shapes = vehicle_component_solids(design)
                    component_stl_tolerance = 0.5
                elif design.family == "mechanical_assembly":
                    mech_domain.export_mechanical_step(design, assembly_step)
                    mech_domain.export_mechanical_stl(design, assembly_stl)
                    component_shapes = mech_domain.mechanical_component_solids(design)
                    component_stl_tolerance = 0.08
                else:
                    cad.export_step(design, assembly_step)
                    cad.export_stl(design, assembly_stl)
                    component_shapes = {
                        component_id: _component_reference_shape(design, component_id)
                        for component_id in component_ids
                    }
                    component_stl_tolerance = 0.08

                assembly_shape = _export_reference_shape(design)
                validations = {
                    "assembly.step": cad_engine.validate_export_round_trip(assembly_step, "step", assembly_shape),
                    "assembly.stl": cad_engine.validate_export_round_trip(assembly_stl, "stl", assembly_shape),
                }
                files: dict[str, Path] = {"assembly.step": assembly_step, "assembly.stl": assembly_stl}
                component_dir = work / "components"
                component_dir.mkdir()
                for component_id in component_ids:
                    shape = component_shapes[component_id]
                    component_path = component_dir / f"{component_id}.stl"
                    native = shape.val() if hasattr(shape, "val") else shape
                    native.exportStl(
                        str(component_path),
                        tolerance=component_stl_tolerance,
                        angularTolerance=0.15,
                        ascii=False,
                        relative=True,
                        parallel=False,
                    )
                    relative_name = f"components/{component_id}.stl"
                    files[relative_name] = component_path
                    validations[relative_name] = cad_engine.validate_export_round_trip(component_path, "stl", shape)

                drawing_path = work / "drawing.pdf"
                drawing_payload, drawing_version = _project_drawing_bytes(design, drawing_path)
                if not drawing_payload.startswith(b"%PDF-"):
                    raise ValueError("Drawing generator did not produce a valid PDF signature.")
                drawing_path.write_bytes(drawing_payload)
                files["drawing.pdf"] = drawing_path
                bom_path = work / "bom.json"
                bom_path.write_text(json.dumps(project_bom_engine.project_bom(design), indent=2, ensure_ascii=False), encoding="utf-8")
                files["bom.json"] = bom_path
                project_path = work / "project.json"
                project_path.write_text(design.model_dump_json(indent=2), encoding="utf-8")
                files["project.json"] = project_path

                for relative_name, path in files.items():
                    validation = validations.get(relative_name, {"valid": True, "method": "JSON serialization"})
                    manifest["files"].append({
                        "path": relative_name,
                        "format": path.suffix.lstrip("."),
                        "size_bytes": path.stat().st_size,
                        "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                        "revision": design.revision,
                        "validation": validation,
                    })
                manifest["drawing_generator_version"] = drawing_version
                manifest["validation_status"] = (
                    "PASSED" if all(item.get("valid") for item in validations.values()) else "FAILED"
                )
                if manifest["validation_status"] != "PASSED":
                    raise ValueError("One or more geometry exports failed validation; package was not published.")
                manifest_path = work / "manifest.json"
                manifest_path.write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")
                files["manifest.json"] = manifest_path

                package_path = work / "deliverables.zip"
                with ZipFile(package_path, "w", compression=ZIP_DEFLATED) as archive:
                    for relative_name, path in files.items():
                        archive.write(path, relative_name)
                package_bytes = package_path.read_bytes()
        path, metadata = publish_current_revision_artifact(
            package_bytes, design, "project-deliverables", "zip", "revision-deliverables-0.1"
        )
    except HTTPException:
        raise
    except Exception as exc:
        raise ArtifactExecutionError(f"Deliverables package failed for revision {design.revision}: {exc}") from exc
    return FileResponse(
        path,
        media_type="application/zip",
        filename=path.name,
        headers=artifact_headers(
            metadata,
            design.revision,
            validation={"valid": manifest["validation_status"] == "PASSED", "format": "ZIP", "geometry_count": len(component_ids)},
        ),
    )


def publish_vehicle_json_artifact(design: VehicleDesign, kind: str, payload: dict):
    require_current_revision(design)
    data = json.dumps(payload, indent=2, ensure_ascii=False).encode("utf-8")
    path, metadata = artifact_store.publish(data, ARTIFACTS, design, kind, "json", VEHICLE_GENERATOR_VERSION)
    return FileResponse(path, media_type="application/json", filename=path.name, headers=artifact_headers(metadata, design.revision))


@app.get("/api/v1/vehicle/manifest.json")
def vehicle_manifest_export():
    design = store.load()
    if design.family != "electric_vehicle": raise HTTPException(status_code=409, detail="Current project is not an electric vehicle.")
    return publish_vehicle_json_artifact(design, "manifest", vehicle_manifest(design))


@app.get("/api/v1/vehicle/bom.json")
def vehicle_bom_export():
    design = store.load()
    if design.family != "electric_vehicle": raise HTTPException(status_code=409, detail="Current project is not an electric vehicle.")
    return publish_vehicle_json_artifact(design, "bom", vehicle_bom(design))


@app.get("/api/v1/vehicle/layout.pdf")
def vehicle_layout_export():
    design = store.load()
    if design.family != "electric_vehicle": raise HTTPException(status_code=409, detail="Current project is not an electric vehicle.")
    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    temporary = ARTIFACTS / f".generating-{uuid.uuid4().hex}.pdf"
    try:
        export_vehicle_drawing_pdf(design, temporary)
        require_current_revision(design)
        path, metadata = artifact_store.publish(temporary.read_bytes(), ARTIFACTS, design, "layout-drawing", "pdf", VEHICLE_DRAWING_VERSION)
    except HTTPException:
        raise
    except Exception as exc:
        raise ArtifactExecutionError(f"Vehicle layout drawing failed: {exc}") from exc
    finally:
        temporary.unlink(missing_ok=True)
    return FileResponse(path, media_type="application/pdf", filename=path.name, headers=artifact_headers(metadata, design.revision))


@app.get("/api/v1/gear/layout.pdf")
def gear_layout_export():
    design = store.load()
    if design.family != "spur_gear_pair":
        raise HTTPException(status_code=409, detail="The gear reference drawing is only available for a spur_gear_pair project.")
    try:
        payload = gear_pair_reference_pdf(design)
        require_current_revision(design)
        path, metadata = artifact_store.publish(payload, ARTIFACTS, design, "gear-reference-drawing", "pdf", GEAR_DRAWING_VERSION)
    except HTTPException:
        raise
    except Exception as exc:
        raise ArtifactExecutionError("Gear reference drawing generation failed.") from exc
    return FileResponse(path, media_type="application/pdf", filename=path.name, headers=artifact_headers(metadata, design.revision))


@app.get("/api/v1/report", response_class=HTMLResponse)
def report():
    design = store.load()
    if design.family == "electric_vehicle":
        document = f"<!doctype html><meta charset='utf-8'><title>EV conceptual geometry R{design.revision}</title><h1>Concept EV packaging note</h1><p>Revision {design.revision} · {design.id} · conceptual only</p><h2>Parameters and provenance</h2><pre>{html.escape(design.requirements.model_dump_json(indent=2))}</pre><h2>Assembly manifest</h2><pre>{html.escape(json.dumps(vehicle_manifest(design),indent=2))}</pre><h2>Limits</h2><p>Range target is not calculated. No mass, structural, crash, thermal, regulatory, safety, or manufacturing verification is provided.</p>"
        path, metadata = artifact_store.publish(document.encode("utf-8"), ARTIFACTS, design, "report", "html", VEHICLE_GENERATOR_VERSION)
        return FileResponse(path,media_type="text/html",headers=artifact_headers(metadata,design.revision))
    derived = derive(design)
    rows = "".join(f"<tr><td>{key}</td><td>{value:.3f}</td></tr>" for key, value in derived.items() if isinstance(value, (int, float)))
    assumptions = "".join(f"<li>{html.escape(item)}</li>" for item in design.assumptions)
    verification = "".join(
        f"<li><strong>{html.escape(key)}: {item.state.value}</strong> — {html.escape(item.summary)}"
        + ("<ul>" + "".join(f"<li>{html.escape(evidence)}</li>" for evidence in item.evidence) + "</ul>" if item.evidence else "")
        + "</li>"
        for key, item in summarize(design).items()
    )
    document = f"""<!doctype html><meta charset="utf-8"><title>AeroPKmech report R{design.revision}</title>
    <style>body{{font:15px system-ui;max-width:900px;margin:48px auto;color:#13283a}}h1{{font-size:32px}}table{{border-collapse:collapse;width:100%}}td{{padding:10px;border-bottom:1px solid #ccd4d9}}.note{{padding:16px;background:#f2f6f8}}</style>
    <h1>AeroPKmech · Engineering note</h1><p>Spur gear pair · revision {design.revision} · report {artifact_store.REPORT_VERSION} · {design.updated_at}</p>
    <h2>Requirements</h2><pre>{html.escape(design.requirements.model_dump_json(indent=2))}</pre><h2>Versioned parameter quantities</h2><pre>{html.escape(json.dumps({key: value.model_dump(mode="json") for key, value in design.parameter_quantities.items()}, indent=2))}</pre><h2>Derived results</h2><table>{rows}</table>
    <h2>Verification</h2><ul>{verification}</ul><p>{html.escape(derived['geometry_note'])}</p>
    <div class="note">Educational model only. No safety, fatigue, thermal, materials, standards, manufacturing or real-world suitability claim is made.</div><h2>Assumptions</h2><ul>{assumptions}</ul>"""
    try:
        path, metadata = artifact_store.publish(document.encode("utf-8"), ARTIFACTS, design, "report", "html", artifact_store.REPORT_VERSION)
    except Exception as exc:
        raise ArtifactExecutionError(f"HTML report generation failed: {exc}") from exc
    return FileResponse(path, media_type="text/html", headers=artifact_headers(metadata, design.revision))


@app.get("/api/v1/report.pdf")
def report_pdf():
    design = store.load()
    calc_rep = calc_framework.run_project_calculations(design)
    assess_rep = assessment_engine.assess_project(design)
    cost_rep = costing_engine.estimate_project_cost(design)
    bom_rep = project_bom_engine.project_bom(design)

    if design.family == "electric_vehicle":
        output = BytesIO()
        doc = SimpleDocTemplate(output, pagesize=letter, title=f"EV engineering report revision {design.revision}", author="AeroPKmech Studio")
        styles = getSampleStyleSheet()
        p = design.requirements
        calc_evidence = [Paragraph(html.escape(f"{r.key}: {r.method}; {r.formula}; reference: {r.reference}; load case: {r.load_case_id}; materials: {', '.join(r.material_ids) or 'unknown'}"), styles["BodyText"]) for r in calc_rep.results]
        calc_rows = [["Calculation", "Value", "Unit", "Status"]] + [
            [r.name, f"{r.value:.3f}" if r.value is not None else "N/A", r.unit, r.status]
            for r in calc_rep.results
        ]
        check_rows = [["Check", "Status", "Observed"]] + [
            [c.check_id, c.status.value, c.observed_value]
            for c in assess_rep.checks
        ]
        story = [
            Paragraph("AEROLITH - Electric Vehicle Packaging & Engineering Report", styles["Title"]),
            Paragraph(f"Revision {design.revision} · Assessment: {assess_rep.overall_status.value} · Est. Unit Cost: {cost_rep.currency} {cost_rep.unit_cost_inr:,.2f}", styles["Normal"]),
            Spacer(1, 10),
            Paragraph("Calculated Quantities (Physics-Based Estimates)", styles["Heading2"]),
            Paragraph(f"Cost status: {cost_rep.estimate_status}. Amount excludes unpriced components; missing prices: {', '.join(cost_rep.missing_prices) or 'none'}. This is not a supplier quotation.", styles["BodyText"]),
            Table(calc_rows, colWidths=[210, 80, 60, 100]),
            *calc_evidence,
            Spacer(1, 10),
            Paragraph("Verification Assessment", styles["Heading2"]),
            Table(check_rows, colWidths=[160, 90, 200]),
            Spacer(1, 10),
            Paragraph("Specified Requirements", styles["Heading2"]),
            Paragraph(html.escape(p.model_dump_json(indent=2)), styles["Code"]),
            Paragraph("Revision BOM (conceptual items; unspecified properties remain unknown)", styles["Heading2"]),
            Table([["Item", "Qty", "Material", "Mass"]] + [[i["description"], str(i["quantity"]), i.get("material_name") or "UNKNOWN", f'{i["mass_kg"]} kg' if i.get("mass_kg") is not None else "UNKNOWN"] for i in bom_rep["items"]], colWidths=[205, 45, 155, 75]),
            Paragraph("Costing assumptions: " + html.escape(" ".join(cost_rep.assumptions)) + " " + html.escape(cost_rep.disclaimer), styles["BodyText"]),
            Spacer(1, 10),
            Paragraph("Limits & Assumptions", styles["Heading2"]),
            Paragraph("target_range_km is a user target, not a calculated range. No structural, crash, thermal, or regulatory verification is claimed.", styles["BodyText"]),
            *[Paragraph(f"- {html.escape(item)}", styles["BodyText"]) for item in design.assumptions],
        ]
        for t in story:
            if isinstance(t, Table):
                t.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#e9f0f3")), ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#b7c3cb")), ("PADDING", (0, 0), (-1, -1), 5)]))
        doc.build(story)
        require_current_revision(design)
        path, metadata = artifact_store.publish(output.getvalue(), ARTIFACTS, design, "report", "pdf", VEHICLE_GENERATOR_VERSION)
        return FileResponse(path, media_type="application/pdf", filename=path.name, headers=artifact_headers(metadata, design.revision))

    if design.family == "mechanical_assembly":
        output = BytesIO()
        doc = SimpleDocTemplate(output, pagesize=letter, title=f"Mechanical assembly report revision {design.revision}", author="AeroPKmech Studio")
        styles = getSampleStyleSheet()
        calc_evidence = [Paragraph(html.escape(f"{r.key}: {r.method}; {r.formula}; reference: {r.reference}; load case: {r.load_case_id}; materials: {', '.join(r.material_ids) or 'unknown'}"), styles["BodyText"]) for r in calc_rep.results]
        calc_rows = [["Calculation", "Value", "Unit", "Status"]] + [
            [r.name, f"{r.value:.3f}" if r.value is not None else "N/A", r.unit, r.status]
            for r in calc_rep.results
        ]
        check_rows = [["Check", "Status", "Observed"]] + [
            [c.check_id, c.status.value, c.observed_value]
            for c in assess_rep.checks
        ]
        bom_rows = [["Component", "Qty", "Mass (kg)", "Unit Cost (INR)"]] + [
            [item.component_name, str(item.quantity), f"{item.estimated_mass_kg:.3f}" if item.estimated_mass_kg is not None else "UNKNOWN", f"{item.unit_total_inr:,.2f}" if item.cost_status == "ESTIMATED" else item.cost_status]
            for item in cost_rep.line_items
        ]
        story = [
            Paragraph("AEROLITH - Mechanical Assembly Engineering Report", styles["Title"]),
            Paragraph(f"Revision {design.revision} · Material: {design.material_id or 'Unspecified'} · Assessment: {assess_rep.overall_status.value}", styles["Normal"]),
            Spacer(1, 10),
            Paragraph("Engineering Calculations", styles["Heading2"]),
            Table(calc_rows, colWidths=[210, 80, 60, 100]),
            Paragraph(html.escape(design.requirements.model_dump_json(indent=2)), styles["Code"]),
            *calc_evidence,
            Spacer(1, 10),
            Paragraph("Verification Assessment", styles["Heading2"]),
            Table(check_rows, colWidths=[160, 90, 200]),
            Spacer(1, 10),
            Paragraph(f"BOM & Cost Estimate (Total: {cost_rep.currency} {cost_rep.unit_cost_inr:,.2f}/unit)", styles["Heading2"]),
            Table(bom_rows, colWidths=[180, 40, 100, 130]),
            Spacer(1, 10),
            Paragraph("Assumptions & Limitations", styles["Heading2"]),
            *[Paragraph(f"- {html.escape(item)}", styles["BodyText"]) for item in (*design.assumptions, *assess_rep.limitations)],
            Paragraph(html.escape(" ".join(cost_rep.assumptions) + " " + cost_rep.disclaimer), styles["BodyText"]),
        ]
        for t in story:
            if isinstance(t, Table):
                t.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#e9f0f3")), ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#b7c3cb")), ("PADDING", (0, 0), (-1, -1), 5)]))
        doc.build(story)
        require_current_revision(design)
        path, metadata = artifact_store.publish(output.getvalue(), ARTIFACTS, design, "report", "pdf", mech_domain.MECHANICAL_GENERATOR_VERSION)
        return FileResponse(path, media_type="application/pdf", filename=path.name, headers=artifact_headers(metadata, design.revision))

    derived = derive(design)
    output = BytesIO()
    doc = SimpleDocTemplate(output, pagesize=letter, title=f"AeroPKmech revision {design.revision}", author="AeroPKmech Studio")
    styles = getSampleStyleSheet()
    calc_evidence = [Paragraph(html.escape(f"{r.key}: {r.method}; {r.formula}; reference: {r.reference}; load case: {r.load_case_id}; materials: {', '.join(r.material_ids) or 'unknown'}"), styles["BodyText"]) for r in calc_rep.results]
    story = [
        Paragraph(f"AeroPKmech - Engineering note ({artifact_store.REPORT_VERSION})", styles["Title"]),
        Paragraph(f"Spur gear pair - revision {design.revision} - {design.updated_at} · Assessment: {assess_rep.overall_status.value}", styles["Normal"]),
        Spacer(1, 14),
        Paragraph("Requirements", styles["Heading2"]),
        Paragraph(" · ".join(f"{k}: {v}" for k, v in design.requirements.model_dump().items()), styles["BodyText"]),
        Spacer(1, 10),
        Paragraph("Versioned parameter quantities", styles["Heading2"]),
        Paragraph(html.escape(json.dumps({key: value.model_dump(mode="json") for key, value in design.parameter_quantities.items()}, indent=2)), styles["Code"]),
        Paragraph("Calculated results", styles["Heading2"]),
        Table([["Result", "Value"]] + [[key.replace("_", " "), f"{value:.3f}"] for key, value in derived.items() if isinstance(value, (int, float))], colWidths=[300, 150]),
        *calc_evidence,
        Spacer(1, 12),
        Paragraph("Verification status", styles["Heading2"]),
        *[
            Paragraph(
                f"{key}: {item.state.value} - {html.escape(item.summary)}"
                + ("<br/>Evidence: " + "; ".join(html.escape(evidence) for evidence in item.evidence) if item.evidence else ""),
                styles["BodyText"],
            )
            for key, item in summarize(design).items()
        ],
        Spacer(1, 10),
        Paragraph(f"BOM & Cost Estimate ({cost_rep.estimate_status} known-cost subtotal: {cost_rep.currency} {cost_rep.unit_cost_inr:,.2f})", styles["Heading2"]),
        *[Paragraph(f"- {html.escape(li.component_name)}: {li.unit_total_inr:,.2f} {cost_rep.currency} ({li.cost_status})", styles["BodyText"]) for li in cost_rep.line_items],
        Paragraph("BOM identity, assigned material, and mass", styles["Heading2"]),
        Table([["Component", "Qty", "Material", "Mass"]] + [[i["description"], str(i["quantity"]), i.get("material_name") or "UNKNOWN", f'{i["mass_kg"]} kg' if i.get("mass_kg") is not None else "UNKNOWN"] for i in bom_rep["items"]], colWidths=[190, 45, 155, 90]),
        Paragraph(html.escape(" ".join(cost_rep.assumptions) + " " + cost_rep.disclaimer + (" Missing prices: " + ", ".join(cost_rep.missing_prices) if cost_rep.missing_prices else "")), styles["BodyText"]),
        Spacer(1, 8),
        Paragraph(derived["geometry_note"], styles["BodyText"]),
        Spacer(1, 12),
        Paragraph("Assumptions", styles["Heading2"]),
        *[Paragraph(f"- {html.escape(item)}", styles["BodyText"]) for item in design.assumptions],
        Spacer(1, 12),
        Paragraph("Educational model only. No safety, fatigue, thermal, material, standards, manufacturing, or real-world suitability claim is made.", styles["BodyText"]),
    ]
    table = next(item for item in story if isinstance(item, Table))
    table.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#e9f0f3")), ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#b7c3cb")), ("PADDING", (0, 0), (-1, -1), 7)]))
    try:
        doc.build(story)
        require_current_revision(design)
        path, metadata = artifact_store.publish(output.getvalue(), ARTIFACTS, design, "report", "pdf", artifact_store.REPORT_VERSION)
    except Exception as exc:
        raise ArtifactExecutionError(f"PDF report generation failed: {exc}") from exc
    return FileResponse(path, media_type="application/pdf", filename=path.name, headers=artifact_headers(metadata, design.revision))


@app.get("/api/v1/gear/bom.json")
def gear_bom_export():
    design = store.load()
    if design.family != "spur_gear_pair":
        raise HTTPException(status_code=409, detail="The gear BOM is only available for a spur_gear_pair project.")
    require_current_revision(design)
    payload = json.dumps(gear_bom(design), indent=2, ensure_ascii=False).encode("utf-8")
    path, metadata = artifact_store.publish(payload, ARTIFACTS, design, "gear-bom", "json", "gear-bom-0.1")
    return FileResponse(path, media_type="application/json", filename=path.name, headers=artifact_headers(metadata, design.revision))


def artifact_headers(metadata: dict, revision: int, stale: bool = False, validation: dict | None = None) -> dict[str, str]:
    headers = {
        "X-Design-Revision": str(revision),
        "X-Artifact-ID": metadata["artifact_id"],
        "X-Artifact-Kind": metadata["kind"],
        "X-Generator-Version": metadata["generator_version"],
        "X-Artifact-SHA256": metadata["sha256"],
        "X-Artifact-Stale": str(stale).lower(),
    }
    if validation:
        headers["X-CAD-Roundtrip-Valid"] = str(validation.get("valid", False)).lower()
        headers["X-CAD-Roundtrip-Format"] = str(validation.get("format", ""))
        headers["X-CAD-Roundtrip-Geometry-Count"] = str(validation.get("geometry_count", 0))
    return headers


@app.get("/api/v1/artifacts")
def get_artifacts():
    design = store.load()
    try:
        return {"current_revision": design.revision, "artifacts": artifact_store.list_artifacts(ARTIFACTS, design)}
    except RuntimeError as exc:
        return JSONResponse(status_code=503, content={"detail": str(exc), "verification": {"state": VerificationState.EXECUTION_ERROR.value}})


@app.get("/api/v1/artifacts/{filename}")
def download_artifact(filename: str):
    if Path(filename).name != filename:
        raise HTTPException(status_code=404, detail="Artifact not found.")
    design = store.load()
    try:
        metadata = next((item for item in artifact_store.list_artifacts(ARTIFACTS, design) if item["filename"] == filename), None)
    except RuntimeError as exc:
        return JSONResponse(status_code=503, content={"detail": str(exc), "verification": {"state": VerificationState.EXECUTION_ERROR.value}})
    if metadata is None:
        raise HTTPException(status_code=404, detail="Artifact not found in the artifact index.")
    path = ARTIFACTS / filename
    if not path.is_file():
        raise HTTPException(status_code=410, detail="The indexed artifact file is no longer available.")
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    if digest != metadata["sha256"]:
        return JSONResponse(status_code=409, content={"detail": "Artifact bytes do not match their recorded checksum.", "verification": {"state": VerificationState.FAILED.value}})
    media_type = {
        ".stl": "model/stl", ".step": "model/step", ".html": "text/html",
        ".pdf": "application/pdf", ".json": "application/json", ".zip": "application/zip",
    }.get(path.suffix, "application/octet-stream")
    headers = artifact_headers(metadata, metadata["revision"], stale=metadata["stale"])
    return FileResponse(path, media_type=media_type, filename=path.name, headers=headers)


# ---------------------------------------------------------------------------
# Phase 1-4 Platform Extensions: Materials, Orchestration, Multi-Project,
# Mechanical Assembly, Costing, and AI Engineering Assistant
# ---------------------------------------------------------------------------

class MaterialAssignRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    material_id: str = Field(min_length=1, max_length=80)
    component_id: str | None = Field(default=None, min_length=1, max_length=80)
    expected_revision: int | None = Field(default=None, ge=1)


class OrchestrateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str = Field(min_length=1, max_length=4000)
    family_id: str | None = Field(default=None, max_length=80)


class ProjectCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    project_id: str = Field(min_length=1, max_length=80)
    family_id: str = Field(default="spur_gear_pair", min_length=1, max_length=80)
    material_id: str | None = Field(default=None, max_length=80)


class MechanicalEditRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    expected_revision: int = Field(ge=1)
    source_prompt: str | None = Field(default=None, max_length=4000)
    material_id: str | None = None
    baseplate_length_mm: float | None = Field(default=None, ge=80.0, le=1000.0)
    baseplate_width_mm: float | None = Field(default=None, ge=50.0, le=600.0)
    baseplate_thickness_mm: float | None = Field(default=None, ge=4.0, le=80.0)
    shaft_diameter_mm: float | None = Field(default=None, ge=8.0, le=120.0)
    shaft_length_mm: float | None = Field(default=None, ge=80.0, le=1200.0)
    housing_center_height_mm: float | None = Field(default=None, ge=20.0, le=300.0)
    housing_width_mm: float | None = Field(default=None, ge=16.0, le=200.0)
    coupling_outer_diameter_mm: float | None = Field(default=None, ge=20.0, le=250.0)
    coupling_length_mm: float | None = Field(default=None, ge=12.0, le=150.0)
    fastener_diameter_mm: float | None = Field(default=None, ge=4.0, le=30.0)
    transmitted_torque_Nm: float | None = Field(default=None, gt=0.0, le=50000.0)
    radial_load_N: float | None = Field(default=None, ge=0.0, le=500000.0)
    speed_rpm: float | None = Field(default=None, gt=0.0, le=30000.0)
    bearing_dynamic_load_C_kN: float | None = Field(default=None, gt=0.0, le=1000.0)
    bearing_static_load_C0_kN: float | None = Field(default=None, gt=0.0, le=2000.0)


class AssistantChatRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    message: str = Field(min_length=1, max_length=4000)
    session_id: str | None = Field(default=None, max_length=100)


class AssistantConfirmRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action_type: Literal["update_gear_parameters", "update_mechanical_parameters", "update_vehicle_parameters", "set_material", "initialize_project", "regenerate_cad", "accept_component_edit"]
    parameters: dict
    expected_revision: int = Field(ge=1)
    session_id: str | None = Field(default=None, max_length=100)
    description: str | None = Field(default=None, max_length=500)


@app.get("/api/v1/materials")
def list_materials_endpoint():
    return {
        "version": materials_lib.MATERIALS_DB_VERSION,
        "materials": [m.model_dump(mode="json") for m in materials_lib.list_materials()],
    }


@app.post("/api/v1/materials/custom", status_code=201)
def register_custom_material_endpoint(body: materials_lib.CustomMaterialRequest):
    spec = materials_lib.register_custom_material(body)
    return spec.model_dump(mode="json")


@app.get("/api/v1/project/calculations")
def project_calculations_endpoint():
    design = store.load()
    return calc_framework.run_project_calculations(design).model_dump(mode="json")


@app.get("/api/v1/project/bom")
def project_bom_endpoint(expected_revision: int | None = Query(default=None, ge=1)):
    design = store.load()
    if expected_revision is not None and expected_revision != design.revision:
        raise HTTPException(status_code=409, detail=f"Revision conflict: expected {expected_revision}, current {design.revision}.", headers={"X-Design-Revision": str(design.revision)})
    return project_bom_engine.project_bom(design)


@app.get("/api/v1/project/engineering-summary")
def project_engineering_summary_endpoint():
    design = store.load()
    return {
        "project_id": design.id, "family_id": design.family, "revision": design.revision,
        "calculations": calc_framework.run_project_calculations(design).model_dump(mode="json"),
        "assessment": assessment_engine.assess_project(design).model_dump(mode="json"),
        "materials": {"catalog_version": materials_lib.MATERIALS_DB_VERSION, "assigned": [materials_lib.get_material(mid).model_dump(mode="json") for mid in sorted({getattr(design, "material_id", None), *(getattr(c, "material_id", None) for c in getattr(design, "components", []))} - {None}) if mid in {m.id for m in materials_lib.list_materials()}]},
        "bom": project_bom_engine.project_bom(design),
        "cost": costing_engine.estimate_project_cost(design).model_dump(mode="json"),
        "assumptions": list(design.assumptions),
    }


@app.get("/api/v1/project/assessment")
def project_assessment_endpoint():
    design = store.load()
    return assessment_engine.assess_project(design).model_dump(mode="json")


@app.post("/api/v1/project/material")
def assign_project_material(body: MaterialAssignRequest):
    design = store.load()
    expected_rev = body.expected_revision if body.expected_revision is not None else design.revision
    if expected_rev != design.revision:
        raise HTTPException(
            status_code=409,
            detail=f"Revision conflict: expected {expected_rev}, current {design.revision}.",
            headers={"X-Design-Revision": str(design.revision)},
        )
    try:
        mat = materials_lib.get_material(body.material_id)
    except KeyError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if not hasattr(design, "material_id"):
        raise HTTPException(status_code=422, detail=f"Family '{design.family}' does not support top-level material assignment.")
    data = design.model_dump(mode="json")
    if body.component_id is not None:
        if design.family == "electric_vehicle":
            raise HTTPException(status_code=422, detail="Component material assignment is unsupported for conceptual EV envelopes.")
        target = next((component for component in data.get("components", []) if component.get("id") == body.component_id), None)
        if target is None and design.family == "mechanical_assembly":
            target = next((component for component in data.get("accessories", []) if component.get("id") == body.component_id), None)
            if target is None:
                target = next((component for component in data.get("reconstructed_components", []) if component.get("id") == body.component_id), None)
        if target is None:
            raise HTTPException(status_code=422, detail=f"Unknown component '{body.component_id}' for family '{design.family}'.")
        target["material_id"] = mat.id
    else:
        data["material_id"] = mat.id
    data["revision"] = design.revision + 1
    data["updated_at"] = datetime.now(timezone.utc).isoformat()
    if "parameter_records" in data:
        data["parameter_records"] = {}
    candidate = type(design).model_validate(data)
    save_candidate_at_revision(candidate, design.revision)
    return response(candidate)


@app.post("/api/v1/orchestrate/interpret")
def orchestrate_interpret_endpoint(body: OrchestrateRequest):
    try:
        return orch_engine.orchestrate_prompt(body.text, explicit_family=body.family_id).model_dump(mode="json")
    except UnsupportedDesignFamily as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.get("/api/v1/projects")
def list_projects_endpoint():
    return {"projects": orch_engine.list_saved_projects()}


@app.post("/api/v1/engineering-inputs/drafts", status_code=201)
def create_engineering_input_draft():
    return input_engine.new_draft()


@app.get("/api/v1/engineering-inputs/drafts/{draft_id}")
def get_engineering_input_draft(draft_id: str):
    try: return input_engine.get_draft(draft_id)
    except (ValueError, OSError, json.JSONDecodeError, ValidationError) as exc: raise HTTPException(status_code=404, detail="Draft not found or unreadable.") from exc


@app.post("/api/v1/engineering-inputs/drafts/{draft_id}/files", status_code=201)
async def upload_engineering_input(draft_id: str, file: UploadFile = File(...)):
    try:
        draft = input_engine.get_draft(draft_id)
        payload = await file.read(input_engine.MAX_FILE_BYTES + 1)
        item = input_engine.store_upload(draft, file.filename or "input", payload)
        return item
    except (ValueError, UnicodeDecodeError) as exc: raise HTTPException(status_code=422, detail=str(exc)) from exc
    except (OSError, json.JSONDecodeError, ValidationError) as exc: raise HTTPException(status_code=404, detail="Draft not found or unreadable.") from exc


@app.delete("/api/v1/engineering-inputs/drafts/{draft_id}/files/{file_id}")
def delete_engineering_input_file(draft_id: str, file_id: str):
    try:
        draft = input_engine.get_draft(draft_id)
        item = next((entry for entry in draft["files"] if entry["id"] == file_id), None)
        if item is None: raise HTTPException(status_code=404, detail="File not found.")
        (input_engine._draft_path(draft_id).parent / item["path"]).unlink(missing_ok=True)
        draft["files"].remove(item); input_engine.save_draft(draft)
        return draft
    except (ValueError, OSError, json.JSONDecodeError, ValidationError) as exc: raise HTTPException(status_code=404, detail="Draft not found or unreadable.") from exc


@app.get("/api/v1/engineering-inputs/drafts/{draft_id}/files/{file_id}/source")
def get_engineering_input_source(draft_id: str, file_id: str):
    try:
        draft = input_engine.get_draft(draft_id)
        item = next((entry for entry in draft["files"] if entry["id"] == file_id), None)
        if item is None: raise HTTPException(status_code=404, detail="File not found.")
        root = input_engine._draft_path(draft_id).parent.resolve()
        path = (root / item["path"]).resolve()
        if path.parent != root or not path.is_file(): raise HTTPException(status_code=404, detail="File not found.")
        media = {".txt": "text/plain; charset=utf-8", ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".pdf": "application/pdf"}[item["suffix"]]
        return FileResponse(path, media_type=media)
    except HTTPException: raise
    except (ValueError, OSError, json.JSONDecodeError, ValidationError) as exc: raise HTTPException(status_code=404, detail="Draft not found or unreadable.") from exc


@app.post("/api/v1/engineering-inputs/drafts/{draft_id}/process")
def process_engineering_input(draft_id: str):
    try:
        draft = input_engine.get_draft(draft_id)
        if not draft["files"]: raise HTTPException(status_code=422, detail="Upload at least one input file.")
        sources = {}; joined = []
        for item in draft["files"]:
            content, rows = input_engine.extract_file(draft_id, item); sources[item["id"]] = (content, rows); joined.append(content)
        return input_engine.review_extraction(draft, "\n".join(joined), sources)
    except HTTPException: raise
    except (ValueError, OSError, RuntimeError) as exc: raise HTTPException(status_code=422, detail=str(exc)) from exc


class EngineeringInputReview(BaseModel):
    model_config = ConfigDict(extra="forbid")
    component_type: Literal["shaft", "spacer_collar", "mounting_plate"]
    parameters: dict[str, object]
    corrections: dict[str, str] = Field(default_factory=dict)
    material_id: str | None = Field(default=None, max_length=80)


@app.put("/api/v1/engineering-inputs/drafts/{draft_id}/review")
def review_engineering_input(draft_id: str, body: EngineeringInputReview):
    try:
        draft = input_engine.get_draft(draft_id)
        parameters = input_engine.validate_parameters(body.component_type, body.parameters)
        if body.material_id is not None:
            try: materials_lib.get_material(body.material_id)
            except KeyError as exc: raise ValueError(f"Unknown material '{body.material_id}'.") from exc
        if "material_name" in draft.get("uncertain_fields", []) and body.material_id is None:
            raise ValueError("Map the extracted material name to a local catalog ID before approving the reviewed specification.")
        for name, value in parameters.items():
            if value is not None and name not in {"hole_positions_xy_mm"} and float(value) <= 0: raise ValueError(f"{name} must be positive.")
        draft.update(component_type=body.component_type, parameters=parameters, material_id=body.material_id, missing=[], conflicts=[], uncertain_fields=[], status="ready_for_preview", corrections=body.corrections)
        draft["fields"] += [input_engine.EvidenceField(parameter=k, raw_value=json.dumps(v), normalized_value=float(v) if isinstance(v, (int, float)) else v if isinstance(v, list) else None, input_id="manual-review", original_unit="mm" if isinstance(v, (int, float, list)) else None, normalized_unit="mm", method="manual", source_kind="manual").model_dump(mode="json") for k, v in parameters.items() if isinstance(v, (int, float, list))]
        if body.material_id is not None:
            draft["fields"].append(input_engine.EvidenceField(parameter="material_id", raw_value=body.material_id, normalized_value=body.material_id, normalized_unit=None, unit=None, input_id="manual-review", method="manual", source_kind="manual").model_dump(mode="json"))
        input_engine.save_draft(draft); return draft
    except (ValueError, KeyError, OSError, json.JSONDecodeError, ValidationError) as exc: raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.get("/api/v1/engineering-inputs/drafts/{draft_id}/preview")
def preview_engineering_input(draft_id: str):
    try: return input_engine.preview(input_engine.get_draft(draft_id))
    except (ValueError, OSError, KeyError, TypeError) as exc: raise HTTPException(status_code=422, detail=str(exc)) from exc


class EngineeringInputApprove(BaseModel):
    model_config = ConfigDict(extra="forbid")
    approved: Literal[True]
    project_id: str = Field(min_length=1, max_length=80)
    expected_revision: int = Field(ge=1)


class EngineeringInputModify(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_revision: int = Field(ge=1)
    parameters: dict[str, object]


@app.post("/api/v1/engineering-inputs/drafts/{draft_id}/approve", status_code=201)
def approve_engineering_input(draft_id: str, body: EngineeringInputApprove):
    try:
        draft = input_engine.get_draft(draft_id)
        preview = input_engine.preview(draft)
        try: design = store.load()
        except Exception as exc: raise HTTPException(status_code=500, detail="Active project cannot be loaded.") from exc
        if design.family != "mechanical_assembly": raise HTTPException(status_code=422, detail="Activate a mechanical assembly project before approval.")
        if body.expected_revision != design.revision: raise HTTPException(status_code=409, detail=f"Revision conflict: expected {body.expected_revision}, current {design.revision}.", headers={"X-Design-Revision": str(design.revision)})
        if any(c["id"] == body.project_id for c in design.reconstructed_components): raise HTTPException(status_code=409, detail="Component ID already exists.")
        component_id = re.sub(r"[^a-zA-Z0-9_-]", "-", body.project_id).strip("-")
        if not component_id: raise HTTPException(status_code=422, detail="Component ID must contain letters or digits.")
        data = design.model_dump(mode="json"); data["reconstructed_components"].append({"id": component_id, "name": component_id, "component_type": draft["component_type"], "parameters": draft["parameters"], "material_id": draft.get("material_id"), "draft_id": draft_id, "source_fields": draft["fields"], "unsupported_features": draft["unsupported_features"], "reconstruction_completeness": "PARTIAL" if draft["unsupported_features"] else "BOUNDED_SUPPORTED_CLASS"})
        data["revision"] += 1; data["updated_at"] = datetime.now(timezone.utc).isoformat()
        candidate = type(design).model_validate(data); save_candidate_at_revision(candidate, design.revision)
        draft.update(status="approved", approved_project=design.id, approved_revision=candidate.revision, approved_component_id=component_id); input_engine.save_draft(draft)
        return {"project": response(candidate), "component_id": component_id, "preview": preview}
    except HTTPException: raise
    except (ValueError, OSError, KeyError, TypeError, ValidationError) as exc: raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.put("/api/v1/project/reconstructed-components/{component_id}")
def modify_reconstructed_component(component_id: str, body: EngineeringInputModify):
    design = store.load()
    if design.family != "mechanical_assembly": raise HTTPException(status_code=422, detail="Active project is not a mechanical assembly.")
    if body.expected_revision != design.revision: raise HTTPException(status_code=409, detail=f"Revision conflict: expected {body.expected_revision}, current {design.revision}.", headers={"X-Design-Revision": str(design.revision)})
    current = next((component for component in design.reconstructed_components if component["id"] == component_id), None)
    if current is None: raise HTTPException(status_code=404, detail="Reconstructed component not found.")
    try: parameters = input_engine.validate_parameters(current["component_type"], body.parameters)
    except (ValueError, KeyError, TypeError, ValidationError) as exc: raise HTTPException(status_code=422, detail=str(exc)) from exc
    data = design.model_dump(mode="json")
    target = next(component for component in data["reconstructed_components"] if component["id"] == component_id)
    before = target["parameters"]
    target["parameters"] = parameters
    data["history"].append({"action": "reviewed_cad_parametric_edit", "component_id": component_id, "from_revision": design.revision, "parameters_before": before, "parameters_after": parameters, "updated_at": datetime.now(timezone.utc).isoformat()})
    data["revision"] += 1; data["updated_at"] = datetime.now(timezone.utc).isoformat()
    try:
        candidate = type(design).model_validate(data); save_candidate_at_revision(candidate, design.revision)
    except (ValueError, ValidationError) as exc: raise HTTPException(status_code=422, detail=str(exc)) from exc
    return response(candidate)


@app.post("/api/v1/projects", status_code=201)
def create_project_endpoint(body: ProjectCreateRequest):
    try:
        design = orch_engine.create_named_project(body.project_id, body.family_id, body.material_id)
    except (ValueError, UnsupportedDesignFamily) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return response(design)


@app.get("/api/v1/component-catalog")
def component_catalog_endpoint():
    components = []
    for key, value in component_library.COMPONENT_CATALOG.items():
        schema = value["parameter_model"].model_json_schema()
        parameters = {name: {**definition, "unit": "mm"} for name, definition in schema["properties"].items()}
        components.append({"type": key, "description": value["description"], "parameters": parameters,
                           "required": schema.get("required", []), "geometry": "CadQuery/Open CASCADE solid",
                           "engineering_state": "UNKNOWN"})
    return {"components": components}


class ComponentCatalogPreviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(pattern=r"^[a-z][a-z0-9_-]{1,63}$")
    type: str
    parameters: dict[str, float]
    material_id: str | None = None


@app.post("/api/v1/component-catalog/preview")
def component_catalog_preview(body: ComponentCatalogPreviewRequest):
    try:
        component = component_library.CatalogComponent.model_validate(body.model_dump())
        return component_library.validate_catalog_component(component)
    except (ValueError, ValidationError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


class MechanicalAccessoryInsertRequest(ComponentCatalogPreviewRequest):
    expected_revision: int = Field(ge=1)


class InterfaceCheckRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["shaft_bearing", "shaft_coupling", "fastener_to_hole"]
    parent_id: str = Field(min_length=1, max_length=64)
    child_id: str = Field(min_length=1, max_length=64)
    tolerance_mm: float = Field(default=0.1, ge=0, le=5)


class RelationshipCreateRequest(mech_domain.AssemblyRelationship):
    expected_revision: int = Field(ge=1)


class ShaftDependencyPreviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    expected_revision: int = Field(ge=1)
    shaft_diameter_mm: float = Field(gt=0, le=120)


class ShaftDependencyApplyRequest(ShaftDependencyPreviewRequest):
    approved: bool


class KeyStressRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    torque_Nm: float = Field(gt=0, le=50000)
    shaft_diameter_mm: float = Field(gt=0, le=120)
    key_width_mm: float = Field(gt=0, le=100)
    key_height_mm: float = Field(gt=0, le=100)
    engagement_length_mm: float = Field(gt=0, le=1000)
    material_id: str | None = None


@app.get("/api/v1/project/relationships")
def mechanical_relationships_get():
    design = store.load()
    if design.family != "mechanical_assembly":
        raise HTTPException(status_code=422, detail="Relationship diagnostics support mechanical_assembly only.")
    try:
        report = mech_closure.relationship_report(design)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return report


@app.post("/api/v1/project/relationships")
def mechanical_relationships_add(body: RelationshipCreateRequest):
    design = store.load()
    if design.family != "mechanical_assembly": raise HTTPException(status_code=422, detail="Mechanical assembly required.")
    _require_requested_revision(design, body.expected_revision)
    rel = mech_domain.AssemblyRelationship.model_validate(body.model_dump(exclude={"expected_revision"}))
    if rel.component_a not in _project_component_ids(design) or rel.component_b not in _project_component_ids(design):
        raise HTTPException(status_code=422, detail="Relationship references must name existing project components.")
    try: diagnostic = mech_closure.relationship_diagnostic(rel)
    except ValueError as exc: raise HTTPException(status_code=422, detail=str(exc)) from exc
    candidate = design.model_copy(deep=True)
    if any(item.id == rel.id for item in candidate.relationships): raise HTTPException(status_code=409, detail="Relationship ID already exists.")
    candidate.relationships.append(rel); candidate.revision += 1; candidate.updated_at = datetime.now(timezone.utc).isoformat()
    candidate = mech_domain.MechanicalDesign.model_validate(candidate.model_dump(mode="json"))
    save_candidate_at_revision(candidate, design.revision)
    return {"revision": candidate.revision, "relationship": rel.model_dump(mode="json"), "diagnostic": diagnostic}


@app.post("/api/v1/project/shaft-edit/preview")
def shaft_dependency_preview(body: ShaftDependencyPreviewRequest):
    design = store.load()
    if design.family != "mechanical_assembly": raise HTTPException(status_code=422, detail="Mechanical assembly required.")
    _require_requested_revision(design, body.expected_revision)
    interfaces = mech_closure.dependent_interfaces(design, body.shaft_diameter_mm)
    return {"project_id": design.id, "revision": design.revision, "proposed": {"shaft_diameter_mm": body.shaft_diameter_mm}, "affected_components": ["shaft", "pillow_left", "pillow_right", "coupling", *[x.id for x in design.accessories]], "relationships": [{"id": r.id, "components": [r.component_a, r.component_b], "kind": r.kind} for r in design.relationships if "shaft" in {r.component_a, r.component_b}], "interface_diagnostics": interfaces, "compatible": all(item["state"] == "PASSED" for item in interfaces), "regeneration_on_approval": ["shaft, bearing bores, coupling bore", "assembly STEP/STL evidence", "BOM and revision-bound calculations"], "approval_required": True}


@app.post("/api/v1/project/shaft-edit/apply")
def shaft_dependency_apply(body: ShaftDependencyApplyRequest):
    if not body.approved: raise HTTPException(status_code=409, detail="Explicit approval is required before applying this shaft edit.")
    design = store.load()
    _require_requested_revision(design, body.expected_revision)
    preview = shaft_dependency_preview(ShaftDependencyPreviewRequest(expected_revision=body.expected_revision, shaft_diameter_mm=body.shaft_diameter_mm))
    if not preview["compatible"]: raise HTTPException(status_code=422, detail={"message":"Shaft edit conflicts with dependent bore interfaces.","preview":preview})
    candidate = mech_domain.apply_mechanical_edit(design, {"shaft_diameter_mm": body.shaft_diameter_mm})
    try:
        mech_domain.mechanical_component_solids(candidate)
        evidence = _build_assembly_evidence(candidate)
    except (ValueError, RuntimeError) as exc: raise HTTPException(status_code=422, detail=f"Candidate geometry regeneration failed: {exc}") from exc
    save_candidate_at_revision(candidate, design.revision)
    result = response(candidate, evidence)
    result["modification_summary"] = {"lifecycle_state":"REGENERATED", "previous_revision":design.revision,"new_revision":candidate.revision,"affected_components":preview["affected_components"],"dependent_changes":["bearing bores and coupling bore regenerated from shaft diameter"],"geometry_regenerated":True,"bom_revision":candidate.revision,"stale_exports_invalidated_by_revision":True}
    return result


@app.post("/api/v1/project/calculations/key-stress")
def key_stress_endpoint(body: KeyStressRequest):
    try: return mech_closure.key_stress(**body.model_dump())
    except KeyError as exc: raise HTTPException(status_code=422, detail=f"Unknown material: {exc}") from exc


@app.get("/api/v1/project/calculations/combined-shaft")
def combined_shaft_calculation_endpoint(stress_concentration_factor: float = Query(default=1.0, ge=1.0, le=10.0)):
    design = store.load()
    if design.family != "mechanical_assembly": raise HTTPException(status_code=422, detail="Mechanical assembly required.")
    return mech_closure.combined_shaft_stress(design, stress_concentration_factor)


@app.post("/api/v1/project/constraints/validate")
def validate_mechanical_interface(body: InterfaceCheckRequest):
    design = store.load()
    if design.family != "mechanical_assembly":
        raise HTTPException(status_code=422, detail="Interface validation currently supports mechanical_assembly only.")
    ids = set(_project_component_ids(design))
    if body.parent_id not in ids or body.child_id not in ids or body.parent_id == body.child_id:
        raise HTTPException(status_code=422, detail="Constraint components must be distinct members of the current project.")
    req = design.requirements
    if body.kind == "shaft_bearing":
        valid_pair = {body.parent_id, body.child_id} in ({"shaft", "pillow_left"}, {"shaft", "pillow_right"})
        expected, actual = req.shaft_diameter_mm + 0.1, req.shaft_diameter_mm
    elif body.kind == "shaft_coupling":
        valid_pair = {body.parent_id, body.child_id} == {"shaft", "coupling"}
        expected, actual = req.shaft_diameter_mm + 0.1, req.shaft_diameter_mm
    else:
        valid_pair = {body.parent_id, body.child_id} == {"baseplate", "fasteners"}
        expected, actual = req.fastener_diameter_mm + 0.6, req.fastener_diameter_mm
    clearance = expected - actual if valid_pair else None
    satisfied = valid_pair and clearance is not None and clearance >= body.tolerance_mm
    return {"constraint": body.kind, "components": [body.parent_id, body.child_id],
            "expected": {"minimum_clearance_mm": body.tolerance_mm, "mating_bore_or_hole_mm": expected if valid_pair else None},
            "actual": {"shaft_or_fastener_diameter_mm": actual if valid_pair else None,
                       "nominal_diametral_clearance_mm": clearance},
            "state": "PASSED" if satisfied else "FAILED",
            "can_resolve": False,
            "diagnostic": ("Nominal dimensional compatibility passes; coordinate solving and physical fit are not performed." if satisfied
                           else "Unsupported component pairing or nominal interface clearance is below the requested minimum."),
            "limitations": ["This check compares nominal dimensions only; it does not solve transforms, tolerances, contact, alignment or load capacity."]}


@app.post("/api/v1/project/accessories")
def insert_mechanical_accessory(body: MechanicalAccessoryInsertRequest):
    current = store.load()
    if current.family != "mechanical_assembly":
        raise HTTPException(status_code=422, detail="Accessories currently integrate with mechanical_assembly projects.")
    _require_requested_revision(current, body.expected_revision)
    try:
        accessory = component_library.CatalogComponent.model_validate({k: v for k, v in body.model_dump().items() if k != "expected_revision"})
        component_library.validate_catalog_component(accessory)
        bore = accessory.parameters.get("bore_diameter_mm")
        if bore is None or bore < current.requirements.shaft_diameter_mm + 0.1:
            raise ValueError(f"Accessory bore must provide at least 0.1 mm nominal diametral clearance over the {current.requirements.shaft_diameter_mm:g} mm shaft.")
        candidate = current.model_copy(deep=True)
        candidate.accessories.append(accessory)
        candidate.revision += 1
        candidate.updated_at = datetime.now(timezone.utc).isoformat()
        candidate = mech_domain.MechanicalDesign.model_validate(candidate.model_dump(mode="json"))
        evidence = _build_assembly_evidence(candidate)
    except (ValueError, ValidationError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    save_candidate_at_revision(candidate, current.revision)
    result = response(candidate, evidence)
    result["modification_summary"] = {"lifecycle_state": "REGENERATED", "component_id": accessory.id,
        "previous_revision": current.revision, "new_revision": candidate.revision,
        "affected_components": [accessory.id], "dependent_changes": [], "geometry_regenerated": True,
        "engineering_state": "UNKNOWN"}
    return result


@app.post("/api/v1/projects/{project_id}/activate")
def activate_project_endpoint(project_id: str):
    try:
        design = orch_engine.switch_active_project(project_id)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return response(design)


@app.patch("/api/v1/project/mechanical")
def patch_mechanical_project(body: MechanicalEditRequest):
    design = store.load()
    if design.family != "mechanical_assembly":
        raise HTTPException(status_code=409, detail="Active project is not a mechanical_assembly.")
    if body.expected_revision != design.revision:
        raise HTTPException(
            status_code=409,
            detail=f"Revision conflict: expected {body.expected_revision}, current {design.revision}.",
            headers={"X-Design-Revision": str(design.revision)},
        )
    updates = body.model_dump(exclude={"expected_revision", "source_prompt"}, exclude_none=True)
    if not updates:
        raise HTTPException(status_code=422, detail="Provide at least one mechanical parameter to update.")
    if "shaft_diameter_mm" in updates:
        diagnostics = mech_closure.dependent_interfaces(design, float(updates["shaft_diameter_mm"]))
        failed = [item for item in diagnostics if item["state"] != "PASSED"]
        if failed:
            raise HTTPException(status_code=422, detail={"message":"Shaft edit is incompatible with dependent interfaces.","interfaces":failed})
    try:
        candidate = mech_domain.apply_mechanical_edit(design, updates)
    except ValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if body.source_prompt is not None:
        candidate.source_prompt = body.source_prompt
    save_candidate_at_revision(candidate, design.revision)
    return response(candidate)


@app.get("/api/v1/project/costing")
def project_costing_endpoint(
    batch_size: int = Query(default=1, ge=1, le=100000),
    material_rate_inr_per_kg: float | None = Query(default=None, gt=0),
    machining_rate_inr_per_hr: float = Query(default=850.0, gt=0),
):
    design = store.load()
    return costing_engine.estimate_project_cost(
        design,
        batch_size=batch_size,
        custom_material_rate_inr_per_kg=material_rate_inr_per_kg,
        custom_machining_rate_inr_per_hr=machining_rate_inr_per_hr,
    ).model_dump(mode="json")


@app.post("/api/v1/project/costing")
def project_costing_configured_endpoint(body: costing_engine.CostingConfig):
    design = store.load()
    return costing_engine.estimate_project_cost(design, config=body).model_dump(mode="json")


@app.get("/api/v1/assistant/tools")
def assistant_tools_endpoint():
    return {
        "tools": list(assistant_engine.ASSISTANT_TOOL_REGISTRY),
        "tool_registry": list(tool_orch_engine.TOOL_REGISTRY),
        "schema_version": "4.0",
    }


@app.post("/api/v1/assistant/chat")
def assistant_chat_endpoint(body: AssistantChatRequest):
    design = store.load()
    session_id = getattr(body, "session_id", None)
    return assistant_engine.handle_assistant_query(
        body.message, design, session_id=session_id
    ).model_dump(mode="json")


@app.post("/api/v1/assistant/confirm")
def assistant_confirm_endpoint(body: AssistantConfirmRequest):
    design = store.load()
    if body.expected_revision != design.revision:
        raise HTTPException(
            status_code=409,
            detail=f"Revision conflict: expected {body.expected_revision}, current {design.revision}.",
            headers={"X-Design-Revision": str(design.revision)},
        )
    result = None
    if body.action_type == "set_material":
        result = assign_project_material(
            MaterialAssignRequest(material_id=body.parameters["material_id"], expected_revision=body.expected_revision)
        )
    elif body.action_type == "update_mechanical_parameters":
        result = patch_mechanical_project(
            MechanicalEditRequest(expected_revision=body.expected_revision, **body.parameters)
        )
    elif body.action_type == "update_vehicle_parameters":
        result = edit_vehicle_project(
            VehicleParameterEditRequest(expected_revision=body.expected_revision, **body.parameters)
        )
    elif body.action_type in ("update_gear_parameters",):
        gear_params = dict(body.parameters)
        gear_params.setdefault("expected_revision", body.expected_revision)
        edit_req = EditRequest(**gear_params)
        result = edit_project(edit_req)
    else:
        raise HTTPException(status_code=422, detail=f"Unknown action_type: '{body.action_type}'.")

    new_rev = result.get("revision") if isinstance(result, dict) else getattr(result, "revision", None)
    ai_conv_engine.record_proposal_decision(
        project_id=design.id,
        action_type=body.action_type,
        description=body.description or f"Confirmed {body.action_type}",
        parameters=body.parameters,
        decision="accepted",
        expected_revision=body.expected_revision,
        resulting_revision=new_rev,
        session_id=body.session_id,
    )
    return result


@app.post("/api/v1/assistant/reject")
def assistant_reject_endpoint(body: AssistantConfirmRequest):
    """Record user rejection of a proposed modification without altering the design."""
    design = store.load()
    ai_conv_engine.record_proposal_decision(
        project_id=design.id,
        action_type=body.action_type,
        description=body.description or f"Rejected {body.action_type}",
        parameters=body.parameters,
        decision="rejected",
        expected_revision=body.expected_revision,
        resulting_revision=None,
        session_id=body.session_id,
    )
    return {"rejected": True, "revision": design.revision, "project_id": design.id}


# ─── Prompt 4: Intent classification endpoint ──────────────────────────────────

class IntentClassifyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str = Field(min_length=1, max_length=4000)


@app.post("/api/v1/assistant/classify-intent")
def classify_intent_endpoint(body: IntentClassifyRequest):
    """Classify natural-language engineering intent deterministically."""
    result = ai_conv_engine.classify_intent(body.text)
    return result.model_dump(mode="json")


# ─── Prompt 4: Conversation session endpoints ─────────────────────────────────

class ConversationStartRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    session_id: str | None = None


@app.post("/api/v1/assistant/conversation/start")
def start_conversation_endpoint(body: ConversationStartRequest | None = None):
    """Start or return a project-scoped conversation session."""
    design = store.load()
    session_id = body.session_id if body else None
    session = ai_conv_engine.get_or_create_session(
        project_id=design.id,
        family_id=design.family,
        revision=design.revision,
        session_id=session_id,
    )
    return {
        "session_id": session.session_id,
        "project_id": session.project_id,
        "family_id": session.family_id,
        "revision": design.revision,
        "created_at": session.created_at,
        "turn_count": len(session.turns),
        "is_stale": session.is_stale(design.revision),
    }


@app.get("/api/v1/assistant/conversation/{session_id}")
def get_conversation_endpoint(session_id: str):
    """Return the full conversation history for a session."""
    session = ai_conv_engine.get_session(session_id)
    if session is None:
        raise HTTPException(status_code=404, detail=f"Conversation session '{session_id}' not found.")
    design = store.load()
    return {
        "session_id": session.session_id,
        "project_id": session.project_id,
        "family_id": session.family_id,
        "created_at": session.created_at,
        "last_active": session.last_active,
        "last_known_revision": session.last_known_revision,
        "current_revision": design.revision,
        "is_stale": session.is_stale(design.revision),
        "turn_count": len(session.turns),
        "turns": [t.model_dump(mode="json") for t in session.turns[-20:]],
        "pending_action": session.pending_action,
        "proposal_decisions": [d.model_dump(mode="json") for d in session.proposal_decisions],
    }


@app.get("/api/v1/assistant/conversations")
def list_conversations_endpoint():
    """List all conversation sessions for the active project."""
    design = store.load()
    sessions = ai_conv_engine.list_sessions(design.id)
    return {"project_id": design.id, "sessions": sessions}


# ─── Prompt 4: Tool registry and validation endpoint ──────────────────────────

class ToolValidateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    tool_name: str = Field(min_length=1, max_length=100)
    parameters: dict = Field(default_factory=dict)


@app.post("/api/v1/assistant/tools/validate")
def validate_tool_endpoint(body: ToolValidateRequest):
    """Validate a tool call against the allowlist and parameter schema."""
    valid, error = tool_orch_engine.validate_tool_call(body.tool_name, body.parameters)
    return {
        "tool_name": body.tool_name,
        "valid": valid,
        "error": error,
        "permission": tool_orch_engine.TOOL_PERMISSIONS.get(body.tool_name, "unknown"),
    }


# ─── Prompt 4: Model status and preflight endpoint ────────────────────────────

@app.get("/api/v1/assistant/model-preflight")
async def model_preflight_endpoint():
    """Return full AI provider status and fallback availability."""
    model_name, model_id = configured_runtime_model(MODEL_REGISTRY, os.environ.get("AEROPKMECH_OLLAMA_MODEL", ""))
    base = {
        "deterministic_fallback": "active",
        "deterministic_provider": "aeropkmech-deterministic-v4",
        "intent_classifier": "deterministic-patterns-v2",
        "conversation_sessions": "in-memory",
        "tool_registry_size": len(tool_orch_engine.KNOWN_TOOLS),
    }
    if not model_name:
        return {**base, "slm_available": False, "slm_status": "DISABLED",
                "note": "No local SLM configured. Full deterministic engineering assistant is active."}
    try:
        provider = OllamaProvider(model_name, os.environ.get("AEROPKMECH_OLLAMA_URL", "http://127.0.0.1:11434"))
    except ValueError:
        return {**base, "slm_available": False, "slm_status": "INVALID_CONFIGURATION", "slm_model": model_name}
    probe = await provider.probe()
    return {
        **base,
        "slm_available": probe["service_reachable"] and probe["model_installed"],
        "slm_status": "MODEL_READY" if probe.get("model_installed") else "MODEL_NOT_INSTALLED",
        "slm_model": model_name,
        "slm_model_id": model_id,
        **probe,
    }


@app.post("/api/v1/cad/drafts")
def cad_draft_create_endpoint(body: cad_generation_engine.CADPromptRequest):
    """Generate editable CAD from constrained reusable shape tools."""
    try:
        return cad_generation_engine.create_tool_plan_draft(body.prompt, output_id=body.draft_id)
    except ModelUnavailable as exc:
        raise HTTPException(status_code=503, detail={"code": exc.code, "message": str(exc)}) from exc
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.post("/api/v1/cad/drafts/jobs", status_code=202)
def cad_draft_create_job_endpoint(body: cad_generation_engine.CADGenerationJobRequest, background_tasks: BackgroundTasks):
    """Run the multi-stage system planner; kept experimental pending acceptance."""
    if body.parent_draft_id:
        try:
            parent = cad_generation_engine.get_draft(body.parent_draft_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        if parent.get("status") != "preview_ready":
            raise HTTPException(status_code=409, detail="The source design is not a validated preview.")
        current_revision = parent.get("revision", 1)
        if body.expected_revision != current_revision:
            raise HTTPException(status_code=409, detail=f"Revision conflict: expected {body.expected_revision}, current revision is {current_revision}.")
    job_id = str(uuid.uuid4())
    background_tasks.add_task(cad_generation_engine.run_draft_job, body.prompt, job_id, body.parent_draft_id)
    return {"id": job_id, "status": "generating", "pipeline": "experimental_staged", "current_stage": "requirements", "parent_draft_id": body.parent_draft_id}


@app.post("/api/v1/cad/drafts/{draft_id}/retry-component", status_code=202)
def cad_draft_retry_component_endpoint(draft_id: str, background_tasks: BackgroundTasks):
    record = cad_generation_engine.get_draft(draft_id)
    if record.get("status") not in {"unresolved_failure", "partial_ready"}:
        raise HTTPException(status_code=409, detail="Only an unresolved staged system can resume component generation.")
    if record.get("pipeline") not in {None, "experimental_staged"}:
        raise HTTPException(status_code=409, detail="This CAD draft does not use staged system generation.")
    background_tasks.add_task(cad_generation_engine.retry_failed_component, draft_id)
    return {"id": draft_id, "status": "generating", "current_stage": "component_retry", "failed_component_id": record.get("failed_component_id"), "accepted_component_ids": record.get("accepted_component_ids", [])}


@app.post("/api/v1/cad/drafts/direct-jobs", status_code=202)
def cad_draft_direct_job_endpoint(body: cad_generation_engine.CADGenerationJobRequest, background_tasks: BackgroundTasks):
    """Run the constrained reusable-shape workflow used by Studio."""
    if body.parent_draft_id:
        try:
            parent = cad_generation_engine.get_draft(body.parent_draft_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        if parent.get("status") != "preview_ready":
            raise HTTPException(status_code=409, detail="The source design is not a validated preview.")
        current_revision = parent.get("revision", 1)
        if body.expected_revision != current_revision:
            raise HTTPException(status_code=409, detail=f"Revision conflict: expected {body.expected_revision}, current revision is {current_revision}.")
    job_id = str(uuid.uuid4())
    background_tasks.add_task(cad_generation_engine.run_tool_plan_job, body.prompt, job_id, body.parent_draft_id)
    return {"id": job_id, "status": "generating", "pipeline": "typed_tool_plan", "current_stage": "tool_plan", "parent_draft_id": body.parent_draft_id}


@app.get("/api/v1/cad/drafts/{draft_id}")
def cad_draft_get_endpoint(draft_id: str):
    try:
        return cad_generation_engine.get_draft(draft_id)
    except (KeyError, ValueError) as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.post("/api/v1/cad/drafts/{draft_id}/modifications")
def cad_draft_modification_endpoint(draft_id: str, body: cad_generation_engine.CADModificationRequest):
    try:
        current = cad_generation_engine.get_draft(draft_id)
        if current.get("revision") != body.expected_revision:
            raise HTTPException(status_code=409, detail=f"Expected revision {body.expected_revision}, current revision is {current.get('revision')}.")
        return cad_generation_engine.create_tool_plan_draft(body.prompt, parent_draft_id=draft_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.post("/api/v1/cad/drafts/{draft_id}/approve")
def cad_draft_approve_endpoint(draft_id: str, body: cad_generation_engine.CADApprovalRequest):
    try:
        return cad_generation_engine.approve_modification(draft_id, body.proposal_id, body.expected_revision)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@app.patch("/api/v1/cad/drafts/{draft_id}/parameters")
def cad_draft_parameters_endpoint(draft_id: str, body: cad_generation_engine.CADParameterUpdate):
    try:
        return cad_generation_engine.update_parameters(draft_id, body.parameters)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (ValueError, ValidationError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.get("/api/v1/cad/drafts/{draft_id}/preview.stl")
def cad_draft_preview_endpoint(draft_id: str):
    try:
        return Response(cad_generation_engine.export_stl(draft_id), media_type="model/stl", headers={"Content-Disposition": f'inline; filename="cad-draft-{draft_id}.stl"'})
    except (KeyError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.get("/api/v1/cad/drafts/{draft_id}/components/{component_id}.stl")
def cad_draft_component_preview_endpoint(draft_id: str, component_id: str):
    try:
        return Response(cad_generation_engine.export_component_stl(draft_id, component_id), media_type="model/stl")
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.get("/api/v1/cad/drafts/{draft_id}/export.step")
def cad_draft_step_endpoint(draft_id: str):
    try:
        return Response(cad_generation_engine.export_step(draft_id), media_type="model/step", headers={"Content-Disposition": f'attachment; filename="cad-draft-{draft_id}.step"'})
    except (KeyError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.get("/api/v1/cad/drafts/{draft_id}/export.stl")
def cad_draft_stl_endpoint(draft_id: str):
    try:
        return Response(cad_generation_engine.export_stl(draft_id), media_type="model/stl", headers={"Content-Disposition": f'attachment; filename="cad-draft-{draft_id}.stl"'})
    except (KeyError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.get("/{path:path}")
def static(path: str):
    target = (PUBLIC / (path or "index.html")).resolve()
    if not target.is_relative_to(PUBLIC.resolve()):
        raise HTTPException(status_code=403, detail="Forbidden")
    if not target.is_file():
        raise HTTPException(status_code=404, detail="Not found")
    media = {".css": "text/css", ".js": "text/javascript", ".html": "text/html"}.get(target.suffix, "application/octet-stream")
    return FileResponse(target, media_type=media)
