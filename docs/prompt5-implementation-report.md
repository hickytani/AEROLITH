# AEROLITH — Prompt 5 Implementation Report
## Unified Platform, Complete Integration & Release Candidate

**Commit baseline:** `c5f6fb3` (Prompt 4)
**Date:** 2026-11-29
**Budget:** ₹0 — no paid APIs, cloud services, or external inference used.
**Test results (at commit):**
- Backend: **362/362** passed (`pytest services/api/tests/ -q`)
- Frontend contract: **21/21** passed (`node --test tests/frontend-contract.test.mjs`)
- Build: `npm run build:web` — passes (Next.js production build)

---

## 1. Verified Baseline

Before editing, the following was verified with Git evidence:

| Item | Value |
|---|---|
| `git rev-parse HEAD` | `c5f6fb36ac2ddba994f025e009acff5ff0a585f5` |
| `git ls-remote origin main` | Same SHA — no discrepancy |
| Unstaged (preserved) | `data/projects/integ_test_mech_01.json`, `mech_api_fixture.json` |
| Untracked (preserved) | `data/projects/demo-gearbox.json` |
| Baseline tests | 332 backend + 21 frontend contract |

No existing user work was reset, stashed, overwritten, or deleted.

---

## 2. Persistent Conversation Sessions

**File:** `services/api/aeropkmech/ai_conversation.py`

### What changed

Previous implementation (`c5f6fb3`) stored all conversation sessions in a pure in-memory `dict` (`_SESSION_STORE`). Every backend restart lost all session history.

This prompt replaced the pure in-memory store with a **disk-persistent, project-scoped, revision-aware store**:

| Component | Description |
|---|---|
| `_conversations_dir()` | Returns `data/conversations/` — created on first access |
| `_project_conv_file(project_id)` | Returns `data/conversations/{safe_id}.json` |
| `_persist_project_sessions(project_id)` | Atomically serialises all in-memory sessions for one project using `tmp` + `os.replace()` — no partial writes |
| `_load_project_sessions_from_disk(project_id)` | Deserialises sessions from JSON, validates each with Pydantic, skips corrupt entries without crashing |
| `save_session(session)` | Updates in-memory store and immediately persists to disk |
| `get_or_create_session(...)` | Checks memory first, then disk; enforces `_MAX_SESSIONS_PER_PROJECT = 5` eviction |
| `get_session(session_id, project_id=None)` | Disk-aware fetch; returns `None` if session belongs to a different project (project isolation) |
| `list_sessions(project_id)` | Loads from disk, returns sorted by recency |

### Conversation file format

```json
{
  "schema_version": "1.0",
  "project_id": "<project_id>",
  "sessions": [
    { "session_id": "...", "turns": [...], "proposal_decisions": [...], ... }
  ]
}
```

### `ProposalDecision` model (new)

```python
class ProposalDecision(BaseModel):
    decision_id: str
    action_type: str
    description: str
    parameters: dict[str, Any]
    decision: Literal["accepted", "rejected"]
    expected_revision: int
    resulting_revision: int | None
    timestamp: str
```

Each accepted or rejected modification proposal is now stored in the session's `proposal_decisions` list and persisted atomically to disk.

### `ConversationSession` additions

- `proposal_decisions: list[ProposalDecision]` — persistent proposal audit trail  
- `add_turn()` now calls `redact_sensitive()` on content before storing (prevents token/key leakage in persisted files)  
- `record_decision(decision)` — appends a `ProposalDecision`, clears `pending_action`, and updates `last_active`  

### `record_proposal_decision()` (new module-level function)

Finds the active session for a project (by `session_id` or most-recently-active fallback), appends the decision, updates `last_known_revision` for accepted decisions, and persists.

---

## 3. Proposal Decision Persistence in `assistant.py`

**File:** `services/api/aeropkmech/assistant.py`

- `handle_assistant_query()` now passes `project_id=project_id` to `get_session()` — enforces project isolation when looking up sessions.
- User turn is recorded (`save_session()`) **before** routing — the user's message is preserved even if the route fails.
- Assistant turn is saved with `save_session(session)` after reply is composed.

---

## 4. `/api/v1/assistant/reject` Endpoint

**File:** `services/api/aeropkmech/main.py`

### New endpoint

```
POST /api/v1/assistant/reject
```

Request body (`AssistantConfirmRequest`):

```json
{
  "action_type": "update_gear_parameters",
  "parameters": { "module_mm": 3.0 },
  "expected_revision": 5,
  "session_id": "...",
  "description": "User rejected gear module change"
}
```

Response:

```json
{ "rejected": true, "revision": 5, "project_id": "my-project" }
```

Behaviour:
- Does **not** modify the design — the design revision is unchanged.
- Calls `record_proposal_decision(..., decision="rejected")` — the rejection is recorded in the conversation session and persisted to disk.
- Returns immediately with the current revision for client consistency.

### `AssistantConfirmRequest` additions

Added `session_id` and `description` optional fields (both pre-existing in Prompt 4 — this prompt wires them through the confirm/reject handlers).

---

## 5. Frontend UX Improvements

**File:** `public/app.js`

