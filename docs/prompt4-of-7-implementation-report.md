# Prompt 4/7 — CAD Quality, Parametric Editing & Assembly Integrity

**Implementation date:** 2026-12-13
**Starting commit:** `2fc771be`
**Status:** Implemented; regression checks and production browser acceptance completed.

## Summary

Prompt 4 builds on the existing CadQuery/Open CASCADE generators. It adds stricter checks around mechanical assembly identity and placement, reports parameter dependencies more accurately, enables mechanical component editing in the existing Studio panel, and validates STEP/STL files by reopening them through OCCT before publishing them.

All three design families retain their existing CAD builders. Supported edits create a validated next revision from canonical source parameters. Invalid or unsupported parameter edits are rejected before save. Exports and individual component meshes are tied to the project identity, family, revision, and complete canonical project state used to generate them.

## Implemented capabilities

### Mechanical assembly integrity

- `MechanicalDesign` now requires its six stable IDs exactly once: `baseplate`, `pillow_left`, `pillow_right`, `shaft`, `coupling`, and `fasteners`. Missing, duplicate, or unexpected entries fail schema validation instead of being silently skipped by assembly generation.
- CAD validation checks each generated component with OCCT, finite bounds, positive volume, and expected solids (one per component, four in the fastener group). It checks component membership, baseplate dimensions, pillow-block seating and lateral datums, shaft length/axis placement, coupling length/placement, and unexpected intersections.
- Assembly hierarchy and component-to-geometry evidence continue to use the existing structured assembly model. Nominal relationships remain marked `PARTIAL` because placements are generated directly in world coordinates; there is no constraint solver enforcing mates.
- Mechanical edit previews now use a canonical parameter-to-component dependency map. For example, changing shaft length regenerates the shaft, coupling placement, and both bearing positions. A torque-only change updates calculations and reports that no CAD geometry changes.
- Mechanical edits copy the caller's input mapping before processing, preserving caller state.

### Studio editing

- Selecting an editable mechanical part opens its source parameters in the existing component editor. The UI supports preview, schema/range validation, affected-component feedback, explicit acceptance, regeneration status, and preservation of the selected part.
- The panel identifies components without an edit contract as inspection-only. It tells users that mechanical alignments are generated placements rather than solver-enforced mates.
- Existing component selection, visibility, isolation, and restore controls remain available across the three families.

### Geometry and export validation

- Solid checks now report solid count, expected count, finite bounds, volume, and actionable issues. The family CAD-validation endpoint checks these values and expected component membership for spur gears, mechanical assemblies, and EV packaging.
- EV validation compares generated IDs against the stable 31-entry component registry, so a missing CAD builder output cannot disappear from both the expected and actual lists.
- Assembly STEP and STL exports and individual component STL meshes are reopened through Open CASCADE before publication. STEP validation checks non-null valid geometry, expected solid inventory, and min/max bounds. STL validation checks that OCCT reads a nonempty mesh with faces and compares its envelope with the source CAD shape.
- Bounds are compared at a 1 mm absolute tolerance to account for OCCT STEP transfer and the existing EV mesh deflection. This tolerance is included in the validation result. The result is also sent in response headers (`X-CAD-Roundtrip-Valid`, format, and geometry count).
- Revision protection compares project ID, family, revision, and canonical serialized state after generation and round-trip validation. A changed design causes HTTP 409 and no artifact publication.

## Parametric and round-trip evidence

The production browser walkthrough edited the mechanical shaft length from 280 mm to 300 mm. Preview identified `shaft`, `coupling`, `pillow_left`, and `pillow_right`; acceptance committed revision 3 and regenerated six components. After reload, the 300 mm value and six loaded component meshes remained, and the fastener compound still contained four solids.

The same walkthrough inspected a spur gear project, accepted a module change from 2.0 mm to 2.5 mm, and verified revision 3 geometry. The EV workflow accepted a wheelbase change to 2600 mm, regenerated its 31 conceptual components, reloaded the project, and passed family CAD validation.

Kernel round-trip results from browser acceptance:

| Family | Revision | STEP solids after re-import | STL faces after re-import | CAD validation |
|---|---:|---:|---:|---|
| Spur gear pair | 3 | 2 | 19,780 | Passed |
| Mechanical assembly | 3 | 9 (six component IDs; four fasteners) | 12,476 | Passed |
| Electric vehicle | 3 | 31 | 15,634 | Passed |

The selected mechanical shaft STL also reopened successfully. Browser acceptance checked the downloaded byte payloads, current revision headers, round-trip validation headers, and STEP signature; the kernel reopen itself runs server-side before the response is published.

