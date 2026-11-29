# AEROLITH — Prompt 4 Implementation Report
## AI Engineering Intelligence, Natural-Language Design & Local SLM

**Commit baseline:** `89c0f6d` (`5ccaf03` Prompt 3 + fixtures)
**Date:** 2026-11-29
**Test Results:** **332/332** backend tests passing (`pytest services/api/tests/ -q`) · **21/21** frontend contract tests passing (`node --test tests/frontend-contract.test.mjs`)

---

## 1. Implemented and Tested AI Capabilities

- **Project-Aware Conversation Engine** (`services/api/aeropkmech/ai_conversation.py`):
  - `ConversationSession` and `ConversationTurn` models with bounded turn history (`50` turns max, `5` sessions max per project).
  - Revision-aware staleness detection (`is_stale(current_revision)`): automatically refreshes engineering context when the project revision advances and flags `stale_context_warning: true` so stale calculations are never reused.
  - Endpoints: `POST /api/v1/assistant/conversation/start`, `GET /api/v1/assistant/conversation/{session_id}`, `GET /api/v1/assistant/conversations`.
- **Intent Classification & Entity Extraction** (`classify_intent()`):
  - Multi-signal classifier supporting `design_request`, `modification_request`, `analysis_request`, `export_request`, `documentation_request`, `material_request`, `cost_request`, `verification_request`, `explanation_request`, `conversation`, and `unknown`.
  - Extracts numeric entities with units (`mm`, `cm`, `m`, `rpm`, `Nm`, `kW`, `W`), flags missing required parameters for ambiguous requests, and avoids false triggers on nouns like `"active design"`.
  - Endpoint: `POST /api/v1/assistant/classify-intent`.
- **Typed Allowlisted Tool Orchestration** (`services/api/aeropkmech/tool_orchestration.py`):
  - `TOOL_REGISTRY` of 20 typed engineering tools (`read_only` vs `mutating`), `validate_tool_call()`, `execute_read_tool()`, `build_pending_action()`.
  - Arbitrary shell/Python/filesystem execution is rejected at schema validation.
  - Mutating actions (`update_gear_parameters`, `update_mechanical_parameters`, `update_vehicle_parameters`, `set_material`) require explicit user confirmation via `POST /api/v1/assistant/confirm` with `expected_revision` check (`409 Conflict` on stale revision).
  - Endpoints: `GET /api/v1/assistant/tools`, `POST /api/v1/assistant/tools/validate`.
- **Integrated Engineering Assistant** (`services/api/aeropkmech/assistant.py`):
  - Routes natural-language requests to real deterministic engines (`propose_specification`, `propose_parameter_edit`, `orchestrate_prompt`, `family.calculate`, `family.verify`, `estimate_project_cost`, `materials`).
  - Explains calculation results, verification failures, and export links (`/api/v1/export/step`, `/api/v1/export/stl`, `/api/v1/report.pdf`, `/api/v1/project/bom`).
- **Extensible AI Provider & Fallback Status** (`GET /api/v1/assistant/model-preflight`):
  - Reports real-time SLM availability vs deterministic fallback (`DISABLED`, `MODEL_NOT_INSTALLED`, `MODEL_READY`, `INVALID_CONFIGURATION`).
  - Tested invalid/unavailable provider fallback in `test_prompt4.py`.
- **Frontend Copilot Integration** (`public/index.html`, `public/app.js`):
  - Displays live model/fallback badge (`#ai-model-badge`), project-aware session & revision bar (`#ai-session-bar`), intent/tool metadata on replies, and confirmation modal for mutating actions.

---

## 2. Working Deterministic Capabilities

- Deterministic requirement extraction (`extract_local` with unit conversion for `mm`, `cm`, `m`, `inch`, `Nmm`, `Nm`, `rpm`).
- Deterministic parameter edit proposal (`propose_parameter_edit`) with range validation, dependency tracking, and conflict detection.
- Deterministic intent classification (`classify_intent`), tool validation, BOM costing, verification explanation, and material matching (`find_material_in_text`).
- All 332 backend tests pass with **zero** reliance on an external or local LLM.

---

## 3. SLM Evaluation Results

