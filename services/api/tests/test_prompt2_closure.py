"""Independent closure checks for relationship references and dependency workflows."""
import math

import pytest
from fastapi.testclient import TestClient

from aeropkmech import main, store
from aeropkmech.main import app
from aeropkmech.mechanical import AssemblyRelationship, default_mechanical_design
from aeropkmech.mechanical_closure import combined_shaft_stress, key_stress, relationship_diagnostic


@pytest.fixture
def isolated_project(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "STATE_FILE", tmp_path / "project.json")
    monkeypatch.setattr(main, "ARTIFACTS", tmp_path / "artifacts")
    store.save(default_mechanical_design())
    return TestClient(app)


@pytest.mark.parametrize("kind,a,b,passed", [
    ("fixed", {"point_mm":[0,0,0],"axis":[1,0,0]}, {"point_mm":[0,0,0],"axis":[1,0,0]}, True),
    ("fixed", {"point_mm":[0,0,0],"axis":[2,0,0]}, {"point_mm":[0,0,0],"axis":[-5,0,0]}, True),
    ("fixed", {"point_mm":[0,0,0],"axis":[1,0,0]}, {"point_mm":[1,0,0],"axis":[0,1,0]}, False),
    ("coaxial", {"point_mm":[0,0,0],"axis":[1,0,0]}, {"point_mm":[10,0,0],"axis":[-1,0,0]}, True),
    ("coaxial", {"point_mm":[0,0,0],"axis":[1,0,0]}, {"point_mm":[0,1,0],"axis":[1,0,0]}, False),
    ("axial_offset", {"point_mm":[0,0,0],"axis":[1,0,0]}, {"point_mm":[10,0,0],"axis":[1,0,0]}, True),
    ("axial_offset", {"point_mm":[0,0,0],"axis":[1,0,0]}, {"point_mm":[10,0,0],"axis":[0,1,0]}, False),
    ("face_alignment", {"point_mm":[0,0,0],"normal":[1,0,0]}, {"point_mm":[0,0,0],"normal":[-1,0,0]}, True),
    ("face_alignment", {"point_mm":[0,0,0],"normal":[1,0,0]}, {"point_mm":[0,1,0],"normal":[1,0,0]}, False),
])
def test_relationship_reference_diagnostics(kind, a, b, passed):
    rel = AssemblyRelationship(id="rel-test", kind=kind, component_a="shaft", component_b="coupling", reference_a=a, reference_b=b, expected_offset_mm=10 if kind == "axial_offset" else 0)
    assert (relationship_diagnostic(rel)["state"] == "PASSED") is passed


def test_relationship_rejects_insufficient_axis_reference():
    from pydantic import ValidationError
    rel = AssemblyRelationship(id="rel-test", kind="coaxial", component_a="shaft", component_b="coupling", reference_a={"point_mm":[0,0,0],"axis":[0,0,0]}, reference_b={"point_mm":[0,0,0],"axis":[1,0,0]})
    with pytest.raises(ValueError, match="nonzero length"):
        relationship_diagnostic(rel)
    missing_pt = AssemblyRelationship(id="rel-missing-pt", kind="fixed", component_a="shaft", component_b="coupling", reference_a={"axis":[1,0,0]}, reference_b={"point_mm":[0,0,0],"axis":[1,0,0]})
    with pytest.raises(ValueError, match="point_mm"):
        relationship_diagnostic(missing_pt)
    with pytest.raises(ValidationError):
        AssemblyRelationship(id="rel-unsupported", kind="tangent_gear_mate", component_a="shaft", component_b="coupling", reference_a={"point_mm":[0,0,0],"axis":[1,0,0]}, reference_b={"point_mm":[0,0,0],"axis":[1,0,0]})


def test_coaxial_interface_accepts_exact_clearance_limit_with_float_roundoff():
    rel = AssemblyRelationship(id="rel-clearance", kind="coaxial", component_a="shaft", component_b="coupling",
        reference_a={"point_mm":[0,0,0],"axis":[1,0,0]}, reference_b={"point_mm":[0,0,0],"axis":[-1,0,0]},
        interface_diameter_a_mm=24.0, interface_diameter_b_mm=24.1, tolerance_mm=.1)
    assert relationship_diagnostic(rel)["state"] == "PASSED"


