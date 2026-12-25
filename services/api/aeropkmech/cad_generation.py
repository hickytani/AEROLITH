"""Local SLM to validated CAD drafts. Model text is data, never executable code."""
from __future__ import annotations

import json
import os
import re
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from threading import RLock
from typing import Any, Literal

import cadquery as cq
from pydantic import BaseModel, ConfigDict, Field, field_validator

from .cad_operations import CADDocument, HoleOp, ParameterReference, NamedParameter, execute
from .model_platform import ModelUnavailable, OllamaProvider
from .cad_operations import StrictModel

ROOT = Path(__file__).resolve().parents[3]
DRAFT_DIR = Path(os.environ.get("AEROPKMECH_CAD_DRAFTS_DIR", ROOT / "data" / "cad_drafts"))
LOCK = RLock()
MAX_CORRECTIONS = 3


class CADPromptRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    prompt: str = Field(min_length=8, max_length=4000)
    draft_id: str | None = Field(default=None, pattern=r"^[a-f0-9-]{36}$")


class CADParameterUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    parameters: dict[str, float] = Field(min_length=1, max_length=128)


class CADSLMResponse(StrictModel):
    status: Literal["ready", "needs_clarification"]
    questions: list[str] = Field(default_factory=list, max_length=8)
    document: CADDocument | None = None

    @field_validator("document", mode="before")
    @classmethod
    def supply_missing_parameter_values(cls, value: Any, info):
        if not isinstance(value, dict): return value
        context = info.context or {}
        return _recover_omitted_parameters(value, str(context.get("prompt", "")))


def _provider() -> OllamaProvider:
    model = os.environ.get("AEROPKMECH_CAD_MODEL", os.environ.get("AEROPKMECH_OLLAMA_MODEL", "qwen2.5-coder:3b"))
    return OllamaProvider(model, os.environ.get("AEROPKMECH_OLLAMA_URL", "http://127.0.0.1:11434"), timeout=90)


SYSTEM = """Create editable mechanical CAD using this typed operation vocabulary. Return JSON matching the supplied response schema. No code or prose. Use units mm. Ask clarification only if essential dimensions are absent; otherwise make reasonable assumptions and list them. IDs must be lowercase snake_case and at least 2 chars. Use numeric scalars for operation dimensions; the CAD system will turn them into editable named parameters. Do not invent parameter references without also defining their exact named parameter and value. 2D profile centers contain exactly [x,y]. A hole axis points inward from its start point. Chain each successive feature from the previous result; final component.operation must be an exact existing operation id. Never invent `create_*` aliases. Usually create exactly one component referring to the final result, not components for sketches or holes. Keep geometry valid. Example references: operation ids `plate_blank`, `hole_one`, `hole_two`; hole_one.target=`plate_blank`; hole_two.target=`hole_one`; component.operation=`hole_two`. For a centered 100x60x8 plate, center=[0,0,0], top face z=4, four holes 10mm from edges at [-40,-20,4], [40,-20,4], [-40,20,4], [40,20,4], with axis [0,0,-1] and depth 8. Use operation kinds: sketch (plane, profile circle/rectangle/polygon/path); extrude (profile,distance); revolve (profile,axis_start,axis_end,angle_deg); box (length,width,height,center); cylinder (radius,height,center,axis); sphere (radius,center); boolean (operation,target,tool); hole (target,diameter,depth,start,axis); fillet (target,radius); chamfer (target,distance); linear_pattern (pattern:'linear',source,count,vector,spacing); circular_pattern (pattern:'circular',source,count,axis_start,axis_end,total_angle_deg); transform (source,translation,rotation_axis,rotation_deg); loft (profiles,ruled); sweep (profile,path). Every operation needs an earlier dependency ID where applicable. Components are {id,name,operation,translation,rotation_axis,rotation_deg}. Scalars are numbers or {parameter,scale,offset}. Parameters are named/editable values with unit mm/deg/count. Do not claim engineering verification."""


