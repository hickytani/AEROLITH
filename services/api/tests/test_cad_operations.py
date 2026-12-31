import pytest
from pydantic import TypeAdapter, ValidationError

from aeropkmech.cad_operations import CADDocument, CADOperation, build_operation_dependency_graph, execute
from aeropkmech.cad_generation import CADSLMResponse, _normalize_document, _semantic_completeness


def doc(operations, component="body"):
    return {"name": "test", "operations": operations,
            "components": [{"id": component, "name": "Test body", "operation": operations[-1]["id"]}]}


def test_parameterized_sketch_extrude_is_valid_and_dimensioned():
    model = CADDocument.model_validate({
        "name": "Plate", "parameters": [{"name": "width", "value": 24}],
        "operations": [
            {"id": "outline", "kind": "sketch", "profile": {"kind": "rectangle", "width": {"parameter": "width"}, "height": 12}},
            {"id": "solid", "kind": "extrude", "profile": "outline", "distance": 5},
        ], "components": [{"id": "plate", "name": "Plate", "operation": "solid"}],
    })
    result = execute(model)
    assert result["solid_count"] == 1
    assert result["bounds_mm"] == pytest.approx({"x": 24, "y": 12, "z": 5})
    assert result["volume_mm3"] == pytest.approx(1440)


def test_boolean_cut_and_hole_create_real_opening():
    result = execute(doc([
        {"id": "plate", "kind": "box", "length": 40, "width": 30, "height": 6},
        {"id": "bore", "kind": "cylinder", "radius": 4, "height": 6, "center": [0, 0, -3]},
        {"id": "cut", "kind": "boolean", "operation": "subtract", "target": "plate", "tool": "bore"},
    ]))
    assert result["components"]["body"].isValid()
    assert result["volume_mm3"] == pytest.approx(40 * 30 * 6 - 3.141592653589793 * 16 * 6, rel=1e-5)


def test_patterns_and_component_placement_preserve_valid_solids():
    result = execute({"name": "Patterned assembly", "operations": [
        {"id": "seed", "kind": "box", "length": 4, "width": 4, "height": 2},
        {"id": "pattern", "kind": "linear_pattern", "pattern": "linear", "source": "seed", "count": 3, "vector": [1, 0, 0], "spacing": 8},
    ], "components": [{"id": "copies", "name": "Copies", "operation": "pattern", "translation": [0, 0, 3]}]})
    assert result["solid_count"] == 3
    assert result["bounds_mm"]["x"] == pytest.approx(20)
    assert result["bounds_mm"]["z"] == pytest.approx(2)


def test_forward_references_and_unknown_parameters_are_rejected():
    with pytest.raises(ValidationError, match="forward operation"):
        CADDocument.model_validate(doc([
            {"id": "result", "kind": "extrude", "profile": "late", "distance": 4},
            {"id": "late", "kind": "sketch", "profile": {"kind": "circle", "radius": 3}},
        ]))
    with pytest.raises(ValidationError, match="unknown parameter"):
        CADDocument.model_validate({"name": "bad", "operations": [
            {"id": "shape", "kind": "box", "length": {"parameter": "missing"}, "width": 5, "height": 3},
        ], "components": [{"id": "body", "name": "Body", "operation": "shape"}]})


def test_independent_holes_are_composed_and_numeric_dimensions_become_editable():
    model = CADDocument.model_validate({"name": "plate", "operations": [
        {"id": "plate_blank", "kind": "box", "length": 100, "width": 60, "height": 8},
        {"id": "hole_one", "kind": "hole", "target": "plate_blank", "diameter": 6, "depth": 8, "start": [-40, -20, 4], "axis": [0, 0, -1]},
        {"id": "hole_two", "kind": "hole", "target": "plate_blank", "diameter": 6, "depth": 8, "start": [40, -20, 4], "axis": [0, 0, -1]},
        {"id": "hole_three", "kind": "hole", "target": "hole_one", "diameter": 6, "depth": 8, "start": [-40, 20, 4], "axis": [0, 0, -1]},
        {"id": "hole_four", "kind": "hole", "target": "hole_one", "diameter": 6, "depth": 8, "start": [40, 20, 4], "axis": [0, 0, -1]},
    ], "components": [
        {"id": "plate", "name": "Plate", "operation": "plate_blank"},
        {"id": "hole_one", "name": "Hole one", "operation": "hole_one", "translation": [-40, -20, 4]},
        {"id": "hole_two", "name": "Hole two", "operation": "hole_two", "translation": [40, -20, 4]},
    ]})
    normalized, notes = _normalize_document(model, "One plate with four holes")
    _semantic_completeness("One plate with four holes", normalized)
    assert [op.target for op in normalized.operations[1:]] == ["plate_blank", "hole_one", "hole_two", "hole_three"]
    assert len(normalized.components) == 1
    assert normalized.components[0].operation == "hole_four"
    assert len(normalized.parameters) >= 7
    result = execute(normalized)
    assert result["bounds_mm"] == pytest.approx({"x": 100, "y": 60, "z": 8})
    assert result["volume_mm3"] < 48_000
    assert any("Chained independent hole" in note for note in notes)