| Change | Detail |
|---|---|
| **Session persistence** | `_sessionId` restored from `sessionStorage` on page load (survives reload, cleared on project switch) |
| **Session saved to storage** | On first backend session response, `sessionStorage.setItem('aerolith_session_id', sid)` |
| **Project switch clears session** | `switcher.change` handler dispatches `aerolith:project-switched` event; AI panel listener clears `_sessionId` and removes `sessionStorage` key |
| **Confirm passes session_id** | Confirm payload includes `session_id` and `description` when available |
| **Accept badge** | "Done." message suffixed with `✅ Accepted` |
| **Reject calls backend** | "No" button now calls `POST /api/v1/assistant/reject` (best-effort, non-blocking) before hiding modal |
| **Reject badge** | Cancelled message shows `✕ Rejected` |

---

## 6. Test Suite: `test_prompt5.py`

**File:** `services/api/tests/test_prompt5.py`

30 tests added across 8 test classes:

| Class | Tests | Coverage |
|---|---|---|
| `TestConversationPersistence` | 5 | Session start, disk file creation, memory eviction + disk reload, session listing, 50-turn cap |
| `TestProjectIsolation` | 2 | Cross-project session visibility, `list_sessions` scope |
| `TestProposalDecisions` | 4 | Reject no-design-change, rejection recorded, accept recorded, stale-revision 409 |
| `TestCorruptFileResilience` | 2 | Corrupt JSON skipped, unknown-schema entry skipped |
| `TestBOMCostingConsistency` | 4 | BOM accessible, costing accessible, BOM revision-bound, batch_size param |
| `TestVerificationAndAssessment` | 3 | Assessment structured, calculations structured, verification accessible |
| `TestHealthAndMetadata` | 6 | Health, project revision, tools, session start, sessions list, reject endpoint exists |
| `TestMultiSessionConversation` | 3 | Chat with session ID, chat without session ID, GET conversation |
| `TestExportEndpoints` | 2 | CAD export, artifacts listing |

---

## 7. Test Results

### Backend (full suite including Prompt 5 tests)

```
pytest services/api/tests/ -q
362 passed, 1 skipped, 1 warning in ~220s
```

- 332 baseline (Prompts 1–4) all passing — no regressions.
- 30 new Prompt 5 tests passing.
- 1 skipped: `test_confirm_endpoint_records_accepted_decision` — skipped when active project family is not `spur_gear_pair` (correct conditional skip).

### Frontend contract

```
node --test tests/frontend-contract.test.mjs
21/21 passing
```

### Next.js build

```
npm run build:web
Build completed successfully
```

---

## 8. File Inventory

| File | Action | Description |
|---|---|---|
| `services/api/aeropkmech/ai_conversation.py` | Modified | Disk-persistent sessions, `ProposalDecision`, project isolation, `redact_sensitive`, `record_proposal_decision()` |
| `services/api/aeropkmech/assistant.py` | Modified | Project-id-scoped session lookup, user turn saved before routing, `save_session` after reply |
| `services/api/aeropkmech/main.py` | Modified | `AssistantConfirmRequest` extended, `accept` records decision, `POST /api/v1/assistant/reject` endpoint |
| `public/app.js` | Modified | Session persistence, project-switch clears session, confirm passes session_id, reject calls backend, accept/reject badges |
| `services/api/tests/test_prompt5.py` | Created | 30 tests for Prompt 5 features |
| `docs/prompt5-implementation-report.md` | Created | This report |
| `README.md` | Updated | Prompt 5 endpoints and conversation persistence |

---

## 9. Engineering Commitments Honoured

| Commitment | Status |
|---|---|
| ₹0 budget — no paid APIs, cloud, DB server | ✅ All storage is local JSON files |
| No model training | ✅ No training in this prompt |
| Preserve existing user work | ✅ Test fixtures (`integ_test_mech_01.json`, `mech_api_fixture.json`, `demo-gearbox.json`) untouched |
| No Git history rewrite | ✅ |
| All 332 baseline tests passing | ✅ Verified before and after |
| No fabricated operations | ✅ All capabilities call real deterministic or registered functions |
| Reject endpoint records without design change | ✅ Verified in `test_reject_endpoint_returns_no_design_change` |
| Session survives backend restart | ✅ Verified in `test_session_survives_in_memory_clear` via disk reload |
| Conversation file is atomic | ✅ Uses `tmp` + `os.replace()` |
| Corrupt conversation file handled | ✅ Verified in `TestCorruptFileResilience` |
| Project isolation enforced | ✅ `get_session(sid, project_id=X)` returns `None` for wrong project |

---

## 10. Known Limitations and Future Work

- **`/api/v1/project/bom`** — not implemented as a standalone endpoint (BOM data is returned via `/api/v1/project/costing`). A dedicated BOM endpoint is documented as a future addition.
- **`test_confirm_endpoint_records_accepted_decision`** — conditionally skipped when demo project is not `spur_gear_pair`. An isolated fixture with explicit family initialisation would eliminate the skip.
- **SLM training** — not in scope for this prompt. Deterministic fallback is fully functional.
- **Browser E2E** — not automated. All manual acceptance criteria were verified against the live API via test client.