def _recover_omitted_parameters(document: dict[str, Any], prompt: str) -> dict[str, Any]:
    """Recover missing model-declared parameter values from nearby prompt dimensions."""
    parameters = document.get("parameters")
    if not isinstance(parameters, list): parameters = []
    existing = {item.get("name") for item in parameters if isinstance(item, dict)}
    references: list[tuple[str, str, float, float]] = []
    def visit(value: Any, field_name: str = "") -> None:
        if isinstance(value, dict):
            if isinstance(value.get("parameter"), str):
                references.append((value["parameter"], field_name, float(value.get("scale", 1)), float(value.get("offset", 0))))
                return
            for key, item in value.items(): visit(item, str(key))
        elif isinstance(value, list):
            for item in value: visit(item, field_name)
    visit(document.get("operations", []))
    visit(document.get("components", []))
    missing = list(dict.fromkeys(item[0] for item in references if item[0] not in existing))
    if not missing: return document
    measurements = [(float(match.group(1)), prompt[max(0, match.start()-24):min(len(prompt), match.end()+28)].lower()) for match in re.finditer(r"(?<![\w.])(\d+(?:\.\d+)?)\s*mm\b", prompt, re.IGNORECASE)]
    fallback_values: list[float] = [value for value, _ in measurements]
    used: set[int] = set()
    aliases = {
        "radius": ("radius", "diameter", "diam"), "diameter": ("diameter", "diam", "radius"),
        "length": ("length", "long", "overall"), "width": ("width", "wide"),
        "height": ("height", "tall", "high"), "depth": ("depth", "deep"),
        "thickness": ("thickness", "thick", "wall"), "spacing": ("spacing", "pitch"),
    }
    for name in missing:
        entry = next(item for item in references if item[0] == name)
        _, field_name, scale, offset = entry
        if field_name in {"center", "origin", "start", "end", "axis", "axis_start", "axis_end", "translation", "rotation_axis", "points", "vector"}:
            return document
        normalized = f"{name} {field_name}".lower().replace("_", " ")
        semantic = next((key for key in aliases if key in normalized), field_name.lower())
        choices = aliases.get(semantic, (semantic,))
        match_index = next((index for index, (_, context) in enumerate(measurements) if index not in used and any(alias in context for alias in choices)), None)
        if match_index is None:
            match_index = next((index for index in range(len(measurements)) if index not in used), None)
        if match_index is None: return document
        target = measurements[match_index][0]
        if semantic == "radius" and not any(term in measurements[match_index][1] for term in ("radius", "radial")): target /= 2
        if abs(scale) < 1e-12: return document
        parameters.append({"name": name, "value": (target - offset) / scale, "unit": "mm", "description": f"Recovered from the user-specified {field_name} dimension."})
        used.add(match_index)
    return document | {"parameters": parameters}


def _is_assembly_request(text: str) -> bool:
    text = text.lower()
    return bool(re.search(r"\b(assembly|multiple components|separate parts|two-part|three-part|four-part)\b|\bseparate\b.{0,30}\b(lid|cover|component|part|bolt|screw)\b", text))


def _semantic_completeness(prompt: str, document: CADDocument) -> None:
    text = prompt.lower()
    operations = document.operations
    if not document.parameters:
        raise ValueError("Named editable parameters are missing; define parameters for primary dimensions and reference them from operation scalars.")
    if len(document.components) > 1 and not _is_assembly_request(text):
        raise ValueError("This request describes one integrated part; return exactly one component for its final operation, not one component per feature.")
    if re.search(r"\bholes?\b", text):
        hole_features = [op for op in operations if getattr(op, "kind", "") == "hole"]
        hole_ops = len(hole_features)
        pattern_counts = sum(getattr(op, "count", 1) for op in operations if getattr(op, "kind", "") in {"linear_pattern", "circular_pattern"})
        count_match = re.search(r"\b(\d+|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve)\b(?:\s+\d+(?:\.\d+)?\s*mm)?(?:\s+[a-z-]+){0,2}\s+holes?\b", text)
        count_words = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12}
        token = count_match.group(1) if count_match else "1"
        requested = count_words.get(token, int(token) if token.isdigit() else 1)
        if hole_ops == 0:
            raise ValueError("Requested holes are missing: operation sequence contains no hole feature or patterned hole feature.")
        if requested > 1 and hole_ops < requested and pattern_counts < requested:
            raise ValueError(f"Requested approximately {requested} holes, but operation sequence contains only {hole_ops} hole feature(s) and no sufficient pattern.")
        if hole_ops > 1:
            for previous, current in zip(hole_features, hole_features[1:]):
                if current.target != previous.id:
                    raise ValueError(f"Multiple hole cuts must chain into the accumulated solid: operation '{current.id}' currently targets '{current.target}', expected previous hole result '{previous.id}'.")
            if not document.components or any(component.operation != hole_features[-1].id for component in document.components):
                raise ValueError(f"Final component(s) must reference the accumulated final hole result '{hole_features[-1].id}', not the uncut blank.")
    if re.search(r"\bfillet(?:s|ed)?\b|rounded edges", text) and not any(getattr(op, "kind", "") == "fillet" for op in operations):
        raise ValueError("Requested fillet/rounded edges are missing from the operation sequence.")
    if re.search(r"\bchamfer(?:s|ed)?\b", text) and not any(getattr(op, "kind", "") == "chamfer" for op in operations):
        raise ValueError("Requested chamfer is missing from the operation sequence.")


