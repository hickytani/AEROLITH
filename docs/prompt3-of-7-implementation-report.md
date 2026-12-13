# Prompt 3/7 — End-to-End Engineering Design Workflow

**Implementation date:** 2026-12-13
**Status:** Implemented and validated
**Scope:** Natural-language project creation, review before generation, family-specific project initialization, revision-bound assistant edits, project switching, and stale geometry handling.

## Executive summary

The design workflow now starts from a named project and one of the registered design families. A deterministic interpreter prepares a proposal; the user can inspect its values, evidence, assumptions, limitations, missing inputs, conflicts, validation issues, and unsupported scope before project creation. Mechanical, spur-gear, and electric-vehicle projects use their existing generators and can be reopened from the Studio project switcher.

Assistant edits remain proposals tied to the active project revision. Rejecting a proposal leaves the project unchanged. Confirming it commits through the existing revision-conditional API and regenerates project geometry and calculations. Stale geometry responses are revision checked, and superseded fetch cancellation no longer becomes a user-facing mesh failure.

## Delivered changes

- Added the `/designs/new` workflow with registered family selection, a user-supplied project ID, deterministic interpretation, evidence and assumption review, and explicit create actions.
- Added missing-field clarification and create-readiness checks. Missing or invalid required values, conflicts, and unsupported requests block reviewed creation. Family defaults require a separate, explicit action.
- Created named projects before applying family-specific requirements through the existing gear, mechanical assembly, and EV APIs. Added a duplicate-ID guard so an existing saved project cannot be overwritten.
- Added concise family-specific prompt hints and AEROLITH product metadata and icon.
- Constrained EV assistant edits to allowlisted, revision-bound parameter proposals and exposed affected components/dependencies. Confirmation updates the project; rejection preserves its revision.
- Made project switching clear stale selection/geometry state, bind project and artifact responses to the active project revision, and abort superseded mesh fetches. Restored the gear component controls before accessing them when switching back from mechanical or EV views.
- Updated project-family registry wording and added backend and frontend regression coverage.

## Workflow behavior

1. The user names a project, selects a registered family, and describes one supported design.
2. Interpretation creates a review proposal only. It does not write a project.
3. The review identifies user-provided values and evidence, derived values, assumptions, limitations, missing fields, conflicts, validation errors, and unsupported scope.
4. Creation is enabled only when the proposal is ready. The user can instead explicitly initialize documented family defaults.
5. The user confirms later assistant edits through the existing revision-conditional path. The model does not execute tools or directly mutate design state.

## Validation record

| Check | Result |
|---|---|
| Full backend suite, isolated data/artifact directories | **367 passed, 1 skipped** in 377.36 s |
| Frontend contract suite | **26 passed, 0 failed** |
| Next.js production build | **Passed**; static routes include `/designs/new` and `/icon.svg` |
| Production browser acceptance | **Passed**; Chrome headless with SwiftShader, isolated API and data directory |
| Browser page exceptions | **0** |

The full-suite run initially collided with the repository's existing `integ_test_mech_01` project file after the new duplicate-ID guard was added. The legacy test now uses a unique generated ID; the passing full-suite run used `artifacts/prompt3-full-suite-data` and `artifacts/prompt3-full-suite-artifacts`, leaving user project files isolated.

### Browser acceptance details

The production browser walkthrough completed the following flows:

- Gear request without speed displayed a clarification and did not create a project. Adding speed enabled a review and named project creation; two component meshes loaded.
- Gear assistant proposal was rejected with revision unchanged, then accepted with revision advancing from 2 to 3 and module changing from 2.0 mm to 2.5 mm. Revision 3 geometry loaded.
- Mechanical assembly review and creation produced six component meshes.
- EV review and creation produced 31 component meshes. Rejecting a wheelbase proposal preserved revision 2; confirming it advanced to revision 3 and set wheelbase to 2600 mm. Reload preserved that value.
- Explicit validated-default creation initialized a revision 1 mechanical assembly project.
- Sequential EV-to-gear project switching left the gear project active, with both gear meshes loaded and no stale project UI errors.
- The AEROLITH favicon route returned HTTP 200.

During EV revision regeneration, the API returned **2 expected HTTP 409 responses** for requests still asking for revision 2 after revision 3 had been committed. Those responses are the API's stale-revision guard. The browser completed with revision 3 geometry loaded and no uncaught page exceptions.

The acceptance harness is [browser-prompt3-workflow.mjs](../scripts/browser-prompt3-workflow.mjs). Its full machine-readable run output is under the ignored `artifacts/prompt3-browser-2026-12-13T02-15-34-400Z/acceptance.json` path in this workspace.

## Screenshots

- [Gear requirement review](evidence/prompt3-of-7/gear-requirement-review.png)
- [Revision-bound assistant proposal](evidence/prompt3-of-7/assistant-edit-proposal.png)
- [EV edit and regenerated geometry](evidence/prompt3-of-7/electric-vehicle-edited.png)
- [Explicit validated defaults](evidence/prompt3-of-7/validated-defaults-studio.png)
- [Final project switch with loaded gear meshes](evidence/prompt3-of-7/project-switch-final.png)

Screenshots were inspected at full resolution. The final gear view shows the two rendered gears and revision 3; the EV view shows the 2600 mm wheelbase and loaded 31-component conceptual assembly.

## Limits and interpretation

- The interpreter is deterministic; the UI clearly states that no language model is connected. This workflow does not establish LLM quality or engineering correctness.
- EV geometry is conceptual packaging CAD. A 300 km value remains a target; this workflow does not establish range, crashworthiness, structural strength, safety, or manufacturing readiness.
- Spur-gear geometry and calculations remain bounded by the existing model limitations; they do not establish fatigue life, tooth contact, interference, thermal behavior, or standards compliance.
- Small transient 409 responses can appear in browser network logs when a revision changes while older geometry requests are in flight. The stale results are rejected and the current revision is loaded.

## Files changed for this implementation

`apps/web/app/`, `public/app.js`, `public/mesh-loader.js`, `services/api/aeropkmech/`, `services/api/tests/`, `tests/frontend-contract.test.mjs`, `scripts/browser-prompt3-workflow.mjs`, and this report with its screenshots. Existing unrelated modified project fixtures and the prior `docs/model-strategy-review.md` were not included in this implementation's intended commit.