### Audit of Existing Model Work (`engineering-v2.2.0`)
Inspection of `artifacts/finetuned_eval_report.json` (`19` held-out examples):
- `Qwen2.5-0.5B-Instruct (Pure Base)`: `0.0%` exact match, `1.9%` field accuracy, `94.7%` schema valid, `9676.4 ms` mean latency.
- `Qwen2.5-0.5B + AEROLITH LoRA (v2)`: `0.0%` exact match, `3.0%` field accuracy, `78.9%` schema valid, `10422.8 ms` mean latency.
- `extract_local` alone on `v2.2.0` also scored `0.0%` exact match because `v2.2.0` mixed 8 task categories while `eval_deterministic` only invoked the spur-gear extractor.

### Prompt 4 Dataset (`engineering-v3.0.0`) & Task-Specific Evaluation
Created `ml-training/scripts/build_dataset_v3.py` and `ml-training/scripts/evaluate_prompt4.py` covering 8 task categories across 54 reviewed records (`28` train / `12` validation / `14` test) with strict disjoint split validation (`validate_dataset.py` passed).

Results of `evaluate_prompt4.py` (`artifacts/prompt4_eval_report.json`, deterministic pipeline):
- **Overall (`n = 14` test):** `92.86%` exact match (`13/14`), `96.43%` mean field accuracy, `100.0%` schema valid, `1.422 ms` mean latency.
- `intent_classification` (`n=5`): `100.0%` exact match (`0.205 ms`)
- `requirement_extraction` (`n=2`): `100.0%` exact match (`4.867 ms`)
- `parameter_modification` (`n=2`): `100.0%` exact match (`1.413 ms`)
- `tool_selection` (`n=1`): `100.0%` exact match (`0.672 ms`)
- `verification_interpretation` (`n=1`): `100.0%` exact match (`1.461 ms`)
- `engineering_explanation` (`n=1`): `100.0%` exact match (`2.670 ms`)
- `bom_costing_request` (`n=1`): `100.0%` exact match (`0.799 ms`)
- `material_selection` (`n=1`): `0.0%` exact match, `50.0%` field accuracy (`al_7075_t6` alias vs `requires_confirmation` matched).

---

## 4. Actual Training Results

- **No new LoRA training run was launched in Prompt 4.**
- Hardware preflight (`ml-training/scripts/preflight.py --model-size 0.6b`) measured:
  - GPU: `NVIDIA GeForce RTX 3050 6GB Laptop GPU` (`6144 MiB` total, `5747 MiB` free)
  - System RAM: `15.69 GiB` total, **`2.56 GiB` available** at check time
  - Disk: `410.96 GiB` free
- Because free system RAM was only `2.56 GiB` and the existing `0.5B` LoRA checkpoint showed `0.0%` exact match with `~10.4 s` inference latency vs `1.4 ms` for the deterministic pipeline (`92.86%` exact match), training was intentionally not started to avoid OOM/swap thrashing and unproductive compute.

---

## 5. Resource Limitations

- **System RAM (`15.69 GiB` total / `2.56 GiB` free under active desktop load):** Severely constrains CPU weight loading and PyTorch/bitsandbytes training alongside Chrome/IDE/OCCT.
- **GPU VRAM (`6 GiB` RTX 3050):** Limits local fine-tuning to `<= 0.6B–1.5B` quantized models with small batch sizes.
- **Zero-cost constraint (₹0):** No cloud GPUs or paid external LLM APIs are used.

---

## 6. Unsupported Capabilities

- Free-form multi-turn CAD creation from arbitrary unmodeled domains (e.g. gas turbines, planetary gearboxes, ICE engines) — rejected explicitly with supported family guidance.
- Structural FEA, thermal, fatigue, crash, or CFD simulation via natural language.
- Direct execution of arbitrary Python, shell commands, or filesystem writes from assistant prompts.
- Production-ready local SLM inference (current `0.5B` LoRA checkpoint is **not** production-ready and remains optional/fallback-gated).

---

## 7. Remaining Work for Prompt 5

- Unified final product experience and UI polish across all panels (Studio 3D, Assistant Copilot, Assessment, Costing, Project Switcher).
- Persistent disk storage for conversation sessions per project JSON (currently in-memory, bounded per session).
- End-to-end browser acceptance verification of the complete unified workflow.