def test_coaxial_relationship_rejects_insufficient_diametral_clearance():
    rel = AssemblyRelationship(id="rel-clearance", kind="coaxial", component_a="shaft", component_b="coupling",
        reference_a={"point_mm":[0,0,0],"axis":[1,0,0]}, reference_b={"point_mm":[0,0,0],"axis":[-1,0,0]},
        interface_diameter_a_mm=24.0, interface_diameter_b_mm=24.05, minimum_clearance_mm=.1)
    assert relationship_diagnostic(rel)["state"] == "FAILED"


def test_key_shear_and_bearing_independent_reference():
    result = key_stress(35, 24, 8, 6, 27.2, None)
    force = 2000*35/24
    assert result["values"]["key_shear_MPa"] == pytest.approx(force/(8*27.2))
    assert result["values"]["key_bearing_MPa"] == pytest.approx(force/(3*27.2))
    assert result["status"] == "UNKNOWN"


def test_key_material_provenance_is_explicit_and_missing_allowables_stay_unknown():
    result = key_stress(35, 24, 8, 6, 27.2, "aisi_1045_steel")
    assert result["material"]["source"]
    assert result["material"]["confidence"]["shear_yield_MPa"] == "verified-reference"
    assert result["status"] in {"PASSED", "FAILED"}
    missing = key_stress(35, 24, 8, 6, 27.2, None)
    assert missing["status"] == "UNKNOWN"


def test_material_change_advances_revision_and_recalculates_with_new_provenance(isolated_project, monkeypatch):
    before_calc = isolated_project.get("/api/v1/project/calculations/combined-shaft").json()
    changed = isolated_project.post("/api/v1/project/material", json={"material_id":"aisi_4140_alloy_steel","expected_revision":1})
    assert changed.status_code == 200 and changed.json()["revision"] == 2
    result = isolated_project.get("/api/v1/project/calculations/combined-shaft").json()
    assert result["material"]["id"] == "aisi_4140_alloy_steel"
    assert result["material"]["source"]
    assert result["values"]["safety_factor"] != before_calc["values"]["safety_factor"]
    assert isolated_project.get("/api/v1/project/bom").json()["revision"] == 2
    from aeropkmech import materials as materials_mod
    monkeypatch.setattr(materials_mod, "_CUSTOM_MATERIALS", dict(materials_mod._CUSTOM_MATERIALS))
    custom = isolated_project.post("/api/v1/materials/custom", json={
        "id": "custom_test_alloy_no_shear", "name": "Custom Test Alloy", "category": "Steel",
        "density_kg_m3": 7800, "elastic_modulus_GPa": 200, "poissons_ratio": 0.3,
        "yield_strength_MPa": 350, "ultimate_strength_MPa": 500,
    })
    assert custom.status_code == 201
    key_custom = isolated_project.post("/api/v1/project/calculations/key-stress", json={
        "torque_Nm": 35, "shaft_diameter_mm": 24, "key_width_mm": 8, "key_height_mm": 6, "engagement_length_mm": 27.2,
        "material_id": "custom_test_alloy_no_shear",
    }).json()
    assert key_custom["material"]["confidence"]["yield_strength_MPa"] == "user-provided"
    assert key_custom["material"]["confidence"]["shear_yield_MPa"] == "missing"
    assert key_custom["status"] == "UNKNOWN"


def test_combined_shaft_stress_independent_reference(isolated_project):
    p = isolated_project.get("/api/v1/project").json()
    req = p["requirements"]
    # Independent hand calculation using the stored simple-support span rule.
    span = min(req["baseplate_length_mm"]*.55, req["shaft_length_mm"]-2*req["coupling_length_mm"]-req["housing_width_mm"]-6)
    d = req["shaft_diameter_mm"]
    sigma = 32*(req["radial_load_N"]*span/4)/(math.pi*d**3)
    tau = 16*(req["transmitted_torque_Nm"]*1000)/(math.pi*d**3)
    result = isolated_project.get("/api/v1/project/calculations/combined-shaft").json()
    assert result["values"]["bending_stress_MPa"] == pytest.approx(sigma)
    assert result["values"]["torsional_shear_MPa"] == pytest.approx(tau)
    assert result["values"]["von_mises_MPa"] == pytest.approx(math.sqrt(sigma**2+3*tau**2))
    kt = isolated_project.get("/api/v1/project/calculations/combined-shaft?stress_concentration_factor=1.5").json()
    assert kt["values"]["bending_stress_MPa"] == pytest.approx(1.5*sigma)
    assert kt["values"]["torsional_shear_MPa"] == pytest.approx(1.5*tau)
    assert kt["values"]["von_mises_MPa"] == pytest.approx(1.5*math.sqrt(sigma**2+3*tau**2))