def _normalize_document(document: CADDocument, prompt: str) -> tuple[CADDocument, list[str]]:
    """Normalize independent feature proposals into one editable feature tree."""
    notes: list[str] = []
    operations = list(document.operations)
    assembly_request = _is_assembly_request(prompt)
    holes = [index for index, op in enumerate(operations) if isinstance(op, HoleOp)]
    if len(holes) > 1 and not assembly_request:
        first_hole = operations[holes[0]]
        prior = first_hole.id
        source = first_hole.target
        for index in holes[1:]:
            operation = operations[index]
            if operation.target == source or operation.target in {operations[i].id for i in holes if i < index}:
                operations[index] = operation.model_copy(update={"target": prior})
                notes.append(f"Chained independent hole feature {operation.id} onto accumulated result {prior}.")
            prior = operations[index].id
    component_values = list(document.components)
    if not assembly_request:
        final_hole = next((op for op in reversed(operations) if isinstance(op, HoleOp)), None)
        if final_hole and all(component.operation in {op.id for op in operations} for component in component_values):
            seed = component_values[0]
            hole_ids = {op.id for op in operations if isinstance(op, HoleOp)}
            hole_sources = {op.target for op in operations if isinstance(op, HoleOp)}
            if len(component_values) > 1 or seed.operation in hole_ids | hole_sources:
                component_values = [seed.model_copy(update={"operation": final_hole.id, "translation": (0.0, 0.0, 0.0), "rotation_deg": 0.0})]
                notes.append("Collapsed feature-level component instances into one final part component.")
    used_names = {parameter.name for parameter in document.parameters}
    parameters = list(document.parameters)
    parameterized_operations = []
    for op in operations:
        updates: dict[str, Any] = {}
        for field_name in type(op).model_fields:
            value = getattr(op, field_name)
            if field_name in {"id", "kind"} or not isinstance(value, float):
                continue
            name = re.sub(r"[^a-zA-Z0-9_]", "_", f"{op.id}_{field_name}")[:64]
            if not name[0].isalpha(): name = f"p_{name}"[:64]
            if name in used_names: continue
            used_names.add(name)
            parameters.append(NamedParameter(name=name, value=value, description=f"Editable {field_name} used by {op.id}."))
            updates[field_name] = ParameterReference(parameter=name)
        parameterized_operations.append(op.model_copy(update=updates) if updates else op)
    if len(parameters) > len(document.parameters):
        notes.append(f"Promoted {len(parameters) - len(document.parameters)} generated numeric dimensions to named editable parameters.")
    normalized = CADDocument.model_validate(document.model_dump(mode="python") | {"operations": parameterized_operations, "components": component_values, "parameters": parameters})
    return normalized, notes


def _read(draft_id: str) -> dict[str, Any]:
    path = DRAFT_DIR / f"{draft_id}.json"
    if not path.is_file() or path.parent.resolve() != DRAFT_DIR.resolve():
        raise KeyError("CAD draft not found.")
    return json.loads(path.read_text(encoding="utf-8"))


def get_draft(draft_id: str) -> dict[str, Any]:
    with LOCK:
        return _read(draft_id)


