"""Prompt 4 Integration & Unit Tests: AI Engineering Intelligence,
Natural-Language Design, Tool Orchestration, Conversation Memory, and SLM Pipeline.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

REPO_ROOT = Path(__file__).resolve().parents[3]
ML_SCRIPTS = REPO_ROOT / "ml-training" / "scripts"
if str(ML_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(ML_SCRIPTS))


@pytest.fixture(scope="module")
def client():
    from aeropkmech.main import app
    with TestClient(app) as c:
        c.post("/api/v1/project/demo")
        yield c


# ─── 1. Intent Classification & Ambiguity ─────────────────────────────────────

class TestIntentClassification:
    def test_classify_design_request(self, client):
        r = client.post("/api/v1/assistant/classify-intent", json={
            "text": "Design a spur gear transmission for 8 Nm input torque and 900 RPM."
        })
        assert r.status_code == 200
        body = r.json()
        assert body["intent"] == "design_request"
        assert body["domain_hint"] == "mechanical"
        assert body["entities"]["torque_nm"] == 8.0
        assert body["entities"]["speed_rpm"] == 900.0

    def test_classify_modification_request(self, client):
        r = client.post("/api/v1/assistant/classify-intent", json={
            "text": "Change the gear ratio to 4:1."
        })
        assert r.status_code == 200
        assert r.json()["intent"] == "modification_request"

    def test_classify_analysis_request(self, client):
        r = client.post("/api/v1/assistant/classify-intent", json={
            "text": "Calculate the shaft's torsional stress."
        })
        assert r.status_code == 200
        assert r.json()["intent"] == "analysis_request"

    def test_classify_ambiguous_design_flags_missing_parameters(self, client):
        r = client.post("/api/v1/assistant/classify-intent", json={
            "text": "Design a gear"
        })
        assert r.status_code == 200
        body = r.json()
        assert body["intent"] == "design_request"
        assert len(body["missing_required"]) >= 1

    def test_unit_interpretation_in_requirement_extraction(self):
        from aeropkmech.intelligence import extract_local
        ext = extract_local(
            "Spur gear pair with 20 pinion teeth, 60 gear teeth, 0.25 cm module, "
            "face width 2.5 cm, torque 5000 Nmm at 1200 rpm."
        )
        assert ext.proposal.module_mm == pytest.approx(2.5, abs=1e-4)
        assert ext.proposal.face_width_mm == pytest.approx(25.0, abs=1e-4)
        assert ext.proposal.input_torque_Nm == pytest.approx(5.0, abs=1e-4)


# ─── 2. Typed Tool Schema Validation & Allowlist ──────────────────────────────

class TestToolOrchestration:
    def test_tool_registry_endpoint(self, client):
        r = client.get("/api/v1/assistant/tools")
        assert r.status_code == 200
        body = r.json()
        names = {t["name"] for t in body["tool_registry"]}
        assert {"run_calculations", "run_verification", "estimate_cost", "propose_parameter_edit", "set_material"} <= names

    def test_reject_unknown_or_arbitrary_tool(self, client):
        r = client.post("/api/v1/assistant/tools/validate", json={
            "tool_name": "exec_shell_command",
            "parameters": {"cmd": "rm -rf /"},
        })
        assert r.status_code == 200
        body = r.json()
        assert body["valid"] is False
        assert "allowlist" in body["error"].lower()

    def test_validate_allowed_read_and_mutating_tools(self, client):
        r1 = client.post("/api/v1/assistant/tools/validate", json={
            "tool_name": "run_calculations",
            "parameters": {},
        })
        assert r1.status_code == 200
        assert r1.json()["valid"] is True
        assert r1.json()["permission"] == "read_only"

        r2 = client.post("/api/v1/assistant/tools/validate", json={
            "tool_name": "propose_parameter_edit",
            "parameters": {},
        })
        assert r2.status_code == 200
        assert r2.json()["valid"] is False  # missing parameter_name/changes


# ─── 3. Project-Aware Conversation & Revision-Safe Memory ─────────────────────

class TestConversationAndRevisionSafety:
    def test_session_lifecycle_and_revision_refresh(self, client):
        client.post("/api/v1/project/demo")
        start = client.post("/api/v1/assistant/conversation/start", json={}).json()
        sid = start["session_id"]
        rev0 = start["revision"]
        assert start["is_stale"] is False

        # Turn 1: analysis query
        r1 = client.post("/api/v1/assistant/chat", json={
            "message": "Calculate bending stress and torque",
            "session_id": sid,
        })
        assert r1.status_code == 200
        b1 = r1.json()
        assert b1["session_id"] == sid
        assert b1["stale_context_warning"] is False

        # Mutate design outside conversation -> revision advances
        patch = client.patch("/api/v1/project", json={"module_mm": 3.0})
        assert patch.status_code == 200
        rev1 = patch.json()["revision"]
        assert rev1 > rev0

        # Check session shows stale before next turn
        sess = client.get(f"/api/v1/assistant/conversation/{sid}").json()
        assert sess["is_stale"] is True

        # Turn 2: refreshes context and flags stale_context_warning
        r2 = client.post("/api/v1/assistant/chat", json={
            "message": "Why did verification pass or fail?",
            "session_id": sid,
        })
        assert r2.status_code == 200
        b2 = r2.json()
        assert b2["stale_context_warning"] is True
        assert b2["revision"] == rev1

    def test_modification_requires_approval_and_rejects_stale_revision(self, client):
        client.post("/api/v1/project/demo")
        proj = client.get("/api/v1/project").json()
        rev = proj["revision"]

        # Propose edit via assistant
        chat = client.post("/api/v1/assistant/chat", json={
            "message": "Change module to 2.5 mm"
        }).json()
        assert chat["requires_confirmation"] is True
        assert chat["pending_action"] is not None
        assert chat["pending_action"]["action_type"] == "update_gear_parameters"

        # Stale revision confirm -> 409
        stale = client.post("/api/v1/assistant/confirm", json={
            "action_type": chat["pending_action"]["action_type"],
            "parameters": chat["pending_action"]["parameters"],
            "expected_revision": rev + 99,
        })
        assert stale.status_code == 409

        # Valid confirm -> 200 & revision advances
        ok = client.post("/api/v1/assistant/confirm", json={
            "action_type": chat["pending_action"]["action_type"],
            "parameters": chat["pending_action"]["parameters"],
            "expected_revision": rev,
        })
        assert ok.status_code == 200
        assert ok.json()["revision"] == rev + 1
        assert ok.json()["requirements"]["module_mm"] == pytest.approx(2.5)


# ─── 4. End-to-End Natural-Language Acceptance Workflow ───────────────────────

class TestAcceptanceWorkflow:
    def test_end_to_end_assistant_workflow(self, client):
        client.post("/api/v1/project/demo")
        sid = client.post("/api/v1/assistant/conversation/start", json={}).json()["session_id"]

        # 1. Material proposal + approval
        m_resp = client.post("/api/v1/assistant/chat", json={
            "message": "Switch material to AISI 4140 alloy steel.",
            "session_id": sid,
        }).json()
        assert m_resp["requires_confirmation"] is True
        assert m_resp["pending_action"]["action_type"] == "set_material"
        confirm_mat = client.post("/api/v1/assistant/confirm", json={
            "action_type": m_resp["pending_action"]["action_type"],
            "parameters": m_resp["pending_action"]["parameters"],
            "expected_revision": m_resp["revision"],
        })
        assert confirm_mat.status_code == 200

        # 2. Run calculations via assistant
        c_resp = client.post("/api/v1/assistant/chat", json={
            "message": "Calculate bending stress and tangential force",
            "session_id": sid,
        }).json()
        assert "calculations" in c_resp["data"]

        # 3. Verification explanation
        v_resp = client.post("/api/v1/assistant/chat", json={
            "message": "Why did verification pass or fail?",
            "session_id": sid,
        }).json()
        assert "verification" in v_resp["data"]

        # 4. BOM & cost estimation
        b_resp = client.post("/api/v1/assistant/chat", json={
            "message": "Estimate BOM and manufacturing cost for batch of 15",
            "session_id": sid,
        }).json()
        assert b_resp["data"]["cost_estimate"]["batch_size"] == 15

        # 5. Export & Report links
        e_resp = client.post("/api/v1/assistant/chat", json={
            "message": "Export the assembly to STEP and generate the PDF report.",
            "session_id": sid,
        }).json()
        assert "/api/v1/export/step" in e_resp["reply"]
        assert "/api/v1/report.pdf" in e_resp["reply"]


# ─── 5. Model Unavailable, Deterministic Fallback & SLM Pipeline ──────────────

class TestModelPlatformAndSLM:
    def test_model_preflight_reports_deterministic_fallback_when_unconfigured(self, client, monkeypatch):
        monkeypatch.setenv("AEROPKMECH_OLLAMA_MODEL", "")
        r = client.get("/api/v1/assistant/model-preflight")
        assert r.status_code == 200
        body = r.json()
        assert body["deterministic_fallback"] == "active"
        assert body["slm_available"] is False
        assert body["slm_status"] == "DISABLED"

    def test_invalid_model_output_falls_back_cleanly(self):
        import asyncio
        from aeropkmech.intelligence import extract

        class BrokenProvider:
            async def propose(self, text: str) -> dict:
                raise RuntimeError("corrupted model json")

        res = asyncio.run(extract(
            "Spur gear pair 20 pinion teeth, 60 gear teeth, module 2 mm, face width 20 mm, 10 Nm torque at 1000 rpm",
            provider=BrokenProvider(),
        ))
        assert res.inference_path == "deterministic_fallback"
        assert res.parsed is True
        assert res.proposal.pinion_teeth == 20

    def test_dataset_v3_valid_and_disjoint(self):
        from validate_dataset import validate
        ds_dir = REPO_ROOT / "data" / "learning" / "engineering-v3.0.0"
        summary = validate(ds_dir)
        assert summary["dataset_version"] == "engineering-v3.0.0"
        assert summary["examples"] >= 50
        assert summary["counts"]["train"] > 0
        assert summary["counts"]["validation"] > 0
        assert summary["counts"]["test"] > 0

    def test_prompt4_eval_reproducible(self):
        from evaluate_prompt4 import run_evaluation
        report1 = run_evaluation()
        report2 = run_evaluation()
        assert report1["overall"]["exact_match_rate"] == report2["overall"]["exact_match_rate"]
        assert report1["overall"]["schema_valid_rate"] == 1.0
        assert report1["overall"]["exact_match_rate"] >= 0.9

    def test_hardware_preflight_runs_cleanly(self):
        from preflight import check_hardware
        res = check_hardware(min_vram_mib=4096, min_ram_gib=12, min_available_ram_gib=1.0)
        assert "ready" in res
        assert res["training_started"] is False
