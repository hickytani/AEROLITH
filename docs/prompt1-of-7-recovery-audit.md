# AEROLITH — Prompt 1/7: Master Project Recovery & Remaining Work Audit

**Repository:** `hickytani/AEROLITH`  
**Audit Date:** `2026-12-12`  
**Verified Commit Baseline:** `047d636942593c4db67da878319370dae360b86a` (includes `31d0daa4bace6595648164e31d00f5d2db6d39dd`)  
**Constraint Basis:** ₹0 local-first Windows engineering platform — no paid APIs, cloud inference, or unverified safety/certification claims.

---

## 1. Current Git & Repository State

| Check | Verified Evidence |
|---|---|
| Active branch | `main` (`codex/sprint-2-engineering-validation` also exists locally/remotely, untouched) |
| Local `HEAD` | `047d636942593c4db67da878319370dae360b86a` |
| `origin/main` | `047d636942593c4db67da878319370dae360b86a` (**synchronized**; ahead of historical prompt note `31d0daa` by 1 verified fix commit `047d636`) |
| Git identity | `hickytani <prasun051205@gmail.com>` |
| Worktrees | Single checkout (`C:\Users\prasu\Downloads\aeromech`), no orphan worktrees |
| Unstaged / untracked fixtures preserved | `M data/projects/integ_test_mech_01.json`, `M data/projects/mech_api_fixture.json`, `?? data/projects/asst_confirm_test.json`, `?? data/projects/demo-gearbox.json`, `?? data/projects/gear_costing_test.json` |

---

## 2. Verified Summary of Completed Prompts (Prompts 1–5 + Browser Fixes)

| Phase / Commit | Claimed Milestones | Code & Test Verification Status |
|---|---|---|
| **Prompt 1 / Baseline** (`06a4be1`, `32fcc5c`, `0ac597c`) | Core FastAPI + Next.js workspace, revisioned `data/project.json`, CadQuery involute spur gear CAD, component modification workflow | Verified present across `main.py` (1,785 lines), `cad.py` (382 lines), `domain.py` (210 lines), `modifications.py` (542 lines), `public/app.js`, `apps/web/` |
| **Prompt 2** (`446a6ef`) | Parametric `cad_engine.py`, 6-part `mechanical_assembly`, EV 31-part packaging + brake discs, `GET /api/v1/project/cad-validation` | Verified in `cad_engine.py` (595 lines), `mechanical.py` (529 lines), `automotive.py` (1,055 lines), `assemblies.py` (612 lines); OCCT solid + intersection validation implemented |
| **Prompt 3** (`5ccaf03`) | Unified Pint SI calculation framework, 10-material DB + custom materials, unified assessment/recommendations, BOM/costing, PDF reports | Verified in `calc_framework.py` (115 lines), `domain_calcs.py` (373 lines), `materials.py` (401 lines), `assessment.py` (438 lines), `costing.py` (303 lines), `drawings.py` (250 lines) |
| **Prompt 4** (`c5f6fb3`) | Project-aware AI conversation engine, intent classification, 20 allowlisted tools, approval gates, dataset v3.0.0 & evaluation | Verified in `ai_conversation.py` (469 lines), `assistant.py` (763 lines), `tool_orchestration.py` (361 lines), `model_platform.py` (397 lines), `ml-training/scripts/evaluate_prompt4.py` |
| **Prompt 5** (`bb2a9a1`) | Disk-persistent project-scoped sessions (`data/conversations/`), `ProposalDecision` accept/reject tracking, `app.js` session persistence & badges | Verified in `ai_conversation.py`, `assistant.py`, `main.py`, `public/app.js`, `tests/test_prompt5.py`, `docs/prompt5-implementation-report.md` |
| **Security & Acceptance Fixes** (`8ee0da5`, `31d0daa`, `047d636`) | Next.js `16.4.6` upgrade, `proposal_decisions` in conversation GET, `--timeout-keep-alive 75`, `proxyTimeout: 60000`, React StrictMode `AbortController`, 3D `EXPLODE`/`TOP` fixes, atomic `orchestration.py` | Verified in `package.json`, `scripts/run.mjs`, `apps/web/next.config.mjs`, `main.py`, `orchestration.py`, `public/app.js`, `tests/test_prompt5.py` |

---

## 3. Current Test & Build Baseline Results (Re-run on `2026-12-12`)