def test_operation_dependency_graph_resolves_one_compatible_future_profile_and_stabilizes_ids():
    operations = [
        {"id": "freeform_extrude", "kind": "extrude", "profile": "rectangle.profile", "distance": 12},
        {"id": "user_profile", "kind": "sketch", "profile": {"kind": "rectangle", "width": 40, "height": 20}},
    ]
    adapter = TypeAdapter(CADOperation)
    parsed = [adapter.validate_python(item) for item in operations]
    graph = build_operation_dependency_graph(parsed, resolve_unique_references=True, stable_ids=True, topological_order=True)
    assert [operation.id for operation in graph.ordered_operations] == ["sketch_001", "extrude_001"]
    assert graph.ordered_operations[1].profile == "sketch_001"
    extrusion_node = next(node for node in graph.nodes if node.operation_id == "extrude_001")
    assert extrusion_node.dependencies[0].target_id == "sketch_001"
    again = build_operation_dependency_graph(parsed, resolve_unique_references=True, stable_ids=True, topological_order=True)
    assert [operation.id for operation in again.ordered_operations] == ["sketch_001", "extrude_001"]


def test_operation_dependency_graph_rejects_ambiguous_profile_and_incompatible_target():
    adapter = TypeAdapter(CADOperation)
    ambiguous = [
        {"id": "extrusion", "kind": "extrude", "profile": "generic_profile.profile", "distance": 5},
        {"id": "profile_a", "kind": "sketch", "profile": {"kind": "rectangle", "width": 10, "height": 5}},
        {"id": "profile_b", "kind": "sketch", "profile": {"kind": "circle", "radius": 3}},
    ]
    with pytest.raises(ValueError, match="ambiguous"):
        build_operation_dependency_graph([adapter.validate_python(item) for item in ambiguous], resolve_unique_references=True, topological_order=True)
    explicit_rectangle = [
        adapter.validate_python({"id": "extrusion", "kind": "extrude", "profile": "rectangle.profile", "distance": 5}),
        adapter.validate_python({"id": "profile_a", "kind": "sketch", "profile": {"kind": "rectangle", "width": 10, "height": 5}}),
        adapter.validate_python({"id": "profile_b", "kind": "sketch", "profile": {"kind": "circle", "radius": 3}}),
    ]
    graph = build_operation_dependency_graph(explicit_rectangle, resolve_unique_references=True, topological_order=True)
    assert next(operation for operation in graph.ordered_operations if operation.kind == "extrude").profile == "profile_a"
    no_profile = [adapter.validate_python({"id": "bad_extrude", "kind": "extrude", "profile": "rectangle.profile", "distance": 5})]
    with pytest.raises(ValueError, match="has no compatible target"):
        build_operation_dependency_graph(no_profile, resolve_unique_references=True, stable_ids=True, topological_order=True)

    with pytest.raises(ValidationError, match="incompatible target kind 'box'"):
        CADDocument.model_validate({
            "name": "bad dependency",
            "operations": [
                {"id": "solid_box", "kind": "box", "length": 10, "width": 5, "height": 2},
                {"id": "bad_extrude", "kind": "extrude", "profile": "solid_box", "distance": 3},
            ],
            "components": [{"id": "part", "name": "Part", "operation": "bad_extrude"}],
        })
def test_omitted_simple_parameter_values_are_recovered_from_prompt_dimensions():
    raw = {"status": "ready", "questions": [], "document": {"name": "cylinder", "operations": [
        {"id": "cylinder", "kind": "cylinder", "radius": {"parameter": "cylinder_radius", "scale": 1, "offset": 0}, "height": {"parameter": "cylinder_height", "scale": 1, "offset": 0}, "center": [0, 0, 0], "axis": [0, 0, 1]},
    ], "components": [{"id": "body", "name": "Cylinder", "operation": "cylinder"}]}}
    response = CADSLMResponse.model_validate(raw, context={"prompt": "solid cylinder 30 mm in diameter and 80 mm long"})
    assert {item.name: item.value for item in response.document.parameters} == {"cylinder_radius": 15, "cylinder_height": 80}
    geometry = execute(response.document)
    assert geometry["bounds_mm"] == pytest.approx({"x": 30, "y": 30, "z": 80})


@pytest.mark.parametrize("kind,feature", [
    ("fillet", {"radius": 0.6}), ("chamfer", {"distance": 0.5}),
])
def test_edge_features_execute(kind, feature):
    result = execute({"name": kind, "operations": [
        {"id": "blank", "kind": "box", "length": 20, "width": 15, "height": 8},
        {"id": "finish", "kind": kind, "target": "blank", **feature},
    ], "components": [{"id": "part", "name": "Part", "operation": "finish"}]})
    assert result["components"]["part"].isValid()
    assert result["volume_mm3"] < 2400
