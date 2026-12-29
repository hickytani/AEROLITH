import json
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest

from aeropkmech.cad_generation import (
    CADToolPlan,
    _structured_prompt_constraints,
    _validate_tool_plan_geometry,
    CADAssemblyPlan,
    EngineeringRequirementsResponse,
    SystemDecompositionResponse,
    create_direct_draft,
    create_tool_plan_draft,
    _compile_tool_plan,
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


def test_direct_document_path_remains_available_and_persists_valid_geometry(monkeypatch):
    document = {
        "schema_version": "1.0",
        "name": "Block",
        "units": "mm",
        "parameters": [],
        "operations": [
            {"kind": "sketch", "id": "block_profile", "profile": {"kind": "rectangle", "width": 20, "height": 10}},
            {"kind": "extrude", "id": "block_solid", "profile": "rectangle.profile", "distance": 5},
        ],
        "components": [{"id": "model_named_part", "name": "Block", "operation": "block_solid.result"}],
        "model_notes": [],
    }
    raw = json.dumps({"status": "ready", "questions": [], "document": document})

    class Provider:
        async def generate(self, prompt, **kwargs):
            return raw

    with TemporaryDirectory() as temporary_dir:
        drafts_dir = Path(temporary_dir)
        monkeypatch.setattr("aeropkmech.cad_generation.DRAFT_DIR", drafts_dir)
        monkeypatch.setattr("aeropkmech.cad_generation._provider", lambda: Provider())

        result = create_direct_draft("Create one rectangular block.")
        saved = json.loads((drafts_dir / f"{result['id']}.json").read_text(encoding="utf-8"))

    assert result["status"] == "preview_ready"
    assert result["pipeline"] == "direct_document"
    assert result["geometry"]["solid_count"] == 1
    assert saved["attempts"][0]["raw_output"] == raw
    assert [operation["id"] for operation in saved["document"]["operations"]] == ["sketch_001", "extrude_001"]
    assert saved["document"]["operations"][1]["profile"] == "sketch_001"
    assert saved["document"]["components"][0]["id"] == "block"


def test_reusable_tool_plan_builds_hollow_shell_lid_and_exact_assembly_bounds(monkeypatch):
    plan = {
        "name": "Electronics enclosure",
        "coordinate_convention": "X_length_Y_width_Z_height_origin_at_component_minimum",
        "assumptions": ["Lid thickness is 3 mm and included in the 60 mm assembled height."],
        "components": [
            {"id": "enclosure_body", "name": "Enclosure body",
             "shape": {"kind": "open_box", "length_mm": 160, "width_mm": 100, "height_mm": 57, "wall_thickness_mm": 3},
             "translation_mm": [0, 0, 0]},
            {"id": "removable_lid", "name": "Removable lid",
             "shape": {"kind": "box", "length_mm": 160, "width_mm": 100, "height_mm": 3},
             "translation_mm": [0, 0, 57]},
        ],
    }
    document = _compile_tool_plan(CADToolPlan.model_validate(plan))
    from aeropkmech.cad_operations import execute
    geometry = execute(document)
    body = geometry["components"]["enclosure_body"]
    bounds = body.BoundingBox()
    cavity_length = 160 - 2 * 3
    cavity_width = 100 - 2 * 3
    cavity_height = 57 - 3
    assert (round(bounds.xlen, 6), round(bounds.ylen, 6), round(bounds.zlen, 6)) == (160, 100, 57)
    assert (cavity_length, cavity_width, cavity_height) == (154, 94, 54)
    assert geometry["bounds_mm"] == {"x": 160.0, "y": 100.0, "z": 60.0}
    assert geometry["solid_count"] == 2
    assert geometry["overlap_pairs"] == []
    assert len(document.parameters) >= 10


def test_typed_hole_tools_compile_to_sequential_real_cuts():
    plan = CADToolPlan.model_validate({
        "name": "Drilled plate", "coordinate_convention": "X_length_Y_width_Z_height_origin_at_component_minimum",
        "components": [{"id": "plate", "name": "Plate",
                        "shape": {"kind": "box", "length_mm": 50, "width_mm": 40, "height_mm": 10},
                        "holes": [
                            {"diameter_mm": 5, "depth_mm": 10, "start_mm": [10, 20, 10], "axis": [0, 0, -1]},
                            {"diameter_mm": 5, "depth_mm": 10, "start_mm": [40, 20, 10], "axis": [0, 0, -1]},
                        ]}],
    })
    from aeropkmech.cad_operations import execute
    document = _compile_tool_plan(plan)
    result = execute(document)
    assert [operation.kind for operation in document.operations] == ["box", "hole", "hole"]
    assert document.components[0].operation == "plate_hole_002"
    assert result["solid_count"] == 1
    assert abs(result["volume_mm3"] - (50 * 40 * 10 - 2 * 3.141592653589793 * 2.5**2 * 10)) < 1e-3


def test_primary_tool_plan_generation_persists_raw_plan_and_geometry(monkeypatch):
    raw = json.dumps({"status": "ready", "questions": [], "plan": {
        "name": "Block", "coordinate_convention": "X_length_Y_width_Z_height_origin_at_component_minimum",
        "components": [{"id": "main_part", "name": "Main part",
                        "shape": {"kind": "box", "length_mm": 20, "width_mm": 10, "height_mm": 5},
                        "translation_mm": [0, 0, 0]}], "assumptions": []}})

    class Provider:
        async def generate(self, prompt, **kwargs):
            assert kwargs["format_schema"]["$defs"]
            return raw

    with TemporaryDirectory() as temporary_dir:
        drafts_dir = Path(temporary_dir)
        monkeypatch.setattr("aeropkmech.cad_generation.DRAFT_DIR", drafts_dir)
        monkeypatch.setattr("aeropkmech.cad_generation._provider", lambda: Provider())
        result = create_tool_plan_draft("Create a simple rectangular block.")
        saved = json.loads((drafts_dir / f"{result['id']}.json").read_text(encoding="utf-8"))

    assert result["status"] == "preview_ready"
    assert result["pipeline"] == "typed_tool_plan"
    assert result["geometry"]["solid_count"] == 1
    assert saved["attempts"][0]["raw_output"] == raw
    assert saved["attempts"][0]["tool_plan"]["components"][0]["shape"]["kind"] == "box"


def test_explicit_dimensions_are_extracted_as_hard_constraints():
    constraints = _structured_prompt_constraints(
        "Enclosure measuring 160 mm long, 100 mm wide and 60 mm high, 3 mm wall thickness, "
        "separate removable lid; use 3 mm lid thickness included in total height."
    )
    assert constraints["overall_dimensions_mm"] == {"length_x": 160, "width_y": 100, "height_z": 60}
    assert constraints["wall_thickness_mm"] == 3
    assert constraints["lid_thickness_mm"] == 3
    assert constraints["component_count"] == 2
    assert constraints["separate_components_required"] is True
    from aeropkmech.cad_generation import _prompt_dimension
    assert _prompt_dimension("Make a heat sink with base 80 x 60 x 6 mm and twelve fins, each 2 mm thick, 25 mm tall and 55 mm long.", ("tall", "height")) is None
    assert _prompt_dimension("Increase enclosure length to 180 mm.", ("length",)) == 180

    wrong = CADToolPlan.model_validate({
        "name": "Bad update", "coordinate_convention": "X_length_Y_width_Z_height_origin_at_component_minimum",
        "components": [
            {"id": "outer", "name": "Outer", "shape": {"kind": "box", "length_mm": 180, "width_mm": 100, "height_mm": 57}},
            {"id": "cavity", "name": "Cavity tool", "shape": {"kind": "box", "length_mm": 154, "width_mm": 94, "height_mm": 54}, "translation_mm": [0, 0, 1.5]},
            {"id": "lid", "name": "Lid", "shape": {"kind": "box", "length_mm": 180, "width_mm": 100, "height_mm": 3}, "translation_mm": [0, 0, 57]},
        ],
    })
    with pytest.raises(ValueError, match="wall thickness"):
        _validate_tool_plan_geometry(
            "Increase the enclosure length to 180 mm and the wall thickness to 4 mm while retaining the separate removable lid.",
            wrong,
            {"bounds_mm": {"x": 180, "y": 100, "z": 60}},
        )


def test_modification_prompt_uses_component_summary_and_preserves_parent_revision(monkeypatch):
    raw = json.dumps({"status": "ready", "plan": {
        "name": "Enclosure revision 2", "coordinate_convention": "X_length_Y_width_Z_height_origin_at_component_minimum",
        "components": [
            {"id": "enclosure", "name": "Enclosure body", "shape": {"kind": "open_box", "length_mm": 180, "width_mm": 100, "height_mm": 57, "wall_thickness_mm": 4}},
            {"id": "lid", "name": "Lid", "shape": {"kind": "box", "length_mm": 180, "width_mm": 100, "height_mm": 3}, "translation_mm": [0, 0, 57]},
        ], "assumptions": ["3 mm lid thickness included in overall height"]}})
    seen = {}

    class Provider:
        async def generate(self, prompt, **kwargs):
            seen["prompt"] = prompt
            return raw

    parent = {"id": "e5d94cd4-0df7-45a5-b7c9-bb1d2b8ee273", "status": "preview_ready", "revision": 1,
              "document": {"name": "Enclosure", "operations": [{"kind": "private_low_level_detail"}], "parameters": [], "components": []},
              "attempts": [{"tool_plan": {"name": "Enclosure", "components": [{"id": "enclosure"}, {"id": "lid"}]}}]}

    with TemporaryDirectory() as temporary_dir:
        monkeypatch.setattr("aeropkmech.cad_generation.DRAFT_DIR", Path(temporary_dir))
        monkeypatch.setattr("aeropkmech.cad_generation.get_draft", lambda draft_id: parent)
        monkeypatch.setattr("aeropkmech.cad_generation._provider", lambda: Provider())
        proposal = create_tool_plan_draft(
            "Increase the enclosure length to 180 mm and the wall thickness to 4 mm while retaining the separate removable lid.",
            parent_draft_id=parent["id"],
        )

    assert proposal["status"] == "preview_ready"
    assert proposal["parent_draft_id"] == parent["id"]
    assert proposal["base_revision"] == 1
    serialized_request = json.loads(seen["prompt"])["request"]
    assert "private_low_level_detail" not in serialized_request
    assert '"id": "enclosure"' in serialized_request

