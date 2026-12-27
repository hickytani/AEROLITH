import json
from pathlib import Path
from tempfile import TemporaryDirectory

from aeropkmech.cad_generation import (
    CADAssemblyPlan,
    EngineeringRequirementsResponse,
    SystemDecompositionResponse,
    _generate_stage,
    _normalize_component_operation_response,
    _normalize_hierarchy,
    _validate_decomposition_against_request,
    _validate_hierarchy,
    _validate_plan_hierarchy,
)


def test_operation_reference_label_is_resolved_to_prior_sketch_id():
    raw = json.dumps({
        "status": "ready",
        "component_id": "model_named_part",
        "operations": [
            {"kind": "sketch", "id": "base_sketch", "profile": {"kind": "rectangle", "width": 40, "height": 20}},
            {"kind": "extrude", "id": "base_solid", "profile": "rectangle.profile", "distance": 8},
        ],
    })

    response, normalized = _normalize_component_operation_response(raw, "base")

    assert response.component_id == "base"
    assert response.operations[1].profile == "base_sketch"
    assert normalized["operations"][1]["profile"] == "base_sketch"
    assert json.loads(raw)["operations"][1]["profile"] == "rectangle.profile"


def test_hierarchy_rejects_missing_parent_and_accepts_system_tree():
    valid = SystemDecompositionResponse.model_validate({
        "status": "ready",
        "root_system_id": "machine_system",
        "nodes": [
            {"id": "machine_system", "name": "Machine", "kind": "system", "responsibility": "Complete requested system", "required_features": [], "depends_on": []},
            {"id": "drive_assembly", "name": "Drive", "kind": "assembly", "parent_id": "machine_system", "responsibility": "Transmit power", "required_features": [], "depends_on": []},
            {"id": "drive_shaft", "name": "Drive shaft", "kind": "component", "parent_id": "drive_assembly", "responsibility": "Transmit torque", "required_features": ["shaft body"], "depends_on": []},
        ],
        "relationships": [],
    })
    assert _validate_hierarchy(valid) == []

    invalid = valid.model_copy(update={"nodes": [valid.nodes[0], valid.nodes[2]]})
    assert any("missing parent" in error for error in _validate_hierarchy(invalid))

    loose_root = valid.model_copy(update={"nodes": [valid.nodes[0], valid.nodes[1], valid.nodes[2].model_copy(update={"parent_id": None})]})
    normalized, changes = _normalize_hierarchy(loose_root)
    assert _validate_hierarchy(normalized) == []
    assert normalized.nodes[-1].parent_id == "machine_system"
    assert changes
    assert _validate_decomposition_against_request(normalized, "Generate one L-shaped bracket.") == []
    assert _validate_decomposition_against_request(normalized, "Generate the enclosure and lid as separate editable 3D components.")


def test_component_plan_must_match_decomposed_component_ids_and_parents():
    hierarchy = SystemDecompositionResponse.model_validate({
        "status": "ready", "root_system_id": "system",
        "nodes": [
            {"id": "system", "name": "System", "kind": "system", "responsibility": "Root", "required_features": [], "depends_on": []},
            {"id": "frame", "name": "Frame assembly", "kind": "assembly", "parent_id": "system", "responsibility": "Support", "required_features": [], "depends_on": []},
            {"id": "base_plate", "name": "Base plate", "kind": "component", "parent_id": "frame", "responsibility": "Mounting", "required_features": [], "depends_on": []},
        ], "relationships": [],
    })
    plan = CADAssemblyPlan.model_validate({
        "name": "System", "coordinate_convention": "local_component_center_then_one_assembly_translation",
        "overall_dimensions_mm": {"length": 60, "width": 40, "height": 10},
        "components": [{"id": "base_plate", "name": "Base plate", "role": "mounting", "parent_id": "frame", "outer_dimensions_mm": {"length": 60, "width": 40, "height": 10}, "internal_dimensions_mm": {}, "wall_thickness_mm": 0, "features": [], "placement_translation_mm": [0, 0, 0]}],
    })
    assert _validate_plan_hierarchy(plan, hierarchy) == []
    wrong = plan.model_copy(update={"components": [plan.components[0].model_copy(update={"parent_id": None})]})
    assert any("hierarchy parent" in error for error in _validate_plan_hierarchy(wrong, hierarchy))


def test_structured_stage_persists_raw_output_and_selected_response(monkeypatch):
    class Provider:
        async def generate(self, prompt, **kwargs):
            return json.dumps({
                "status": "ready", "intended_function": "Store electronic components.",
                "requirements": [{"id": "outer_length", "category": "dimension", "statement": "Length is 160 mm.", "value": "160 mm", "source": "explicit"}],
                "assumptions": [], "missing_information": [], "required_analyses": [], "questions": [],
            })

    with TemporaryDirectory() as temporary_dir:
        drafts_dir = Path(temporary_dir)
        monkeypatch.setattr("aeropkmech.cad_generation.DRAFT_DIR", drafts_dir)
        record = {"id": "cf9d8e71-2de6-49f2-9d94-10bca77bc5dc", "status": "generating"}
        response = _generate_stage(Provider(), "requirements", {"prompt": "enclosure"}, "system", EngineeringRequirementsResponse, record, 300)

        saved = json.loads((drafts_dir / f"{record['id']}.json").read_text(encoding="utf-8"))
        assert response.requirements[0].value == "160 mm"
        assert saved["stages"]["requirements"]["response"]["intended_function"] == "Store electronic components."
        assert saved["stages"]["requirements"]["raw_outputs"]