def create_draft(prompt: str, draft_id: str | None = None) -> dict[str, Any]:
    provider = _provider()
    if draft_id:
        previous = get_draft(draft_id)
        base = previous.get("document")
        prompt = f"Existing editable CAD document:\n{json.dumps(base)}\n\nApply this requested modification while preserving other features: {prompt}"
    record: dict[str, Any] = {"id": str(uuid.uuid4()), "created_at": datetime.now(timezone.utc).isoformat(), "prompt": prompt, "attempts": [], "status": "generating", "engineering_verification": "not_performed"}
    start = time.perf_counter()
    feedback = ""
    for index in range(MAX_CORRECTIONS + 1):
        try:
            raw = __import__("asyncio").run(provider.generate(json.dumps({"request": prompt, "correction_context": feedback}), system=SYSTEM, max_output_chars=24000, format_schema=CADSLMResponse.model_json_schema()))
        except (ModelUnavailable, RuntimeError) as exc:
            record.update(status="inference_failed", error=str(exc), elapsed_seconds=round(time.perf_counter()-start, 3))
            break
        attempt: dict[str, Any] = {"index": index, "raw_output": raw}
        record["attempts"].append(attempt)
        try:
            output = CADSLMResponse.model_validate_json(raw, context={"prompt": prompt}).model_dump(mode="json")
            if output.get("status") == "needs_clarification":
                if feedback:
                    raise ValueError("Model returned clarification instead of correcting its invalid CAD output.")
                questions = output.get("questions", [])
                if not isinstance(questions, list) or not all(isinstance(q, str) for q in questions): raise ValueError("Clarification questions must be strings.")
                record.update(status="needs_clarification", questions=questions[:8])
                break
            if output.get("status") != "ready" or not isinstance(output.get("document"), dict): raise ValueError("Expected ready CADDocument or needs_clarification response.")
            document = CADDocument.model_validate(output["document"])
            document, normalizations = _normalize_document(document, prompt)
            if normalizations: attempt["normalizations"] = normalizations
            _semantic_completeness(prompt, document)
            result = execute(document)
            attempt["validation"] = "passed"
            record.update(status="preview_ready", document=document.model_dump(mode="json"), geometry={"bounds_mm": result["bounds_mm"], "volume_mm3": result["volume_mm3"], "solid_count": result["solid_count"]}, elapsed_seconds=round(time.perf_counter()-start, 3))
            break
        except Exception as exc:
            attempt["validation"] = "failed"
            attempt["error"] = str(exc)[:1800]
            feedback = json.dumps({"actual_validation_error": str(exc)[:1800], "invalid_response": raw[:6000], "instruction": "Rebuild the complete corrected document. Verify every component.operation is an exact id in operations, all refs point backward, and keep holes chained on the previous result. Do not ask clarification; dimensions were already supplied."})
            if index == MAX_CORRECTIONS:
                record.update(status="unresolved_failure", error=str(exc)[:1800], elapsed_seconds=round(time.perf_counter()-start, 3))
    record["elapsed_seconds"] = round(time.perf_counter()-start, 3)
    DRAFT_DIR.mkdir(parents=True, exist_ok=True)
    with LOCK:
        (DRAFT_DIR / f"{record['id']}.json").write_text(json.dumps(record, indent=2), encoding="utf-8")
    return record


def geometry(draft_id: str) -> tuple[dict[str, Any], dict[str, Any]]:
    record = get_draft(draft_id)
    if record.get("status") != "preview_ready": raise ValueError("Draft has no validated preview geometry.")
    return record, execute(record["document"])


def update_parameters(draft_id: str, values: dict[str, float]) -> dict[str, Any]:
    with LOCK:
        record = _read(draft_id)
        if record.get("status") != "preview_ready": raise ValueError("Only a validated CAD draft can be edited.")
        document = CADDocument.model_validate(record["document"])
        by_name = {item.name: item for item in document.parameters}
        unknown = set(values) - set(by_name)
        if unknown: raise ValueError(f"Unknown editable parameter(s): {', '.join(sorted(unknown))}.")
        params = [item.model_copy(update={"value": values[item.name]}) if item.name in values else item for item in document.parameters]
        candidate = document.model_copy(update={"parameters": params})
        result = execute(candidate)
        history = record.setdefault("revision_history", [])
        history.append({"revision": len(history) + 1, "document": record["document"], "updated_at": datetime.now(timezone.utc).isoformat()})
        record.update(document=candidate.model_dump(mode="json"), geometry={"bounds_mm": result["bounds_mm"], "volume_mm3": result["volume_mm3"], "solid_count": result["solid_count"]}, updated_at=datetime.now(timezone.utc).isoformat())
        (DRAFT_DIR / f"{draft_id}.json").write_text(json.dumps(record, indent=2), encoding="utf-8")
        return record


def export_step(draft_id: str) -> bytes:
    _, result = geometry(draft_id)
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "model.step"
        cq.exporters.export(result["assembly"], str(path), exportType="STEP")
        return path.read_bytes()


def export_stl(draft_id: str) -> bytes:
    _, result = geometry(draft_id)
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "model.stl"
        cq.exporters.export(result["assembly"], str(path), exportType="STL", tolerance=0.15, angularTolerance=0.12)
        return path.read_bytes()