| Check | Command | Actual Outcome |
|---|---|---|
| **Backend unit & integration suite** | `.venv\Scripts\pytest.exe tests/ -q --tb=short -p no:cacheprovider` (`OPENBLAS_NUM_THREADS=1`) | **363 passed, 1 skipped** in `408.52s` (`test_confirm_endpoint_records_accepted_decision` skipped when active family != `spur_gear`) |
| **Frontend contract suite** | `node --test tests/frontend-contract.test.mjs` | **21 passed, 0 failed** (`410.58 ms`) |
| **Production Next.js build** | `npm run build:web` | **Exit 0** — Next.js `16.4.6` Turbopack compiled 5 routes (`/`, `/_not-found`, `/designs/new`, `/learn`, `/platform`) |

---

## 4. Current Application Runtime Status

- **Backend API (`http://127.0.0.1:8000/api/v1/health`):** `200 OK` — `{"ok":true,"service":"AeroPKmech API","kernel":"CadQuery / Open CASCADE","state":"local-file"}`
- **Frontend Web (`http://127.0.0.1:3000`):** `200 OK` (Next.js `16.4.6` proxying `/api/v1/*` and `/vendor/*` to FastAPI)
- **Live Assistant Mode:** Deterministic engine (`aeropkmech-deterministic-v4`), `tool_registry_size: 20`, `slm_status: "DISABLED"`.

---

## 5. Honest Local SLM Status Audit

No model training was initiated during this audit. Inspection of `artifacts/` and `.local-models/runs/` confirms a critical distinction between the **deterministic engineering pipeline** and the **local LoRA SLM**:

| System | Dataset / Split | Exact Match | Field Accuracy | Schema Validity | Mean Latency | Status / Assessment |
|---|---|---|---|---|---|---|
| **Deterministic Pipeline v4** (`evaluate_prompt4.py`) | `engineering-v3.0.0` (`n=14` test across 8 task categories) | **92.86% (13/14)** | **96.43%** | **100.0%** | `18.49 ms` | Production-usable deterministic authority (1 miss: `al_7075_t6` vs `al_6061_t6` alias) |
| **Deterministic Extractor** (`extract_local` on `v2.2.0`) | `engineering-v2.2.0` (`n=19` mixed tasks) | `0.0%` | `5.3%` | `100.0%` | `0.5 ms` | Only ran gear extractor on mixed 8-category split |
| **Base `Qwen2.5-0.5B-Instruct`** (`finetuned_eval_report.json`) | `engineering-v2.2.0` (`n=19`) | `0.0%` | `1.9%` | `94.7%` | `9,676.4 ms` | Unusable standalone without deterministic authority |
| **`Qwen2.5-0.5B + AEROLITH LoRA v2`** (10 CPU steps, `57,969s`) | `engineering-v2.2.0` (`n=19`) | **0.0%** | **3.0%** | **78.9%** | `10,422.8 ms` | **Not production-ready** (`final_train_loss=1.6099`, `mean_val_loss=1.846`); `qwen3-0.6b-aerolith-lora` collapsed at `loss=11.9312` |

**Conclusion:** Deterministic NLP + schema validation (`intelligence.py`, `ai_conversation.py`, `tool_orchestration.py`) achieves **92.86%** exact match at sub-20ms latency. The fine-tuned 0.5B/0.6B LoRA adapters achieved **0.0% exact match** at ~10.4s latency and remain strictly disabled/optional fallback experiments.

---

## 6. Feature-by-Feature Acceptance Inventory

Status legend: `VERIFIED COMPLETE` · `IMPLEMENTED BUT NOT VERIFIED` · `PARTIAL` · `NOT IMPLEMENTED` · `BLOCKED`