def test_shaft_edit_preview_apply_and_incompatible_rejection(isolated_project):
    inserted = isolated_project.post("/api/v1/project/accessories", json={"id":"dep-collar","type":"spacer_collar","parameters":{"bore_diameter_mm":24.2,"outer_diameter_mm":40,"length_mm":15},"expected_revision":1})
    assert inserted.status_code == 200
    preview = isolated_project.post("/api/v1/project/shaft-edit/preview", json={"expected_revision":2,"shaft_diameter_mm":24.05})
    assert preview.status_code == 200 and preview.json()["compatible"] is True
    no_approval = isolated_project.post("/api/v1/project/shaft-edit/apply", json={"expected_revision":2,"shaft_diameter_mm":24.05,"approved":False})
    assert no_approval.status_code == 409
    bom_before = isolated_project.get("/api/v1/project/bom?expected_revision=2").json()
    shaft_mass_before = next(item for item in bom_before["items"] if item["component_id"] == "shaft")["mass_kg"]
    applied = isolated_project.post("/api/v1/project/shaft-edit/apply", json={"expected_revision":2,"shaft_diameter_mm":24.05,"approved":True})
    assert applied.status_code == 200
    assert applied.json()["revision"] == 3
    assert applied.json()["modification_summary"]["geometry_regenerated"] is True
    assert applied.json()["accessories"][0]["id"] == "dep-collar"
    bom = isolated_project.get("/api/v1/project/bom?expected_revision=3").json()
    shaft_mass_after = next(item for item in bom["items"] if item["component_id"] == "shaft")["mass_kg"]
    assert bom["revision"] == 3 and any(item.get("component_id") == "dep-collar" for item in bom["items"])
    assert shaft_mass_after > shaft_mass_before
    stale = isolated_project.get("/api/v1/geometry/shaft.step?revision=2")
    assert stale.status_code == 409
    assert isolated_project.get("/api/v1/export/step?expected_revision=2").status_code == 409
    assert isolated_project.get("/api/v1/export/stl?expected_revision=2").status_code == 409
    current = isolated_project.get("/api/v1/geometry/shaft.step?revision=3")
    assert current.status_code == 200 and current.headers["x-cad-roundtrip-valid"] == "true"
    asm_step = isolated_project.get("/api/v1/export/step?expected_revision=3")
    asm_stl = isolated_project.get("/api/v1/export/stl?expected_revision=3")
    assert asm_step.status_code == 200 and asm_step.headers["x-cad-roundtrip-valid"] == "true"
    assert asm_stl.status_code == 200 and asm_stl.headers["x-cad-roundtrip-valid"] == "true"
    bad = isolated_project.post("/api/v1/project/shaft-edit/preview", json={"expected_revision":3,"shaft_diameter_mm":24.2})
    assert bad.status_code == 200 and bad.json()["compatible"] is False
    rejected = isolated_project.post("/api/v1/project/shaft-edit/apply", json={"expected_revision":3,"shaft_diameter_mm":24.2,"approved":True})
    assert rejected.status_code == 422
    assert isolated_project.get("/api/v1/project").json()["revision"] == 3


def test_direct_mechanical_patch_rejects_incompatible_shaft_bore_dependencies(isolated_project):
    inserted = isolated_project.post("/api/v1/project/accessories", json={"id":"patch-collar","type":"spacer_collar","parameters":{"bore_diameter_mm":24.2,"outer_diameter_mm":40,"length_mm":15},"expected_revision":1})
    assert inserted.status_code == 200
    direct_patch = isolated_project.patch("/api/v1/project/mechanical", json={"expected_revision":2,"shaft_diameter_mm":24.5})
    assert direct_patch.status_code == 422
    assert isolated_project.get("/api/v1/project").json()["revision"] == 2


def test_relationship_is_persisted_and_revisioned(isolated_project):
    body = {"id":"shaft-coupling-axis","kind":"coaxial","component_a":"shaft","component_b":"coupling","reference_a":{"point_mm":[0,0,0],"axis":[1,0,0]},"reference_b":{"point_mm":[20,0,0],"axis":[-1,0,0]},"expected_revision":1}
    added = isolated_project.post("/api/v1/project/relationships", json=body)
    assert added.status_code == 200 and added.json()["revision"] == 2
    report = isolated_project.get("/api/v1/project/relationships").json()
    assert report["relationships"][0]["state"] == "PASSED"
    assert isolated_project.get("/api/v1/project").json()["relationships"][0]["id"] == body["id"]
