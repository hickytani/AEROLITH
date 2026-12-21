from fastapi.testclient import TestClient

from aeropkmech import store
from aeropkmech.main import app


def test_reviewed_mechanical_creation_persists_requirement_provenance(tmp_path, monkeypatch):
    data_dir = tmp_path / "data"
    monkeypatch.setattr(store, "DATA_DIR", data_dir)
    monkeypatch.setattr(store, "STATE_FILE", data_dir / "project.json")
    client = TestClient(app)
    prompt = (
        "Mechanical shaft assembly with shaft diameter 24 mm, shaft length 240 mm, "
        "baseplate length 220 mm, baseplate width 120 mm, torque 35 Nm, "
        "radial load 650 N, and speed 1200 rpm."
    )
    created = client.post(
        "/api/v1/projects",
        json={"project_id": "reviewed-mechanical", "family_id": "mechanical_assembly"},
    )
    assert created.status_code == 201

    interpreted = client.post(
        "/api/v1/orchestrate/interpret",
        json={"text": prompt, "family_id": "mechanical_assembly"},
    )
    assert interpreted.status_code == 200
    proposal = interpreted.json()
    assert proposal["can_commit"] is True
    assert proposal["missing_parameters"] == []

    updated = client.patch(
        "/api/v1/project/mechanical",
        json={
            **proposal["extracted_parameters"],
            "expected_revision": created.json()["revision"],
            "source_prompt": prompt,
        },
    )
    assert updated.status_code == 200, updated.text
    result = updated.json()
    assert result["source_prompt"] == prompt
    assert result["revision"] == created.json()["revision"] + 1
    assert result["parameter_sources"]["shaft_diameter_mm"] == "user-provided"

    activated = client.post("/api/v1/projects/reviewed-mechanical/activate")
    assert activated.status_code == 200
    assert activated.json()["source_prompt"] == prompt
    assert activated.json()["requirements"]["shaft_diameter_mm"] == 24


def test_gear_edit_preview_clears_superseded_source_evidence_without_mutating_project(tmp_path, monkeypatch):
    data_dir = tmp_path / "data"
    monkeypatch.setattr(store, "DATA_DIR", data_dir)
    monkeypatch.setattr(store, "STATE_FILE", data_dir / "project.json")
    client = TestClient(app)
    prompt = "Spur gear pair, module 2 mm, face width 12 mm."
    created = client.post(
        "/api/v1/projects",
        json={"project_id": "reviewed-gear-preview", "family_id": "spur_gear_pair"},
    ).json()
    updated = client.patch(
        "/api/v1/project",
        json={
            "expected_revision": created["revision"],
            "face_width_mm": 12,
            "source_prompt": prompt,
            "requirement_sources": {"face_width_mm": "user-provided"},
            "requirement_evidence": {"face_width_mm": "face width 12 mm"},
        },
    )
    assert updated.status_code == 200, updated.text

    preview = client.post(
        "/api/v1/project/component-edit/preview",
        json={
            "component_id": "pinion",
            "expected_revision": updated.json()["revision"],
            "parameters": {"face_width_mm": 13},
        },
    )
    assert preview.status_code == 200, preview.text
    assert preview.json()["valid"] is True
    assert preview.json()["design_mutated"] is False
    current = client.get("/api/v1/project").json()
    assert current["revision"] == updated.json()["revision"]
    assert current["requirements"]["face_width_mm"] == 12

    applied = client.post(
        "/api/v1/project/component-edit/apply",
        json={
            "component_id": "pinion",
            "expected_revision": updated.json()["revision"],
            "parameters": {"face_width_mm": 13},
        },
    )
    assert applied.status_code == 200, applied.text
    result = applied.json()
    assert result["revision"] == updated.json()["revision"] + 1
    assert result["requirements"]["face_width_mm"] == 13
    assert result["assembly_verification"]["revision"] == result["revision"]