| # | Area / Capability | Status | Evidence & Notes |
|---|---|---|---|
| 1 | **Git & Dependency Baseline (Next.js 16.4.6 + Python 3.12 + OCCT)** | **VERIFIED COMPLETE** | Synced at `047d636`, `npm run build:web` passes, `363` backend + `21` contract tests pass |
| 2 | **Spur-Gear Studio 3D Browser Workflow** | **VERIFIED COMPLETE** | Previously verified in real Chrome CDP (`21/21` checks, `0` console/page errors): WebGL render, `TOP`/`ISO`/`EXPLODE`, component select/isolate, AI explain/reject/confirm, assessment, costing, reload persistence |
| 3 | **Spur-Gear STEP/STL/PDF/BOM Exports & Geometry** | **VERIFIED COMPLETE** | OpenCASCADE `importStep` verified (`2` valid solids, `(184.99, 140.00, 12.00) mm`), binary STL (`20,136` tris), `gear_layout.pdf` + `report.pdf` + `gear_bom.json` mutually consistent |
| 4 | **`mechanical_assembly` End-to-End Browser Workflow** | **IMPLEMENTED BUT NOT VERIFIED** | Backend builders, 6-solid assembly, shaft/bearing/key/bolt calcs, costing, and unit tests pass; never exercised live in Chrome 3D Studio UI |
| 5 | **`electric_vehicle` End-to-End Browser Workflow** | **IMPLEMENTED BUT NOT VERIFIED** | 31-part packaging solids, EV parameter editor, range/power/braking calcs, layout PDF/manifest/BOM tested in API/pytest; not yet run end-to-end in Chrome UI after `047d636` fixes |
| 6 | **Interactive `+ New` Modal & Multi-Project Creation in Browser** | **IMPLEMENTED BUT NOT VERIFIED** | `create_named_project` validation bug fixed and covered by `TestConcurrentProjectSwitch`, but UI `window.prompt()` flow (`#new-project-btn`) not yet clicked/verified in browser |
| 7 | **Natural-Language Prompt -> Full System Generation Across Domains** | **PARTIAL** | Works cleanly for `spur_gear_pair` and proposes specs for `mechanical_assembly`/`electric_vehicle`; arbitrary open-domain mechanical assemblies (e.g., planetary gears, brackets-only custom CAD) are rejected or conceptual |
| 8 | **Engineering Calculations & Materials Provenance** | **VERIFIED COMPLETE** | Pint SI conversion, finite checks, Lewis / AGMA Hertzian / shaft / ISO 281 / EV physics models + 10-material DB verified (`363` tests); intentionally avoids unsupported extrapolation |
| 9 | **Engineering Drawings (2D Orthographic Projections & GD&T)** | **PARTIAL** | Parametric spur-gear and EV layout reference PDFs work (`gear_layout.pdf`, `vehicle/layout.pdf`), clearly marked `NOT FOR MANUFACTURE`; general mechanical assembly DXF/multi-view orthographic GD&T drawings not implemented |
| 10 | **Conversation & Project Persistence** | **VERIFIED COMPLETE** | Atomic project writes (`_PROJECTS_LOCK` + `os.replace`), disk-persisted `data/conversations/{project_id}.json`, `proposal_decisions` in GET JSON, and browser reload log restoration verified |
| 11 | **UI Branding Consistency & Assets** | **PARTIAL** | `/` uses `AEROLITH` branding while `ProductHeader.tsx` (`/designs/new`, `/learn`, `/platform`) still shows `AeroPKmech`; `/favicon.ico` returns `404`; `app.js` is 2,200+ lines in one monolithic file |
| 12 | **Drawing / Image Upload → CAD Interpretation** | **NOT IMPLEMENTED** | Listed in long-term vision ("requirements, specifications, drawings or images"); no image/DXF-to-parametric-CAD ingestion pipeline exists |
| 13 | **Local SLM Fine-Tuned Production Inference** | **BLOCKED** | `Qwen2.5-0.5B` LoRA scored `0.0%` exact match on `engineering-v2.2.0`; constrained by `15.69 GiB` system RAM (`~2.5 GiB` free under desktop load) and `6 GiB` RTX 3050 VRAM (`₹0` budget) |
| 14 | **Desktop Chrome DevTools MCP Attachment** | **BLOCKED** | Chrome DevTools MCP (`list_pages`) blocked unless user launches desktop Chrome with remote debugging (`chrome://inspect/#remote-debugging`); isolated headless CDP works |

---

## 7. Prioritized Remaining Release Blockers vs. Optional Improvements

### Release Blockers (Must Address Across Prompts 2/7 – 7/7)
1. **P0 — Multi-Domain Browser E2E Verification (`mechanical_assembly` & `electric_vehicle`):** Real-Chrome UI workflows for creating, editing, exploding, AI-modifying, calculating, and exporting STEP/STL/PDF/BOM for `mechanical_assembly` and `electric_vehicle` have not been verified in browser after `047d636`.
2. **P0 — Interactive `+ New` Project Creation & Switching UX in Browser:** Verify `#new-project-btn` + `/designs/new` initialization in browser and ensure material selection, BOM/costing, and assessment panels update properly across all 3 families without stale state.
3. **P1 — Missing UI/Domain Wiring Gaps:**
   - Dedicated `GET /api/v1/project/bom` unified endpoint (`test_prompt5.py` currently accepts `404` on `/api/v1/project/bom` because only `/gear/bom.json` and `/vehicle/bom.json` exist, leaving `mechanical_assembly` without a unified BOM endpoint and failing prompt discovery consistency).
   - `mechanical_assembly` PDF reference drawing endpoint parity (currently `gear/layout.pdf` and `vehicle/layout.pdf` exist, no `/mechanical/layout.pdf`).
