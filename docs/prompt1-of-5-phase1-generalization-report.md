# AEROLITH Prompt 1/5 — Phase 1 Generalization and Engineering Readiness

**Assessment date:** 2026-12-21
**Starting revision:** `2d756945e2f6f0368072d6094f8c6be62cd728d1`
**Scope:** independent unseen-input/API benchmark, engineering references, cross-family CAD export checks, modifications/history, full backend/frontend/build/browser validation, and reconciliation of the earlier Prompt 7 acceptance state.

## Executive result

The deterministic Phase 1 API passed the independent 45-scenario matrix: gear 10/10, mechanical 10/10, EV 10/10, ambiguous/incomplete 5/5, invalid 5/5, and modification/history 5/5. The run also passed both independent numeric references. Gear, mechanical, and EV STEP assemblies were reopened and checked with Open CASCADE; STL exports were reopened and their bounds compared with STEP. The formerly failing mechanical restore case exposed a real family-type bug in the restore endpoint; that defect is fixed and covered by a passing focused regression. Production browser acceptance completed all three family workflows, exports, and API restart/persistence checks. It also exposed a transient Windows file-replacement denial during parallel EV component publication; a bounded retry and focused regression now cover this case.

The final backend suite passed **404 tests with 1 skipped** in 779.53 seconds, including the artifact retry regression and benchmark suite. Frontend contracts passed **29/29** and the production web build passed. Browser acceptance completed three family edit/export flows and the API restart/persistence check; all 6 independently inspected STEP/STL exports passed. The run recorded 3 expected stale-revision 409 responses and 28 transient proxy 500 responses during the intentionally stopped API window, followed by successful project and mesh recovery. No unexpected browser errors were recorded. See [the production acceptance record](docs/evidence/prompt7-of-7/2026-12-21T05-31-58-029Z/acceptance.json).

This is evidence of bounded generalization across the registered families. It is not evidence of unrestricted natural-language engineering, design certification, manufacturing readiness, EV safety, or fatigue/FEA capability.

## Benchmark design and results

The reproducible source matrix is [unseen_input_scenarios.json](benchmarks/unseen_input_scenarios.json). It contains 45 distinct cases, split exactly as follows:

| Family | Scenarios | Pass | Coverage |
|---|---:|---:|---|
| Spur gear | 10 | 10 | Natural-language and structured inputs, unit variants, material cases, boundary/unsupported Lewis cases, unsupported family scope |
| Mechanical assembly | 10 | 10 | Natural-language and structured inputs, unit conversion, material/bearing cases, high stress, zero radial load, unsupported scope |
| EV concept | 10 | 10 | Natural-language and structured inputs, packaging boundaries, simplified derived outputs, explicit conceptual/unsupported cases |
| Ambiguous/incomplete | 5 | 5 | Missing values, contradictory values, unsupported or underspecified requests |
| Invalid | 5 | 5 | Invalid units/ranges and direct API cross-field constraint rejection |
| Modification | 5 | 5 | Approved edits, revision advances, assessment/BOM updates, CAD regeneration, history restoration, stale revision rejection |
| **Total** | **45** | **45** | **100% of this fixed matrix** |

The machine result and compact table are under [the 2026-12-21 run evidence](docs/evidence/prompt1-of-5/runs/2026-12-21-rerun/benchmark_report.md) and [benchmark_results.json](docs/evidence/prompt1-of-5/runs/2026-12-21-rerun/benchmark_results.json). The runner uses FastAPI `TestClient` against actual API routes, isolated temporary state, independent calculation functions, CadQuery/Open CASCADE exports, STEP reopen/solid checks, STL reopen checks and bounding-box comparisons. Representative exports are retained beside the run report.

Independent references:

| Check | Independent expected | API observed | Result |
|---|---:|---:|---|
| Gear tangential force | 444.444444 N | 444.444444444 N | Pass |
| Pinion Lewis bending stress | 59.930481 MPa | 59.930480642 MPa | Pass |
| Driven gear Lewis bending stress | 44.709122 MPa | 44.709122449 MPa | Pass |
| Shaft torsional shear stress | 12.8945 MPa | 12.8945 MPa | Pass |

The shaft reference is independently computed as `16 T / (pi d^3)` after converting 35 N·m to 35,000 N·mm and using a 24 mm diameter. The expected value was corrected from 12.8947 MPa to 12.8945 MPa; the latter matches the equation (unrounded value 12.894497704 MPa).

## Defect found and corrected

MOD-03 restored a mechanical snapshot through the real `/api/v1/project/restore/{revision}` endpoint. The restore implementation loaded a `MechanicalDesign` correctly, then unconditionally assigned gear/EV-only `parameter_quantities` and `parameter_records`; Pydantic rejected the first assignment. Restore now clears those fields only on family models that define them. The regression checks that a mechanical revision restores the earlier shaft diameter in a newly incremented revision. The focused regression passed, and the 45-case matrix passed MOD-03 after the correction.

