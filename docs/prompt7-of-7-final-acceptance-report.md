# AEROLITH Prompt 7/7 — Final Acceptance Report

## Release

- Product version: `v0.3.0-beta.1`
- Release identifier: `aerolith-local-beta-2026-12`
- Starting revision: `2d756945e2f6f0368072d6094f8c6be62cd728d1`
- Implementation commit: pending final commit
- Acceptance evidence: `docs/evidence/prompt7-of-7/<run-id>/acceptance.json`

## Implemented

- Updated the product overview, Windows startup and shutdown path, local data backup/recovery steps, sample-project generation, beta scope and explicit engineering limitations.
- Added a non-overwriting sample project generator for all three registered families.
- Fixed reviewed mechanical project creation so the accepted source prompt is persisted alongside parsed requirements and provenance. Gear and EV reviewed creation paths already persisted their source prompt.
- Fixed gear component-edit previews so changed canonical inputs replace superseded source evidence and update provenance before validating the preview candidate. A production browser acceptance run exposed this defect for a reviewed face-width value; a regression test now covers the failure while asserting the active project remains unchanged.
- Added per-file SHA-256 checksums to the deliverables ZIP manifest. The acceptance runner and focused API test verify these bytes.
- Corrected stale Studio copy that called the shipped geometry “AI-powered” and described gear meshes as trapezoidal rather than the current sampled-involute implementation.
- Added a browser acceptance runner using a production Next.js server and isolated local API/data/artifact directories. It creates projects via the New Design review and commit UI, inspects geometry and calculation/assessment/BOM/cost endpoints, approves a revision-bound edit, exercises drawings and STEP/ZIP retrieval, checks server restart and project switching, persists an assistant proposal, and independently reopens packaged STEP/STL files with OCCT.

## Actual acceptance results

The machine-readable record and browser screenshots are the source of truth for project IDs, revisions, checks, errors, file sizes, checksums, and geometry results:

- Evidence directory: `docs/evidence/prompt7-of-7/2026-12-21T05-31-58-029Z/`
- Acceptance record: `acceptance.json` (3 families, revision 3 after edit; 9 retrieved artifacts; 7 screenshots)
- Restart persistence: EV project reopened at revision 3; pending gear assistant conversation with two turns restored
- Browser HTTP responses: 3 expected stale-revision `409` checks and 28 transient proxy `500` responses during the deliberately stopped API window; project and meshes recovered after restart; zero unexpected browser errors
- Independent artifact inspection: 6 STEP/STL files reopened and checked with OCCT
- Browser runner: `scripts/browser-prompt7-acceptance.mjs`
- Backend release regression: `services/api/tests/test_prompt7_release.py`

The runner asserts the Prompt 5 reference cases and all three family flows. If it fails, its `acceptance.json` retains the error evidence and the run is not reported as passing.

## Test and build runs

| Check | Result |
|---|---|
| Focused Prompt 7 + Prompt 6 deliverable tests | 7 passed in the earlier focused run |
| Frontend contract tests | 29 passed |
| Full backend suite | 404 passed, 1 skipped; 779.53 s |
| Production build | Passed (`npm run build:web`) |
| Production browser acceptance | All 3 family flows, revision edits, and restart/persistence checks completed |
| Independent artifact inspection | 6 STEP/STL files reopened successfully with OCCT |
| Windows install/startup/health | Current development environment only; fresh-machine certification not performed |

## Known limitations

- Gear drawings are reference sheets; mechanical drawings show projected CAD envelopes rather than detailed part silhouettes; EV drawings are conceptual packaging.
- EV range remains a target, not a calculated performance result. Vehicle safety, crashworthiness, strength, and production suitability are unsupported.
- Mechanical checks can be partial or unknown where material/bearing/joint allowables and fatigue/FEA evidence are missing. PASS applies only to its named check.
- Geometry validity does not establish manufacturing suitability. The deliverables ZIP includes per-component STL, not per-component STEP; individual component STEP export is available separately.
- Persistence is local and single-process/single-writer. No multi-process or multi-user guarantee is made.
- Optional local SLM output is advisory only; deterministic schema-validated calculations, verification, CAD and approval flows remain authoritative.

## Git delivery

The release implementation and acceptance evidence are committed on `main` and pushed to `origin/main`; the remote head is verified against the local head.
