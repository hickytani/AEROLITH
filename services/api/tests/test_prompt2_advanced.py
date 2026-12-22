"""Independent scenarios for Prompt 2 catalog geometry and revision integration."""
from __future__ import annotations

import math

import pytest
from fastapi.testclient import TestClient

from aeropkmech import store
from aeropkmech.component_library import (
    CatalogComponent, KeyedHubParameters, SpacerCollarParameters,
    build_catalog_component, validate_catalog_component,
)
from aeropkmech import main
from aeropkmech.main import app
from aeropkmech.mechanical import default_mechanical_design
from aeropkmech.project_bom import project_bom


@pytest.fixture
def isolated_project(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "STATE_FILE", tmp_path / "project.json")
    monkeypatch.setattr(main, "ARTIFACTS", tmp_path / "artifacts")
    store.save(default_mechanical_design())
    return TestClient(app)


@pytest.mark.parametrize("outer,length", [(30, 5), (32, 10), (40, 15), (55, 20), (80, 35),
                                           (100, 50), (120, 60), (150, 80), (180, 90), (200, 100)])
def test_spacer_collar_valid_sensitivity_and_real_volume(outer, length):
    part = CatalogComponent(id="collar-test", type="spacer_collar",
                            parameters={"bore_diameter_mm": 20, "outer_diameter_mm": outer, "length_mm": length})
    checked = validate_catalog_component(part)
    expected = math.pi * (outer**2 - 20**2) / 4 * length
    assert checked["valid"]
    assert checked["volume_mm3"] == pytest.approx(expected, abs=0.001)
    assert checked["bounds_mm"]["height"] == pytest.approx(length)


@pytest.mark.parametrize("p", [
    {"bore_diameter_mm": 20, "outer_diameter_mm": 22, "length_mm": 10},
    {"bore_diameter_mm": 20, "outer_diameter_mm": 30, "length_mm": 0},
    {"bore_diameter_mm": 0, "outer_diameter_mm": 30, "length_mm": 10},
    {"bore_diameter_mm": 20, "outer_diameter_mm": 201, "length_mm": 10},
    {"bore_diameter_mm": 101, "outer_diameter_mm": 120, "length_mm": 10},
    {"bore_diameter_mm": float("nan"), "outer_diameter_mm": 30, "length_mm": 10},
    {"bore_diameter_mm": 20, "outer_diameter_mm": 30, "length_mm": 2},
    {"bore_diameter_mm": 20, "outer_diameter_mm": 30, "length_mm": 101},
    {"bore_diameter_mm": 20, "outer_diameter_mm": 30, "length_mm": 10, "extra": 1},
    {"bore_diameter_mm": 20, "outer_diameter_mm": 0, "length_mm": 10},
])
def test_spacer_invalid_parameters_are_rejected(p):
    with pytest.raises(ValueError):
        SpacerCollarParameters.model_validate(p)


@pytest.mark.parametrize("outer,bore,width,depth", [(40, 20, 6, 3), (45, 24, 8, 4), (60, 30, 10, 5),
                                                      (80, 40, 12, 6), (100, 50, 14, 7)])
def test_keyed_hub_geometry_is_valid_and_sized(outer, bore, width, depth):
    p = KeyedHubParameters(bore_diameter_mm=bore, outer_diameter_mm=outer,
                           length_mm=25, keyway_width_mm=width, keyway_depth_mm=depth)
    solid = build_catalog_component(CatalogComponent(id="hub-test", type="keyed_hub", parameters=p.model_dump()))
    assert solid.val().isValid()
    assert solid.val().Volume() > 0
    assert solid.val().BoundingBox().zlen == pytest.approx(25)


@pytest.mark.parametrize("outer,bore,width,depth", [(25, 24, 8, 4), (40, 30, 30, 4), (50, 30, 8, 11),
                                                      (201, 30, 8, 4), (50, 101, 8, 4)])
def test_keyed_hub_incompatible_dimensions_rejected(outer, bore, width, depth):
    with pytest.raises(ValueError):
        KeyedHubParameters(bore_diameter_mm=bore, outer_diameter_mm=outer,
                           length_mm=25, keyway_width_mm=width, keyway_depth_mm=depth)


