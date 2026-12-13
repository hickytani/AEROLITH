import json

from fastapi.testclient import TestClient

from aeropkmech import store
from aeropkmech.main import app
from aeropkmech.orchestration import orchestrate_prompt


def test_design_family_registry_describes_named_project_persistence(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "DATA_DIR", tmp_path / "data")
    monkeypatch.setattr(store, "STATE_FILE", tmp_path / "data" / "project.json")
    result = TestClient(app).get("/api/v1/design-families")
    assert result.status_code == 200
    assert "Named local projects are saved independently" in result.json()["persistence"]


def test_mechanical_prompt_requires_all_supported_inputs_and_valid_ranges():
    complete = orchestrate_prompt(
        "shaft diameter 25 mm, shaft length 280 mm, baseplate length 240 mm, "
        "baseplate width 140 mm, torque 60 Nm, radial load 800 N, speed 1500 rpm",
        explicit_family="mechanical_assembly",
    )
    assert complete.can_commit is True
    assert complete.missing_parameters == []
    assert complete.extracted_parameters["shaft_diameter_mm"] == 25

    missing = orchestrate_prompt("shaft diameter 25 mm", explicit_family="mechanical_assembly")
    assert missing.can_commit is False
    assert "speed_rpm" in missing.missing_parameters

    invalid = orchestrate_prompt(
        "shaft diameter 140 mm, shaft length 280 mm, baseplate length 240 mm, "
        "baseplate width 140 mm, torque 60 Nm, radial load 800 N, speed 1500 rpm",
        explicit_family="mechanical_assembly",
    )
    assert invalid.can_commit is False
    assert any("shaft_diameter_mm" in item for item in invalid.validation_issues)


def test_named_project_creation_rejects_duplicate_ids_without_overwriting_saved_design(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "DATA_DIR", tmp_path / "data")
    monkeypatch.setattr(store, "STATE_FILE", tmp_path / "data" / "project.json")
    client = TestClient(app)
    created = client.post("/api/v1/projects", json={"project_id": "workflow-gear", "family_id": "spur_gear_pair"})
    assert created.status_code == 201
    path = tmp_path / "data" / "projects" / "workflow-gear.json"
    before = path.read_text(encoding="utf-8")
    duplicate = client.post("/api/v1/projects", json={"project_id": "workflow-gear", "family_id": "electric_vehicle"})
    assert duplicate.status_code == 422
    assert "already exists" in duplicate.json()["detail"]
    assert path.read_text(encoding="utf-8") == before
    assert json.loads(before)["family"] == "spur_gear_pair"


def test_ev_assistant_proposal_can_be_rejected_or_accepted_with_revision_and_geometry_update(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "DATA_DIR", tmp_path / "data")
    monkeypatch.setattr(store, "STATE_FILE", tmp_path / "data" / "project.json")
    client = TestClient(app)
    initialized = client.post("/api/v1/project/initialize", json={"family_id": "electric_vehicle"}).json()
    before = initialized["requirements"]["wheelbase_mm"]["value"]
    proposal = client.post("/api/v1/assistant/chat", json={"message": "Change wheelbase to 2600 mm"})
    assert proposal.status_code == 200
    pending = proposal.json()
    assert pending["requires_confirmation"] is True
    assert pending["pending_action"]["action_type"] == "update_vehicle_parameters"
    assert pending["pending_action"]["parameters"] == {"wheelbase_mm": 2600}
    assert "Affected components" in pending["reply"]

    reject = client.post("/api/v1/assistant/reject", json={
        "action_type": "update_vehicle_parameters",
        "parameters": pending["pending_action"]["parameters"],
        "expected_revision": initialized["revision"],
        "session_id": pending["session_id"],
        "description": "Reject EV wheelbase change",
    })
    assert reject.status_code == 200
    assert client.get("/api/v1/project").json()["requirements"]["wheelbase_mm"]["value"] == before

    second = client.post("/api/v1/assistant/chat", json={"message": "Change wheelbase to 2600 mm"}).json()
    accepted = client.post("/api/v1/assistant/confirm", json={
        "action_type": "update_vehicle_parameters",
        "parameters": second["pending_action"]["parameters"],
        "expected_revision": second["pending_action"]["expected_revision"],
        "session_id": second["session_id"],
        "description": second["pending_action"]["description"],
    })
    assert accepted.status_code == 200, accepted.text
    updated = accepted.json()
    assert updated["revision"] == initialized["revision"] + 1
    assert updated["requirements"]["wheelbase_mm"]["value"] == 2600
    assert len(updated["edit_result"]["regenerated_components"]) > 0
    assert client.get("/api/v1/project").json()["requirements"]["wheelbase_mm"]["value"] == 2600