## Validation and regression results

- Full backend suite: **373 passed, 1 skipped** in 415.24 seconds.
- Focused CAD/API/edit regression group: **96 passed** in 138.42 seconds.
- Updated all-family CAD validation endpoint test: **1 passed** in 23.15 seconds. It checks finite bounds and one solid per gear/EV component, plus four solids for mechanical fasteners.
- The same all-family endpoint test passed again after adding the fixed EV registry comparison (**1 passed** in 17.74 seconds).
- Frontend contract suite: **27 passed, 0 failed**.
- Production Next.js build: **passed**; compiled and generated all seven static routes.
- Production browser acceptance: **passed** in headless Chrome with SwiftShader and isolated project/artifact data. It exercised reviewed project creation, gear and mechanical edits, mechanical isolation and visibility restore, EV editing, STEP/STL downloads across all families, and mechanical/EV reload validation. No uncaught page exceptions occurred. In-flight old-revision geometry requests returned expected HTTP 409 responses and were discarded.
- `git diff --check`: passed (Git reports its standard LF-to-CRLF working-copy notices for Python files).

The full suite used an isolated pytest `--basetemp` because the repository's pre-existing `services/api/pytest_temp` directory cannot be enumerated or removed under the current Windows permissions. Pytest also emitted a cache-write permission warning for `.pytest_cache`; neither affected test execution. The separate all-family validation test was rerun after the endpoint's final membership/count checks were added.

## Browser evidence

Machine-readable acceptance results and screenshots are under [Prompt 4 browser evidence](evidence/prompt4-of-7/). The final successful run is linked below; paths in the JSON are absolute to the test workspace.

- [Mechanical parameter preview](evidence/prompt4-of-7/2026-12-13T09-49-53-224Z/mechanical-edit-preview.png)
- [Mechanical regenerated assembly](evidence/prompt4-of-7/2026-12-13T09-49-53-224Z/mechanical-regenerated-model.png)
- [Mechanical edited component panel](evidence/prompt4-of-7/2026-12-13T09-49-53-224Z/mechanical-edited.png)
- [EV revision 3 geometry](evidence/prompt4-of-7/2026-12-13T09-49-53-224Z/electric_vehicle-edited.png)
- [Acceptance data](evidence/prompt4-of-7/2026-12-13T09-49-53-224Z/acceptance.json)

The browser runner is [browser-prompt4-workflow.mjs](../scripts/browser-prompt4-workflow.mjs).

## Known limitations

- Mechanical assembly constraints describe nominal placement and alignment evidence; there is no general-purpose mate solver or independent rigid-body transform tree. Mechanical components are generated in world coordinates.
- An STL is a combined triangulated mesh and cannot preserve component identities or a browsable assembly tree. STEP round-trip validation confirms solid count and envelope; it does not claim cross-CAD-app fidelity of every assembly label or hierarchy.
- Spur gear teeth use the existing sampled involute geometry and simplified radial root connection. The workflow does not certify tooth contact, interference, fatigue, strength, tolerances, thermal performance, or manufacturing readiness.
- EV solids remain conceptual packaging envelopes. No crashworthiness, structural, range, dynamics, safety, or manufacturing validation is added.
- OCCT solid validity and geometric placement checks do not establish bearing fit, bolted-joint preload, fatigue, FEA, or physical safety.

## Files changed

- `services/api/aeropkmech/cad_engine.py`
- `services/api/aeropkmech/main.py`
- `services/api/aeropkmech/mechanical.py`
- `services/api/aeropkmech/modifications.py`
- `public/app.js`
- `services/api/tests/test_api.py`
- `services/api/tests/test_interactive_modification.py`
- `services/api/tests/test_mechanical.py`
- `services/api/tests/test_prompt2.py`
- `tests/frontend-contract.test.mjs`
- `scripts/browser-prompt4-workflow.mjs`
- `docs/evidence/prompt4-of-7/`

Pre-existing edits to `apps/web/next-env.d.ts`, user project JSON files, and `docs/model-strategy-review.md` were kept separate from this implementation.

## Git delivery

- Implementation commit: `726087f27d5becbff4582aec270a88e88ccd6da3` (`Implement CAD assembly integrity and export validation`).
- Final stable EV ID hardening commit: `9f800334cfda27e69ecb18b2310931a948febcee` (`Validate EV CAD against stable component IDs`).
- `git push origin main` succeeded. After the final CAD code commit, `git ls-remote origin refs/heads/main` returned the same SHA as local HEAD (`9f800334cfda27e69ecb18b2310931a948febcee`). The report metadata commit follows that verified code commit.
