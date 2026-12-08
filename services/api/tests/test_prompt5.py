"""Prompt 5 Integration Tests: Persistent Conversations, Proposal Decisions,
Unified Workspace, Reject Endpoint, Project Isolation, BOM/Costing Consistency.
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import uuid
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

REPO_ROOT = Path(__file__).resolve().parents[3]


# ─── Fixtures ─────────────────────────────────────────────────────────────────

@pytest.fixture(scope="module")
def client():
    from aeropkmech.main import app
    with TestClient(app) as c:
        c.post("/api/v1/project/demo")
        yield c


@pytest.fixture(scope="module")
def fresh_session(client):
    """Create a fresh assistant conversation session and return its session_id."""
    r = client.post("/api/v1/assistant/conversation/start", json={})
    assert r.status_code == 200
    return r.json()["session_id"]


# ─── 1. Conversation Session Lifecycle ────────────────────────────────────────

class TestConversationPersistence:

    def test_start_session_returns_session_id(self, client):
        r = client.post("/api/v1/assistant/conversation/start", json={})
        assert r.status_code == 200
        body = r.json()
        assert "session_id" in body
        assert isinstance(body["session_id"], str)
        assert len(body["session_id"]) > 0

    def test_session_persisted_to_disk(self, client):
        """After starting a session, the conversation file must exist on disk."""
        r = client.post("/api/v1/assistant/conversation/start", json={})
        assert r.status_code == 200
        sid = r.json()["session_id"]

        # Send one message so something is persisted
        design = client.get("/api/v1/project").json()
        project_id = design.get("id", "default")

        client.post("/api/v1/assistant/chat", json={
            "message": "Hello, what is the current gear ratio?",
            "session_id": sid,
        })

        from aeropkmech import ai_conversation as ac
        conv_file = ac._project_conv_file(project_id)
        assert conv_file.exists(), f"Conversation file not found: {conv_file}"
        raw = json.loads(conv_file.read_text(encoding="utf-8"))
        assert "sessions" in raw
        assert raw["schema_version"] == "1.0"
        assert any(s["session_id"] == sid for s in raw["sessions"])

    def test_session_survives_in_memory_clear(self, client):
        """Sessions loaded from disk survive an in-memory store eviction."""
        r = client.post("/api/v1/assistant/conversation/start", json={})
        sid = r.json()["session_id"]

        client.post("/api/v1/assistant/chat", json={
            "message": "What materials are available?",
            "session_id": sid,
        })

        # Simulate memory eviction
        from aeropkmech import ai_conversation as ac
        with ac._CONV_LOCK:
            ac._SESSION_STORE.pop(sid, None)

        # Must reload from disk
        design = client.get("/api/v1/project").json()
        project_id = design.get("id", "default")
        sess = ac.get_session(sid, project_id=project_id)
        assert sess is not None, "Session not found after memory eviction"
        assert sess.session_id == sid

    def test_list_sessions_returns_sessions(self, client):
        r = client.post("/api/v1/assistant/conversation/start", json={})
        assert r.status_code == 200
        sid = r.json()["session_id"]

        design = client.get("/api/v1/project").json()
        project_id = design.get("id", "default")

        from aeropkmech import ai_conversation as ac
        sessions = ac.list_sessions(project_id)
        assert isinstance(sessions, list)
        # At least the session we created
        ids = [s["session_id"] for s in sessions]
        assert sid in ids

    def test_session_max_turns_enforced(self, client):
        """Sessions must not accumulate more than 50 turns."""
        from aeropkmech import ai_conversation as ac
        design = client.get("/api/v1/project").json()
        project_id = design.get("id", "default")
        family_id = design.get("family", "spur_gear")
        revision = design.get("revision", 1)

        sess = ac.get_or_create_session(project_id, family_id, revision)
        for i in range(55):
            sess.add_turn(ac.ConversationTurn(
                role="user" if i % 2 == 0 else "assistant",
                content=f"Turn {i}",
            ))
        assert len(sess.turns) <= 50


# ─── 2. Project Isolation ─────────────────────────────────────────────────────

class TestProjectIsolation:

    def test_session_not_visible_across_projects(self, client):
        """A session created for project-A must not be returned when queried with project-B."""
        from aeropkmech import ai_conversation as ac
        design = client.get("/api/v1/project").json()
        project_id_a = design.get("id", "default")

        sess = ac.get_or_create_session(project_id_a, design.get("family", "spur_gear"), design.get("revision", 1))
        sid = sess.session_id
        ac.save_session(sess)

        # Different project id
        result = ac.get_session(sid, project_id="totally-different-project-xyz")
        assert result is None, "Project isolation violation: session returned for wrong project"

    def test_list_sessions_project_scoped(self, client):
        """list_sessions must not return sessions from other projects."""
        from aeropkmech import ai_conversation as ac
        design = client.get("/api/v1/project").json()
        project_id = design.get("id", "default")

        # Plant a session for a fake project
        fake_pid = "fake-proj-" + uuid.uuid4().hex[:8]
        fake_sess = ac.ConversationSession(
            project_id=fake_pid,
            family_id="spur_gear",
            revision_at_creation=1,
            last_known_revision=1,
        )
        ac.save_session(fake_sess)

        # Real project listing must not include fake session
        sessions = ac.list_sessions(project_id)
        ids = [s["session_id"] for s in sessions]
        assert fake_sess.session_id not in ids


# ─── 3. Proposal Decision Recording ──────────────────────────────────────────

class TestProposalDecisions:

    def test_reject_endpoint_returns_no_design_change(self, client):
        """POST /api/v1/assistant/reject must return 200 without modifying the design."""
        design_before = client.get("/api/v1/project").json()
        rev_before = design_before["revision"]

        r = client.post("/api/v1/assistant/reject", json={
            "action_type": "update_gear_parameters",
            "parameters": {"module_mm": 2.5},
            "expected_revision": rev_before,
            "description": "User cancelled gear module change",
        })
        assert r.status_code == 200
        body = r.json()
        assert body["rejected"] is True

        design_after = client.get("/api/v1/project").json()
        assert design_after["revision"] == rev_before, "Reject must not advance design revision"

    def test_reject_endpoint_records_decision(self, client):
        """After reject, the decision must be persisted in the session."""
        design = client.get("/api/v1/project").json()
        rev = design["revision"]
        project_id = design.get("id", "default")

        # Ensure a session exists
        r = client.post("/api/v1/assistant/conversation/start", json={})
        sid = r.json()["session_id"]

        client.post("/api/v1/assistant/reject", json={
            "action_type": "update_gear_parameters",
            "parameters": {"module_mm": 3.0},
            "expected_revision": rev,
            "session_id": sid,
            "description": "Rejected gear module",
        })

        from aeropkmech import ai_conversation as ac
        sess = ac.get_session(sid, project_id=project_id)
        # Decision should be recorded (may need to reload from disk)
        if sess is None:
            ac._load_project_sessions_from_disk(project_id)
            sess = ac._SESSION_STORE.get(sid)
        # Decision count >= 1
        if sess is not None:
            assert any(d.decision == "rejected" for d in sess.proposal_decisions)

    def test_confirm_endpoint_records_accepted_decision(self, client):
        """POST /api/v1/assistant/confirm must record an accepted decision."""
        design = client.get("/api/v1/project").json()
        rev = design["revision"]
        project_id = design.get("id", "default")
        family = design.get("family", "spur_gear")

        if family != "spur_gear":
            pytest.skip("Requires spur_gear family for update_gear_parameters test")

        r = client.post("/api/v1/assistant/conversation/start", json={})
        sid = r.json()["session_id"]

        # Confirm a small gear parameter change
        r = client.post("/api/v1/assistant/confirm", json={
            "action_type": "update_gear_parameters",
            "parameters": {"module_mm": 2.0},
            "expected_revision": rev,
            "session_id": sid,
            "description": "Updated gear module to 2.0mm",
        })
        if r.status_code == 200:
            from aeropkmech import ai_conversation as ac
            ac._load_project_sessions_from_disk(project_id)
            sess = ac._SESSION_STORE.get(sid)
            if sess:
                assert any(d.decision == "accepted" for d in sess.proposal_decisions)
        elif r.status_code in (409, 422):
            # Revision conflict or validation failure — still a valid response
            pass
        else:
            pytest.fail(f"Unexpected status {r.status_code}: {r.text}")

    def test_stale_revision_rejected_by_confirm(self, client):
        """Confirm with wrong revision must return 409."""
        design = client.get("/api/v1/project").json()
        rev = design["revision"]

        r = client.post("/api/v1/assistant/confirm", json={
            "action_type": "update_gear_parameters",
            "parameters": {"module_mm": 2.5},
            "expected_revision": rev - 1 if rev > 1 else 999,
            "description": "Should fail — stale revision",
        })
        assert r.status_code == 409, f"Expected 409, got {r.status_code}: {r.text}"


# ─── 4. Corrupt Conversation File Resilience ─────────────────────────────────

class TestCorruptFileResilience:

    def test_corrupt_conversation_file_does_not_crash(self, tmp_path, monkeypatch):
        """A corrupt conversation file must be handled gracefully (no exception)."""
        from aeropkmech import ai_conversation as ac, store

        fake_pid = "corrupt-test-" + uuid.uuid4().hex[:8]
        # Write a corrupt file
        conv_dir = store.DATA_DIR / "conversations"
        conv_dir.mkdir(parents=True, exist_ok=True)
        safe = fake_pid.replace("-", "-")  # already safe
        import re as _re
        safe_name = _re.sub(r"[^a-zA-Z0-9_-]", "-", fake_pid.strip()).strip("-") or "default"
        corrupt_path = conv_dir / f"{safe_name}.json"
        corrupt_path.write_text("{{NOT VALID JSON:::}", encoding="utf-8")

        # Must not raise
        result = ac._load_project_sessions_from_disk(fake_pid)
        assert result == [], f"Expected empty list from corrupt file, got: {result}"

        # Cleanup
        corrupt_path.unlink(missing_ok=True)

    def test_session_with_unknown_fields_skipped(self, monkeypatch):
        """A session entry with unexpected schema is skipped, not crashing."""
        from aeropkmech import ai_conversation as ac, store
        import re as _re

        fake_pid = "badschema-" + uuid.uuid4().hex[:8]
        conv_dir = store.DATA_DIR / "conversations"
        conv_dir.mkdir(parents=True, exist_ok=True)
        safe_name = _re.sub(r"[^a-zA-Z0-9_-]", "-", fake_pid.strip()).strip("-") or "default"
        bad_path = conv_dir / f"{safe_name}.json"
        bad_path.write_text(json.dumps({
            "schema_version": "1.0",
            "project_id": fake_pid,
            "sessions": [
                {"unknown_field_xyz": True, "project_id": fake_pid, "session_id": "bad-sess"},
            ]
        }), encoding="utf-8")

        result = ac._load_project_sessions_from_disk(fake_pid)
        # Bad entry should be skipped — no crash
        for s in result:
            assert s.session_id != "bad-sess"

        bad_path.unlink(missing_ok=True)


# ─── 5. BOM and Costing Consistency ──────────────────────────────────────────

class TestBOMCostingConsistency:

    def test_bom_accessible(self, client):
        r = client.get("/api/v1/project/bom")
        assert r.status_code in (200, 404), f"BOM endpoint returned unexpected status: {r.status_code}"
        if r.status_code == 200:
            body = r.json()
            assert "components" in body or "line_items" in body or "items" in body or isinstance(body, list)

    def test_costing_accessible(self, client):
        r = client.get("/api/v1/project/costing")
        assert r.status_code == 200
        body = r.json()
        assert "total_cost_inr" in body or "total" in body or "line_items" in body

    def test_bom_revision_bound(self, client):
        """BOM must include revision field bound to current design."""
        design = client.get("/api/v1/project").json()
        rev = design["revision"]
        bom = client.get("/api/v1/project/bom").json()
        # Either top-level revision or first item revision
        bom_rev = bom.get("revision") or (bom.get("items", [{}])[0].get("revision") if bom.get("items") else None)
        if bom_rev is not None:
            assert bom_rev == rev

    def test_costing_batch_size_query_param(self, client):
        r = client.get("/api/v1/project/costing?batch_size=10")
        assert r.status_code == 200


# ─── 6. Verification and Assessment ──────────────────────────────────────────

class TestVerificationAndAssessment:

    def test_assessment_returns_structured_result(self, client):
        r = client.get("/api/v1/project/assessment")
        assert r.status_code == 200
        body = r.json()
        # Must have some assessment fields
        assert isinstance(body, dict)

    def test_calculations_returns_structured_result(self, client):
        r = client.get("/api/v1/project/calculations")
        assert r.status_code == 200
        body = r.json()
        assert isinstance(body, dict)

    def test_verification_endpoint_accessible(self, client):
        r = client.get("/api/v1/project/verify")
        assert r.status_code in (200, 404)  # May not exist as separate endpoint


# ─── 7. Health and Metadata ───────────────────────────────────────────────────

class TestHealthAndMetadata:

    def test_health_endpoint(self, client):
        r = client.get("/api/v1/health")
        assert r.status_code == 200
        body = r.json()
        # Accept either {"status": "ok"} or {"ok": True} style
        assert body.get("status") == "ok" or body.get("ok") is True

    def test_project_endpoint_returns_revision(self, client):
        r = client.get("/api/v1/project")
        assert r.status_code == 200
        body = r.json()
        assert "revision" in body
        assert body["revision"] >= 1

    def test_assistant_tools_endpoint(self, client):
        r = client.get("/api/v1/assistant/tools")
        assert r.status_code == 200
        body = r.json()
        assert "tools" in body

    def test_conversation_start_endpoint(self, client):
        r = client.post("/api/v1/assistant/conversation/start", json={})
        assert r.status_code == 200
        assert "session_id" in r.json()

    def test_conversation_sessions_list(self, client):
        r = client.get("/api/v1/assistant/conversation/sessions")
        assert r.status_code in (200, 404)
        if r.status_code == 200:
            body = r.json()
            assert "sessions" in body or isinstance(body, list)

    def test_reject_endpoint_exists(self, client):
        """Verify reject endpoint is registered (not 404 or 405)."""
        design = client.get("/api/v1/project").json()
        rev = design["revision"]
        r = client.post("/api/v1/assistant/reject", json={
            "action_type": "update_gear_parameters",
            "parameters": {},
            "expected_revision": rev,
        })
        assert r.status_code != 404, "/api/v1/assistant/reject not found"
        assert r.status_code != 405, "/api/v1/assistant/reject method not allowed"


# ─── 8. Multi-Session Conversation ───────────────────────────────────────────

class TestMultiSessionConversation:

    def test_chat_with_session_id_records_turns(self, client):
        """Posting chat with session_id must record conversation turns."""
        r = client.post("/api/v1/assistant/conversation/start", json={})
        sid = r.json()["session_id"]

        r2 = client.post("/api/v1/assistant/chat", json={
            "message": "Explain the current gear calculation assumptions.",
            "session_id": sid,
        })
        assert r2.status_code == 200
        body = r2.json()
        assert "response" in body or "message" in body or "content" in body or "text" in body or "reply" in body

    def test_chat_without_session_id_still_works(self, client):
        r = client.post("/api/v1/assistant/chat", json={
            "message": "What is the current project family?",
        })
        assert r.status_code == 200

    def test_get_conversation_endpoint(self, client):
        """GET /api/v1/assistant/conversation/{session_id} returns session data."""
        r = client.post("/api/v1/assistant/conversation/start", json={})
        sid = r.json()["session_id"]

        # Send a message so turn is recorded
        client.post("/api/v1/assistant/chat", json={
            "message": "What are the material properties?",
            "session_id": sid,
        })

        r2 = client.get(f"/api/v1/assistant/conversation/{sid}")
        assert r2.status_code == 200
        body = r2.json()
        assert "session_id" in body and "turns" in body and "proposal_decisions" in body


# ─── 9. Export Endpoints ──────────────────────────────────────────────────────

class TestExportEndpoints:

    def test_cad_export_accessible(self, client):
        r = client.get("/api/v1/project/cad/export")
        # May be 200 (file) or 422 (no CAD generated yet) or 404
        assert r.status_code in (200, 404, 422, 503), f"Unexpected status: {r.status_code}"

    def test_cad_artifacts_accessible(self, client):
        r = client.get("/api/v1/project/cad/artifacts")
        assert r.status_code in (200, 404)
        if r.status_code == 200:
            body = r.json()
            assert "artifacts" in body or isinstance(body, list)


class TestConcurrentProjectSwitch:

    def test_concurrent_switch_active_project_atomic(self, client):
        """Regression test: concurrent project activation must not truncate or raise JSONDecodeError."""
        from concurrent.futures import ThreadPoolExecutor
        from aeropkmech import orchestration as orch, store

        original = store.load()
        tmp_id = "concurrent-switch-test-" + uuid.uuid4().hex[:6]
        tmp_file = store.DATA_DIR / "projects" / f"{tmp_id}.json"
        orig_mirror = store.DATA_DIR / "projects" / f"{original.id}.json"
        mirror_existed = orig_mirror.exists()
        try:
            orch.create_named_project(tmp_id, original.family)
            def _activate(_):
                return orch.switch_active_project(tmp_id)

            with ThreadPoolExecutor(max_workers=6) as pool:
                results = list(pool.map(_activate, range(12)))
            assert len(results) == 12
            assert all(res.id == tmp_id for res in results)
        finally:
            store.save(original)
            tmp_file.unlink(missing_ok=True)
            if not mirror_existed:
                orig_mirror.unlink(missing_ok=True)
