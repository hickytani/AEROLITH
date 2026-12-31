import json
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest
from aeropkmech.cad_operations import CADDocument, BoxOp, BooleanOp

from aeropkmech.cad_generation import (
    CADToolPlan,
    _structured_prompt_constraints,
    _validate_tool_plan_geometry,
    _validate_hole_operations,
    _validate_through_holes,
    CADAssemblyPlan,
    EngineeringRequirementsResponse,
    CADPlanResponse,
    CADOperationGenerationError,
    SystemDecompositionResponse,
    SystemRelationship,
    create_direct_draft,
    create_tool_plan_draft,
    _compile_tool_plan,
    _explicit_component_count,
    _derived_request_constraints,
    _named_linear_measurements,
    _generate_stage,
    _normalize_component_operation_response,
    _normalize_hierarchy,
    _validate_decomposition_against_request,
    _validate_hierarchy,
    _validate_named_component_counts,
    _resolve_wheel_relationships,
    _validate_named_assembly_extents,
    _validate_plan_hierarchy,
    _normalize_plan_hierarchy,
    _constrain_plan_component_schema,
    _generate_planned_document,
    _resolve_component_axis_swap,
    _validate_plan_document,
    _system_decomposition_request,
    PLAN_SYSTEM,
    _validate_requirement_scope,
    _component_operation_system,
    _component_operation_schema,
    _resolve_planned_cavity_center,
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
    assert response.operations[1].profile == "base_sketch_001"
    assert normalized["operations"][0]["id"] == "base_sketch_001"
    assert normalized["operations"][1]["id"] == "base_extrude_001"
    assert normalized["operations"][1]["profile"] == "base_sketch_001"
    assert normalized["dependency_normalizations"]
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
    assert _validate_decomposition_against_request(normalized, "Generate the enclosure and lid as separate editable 3D components.") == []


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
    normalized, changes = _normalize_plan_hierarchy(wrong, hierarchy)
    assert normalized.components[0].parent_id == "frame"
    assert changes and _validate_plan_hierarchy(normalized, hierarchy) == []


def test_physical_component_plan_rejects_zero_and_nonfinite_envelope_dimensions():
    base = {
        "id": "physical_part", "name": "Physical part", "role": "Structural part",
        "outer_dimensions_mm": {"length": 10, "width": 5, "height": 2},
        "internal_dimensions_mm": {}, "wall_thickness_mm": None, "features": [],
        "placement_translation_mm": [0, 0, 0],
    }
    assert CADAssemblyPlan.model_validate({
        "name": "Part", "coordinate_convention": "local_component_center_then_one_assembly_translation",
        "overall_dimensions_mm": {"length": 10}, "components": [base],
    }).components[0].outer_dimensions_mm["height"] == 2
    for value in (0, -1, float("inf")):
        invalid = base | {"outer_dimensions_mm": {"length": 10, "width": 5, "height": value}}
        with pytest.raises(ValueError):
            CADAssemblyPlan.model_validate({
                "name": "Part", "coordinate_convention": "local_component_center_then_one_assembly_translation",
                "overall_dimensions_mm": {"length": 10}, "components": [invalid],
            })


def test_axis_swap_resolution_preserves_planned_world_origin_and_geometry_bounds():
    plan = CADAssemblyPlan.model_validate({
        "name": "Panel", "coordinate_convention": "local_component_center_then_one_assembly_translation",
        "overall_dimensions_mm": {"length": 9, "width": 12},
        "components": [{"id": "panel", "name": "Panel", "role": "Panel", "outer_dimensions_mm": {"length": 9, "width": 12, "height": 2}, "internal_dimensions_mm": {}, "wall_thickness_mm": None, "features": [], "placement_translation_mm": [100, 200, 0]}],
    })
    from aeropkmech.cad_operations import CADDocument, execute
    centered = CADDocument.model_validate({
        "name": "Panel",
        "operations": [{"kind": "box", "id": "panel_box", "length": 12, "width": 9, "height": 2, "center": [0, 0, 0]}],
        "components": [{"id": "panel", "name": "Panel", "operation": "panel_box", "translation": [100, 200, 0]}],
    })
    local_result = execute(centered)
    corrected, note = _resolve_component_axis_swap(plan.components[0], centered, local_result)
    assert note and "90 degree Z rotation" in note
    corrected_result = execute(corrected)
    bounds = corrected_result["components"]["panel"].BoundingBox()
    assert round(bounds.xlen, 6) == 9
    assert round(bounds.ylen, 6) == 12
    assert round(bounds.xmin, 6) == 95.5
    assert round(bounds.ymin, 6) == 194
    assert _validate_plan_document(plan, corrected, corrected_result) == []


def test_completed_assembly_plan_rejects_positive_volume_component_interference():
    plan = CADAssemblyPlan.model_validate({
        "name": "Interfering pair", "coordinate_convention": "local_component_center_then_one_assembly_translation",
        "overall_dimensions_mm": {"length": 10, "width": 10, "height": 10},
        "components": [
            {"id": "part_a", "name": "Part A", "role": "Housing", "outer_dimensions_mm": {"length": 10, "width": 10, "height": 10}, "internal_dimensions_mm": {}, "wall_thickness_mm": None, "features": [], "placement_translation_mm": [0, 0, 0]},
            {"id": "part_b", "name": "Part B", "role": "Insert", "outer_dimensions_mm": {"length": 10, "width": 10, "height": 10}, "internal_dimensions_mm": {}, "wall_thickness_mm": None, "features": [], "placement_translation_mm": [0, 0, 0]},
        ], "assumptions": [],
    })
    from aeropkmech.cad_operations import CADDocument, execute
    document = CADDocument.model_validate({
        "name": "Interfering pair",
        "operations": [
            {"id": "box_a", "kind": "box", "length": 10, "width": 10, "height": 10},
            {"id": "box_b", "kind": "box", "length": 10, "width": 10, "height": 10},
        ],
        "components": [{"id": "part_a", "name": "Part A", "operation": "box_a"}, {"id": "part_b", "name": "Part B", "operation": "box_b"}],
    })
    result = execute(document)
    assert result["overlap_pairs"]
    assert any("positive-volume overlap" in error for error in _validate_plan_document(plan, document, result))


def test_hierarchy_normalization_promotes_physical_leaves_but_keeps_real_containers():
    hierarchy = SystemDecompositionResponse.model_validate({
        "status": "ready", "root_system_id": "machine",
        "nodes": [
            {"id": "machine", "name": "Machine", "kind": "system", "responsibility": "Complete system", "required_features": [], "depends_on": []},
            {"id": "drive", "name": "Drive assembly", "kind": "assembly", "parent_id": "machine", "responsibility": "Transmit power", "required_features": [], "depends_on": []},
            {"id": "shaft", "name": "Drive shaft", "kind": "assembly", "parent_id": "drive", "responsibility": "Transmit torque along axis", "required_features": ["cylindrical shaft"], "depends_on": []},
            {"id": "coupling", "name": "Flexible coupling", "kind": "component", "parent_id": "drive", "responsibility": "Connect shaft to load", "required_features": ["hub and bore"], "depends_on": []},
        ], "relationships": [],
    })

    normalized, changes = _normalize_hierarchy(hierarchy)

    kinds = {node.id: node.kind for node in normalized.nodes}
    assert kinds == {"machine": "system", "drive": "assembly", "shaft": "component", "coupling": "component"}
    assert normalized.nodes[2].required_features == ["cylindrical shaft"]
    assert any("shaft" in change and "Promoted" in change for change in changes)
    assert _validate_hierarchy(normalized) == []


def test_hierarchy_requires_explicitly_counted_seats_and_engines():
    nodes = [{"id": "aircraft", "name": "Aircraft", "kind": "system", "responsibility": "Complete aircraft", "required_features": [], "depends_on": []}]
    for index in range(1, 5):
        nodes.append({"id": f"seat_{index}", "name": f"Seat {index}", "kind": "component", "parent_id": "aircraft", "responsibility": "Occupant seating", "required_features": ["seat geometry"], "depends_on": []})
    for index in range(1, 3):
        nodes.append({"id": f"engine_{index}", "name": f"Engine {index}", "kind": "component", "parent_id": "aircraft", "responsibility": "Propulsion", "required_features": ["engine housing"], "depends_on": []})
    hierarchy = SystemDecompositionResponse.model_validate({"status": "ready", "root_system_id": "aircraft", "nodes": nodes, "relationships": []})
    assert _validate_named_component_counts(hierarchy, "Design a four-seat twin-engine aircraft.") == []
    incomplete = SystemDecompositionResponse.model_validate(hierarchy.model_dump(mode="python") | {"nodes": nodes[:-1]})
    errors = _validate_named_component_counts(incomplete, "Design a four-seat twin-engine aircraft.")
    assert len(errors) == 1 and "2 distinct engine component nodes" in errors[0]


def test_plan_schema_limits_component_ids_to_validated_hierarchy():
    hierarchy = SystemDecompositionResponse.model_validate({
        "status": "ready", "root_system_id": "machine",
        "nodes": [
            {"id": "machine", "name": "Machine", "kind": "system", "responsibility": "Complete system", "required_features": [], "depends_on": []},
            {"id": "drive", "name": "Drive", "kind": "assembly", "parent_id": "machine", "responsibility": "Transmit power", "required_features": [], "depends_on": []},
            {"id": "shaft", "name": "Shaft", "kind": "component", "parent_id": "drive", "responsibility": "Transmit torque", "required_features": ["cylindrical body"], "depends_on": []},
        ], "relationships": [],
    })
    schema = _constrain_plan_component_schema(CADPlanResponse.model_json_schema(), hierarchy)
    assert schema["$defs"]["CADPlanComponent"]["properties"]["id"]["enum"] == ["shaft"]
    parent_schema = schema["$defs"]["CADPlanComponent"]["properties"]["parent_id"]["anyOf"]
    assert next(choice for choice in parent_schema if choice.get("type") == "string")["enum"] == ["drive"]
    assert schema["$defs"]["CADAssemblyPlan"]["properties"]["components"]["minItems"] == 1


def test_failed_component_retry_preserves_accepted_parts_and_does_not_regenerate_them(monkeypatch):
    plan = CADAssemblyPlan.model_validate({
        "name": "Two part system", "coordinate_convention": "local_component_center_then_one_assembly_translation",
        "overall_dimensions_mm": {"length": 40, "width": 10, "height": 5},
        "components": [
            {"id": "part_a", "name": "Part A", "role": "Base", "outer_dimensions_mm": {"length": 20, "width": 10, "height": 5}, "internal_dimensions_mm": {}, "wall_thickness_mm": None, "features": [], "placement_translation_mm": [-10, 0, 0]},
            {"id": "part_b", "name": "Part B", "role": "Cover", "outer_dimensions_mm": {"length": 20, "width": 10, "height": 5}, "internal_dimensions_mm": {}, "wall_thickness_mm": None, "features": [], "placement_translation_mm": [10, 0, 0]},
        ], "assumptions": [],
    })
    monkeypatch.setattr("aeropkmech.cad_generation.MAX_CORRECTIONS", 1)

    class FirstPassProvider:
        def __init__(self): self.calls = []
        async def generate(self, prompt, **kwargs):
            request = json.loads(prompt)
            part_id = request["validated_component_plan"]["id"]
            self.calls.append(part_id)
            if part_id == "part_a":
                return json.dumps({"status": "ready", "component_id": part_id, "operations": [{"kind": "box", "id": "box", "length": 20, "width": 10, "height": 5, "center": [0, 0, 0]}]})
            return json.dumps({"status": "ready", "component_id": part_id, "operations": [{"kind": "extrude", "id": "extrusion", "profile": "rectangle.profile", "distance": 5}]})

    first_provider = FirstPassProvider()
    with pytest.raises(CADOperationGenerationError) as caught:
        _generate_planned_document(first_provider, "Create two parts.", plan)
    failure = caught.value
    assert failure.failed_component_id == "part_b"
    assert failure.partial_document is not None
    assert [component.id for component in failure.partial_document.components] == ["part_a"]
    assert first_provider.calls == ["part_a", "part_b", "part_b"]

    class RetryProvider:
        def __init__(self): self.calls = []
        async def generate(self, prompt, **kwargs):
            part_id = json.loads(prompt)["validated_component_plan"]["id"]
            self.calls.append(part_id)
            return json.dumps({"status": "ready", "component_id": part_id, "operations": [{"kind": "box", "id": "box", "length": 20, "width": 10, "height": 5, "center": [0, 0, 0]}]})

    retry_provider = RetryProvider()
    completed, _attempts = _generate_planned_document(retry_provider, "Create two parts.", plan, existing_document=failure.partial_document, prior_attempts=failure.attempts)
    assert retry_provider.calls == ["part_b"]
    assert [component.id for component in completed.components] == ["part_a", "part_b"]
    assert len({operation.id for operation in completed.operations}) == len(completed.operations)
    from aeropkmech.cad_operations import execute
    result = execute(completed)
    assert result["solid_count"] == 2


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
    assert constraints["overall_dimensions_mm"] == {"length_x": 160, "width_y": 100, "height_z": 60}
    modification = _structured_prompt_constraints(
        "Increase the enclosure length to 180 mm and the wall thickness to 4 mm while retaining the separate removable lid."
    )
    assert modification["overall_dimensions_mm"]["length_x"] == 180
    from aeropkmech.cad_generation import _prompt_dimension
    assert _prompt_dimension("Make a heat sink with base 80 x 60 x 6 mm and twelve fins, each 2 mm thick, 25 mm tall and 55 mm long.", ("tall", "height")) is None
    assert _prompt_dimension("Increase enclosure length to 180 mm.", ("length",)) == 180


def test_structured_constraints_preserve_hole_groups_without_misreading_part_dimensions():
    from aeropkmech.cad_generation import _structured_prompt_constraints

    bracket = _structured_prompt_constraints(
        "Generate a two-component bracket assembly with two 8 mm mounting holes in the base and two in the upright."
    )
    assert bracket["hole_requirements"] == [
        {"count": 2, "diameter_mm": 8.0, "location": "base", "through": False},
        {"count": 2, "diameter_mm": 8.0, "location": "upright", "through": False},
    ]
    plate = _structured_prompt_constraints(
        "Make one plate with four 6 mm mounting holes and a centered 22 mm through opening."
    )
    assert plate["hole_requirements"] == [
        {"count": 4, "diameter_mm": 6.0, "location": None, "through": False},
        {"count": 1, "diameter_mm": 22.0, "location": None, "through": True},
    ]

    # A part-local length is not an assembled X bound for a multi-part request.
    assembly = _structured_prompt_constraints(
        "Make a two-part coaxial assembly with a 28 mm diameter by 30 mm long plug and a 42 mm collar."
    )
    assert "overall_dimensions_mm" not in assembly

    # Nor should a feature height be treated as the total height of an integrated part.
    pedestal = _structured_prompt_constraints(
        "Create a support pedestal with a 65 x 60 x 8 mm base and a 25 mm column 50 mm tall."
    )
    assert "overall_dimensions_mm" not in pedestal


def test_holes_must_remove_material_from_the_actual_occt_target():
    from aeropkmech.cad_operations import CADDocument

    def plate_with_hole(start, axis):
        return CADDocument.model_validate({
            "name": "Hole validation plate", "units": "mm", "parameters": [],
            "operations": [
                {"kind": "box", "id": "plate", "length": 120, "width": 80, "height": 8, "center": [60, 40, 4]},
                {"kind": "hole", "id": "cut", "target": "plate", "diameter": 6, "depth": 8, "start": start, "axis": axis},
            ],
            "components": [{"id": "plate_part", "name": "Plate", "operation": "cut"}],
        })

    with pytest.raises(ValueError, match="removed no material"):
        _validate_hole_operations(plate_with_hole([-20, 20, 8], [0, 0, -1]))
    tangent = plate_with_hole([40, 20, 0], [1, 0, 0])
    _validate_hole_operations(tangent)
    with pytest.raises(ValueError, match="must start on an exterior face"):
        _validate_through_holes("Make a plate with one 6 mm through hole", tangent)

    through = plate_with_hole([40, 20, 8], [0, 0, -1])
    _validate_hole_operations(through)
    _validate_through_holes("Make a plate with one 6 mm through hole", through)


def test_rectangular_grid_pattern_compiles_to_parameterized_occt_hole_cuts():
    plan = CADToolPlan.model_validate({
        "name": "Perforated plate", "coordinate_convention": "X_length_Y_width_Z_height_origin_at_component_minimum",
        "components": [{
            "id": "plate", "name": "Plate", "shape": {"kind": "box", "length_mm": 120, "width_mm": 80, "height_mm": 8},
            "hole_patterns": [{"pattern": "rectangular_grid", "diameter_mm": 6, "depth_mm": 8,
                               "face": "z_max", "count_x": 4, "count_y": 2, "edge_margin_mm": 10}],
        }],
    })
    from aeropkmech.cad_generation import _validate_through_holes
    document = _compile_tool_plan(plan)
    assert len([operation for operation in document.operations if operation.kind == "hole"]) == 8
    assert document.components[0].operation == "plate_grid_01_008"
    holes = [operation for operation in document.operations if operation.kind == "hole"]
    assert holes[0].start == (10.0, 10.0, 8.0) and holes[0].axis == (0.0, 0.0, -1.0)
    assert holes[-1].start == (110.0, 70.0, 8.0)
    _validate_hole_operations(document)
    _validate_through_holes("Plate with eight 6 mm through holes", document)


def test_single_part_hole_requirements_are_enforced_in_generation_schema():
    from aeropkmech.cad_generation import _tool_plan_response_schema

    schema = _tool_plan_response_schema(
        "Generate a 120 x 80 x 8 mm plate with eight 6 mm through holes in two evenly spaced rows of four; keep every hole 10 mm from its nearest outer edge."
    )
    component = schema["$defs"]["CADToolComponent"]
    assert "hole_patterns" in component["required"]
    assert component["properties"]["hole_patterns"]["minItems"] == 1
    assert schema["$defs"]["GridHolePatternTool"]["properties"]["face"]["enum"] == ["z_min", "z_max"]
    assert schema["$defs"]["GridHolePatternTool"]["properties"]["count_x"]["const"] == 4
    assert schema["$defs"]["GridHolePatternTool"]["properties"]["count_y"]["const"] == 2


def test_face_anchored_holes_compile_to_inward_coordinates_and_axis():
    plan = CADToolPlan.model_validate({
        "name": "Face hole plate", "coordinate_convention": "X_length_Y_width_Z_height_origin_at_component_minimum",
        "components": [{"id": "plate", "name": "Plate", "shape": {"kind": "box", "length_mm": 120, "width_mm": 80, "height_mm": 8},
                        "face_holes": [{"face": "z_max", "diameter_mm": 6, "depth_mm": 8, "position_uv_mm": [10, 20]}]},
                       {"id": "side_plate", "name": "Side plate", "shape": {"kind": "box", "length_mm": 40, "width_mm": 20, "height_mm": 10},
                        "face_holes": [{"face": "x_min", "diameter_mm": 4, "depth_mm": 20, "position_uv_mm": [10, 5]}]}],
    })
    document = _compile_tool_plan(plan)
    first, second = [operation for operation in document.operations if operation.kind == "hole"]
    assert first.start == (10.0, 20.0, 8.0) and first.axis == (0.0, 0.0, -1.0)
    assert second.start == (0.0, 10.0, 5.0) and second.axis == (1.0, 0.0, 0.0)
    _validate_hole_operations(document)


def test_face_anchored_axial_bore_is_supported_on_cylinder_end_face():
    plan = CADToolPlan.model_validate({
        "name": "Pulley blank", "coordinate_convention": "X_length_Y_width_Z_height_origin_at_component_minimum",
        "components": [{"id": "pulley", "name": "Pulley", "shape": {"kind": "cylinder", "diameter_mm": 80, "height_mm": 25},
                        "face_holes": [{"face": "z_min", "diameter_mm": 16, "depth_mm": 25, "position_uv_mm": [40, 40]}]},
                       ],
    })
    document = _compile_tool_plan(plan)
    hole = next(operation for operation in document.operations if operation.kind == "hole")
    assert hole.start[0].parameter == "pulley_diameter" and hole.start[0].scale == 0.5
    assert hole.start[1] == hole.start[0] and hole.start[2] == 0.0 and hole.axis == (0.0, 0.0, 1.0)
    from aeropkmech.cad_operations import execute
    result = execute(document)
    assert result["bounds_mm"] == {"x": 80.0, "y": 80.0, "z": 25.0}
    _validate_hole_operations(document)
    _validate_through_holes("Create a pulley with a 16 mm through bore", document)

    bad = plan.model_copy(update={"components": [plan.components[0].model_copy(update={
        "face_holes": [plan.components[0].face_holes[0].model_copy(update={"position_uv_mm": [5, 5]})]
    })]})
    # Cylinder end-face bores use a semantic concentric reference, so bad model
    # UV coordinates cannot displace the bore from the actual cylinder axis.
    bad_document = _compile_tool_plan(bad)
    bad_hole = next(operation for operation in bad_document.operations if operation.kind == "hole")
    assert bad_hole.start[0].parameter == "pulley_diameter" and bad_hole.start[0].scale == 0.5
    assert bad_hole.start[1] == bad_hole.start[0] and bad_hole.start[2] == 0.0


def test_axis_relative_keyway_and_symmetric_grooves_execute_as_one_solid():
    plan = CADToolPlan.model_validate({
        "name": "Axis feature pulley", "coordinate_convention": "X_length_Y_width_Z_height_origin_at_component_minimum",
        "components": [{"id": "pulley", "name": "Pulley", "shape": {"kind": "cylinder", "diameter_mm": 80, "height_mm": 25},
            "face_holes": [{"face": "z_min", "diameter_mm": 16, "depth_mm": 25, "position_uv_mm": [7, 9]}],
            "keyways": [{"width_mm": 5, "through_all": True}],
            "circumferential_grooves": [{"count": 2, "symmetric": True, "spacing_mm": 8, "width_mm": 4, "depth_mm": 3, "profile": "v", "included_angle_deg": 67.4}]}],
    })
    document = _compile_tool_plan(plan)
    from aeropkmech.cad_operations import execute
    result = execute(document)
    solid = result["components"]["pulley"]
    assert solid.isValid() and len(solid.Solids()) == 1
    assert result["bounds_mm"] == {"x": 80.0, "y": 80.0, "z": 25.0}
    kinds = [operation.kind for operation in document.operations]
    assert kinds.count("revolve") == 2
    assert kinds.count("boolean") == 3
    keyway_box = next(operation for operation in document.operations if operation.id == "pulley_keyway_tool_01")
    assert keyway_box.height == 25
    bore = next(operation for operation in document.operations if operation.kind == "hole")
    assert bore.start[0].parameter == "pulley_diameter" and bore.start[1] == bore.start[0]


def test_cylinder_axis_features_follow_parent_diameter_parameter_edits():
    plan = CADToolPlan.model_validate({
        "name": "Editable axis features", "coordinate_convention": "X_length_Y_width_Z_height_origin_at_component_minimum",
        "components": [{"id": "pulley", "name": "Pulley", "shape": {"kind": "cylinder", "diameter_mm": 80, "height_mm": 25},
            "face_holes": [{"face": "z_min", "diameter_mm": 16, "depth_mm": 25, "position_uv_mm": [2, 3]}],
            "keyways": [{"width_mm": 5, "through_all": True}],
            "circumferential_grooves": [{"profile": "v"}, {"profile": "v"}]}],
    })
    from aeropkmech.cad_operations import execute
    document = _compile_tool_plan(plan)
    diameter_name = next(parameter.name for parameter in document.parameters if parameter.name == "pulley_diameter")
    edited = document.model_copy(update={
        "parameters": [parameter.model_copy(update={"value": 85.0}) if parameter.name == diameter_name else parameter
                        for parameter in document.parameters]
    })
    solid = execute(edited)["components"]["pulley"]
    assert solid.isValid() and len(solid.Solids()) == 1
    assert solid.BoundingBox().xlen == pytest.approx(85.0, abs=1e-5)
    # Bore stays at the new cylinder axis; the keyway stays attached to it.
    assert not solid.isInside((42.5, 42.5, 12.5), 1e-5)
    assert solid.isInside((52.5, 42.5, 12.5), 1e-5)
    assert not solid.isInside((42.5, 52.0, 12.5), 1e-5)
    assert solid.isInside((42.5, 54.0, 12.5), 1e-5)
    # Both V grooves are cut from the outside circumference, not from an
    # obsolete diameter axis. Their roots retain parent material.
    for center in (25 / 3, 50 / 3):
        assert not solid.isInside((82.5, 42.5, center), 1e-5)
        assert solid.isInside((72.5, 42.5, center), 1e-5)
    assert solid.isInside((82.5, 42.5, 12.5), 1e-5)


def test_counted_grooves_without_explicit_spacing_are_placed_from_axial_length():
    plan = CADToolPlan.model_validate({
        "name": "Centered groove pattern", "coordinate_convention": "X_length_Y_width_Z_height_origin_at_component_minimum",
        "components": [{"id": "roller", "name": "Roller", "shape": {"kind": "cylinder", "diameter_mm": 50, "height_mm": 30},
            "circumferential_grooves": [{"count": 2, "profile": "v"}]}],
    })
    document = _compile_tool_plan(plan)
    sketches = [operation for operation in document.operations if operation.kind == "sketch"]
    assert len(sketches) == 2
    centers = [(sketch.profile.points[0][1] + sketch.profile.points[2][1]) / 2 for sketch in sketches]
    assert centers == pytest.approx([10.0, 20.0])
    from aeropkmech.cad_operations import execute
    solid = execute(document)["components"]["roller"]
    assert solid.isValid() and len(solid.Solids()) == 1


def test_system_decomposition_does_not_default_unstated_component_count_to_one():
    prompt = "Design a four-seat twin-engine propeller aircraft with a 12 m wingspan and 9 m fuselage, conventional tail and tricycle gear."
    assert _explicit_component_count(prompt, default_single=False) is None
    assert _explicit_component_count("Generate exactly 4 physical components", default_single=False) == 4
    hierarchy = SystemDecompositionResponse.model_validate({
        "status": "ready", "root_system_id": "aircraft_system", "relationships": [], "nodes": [
            {"id": "aircraft_system", "name": "Aircraft", "kind": "system", "responsibility": "Root aircraft system", "required_features": [], "depends_on": []},
            {"id": "wing", "name": "Wing", "kind": "component", "parent_id": "aircraft_system", "responsibility": "Lifting surface", "required_features": ["airfoil"], "depends_on": []},
            {"id": "fuselage", "name": "Fuselage", "kind": "component", "parent_id": "aircraft_system", "responsibility": "Crew and payload body", "required_features": ["taper"], "depends_on": []},
        ]
    })
    errors = _validate_decomposition_against_request(hierarchy, prompt)
    assert any("engine component nodes" in error for error in errors)
    assert any("seat component nodes" in error for error in errors)


def test_named_system_dimensions_convert_units_and_preserve_semantics():
    aircraft = "Design a twin-engine aircraft with a wingspan of 12 metres and fuselage length 9 metres."
    assert _named_linear_measurements(aircraft) == {"wingspan": 12000.0, "fuselage_length": 9000.0}
    constraints = _derived_request_constraints(aircraft)
    assert constraints["overall_dimensions_mm"] == {"length": 9000.0, "width": 12000.0}
    automobile = "Design an electric automobile with wheelbase 2,700 mm and track width 1,600 mm."
    assert _named_linear_measurements(automobile) == {"wheelbase": 2700.0, "track_width": 1600.0}
    assert _derived_request_constraints(automobile)["overall_dimensions_mm"] == {}


def test_system_hierarchy_rejects_empty_physical_subsystems():
    hierarchy = SystemDecompositionResponse.model_validate({
        "status": "ready", "root_system_id": "design_system", "relationships": [], "nodes": [
            {"id": "design_system", "name": "Design", "kind": "system", "responsibility": "System root", "required_features": [], "depends_on": []},
            {"id": "wing_subsystem", "name": "Wing subsystem", "kind": "subsystem", "parent_id": "design_system", "responsibility": "Wing structure", "required_features": ["airfoil"], "depends_on": []},
            {"id": "body", "name": "Body", "kind": "component", "parent_id": "design_system", "responsibility": "Main physical component", "required_features": [], "depends_on": []},
        ]
    })
    assert any("wing_subsystem" in error and "no component descendant" in error for error in _validate_hierarchy(hierarchy))


def test_out_of_bounds_symmetric_groove_pattern_is_rejected_before_execution():
    plan = CADToolPlan.model_validate({
        "name": "Out of bounds", "coordinate_convention": "X_length_Y_width_Z_height_origin_at_component_minimum",
        "components": [{"id": "pulley", "name": "Pulley", "shape": {"kind": "cylinder", "diameter_mm": 80, "height_mm": 25},
            "circumferential_grooves": [{"count": 2, "symmetric": True, "spacing_mm": 24, "width_mm": 4, "depth_mm": 3, "included_angle_deg": 67.4}]}],
    })
    with pytest.raises(ValueError, match="outside cylinder length"):
        _compile_tool_plan(plan)


def test_overlapping_symmetric_grooves_are_rejected_before_occt_boolean():
    plan = CADToolPlan.model_validate({
        "name": "Overlapping grooves", "coordinate_convention": "X_length_Y_width_Z_height_origin_at_component_minimum",
        "components": [{"id": "shaft", "name": "Shaft", "shape": {"kind": "cylinder", "diameter_mm": 30, "height_mm": 20},
            "circumferential_grooves": [{"count": 2, "symmetric": True, "spacing_mm": 2, "width_mm": 2, "depth_mm": 1, "profile": "v", "included_angle_deg": 90}]}],
    })
    with pytest.raises(ValueError, match="overlaps itself"):
        _compile_tool_plan(plan)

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


def test_explicit_aircraft_system_entities_cannot_be_silently_omitted():
    prompt = "Design a four-seat twin-engine aircraft with wings, a fuselage, conventional tail configuration, and tricycle landing gear."

    def node(item_id, name):
        return {"id": item_id, "name": name, "kind": "component", "parent_id": "aircraft_system",
            "responsibility": f"Provides the {name} function", "required_features": [name], "depends_on": []}

    root = {"id": "aircraft_system", "name": "Aircraft", "kind": "system", "responsibility": "Complete aircraft", "required_features": [], "depends_on": []}
    valid_nodes = [root, node("left_engine", "Left engine"), node("right_engine", "Right engine"),
        *(node(f"seat_{index}", f"Seat {index}") for index in range(1, 5)),
        node("main_wing", "Main wing"), node("fuselage", "Fuselage"), node("tail", "Tail assembly"),
        node("landing_gear", "Landing gear")]
    valid = SystemDecompositionResponse.model_validate({"status": "ready", "root_system_id": "aircraft_system",
        "nodes": valid_nodes, "relationships": []})
    assert _validate_decomposition_against_request(valid, prompt) == []

    incomplete = valid.model_copy(update={"nodes": [item for item in valid.nodes if item.id not in {"tail", "landing_gear"}]})
    errors = _validate_decomposition_against_request(incomplete, prompt)
    assert any("explicitly names 'tail'" in error for error in errors)
    assert any("explicitly names 'landing gear'" in error for error in errors)


def test_generic_subsystem_cannot_be_treated_as_a_physical_geometry_component():
    hierarchy = SystemDecompositionResponse.model_validate({"status": "ready", "root_system_id": "aircraft",
        "nodes": [{"id": "aircraft", "name": "Aircraft", "kind": "system", "responsibility": "Root aircraft system", "required_features": [], "depends_on": []},
            {"id": "aircraft_subsystem", "name": "Aircraft Subsystem", "kind": "component", "parent_id": "aircraft",
                "responsibility": "Provides overall aircraft geometry", "required_features": [], "depends_on": []}], "relationships": []})
    errors = _validate_decomposition_against_request(hierarchy, "Design an aircraft with a 9000 mm fuselage.")
    assert any("named as a system or subsystem" in error for error in errors)


def test_decomposition_retry_passes_prior_hierarchy_and_targeted_validation_errors():
    prior = {"nodes": [{"id": "wing_left", "kind": "component"}, {"id": "engine_left", "kind": "component"}]}
    errors = ["The explicit requirement 'four-seat' requires 4 distinct seat component nodes, but the hierarchy contains 0."]
    request = _system_decomposition_request("Design a four-seat aircraft.", {"requirements": []}, prior, errors)
    assert [node["id"] for node in request["existing_hierarchy"]["nodes"]] == ["wing_left", "engine_left"]
    assert "responsibility" not in request["existing_hierarchy"]["nodes"][0]
    assert request["correction_context"]["validation_errors"] == errors
    assert "Preserve valid nodes" in request["correction_context"]["instruction"]
    assert request["explicit_physical_component_counts"] == [{"noun": "seat", "count": 4, "source_phrase": "four-seat"}]
    assert request["explicit_physical_entities"] == ["seat"]


def test_generic_plan_context_does_not_inject_unrequested_enclosure_or_lid_defaults():
    constraints = _derived_request_constraints(
        "Design a four-seat twin-engine aircraft with wingspan 12000 mm and fuselage length 9000 mm."
    )
    assert constraints["wall_thickness_mm"] is None
    assert constraints["assumed_lid_thickness_mm"] is None
    assert "Do not add an enclosure, cavity, wall thickness, hollow feature, or lid unless required by the current request." in PLAN_SYSTEM
    assert "included_in_overall_height=true" not in PLAN_SYSTEM
    response = EngineeringRequirementsResponse.model_validate({"status": "ready", "intended_function": "design aircraft",
        "requirements": [], "assumptions": ["wall_thickness_mm", "lid_thickness_mm"],
        "missing_information": [], "required_analyses": []})
    errors = _validate_requirement_scope(response, "Design a four-seat twin-engine aircraft.")
    assert len(errors) == 1 and "unrelated assumptions" in errors[0]
    assert _validate_requirement_scope(response, "Design an enclosure with a removable lid.") == []


def test_component_operation_context_only_requests_hollow_geometry_when_plan_has_a_wall():
    base = {"id": "fuselage", "name": "Fuselage", "role": "airframe body", "parent_id": None,
        "outer_dimensions_mm": {"length": 9000, "width": 1200, "height": 1100},
        "internal_dimensions_mm": {"length": 8800, "width": 1000, "height": 900},
        "wall_thickness_mm": None, "features": ["fuselage"], "placement_translation_mm": [0, 0, 0]}
    unspecified = CADAssemblyPlan.model_validate({"name": "Concept", "coordinate_convention": "local_component_center_then_one_assembly_translation",
        "overall_dimensions_mm": {}, "components": [base]})
    context = _component_operation_system(unspecified.components[0])
    assert "do not invent a cavity cutter or a wall dimension" in context
    assert "For a hollow rectangular box" not in context
    specified = CADAssemblyPlan.model_validate({"name": "Concept", "coordinate_convention": "local_component_center_then_one_assembly_translation",
        "overall_dimensions_mm": {}, "components": [base | {"wall_thickness_mm": 5.0}]})
    assert "The validated component plan specifies a hollow body" in _component_operation_system(specified.components[0])
    operation_schema = _component_operation_schema(specified.components[0])["properties"]["operations"]
    assert {item["$ref"].rsplit("/", 1)[-1] for item in operation_schema["items"]["oneOf"]} == {"BoxOp", "BooleanOp"}
    assert operation_schema["minItems"] == 3


def test_component_plan_rejects_assembly_roles_and_features_owned_by_sibling_parts():
    hierarchy = SystemDecompositionResponse.model_validate({"status": "ready", "root_system_id": "aircraft",
        "nodes": [{"id": "aircraft", "name": "Aircraft", "kind": "system", "responsibility": "Root aircraft", "required_features": [], "depends_on": []},
            {"id": "aircraft_body", "name": "Aircraft Body", "kind": "component", "parent_id": "aircraft", "responsibility": "Body part", "required_features": [], "depends_on": []},
            {"id": "wing_left", "name": "Left Wing", "kind": "component", "parent_id": "aircraft", "responsibility": "Left wing", "required_features": [], "depends_on": []}], "relationships": []})
    plan = CADAssemblyPlan.model_validate({"name": "Aircraft", "coordinate_convention": "local_component_center_then_one_assembly_translation",
        "overall_dimensions_mm": {}, "components": [
            {"id": "aircraft_body", "name": "Aircraft Body", "role": "container", "parent_id": "aircraft",
                "outer_dimensions_mm": {"length": 100, "width": 50, "height": 20}, "internal_dimensions_mm": {"length": 80}, "wall_thickness_mm": None,
                "features": ["wing_left"], "placement_translation_mm": [0, 0, 0]},
            {"id": "wing_left", "name": "Left Wing", "role": "lifting surface", "parent_id": "aircraft",
                "outer_dimensions_mm": {"length": 80, "width": 20, "height": 5}, "internal_dimensions_mm": {}, "wall_thickness_mm": None,
                "features": ["wing"], "placement_translation_mm": [0, 0, 0]}]})
    errors = _validate_plan_hierarchy(plan, hierarchy)
    assert any("nonphysical role 'container'" in error for error in errors)
    assert any("sibling physical components ['wing_left']" in error for error in errors)
    assert any("internal_dimensions_mm without a positive wall_thickness_mm" in error for error in errors)


def test_cavity_cutter_center_resolves_only_after_exact_dimensions_and_single_boolean_match():
    operations = [BoxOp(id="outer", kind="box", length=2700, width=800, height=150),
        BoxOp(id="cutter", kind="box", length=2690, width=790, height=140),
        BooleanOp(id="cut", kind="boolean", operation="subtract", target="outer", tool="cutter")]
    targets = {"cavity_cutter": {"dimensions_mm": {"length": 2690, "width": 790, "height": 140}, "center_mm": [0, 0, 5]}}
    resolved, note = _resolve_planned_cavity_center(operations, targets)
    assert resolved[1].center == pytest.approx((0, 0, 5))
    assert "validated component-local cavity center" in note
    with pytest.raises(ValueError, match="do not match the validated internal dimensions"):
        _resolve_planned_cavity_center([operations[0], operations[1].model_copy(update={"height": 139}), operations[2]], targets)
    with pytest.raises(ValueError, match="one unambiguous subtractive Boolean"):
        _resolve_planned_cavity_center([*operations, BooleanOp(id="cut_again", kind="boolean", operation="subtract", target="outer", tool="cutter")], targets)


def test_hollow_component_dimensions_must_match_wall_thickness_before_cad_execution():
    hierarchy = SystemDecompositionResponse.model_validate({"status": "ready", "root_system_id": "frame",
        "nodes": [{"id": "frame", "name": "Frame", "kind": "system", "responsibility": "Root frame", "required_features": [], "depends_on": []},
            {"id": "housing", "name": "Housing", "kind": "component", "parent_id": "frame", "responsibility": "Housing part", "required_features": [], "depends_on": []}], "relationships": []})
    plan = CADAssemblyPlan.model_validate({"name": "Housing", "coordinate_convention": "local_component_center_then_one_assembly_translation",
        "overall_dimensions_mm": {}, "components": [{"id": "housing", "name": "Housing", "role": "shell", "parent_id": "frame",
            "outer_dimensions_mm": {"length": 100, "width": 60, "height": 30},
            "internal_dimensions_mm": {"length": 81, "width": 40, "height": 20}, "wall_thickness_mm": 10,
            "features": [], "placement_translation_mm": [0, 0, 0]}]})
    errors = _validate_plan_hierarchy(plan, hierarchy)
    assert any("expected 80 mm for the planned open cavity" in error for error in errors)


def test_explicit_automobile_subsystems_cannot_be_silently_omitted():
    prompt = ("Design a two-seat electric sports automobile with wheels, chassis, battery, rear propulsion, "
        "suspension, steering, braking, and cabin components.")

    def node(item_id, name):
        return {"id": item_id, "name": name, "kind": "component", "parent_id": "vehicle_system",
            "responsibility": f"Provides the {name} function", "required_features": [name], "depends_on": []}

    root = {"id": "vehicle_system", "name": "Automobile", "kind": "system", "responsibility": "Complete vehicle", "required_features": [], "depends_on": []}
    valid_nodes = [root, node("seat_left", "Left seat"), node("seat_right", "Right seat"), node("wheel_front_left", "Front left wheel"),
        node("wheel_front_right", "Front right wheel"), node("wheel_rear_left", "Rear left wheel"), node("wheel_rear_right", "Rear right wheel"),
        node("chassis_frame", "Chassis frame"), node("battery_pack", "Battery pack"), node("rear_traction_motor", "Rear traction motor"),
        node("suspension_module", "Suspension module"), node("steering_rack", "Steering rack"), node("brake_calipers", "Brake calipers"),
        node("cabin_module", "Cabin module")]
    valid = SystemDecompositionResponse.model_validate({"status": "ready", "root_system_id": "vehicle_system",
        "nodes": valid_nodes, "relationships": []})
    assert _validate_decomposition_against_request(valid, prompt) == []

    incomplete = valid.model_copy(update={"nodes": [item for item in valid.nodes if item.id not in {"suspension_module", "steering_rack"}]})
    errors = _validate_decomposition_against_request(incomplete, prompt)
    assert any("explicitly names 'suspension'" in error for error in errors)
    assert any("explicitly names 'steering'" in error for error in errors)


def test_explicit_wheelbase_and_track_resolve_actual_wheel_placements_deterministically():
    prompt = "Design a two-seat electric car with a wheelbase of 2700 mm and track width of 1600 mm."
    wheel_names = [("front_left", "Front left wheel", 250, 70), ("front_right", "Front right wheel", 250, -90),
        ("rear_left", "Rear left wheel", 2400, 60), ("rear_right", "Rear right wheel", 2400, -75)]
    operations = [{"id": item_id, "kind": "box", "length": 500, "width": 200, "height": 400} for item_id, *_ in wheel_names]
    initial_translations = {item_id: (x, y, 0) for item_id, _name, x, y in wheel_names}
    document = CADDocument.model_validate({"name": "Wheel positioning fixture", "operations": operations,
        "components": [{"id": item_id, "name": name, "operation": item_id, "translation": initial_translations[item_id]}
            for item_id, name, *_ in wheel_names]})
    plan = CADAssemblyPlan.model_validate({"name": "Wheel positioning fixture",
        "coordinate_convention": "local_component_center_then_one_assembly_translation",
        "overall_dimensions_mm": {}, "components": [{"id": item_id, "name": name, "role": "wheel",
            "parent_id": None, "outer_dimensions_mm": {"length": 500, "width": 200, "height": 400},
            "internal_dimensions_mm": {}, "wall_thickness_mm": 0, "features": ["wheel"],
            "placement_translation_mm": initial_translations[item_id]} for item_id, name, *_ in wheel_names]})

    resolved_plan, resolved_document, changes, errors = _resolve_wheel_relationships(plan, document, prompt)
    assert errors == []
    assert len(changes) == 2
    resolved = {part.id: part.placement_translation_mm for part in resolved_plan.components}
    assert resolved["front_left"] == pytest.approx((0, 800, 0))
    assert resolved["front_right"] == pytest.approx((0, -800, 0))
    assert resolved["rear_left"] == pytest.approx((2700, 800, 0))
    assert resolved["rear_right"] == pytest.approx((2700, -800, 0))
    assert resolved_document.model_notes == resolved_plan.assumptions
    geometry = __import__("aeropkmech.cad_operations", fromlist=["execute"]).execute(resolved_document)
    assert geometry["bounds_mm"]["x"] == pytest.approx(3200)
    assert geometry["bounds_mm"]["y"] == pytest.approx(1800)


def test_wheelbase_or_track_constraints_reject_ambiguous_component_side_labels():
    prompt = "Set wheelbase to 2700 mm and track width to 1600 mm."
    operations = [{"id": item_id, "kind": "box", "length": 20, "width": 20, "height": 20}
        for item_id in ("front_axle", "rear_axle")]
    document = CADDocument.model_validate({"name": "Incomplete wheel set", "operations": operations,
        "components": [{"id": item_id, "name": item_id.replace("_", " "), "operation": item_id}
            for item_id in ("front_axle", "rear_axle")]})
    plan = CADAssemblyPlan.model_validate({"name": "Incomplete wheel set",
        "coordinate_convention": "local_component_center_then_one_assembly_translation", "overall_dimensions_mm": {},
        "components": [{"id": item_id, "name": item_id.replace("_", " "), "role": "axle", "parent_id": None,
            "outer_dimensions_mm": {"length": 20, "width": 20, "height": 20}, "internal_dimensions_mm": {},
            "wall_thickness_mm": 0, "features": ["axle"], "placement_translation_mm": (0, 0, 0)}
            for item_id in ("front_axle", "rear_axle")]})
    _, unchanged, _, errors = _resolve_wheel_relationships(plan, document, prompt)
    assert len(errors) == 1 and "left and right wheel groups" in errors[0]
    assert unchanged == document


def test_aircraft_wingspan_and_fuselage_dimensions_are_checked_on_executed_solids():
    from aeropkmech.cad_operations import execute

    prompt = "Design an aircraft with wingspan 12000 mm and fuselage length 9000 mm."
    operations = [{"id": "main_wing", "kind": "box", "length": 500, "width": 12000, "height": 150},
        {"id": "fuselage", "kind": "box", "length": 9000, "width": 1200, "height": 1100}]
    document = CADDocument.model_validate({"name": "Aircraft dimensional fixture", "operations": operations,
        "components": [{"id": "main_wing", "name": "Main wing", "operation": "main_wing"},
            {"id": "fuselage", "name": "Fuselage", "operation": "fuselage"}]})
    plan = CADAssemblyPlan.model_validate({"name": "Aircraft dimensional fixture",
        "coordinate_convention": "local_component_center_then_one_assembly_translation", "overall_dimensions_mm": {},
        "components": [{"id": "main_wing", "name": "Main wing", "role": "lifting surface", "parent_id": None,
            "outer_dimensions_mm": {"length": 500, "width": 12000, "height": 150}, "internal_dimensions_mm": {},
            "wall_thickness_mm": 0, "features": ["main wing"], "placement_translation_mm": (0, 0, 0)},
            {"id": "fuselage", "name": "Fuselage", "role": "airframe body", "parent_id": None,
            "outer_dimensions_mm": {"length": 9000, "width": 1200, "height": 1100}, "internal_dimensions_mm": {},
            "wall_thickness_mm": 0, "features": ["fuselage body"], "placement_translation_mm": (0, 0, 0)}]})
    result = execute(document)
    assert _validate_named_assembly_extents(plan, result, prompt) == []

    wrong = document.model_copy(update={"operations": [document.operations[0].model_copy(update={"width": 11000.0}), document.operations[1]]})
    wrong_result = execute(wrong)
    errors = _validate_named_assembly_extents(plan, wrong_result, prompt)
    assert any("wing geometry spans 11000.000 mm" in error for error in errors)


def test_only_explicitly_declared_full_containment_may_explain_component_overlap():
    from aeropkmech.cad_operations import execute

    document = CADDocument.model_validate({"name": "Packaged battery concept", "operations": [
        {"id": "chassis", "kind": "box", "length": 4000, "width": 1800, "height": 500},
        {"id": "battery", "kind": "box", "length": 1500, "width": 800, "height": 200}],
        "components": [{"id": "chassis", "name": "Chassis", "operation": "chassis"},
            {"id": "battery", "name": "Battery pack", "operation": "battery"}]})
    plan = CADAssemblyPlan.model_validate({"name": "Packaged battery concept",
        "coordinate_convention": "local_component_center_then_one_assembly_translation", "overall_dimensions_mm": {},
        "components": [{"id": "chassis", "name": "Chassis", "role": "frame", "outer_dimensions_mm": {"length": 4000, "width": 1800, "height": 500}, "internal_dimensions_mm": {}, "wall_thickness_mm": 0, "features": [], "placement_translation_mm": [0, 0, 0]},
            {"id": "battery", "name": "Battery pack", "role": "energy storage", "outer_dimensions_mm": {"length": 1500, "width": 800, "height": 200}, "internal_dimensions_mm": {}, "wall_thickness_mm": 0, "features": [], "placement_translation_mm": [0, 0, 0]}]})
    result = execute(document)
    assert result["overlap_pairs"]
    assert any("positive-volume overlap" in error for error in _validate_plan_document(plan, document, result))
    relationship = SystemRelationship(source_id="chassis", target_id="battery", kind="contains", description="The battery pack is packaged inside the chassis envelope.")
    assert _validate_plan_document(plan, document, result, relationships=[relationship]) == []

    outside = document.model_copy(update={"components": [document.components[0], document.components[1].model_copy(update={"translation": (1900.0, 0.0, 0.0)})]})
    partial = execute(outside)
    assert any("positive-volume overlap" in error for error in _validate_plan_document(plan, outside, partial, relationships=[relationship]))