def test_catalog_preview_and_unknown_engineering_state(isolated_project):
    response = isolated_project.post("/api/v1/component-catalog/preview", json={
        "id": "collar-preview", "type": "spacer_collar",
        "parameters": {"bore_diameter_mm": 24, "outer_diameter_mm": 40, "length_mm": 15}})
    assert response.status_code == 200
    assert response.json()["valid"] is True
    assert response.json()["engineering_state"] == "UNKNOWN"


def test_catalog_preview_rejects_invalid_keyseat(isolated_project):
    response = isolated_project.post("/api/v1/component-catalog/preview", json={
        "id": "hub-preview", "type": "keyed_hub",
        "parameters": {"bore_diameter_mm": 30, "outer_diameter_mm": 40, "length_mm": 20,
                       "keyway_width_mm": 8, "keyway_depth_mm": 6}})
    assert response.status_code == 422


@pytest.mark.parametrize("kind,parent,child,tolerance,state", [
    ("shaft_bearing", "shaft", "pillow_left", 0.05, "PASSED"),
    ("shaft_bearing", "shaft", "pillow_right", 0.05, "PASSED"),
    ("shaft_coupling", "shaft", "coupling", 0.05, "PASSED"),
    ("fastener_to_hole", "baseplate", "fasteners", 0.05, "PASSED"),
    ("shaft_bearing", "shaft", "pillow_left", 0.2, "FAILED"),
])
def test_constraint_diagnostics_name_actual_pair_and_state(isolated_project, kind, parent, child, tolerance, state):
    response = isolated_project.post("/api/v1/project/constraints/validate", json={
        "kind": kind, "parent_id": parent, "child_id": child, "tolerance_mm": tolerance})
    assert response.status_code == 200
    result = response.json()
    assert result["state"] == state
    assert result["components"] == [parent, child]
    assert result["can_resolve"] is False
    assert result["actual"]["nominal_diametral_clearance_mm"] is not None


@pytest.mark.parametrize("kind,parameters", [
    ("spacer_collar", {"bore_diameter_mm": 24.2, "outer_diameter_mm": 40, "length_mm": 15}),
    ("spacer_collar", {"bore_diameter_mm": 30, "outer_diameter_mm": 50, "length_mm": 20}),
    ("keyed_hub", {"bore_diameter_mm": 24.2, "outer_diameter_mm": 40, "length_mm": 25, "keyway_width_mm": 8, "keyway_depth_mm": 4}),
    ("keyed_hub", {"bore_diameter_mm": 25, "outer_diameter_mm": 35, "length_mm": 30, "keyway_width_mm": 6, "keyway_depth_mm": 3}),
])
def test_accessory_insert_advances_revision_and_updates_bom(isolated_project, kind, parameters):
    result = isolated_project.post("/api/v1/project/accessories", json={
        "id": f"catalog-{kind}", "type": kind, "parameters": parameters, "expected_revision": 1})
    assert result.status_code == 200, result.text
    project = result.json()
    assert project["revision"] == 2
    assert len(project["accessories"]) == 1
    assert project["modification_summary"]["geometry_regenerated"] is True
    assert project["modification_summary"]["engineering_state"] == "UNKNOWN"
    assert any(row["component_id"] == f"catalog-{kind}" for row in project_bom(store.load())["items"])


def test_accessory_insert_rejects_stale_revision(isolated_project):
    response = isolated_project.post("/api/v1/project/accessories", json={
        "id": "stale-collar", "type": "spacer_collar",
        "parameters": {"bore_diameter_mm": 24.2, "outer_diameter_mm": 40, "length_mm": 15},
        "expected_revision": 2})
    assert response.status_code == 409


def test_accessory_step_and_stl_are_revision_bound(isolated_project):
    inserted = isolated_project.post("/api/v1/project/accessories", json={
        "id": "export-collar", "type": "spacer_collar",
        "parameters": {"bore_diameter_mm": 24.2, "outer_diameter_mm": 40, "length_mm": 15},
        "expected_revision": 1})
    assert inserted.status_code == 200, inserted.text
    for fmt in ("step", "stl"):
        result = isolated_project.get(f"/api/v1/geometry/export-collar.{fmt}?revision=2")
        assert result.status_code == 200, result.text[:500]
        assert result.headers["x-geometry-revision"] == "2"
        assert result.headers["x-cad-roundtrip-valid"] == "true"


def test_independent_shaft_torsion_reference():
    torque_nmm = 35_000
    diameter_mm = 24
    expected = 16 * torque_nmm / (math.pi * diameter_mm**3)
    assert expected == pytest.approx(12.8944977, rel=1e-7)
