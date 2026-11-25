# AEROLITH — Master Implementation Programme Report

**Repository:** `hickytani/AEROLITH`  
**Branch:** `main`  
**Date:** 2026-11-25  
**Scope:** Phases 1–5 (Core Platform, Parametric CAD, Calculation & Costing, AI Assistant & SLM Evaluation, Unified UI)

---

## 1. Executive Summary

AEROLITH has been extended from a single-domain spur-gear demo into a multi-domain, revision-aware engineering design and CAD platform with:
1. **Unified Engineering Project & Domain Orchestration** (`orchestration.py`, `families.py`, `store.py`)
2. **Parametric Multi-Component Mechanical CAD** (`mechanical.py` — 6-component pillow-block / shaft / coupling assembly with CadQuery STEP/STL export)
3. **Materials Library & Engineering Calculations** (`materials.py`, `engineering.py`, `automotive.py`, `costing.py`)
4. **AI Engineering Assistant & SLM Evaluation Pipeline** (`assistant.py`, `ml-training/scripts/evaluate_baseline.py`, `ml-training/results/baseline_v2.json`)
5. **Unified Studio UI** (`public/index.html`, `public/app.js`, `public/style.css`)

All 286 backend tests (239 existing + 47 new) and 21 frontend contract tests are verified against the current codebase.

---

## 2. Feature Matrix

| Capability | Status | Implementation Module(s) | Verification / Evidence | Known Limitations |
| :--- | :--- | :--- | :--- | :--- |
| **Materials Library (6 materials + provenance)** | Implemented | `services/api/aeropkmech/materials.py`, `GET /api/v1/materials`, `POST /api/v1/project/material` | Tested in `test_platform_phase1.py` (`TestMaterialsEndpoint`) | 6 built-in materials (`aisi_1045_steel`, `aisi_4140_alloy_steel`, `al_6061_t6`, `al_7075_t6`, `cast_iron_gg25`, `pom_acetal`); no custom user material CRUD UI yet. |
| **Domain Orchestration & Multi-Project Management** | Implemented | `services/api/aeropkmech/orchestration.py`, `POST /api/v1/orchestrate/interpret`, `/api/v1/projects*` | Tested in `test_platform_phase1.py` (`TestOrchestration`, `TestProjects`) | Keyword-scored deterministic routing across `spur_gear_pair`, `mechanical_assembly`, `electric_vehicle`. |
| **Mechanical Assembly Family (6-part CAD)** | Implemented | `services/api/aeropkmech/mechanical.py`, `families.py`, `PATCH /api/v1/project/mechanical` | 23 tests in `test_mechanical.py` + API tests in `test_platform_phase1.py` | Static shaft torsion/bending/von Mises, fastener shear, ISO 281 L10 life; dynamic fatigue, $K_t$, and FEA are explicitly marked `UNTESTED`. |
| **Artifact Publication for Mechanical Assembly** | Implemented | `services/api/aeropkmech/artifacts.py`, `/api/v1/export/stl`, `/api/v1/export/step` | Tested in `test_mechanical.py` (`TestExports`) and `test_platform_phase1.py` | Revision-bound SHA-256 tracking and dependency keys for all 3 families. |
| **Spur Gear Pair Extended Stress & Mass** | Implemented | `services/api/aeropkmech/engineering.py`, `domain.py` | Covered by existing 239 backend tests | Hertzian contact stress and static SF computed when material assigned; Lewis factor scoped to $20^\circ$ ($z \ge 12$). |
| **EV Physics-Based Range & Power Estimates** | Implemented | `services/api/aeropkmech/automotive.py` | Covered by `test_automotive.py` | Conceptual envelope CAD; `range_physics_estimate` marked `ESTIMATED_WITH_ASSUMPTIONS`; structural FEA remains `UNRESOLVED`. |
| **BOM-Based Cost Estimation** | Implemented | `services/api/aeropkmech/costing.py`, `GET /api/v1/project/costing` | Tested in `test_platform_phase1.py` (`TestCosting`, `TestMechanicalAssemblyAPI`) | Indicative INR estimates with explicit provenance (`price_date: 2026-11`, `confidence: low`); not vendor quotes. |
| **AI Engineering Assistant (Tool-Routed)** | Implemented | `services/api/aeropkmech/assistant.py`, `/api/v1/assistant/tools`, `/chat`, `/confirm` | Tested in `test_platform_phase1.py` (`TestAssistant`) | Deterministic tool routing with explicit confirmation required for state mutations (`set_material`, parameter updates). |
| **SLM Dataset v2 & Deterministic Baseline** | Implemented | `data/learning/engineering-v2/`, `ml-training/scripts/evaluate_baseline.py`, `ml-training/results/baseline_v2.json` | Validated (50 examples: 30/10/10); test split exact match 80.0%, field accuracy 95.4%, schema validity 100%, unsupported claims 0% | No GPU fine-tuning run executed in this phase per hardware/scope constraints. |
| **Unified Studio UI** | Implemented | `public/index.html`, `public/app.js`, `public/style.css` | 21/21 frontend contract tests (`tests/frontend-contract.test.mjs`) | Mechanical assembly 3D viewport inspection uses assembly/component STL endpoints; minimum font size $\ge 12\text{px}$ enforced. |

---

## 3. SLM Deterministic Baseline Summary (`engineering-v2.1.0`)

Evaluated via `uv run python ml-training/scripts/evaluate_baseline.py --dataset data/learning/engineering-v2`:

| Split | Records | Exact Match Accuracy | Mean Field Accuracy | Schema Validity | Unsupported Claim Rate | Mean Latency |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: |
| `train` | 30 | 66.7% | 86.4% | 100.0% | 0.0% | 0.39 ms |
| `validation` | 10 | 60.0% | 80.0% | 100.0% | 0.0% | 0.10 ms |
| `test` | 10 | 80.0% | 95.4% | 100.0% | 0.0% | 0.10 ms |

---

## 4. Files Added & Modified

### New Backend Modules
- `services/api/aeropkmech/materials.py`
- `services/api/aeropkmech/mechanical.py`
- `services/api/aeropkmech/orchestration.py`
- `services/api/aeropkmech/costing.py`
- `services/api/aeropkmech/assistant.py`

### Modified Backend Modules
- `services/api/aeropkmech/domain.py`
- `services/api/aeropkmech/engineering.py`
- `services/api/aeropkmech/automotive.py`
- `services/api/aeropkmech/families.py`
- `services/api/aeropkmech/store.py`
- `services/api/aeropkmech/artifacts.py`
- `services/api/aeropkmech/main.py`

### Tests & Evaluation Artifacts
- `services/api/tests/test_mechanical.py` (23 tests)
- `services/api/tests/test_platform_phase1.py` (24 tests)
- `services/api/tests/test_families_learning.py` (updated for 3 families)
- `ml-training/results/baseline_v2.json`

### Frontend UI
- `public/index.html`
- `public/app.js`
- `public/style.css`