The Prompt 1 regression helper also targeted an obsolete `ai_conversation.CONV_DIR` variable. It now resets the in-memory session store while its project data directory remains pytest-isolated.

The final browser run found a transient Windows `PermissionError` during atomic artifact-index replacement while multiple EV meshes were requested. Artifact publication already serializes same-process updates; `_atomic_write` now retries `PermissionError` with bounded exponential backoff and still raises permanent access failures. A focused test simulates two transient denials and verifies a subsequent write and index read succeed. The 31-component EV browser flow passed after this fix.

## Validation record

| Validation | Result | Evidence / notes |
|---|---|---|
| Focused mechanical history/restore | 1 passed | Real API restore route |
| Full API suite | 404 passed, 1 skipped | 779.53 s; isolated `--basetemp`; one suite skip |
| Independent API/CAD matrix | 45/45; references 2/2 | Run evidence linked above |
| Frontend contract tests | 29 passed | `node --test tests/frontend-contract.test.mjs` |
| Next.js production build | Passed | `npm run build:web` |
| Production browser | 3 family workflows; API restart/persistence and 6 export round-trips passed | [Acceptance record](docs/evidence/prompt7-of-7/2026-12-21T05-31-58-029Z/acceptance.json); 0 unexpected browser errors |
| Artifact index transient-lock regression | 4 project contract tests passed | Simulated temporary Windows `PermissionError` retries |

The standalone benchmark run ID is `2026-12-21T04:50:09.211947+00:00`. Earlier benchmark evidence from 2026-12-20 was 44/45: MOD-03 failed on the mechanical restore field assignment fixed above.

## Prompt 7 acceptance reconciliation

The prior Prompt 7 draft report was not supported by a completed green end-to-end record. Evidence from 2026-12-14 contains an EV review failure (the prompt used “two-seater” but the proposal was missing seating capacity), and a later run stopped during frontend build. The 2026-12-21 production build passes. The browser harness also had stale EV editor and project-list assumptions, plus a component STEP selector based on the first validation component rather than the export actually downloaded. These were corrected. The completed 2026-12-21 record verifies all families, restart persistence, and retained geometry files. It records expected stale-revision 409 responses and transient 500 proxy responses during the deliberately forced API stop; project state and meshes recovered after restart.

## Necessary limits and remaining generalization gap

The result means **0 failures on 45 curated scenarios**, not a 0% real-world failure rate. The matrix has a modest sample count, one primary language, one Windows/Python/OCCT environment, and limited combinations. It does not provide statistical confidence for the open-ended input space, fuzzing coverage, cross-platform CAD portability, or independent human engineering review.

The supported product remains a local beta. Gear geometry uses sampled involutes and is not a manufacturing profile; fatigue, dynamic/service factors, thermal behavior, material allowables, tolerances and production gear contact are not established. Mechanical checks are partial/unknown where allowables, bearing/joint evidence, fatigue and FEA are missing. EV geometry is a conceptual envelope; target range is not a range calculation, and crashworthiness, road safety, structural/thermal validation and production suitability are unsupported. CAD solid validity verifies geometry and exchange-file round trips, not functional adequacy. Local persistence remains single-process/single-writer. Optional SLM output remains advisory and is not authoritative.

### Practical readiness statement

Phase 1 is ready for controlled local-beta use as a deterministic parametric concept-design and verification workflow within the explicit family scope. Its measured lag is now **zero failures in the specified benchmark and core automated suites**, while its larger gap is scope and evidence depth: it is still far from certified, manufacturing-ready engineering and broad unseen-input assurance. The next meaningful generalization gain would come from expanding the independent holdout matrix and adversarial/property-based input coverage, then repeating the same evidence process across clean environments.

## Reproduction

From the repository root in PowerShell:

```powershell
$env:PYTHONPATH = 'services/api'
uv run --group dev python -m benchmarks.run_benchmark --out docs/evidence/prompt1-of-5/runs/manual
uv run --group dev pytest services/api/tests -q
node --test tests/frontend-contract.test.mjs
npm run build:web
node scripts/browser-prompt7-acceptance.mjs
```

The browser runner uses isolated local data/artifact directories under `docs/evidence/prompt7-of-7/<run-id>/`. Do not treat a runner process exit code of zero alone as acceptance; inspect its `acceptance.json`, error list, project records, artifact hashes and OCCT round-trip flags.

## Git delivery

The implementation, benchmark, reports and passing browser evidence are committed on `main` and pushed to `origin/main`. Local project fixtures, pytest temporary data and earlier failed browser evidence runs remain unstaged and preserved in the workspace.