4. **P1 — Brand & Polish Defects Caught in Visual Inspection:** Unify `AEROLITH` header/title branding across `ProductHeader.tsx` & `layout.tsx` (`AeroPKmech` leftover), add `/favicon.ico` (eliminate browser `404`), and verify `assistant/confirm` UI flow for `mechanical_assembly` & `electric_vehicle` actions.
5. **P2 — Repo Hygiene (`data/projects/` & Windows Memory Pressure):** Clean up test-leaked untracked files (`asst_confirm_test.json`, `gear_costing_test.json`) via pytest `tmp_path` isolation so running `pytest` never dirties `data/projects/`; document standalone `npm run build:web` guidance on `16 GB` RAM Windows hosts.

### Optional / Post-Release Improvements (Non-Blocking)
- Image/drawing upload ingestion (`sketch/image -> specification proposal`).
- Re-evaluating larger quantized local models (`Qwen3-1.7B` / `Ollama` 4-bit) only when hardware RAM allows without swapping.
- Refactoring `public/app.js` into focused ES modules.

---

## 8. Exact Scope for Prompt 2/7

**Prompt 2/7 Goal:** **Multi-Domain UI Workflow Parity, Unified BOM/Drawing Endpoints & Polish (Zero-Regression Stabilization)**

1. **Test isolation hygiene:** Ensure pytest suites (`test_prompt5.py`, `test_prompt3.py`, `test_prompt4.py`, etc.) use isolated temporary `AEROPKMECH_DATA_DIR` / clean up created test projects so `pytest` stops leaving untracked fixtures (`asst_confirm_test.json`, `gear_costing_test.json`) in `data/projects/`.
2. **Unified BOM & Mechanical Drawing Parity:**
   - Implement `GET /api/v1/project/bom` working uniformly across `spur_gear_pair`, `mechanical_assembly`, and `electric_vehicle` (reusing existing `costing.py` / `gear_bom` / `vehicle_bom`), and expose it in Studio's exports panel.
   - Add a preliminary reference drawing PDF (`GET /api/v1/mechanical/layout.pdf`) for `mechanical_assembly` (with explicit `NOT FOR MANUFACTURE` bounds).
3. **Frontend Brand & Asset Fixes:**
   - Unify `AEROLITH` branding in `apps/web/app/components/ProductHeader.tsx`, `apps/web/app/layout.tsx`, and PDF report headers (`main.py`), while preserving any contract-tested API health strings.
   - Add `apps/web/public/favicon.ico` (or SVG icon in `layout.tsx`) to eliminate the browser `404 /favicon.ico`.
   - Replace blocking `window.prompt()` on `+ New` (`#new-project-btn`) with an accessible inline/dialog project creation UI supporting `spur_gear_pair`, `mechanical_assembly`, and `electric_vehicle` + material selection.
4. **Live Chrome Browser Verification across ALL 3 Domains:** Run end-to-end headless Chrome CDP tests creating and verifying `spur_gear_pair`, `mechanical_assembly`, and `electric_vehicle` through the real UI (viewport 3D meshes, explode/camera, AI edits, confirm/reject, BOM/costing, STEP/STL/PDF exports, reload persistence).

---

## 9. Short Master Project Status Report

AEROLITH has successfully delivered its core deterministic CAD, calculation, material, verification, costing, AI copilot, and persistence architecture through Prompts 1–5 and browser bug-fix commit `047d636`. On `2026-12-12`, **363/363 executed backend tests** (`1` conditional skip), **21/21 frontend contract tests**, and the **Next.js 16.4.6 production build** all pass, with both local services running cleanly. The deterministic assistant pipeline scores **92.86% exact match (13/14)** and **100% schema validity** on `engineering-v3.0.0`, whereas the experimental `Qwen2.5-0.5B` LoRA checkpoint sits at **0.0% exact match** and remains rightly disabled. The remaining work across Prompts 2/7–7/7 is targeted stabilization and verification — unifying `/api/v1/project/bom` and mechanical drawing parity, fixing minor branding/`favicon`/modal UX gaps, cleaning test isolation in `data/projects/`, and extending real-browser Chrome E2E verification beyond `spur_gear_pair` to `mechanical_assembly` and `electric_vehicle`.
