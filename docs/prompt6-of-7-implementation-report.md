# Prompt 6/7 implementation report

## Delivered

- Added one current-revision drawing route for spur gears, mechanical assemblies, and EV packaging. Gear dimensions are calculated from the gear inputs; mechanical orthographic views and envelope dimensions are projected from generated CadQuery/Open CASCADE bounds. EV output is explicitly conceptual. The mechanical drawing labels CAD envelopes and dimensions as reference-only. None of the drawings claim standards compliance or manufacturing readiness.
- Added revision-checked assembly exports, component STEP export for all supported families, and a single downloadable ZIP with assembly STEP/STL, per-component STL, drawing PDF, BOM, saved project JSON, and a manifest. STEP and STL files are reopened with Open CASCADE and checked for valid/non-empty geometry, solid or triangular-face counts, and bounds within 1 mm. A current-revision check and artifact publication are protected by the project write lock.
- Added revision-aware export links, component export controls, checksum/revision verification, and visible success/failure status in Studio. Windows-first local setup and native CadQuery/OCCT constraints are documented in the README and API reference.
- Added regression checks for the gear and shaft reference values, stale drawing requests (before and during generation), geometry round trips, ZIP manifest contents, and drawing metadata.

## Verification

Environment: Windows, CPython 3.12, local CadQuery/Open CASCADE and Chromium. No hosted service or paid API was used.

- Full backend: **395 passed, 1 skipped**, `docs/evidence/prompt6-of-7/2026-12-13T15-49-40-096Z/backend-full-suite.log`. The project, artifacts, and pytest temporary state were isolated; checked-in learning datasets remained available read-only to the tests. No native OCCT crash occurred in this run.
- Focused drawing/export/persistence tests: **39 passed** after adding the during-generation stale-revision regression.
- Frontend contracts: **29 passed**.
- Production Next.js build: passed.
- Browser acceptance: gear, mechanical assembly, and EV projects were opened/reloaded in the production Studio against an isolated API. All component meshes loaded for the active revision. For each family, a revision-bound PDF, ZIP package, and standalone component STEP were generated; stale drawing requests returned HTTP 409. All three projects and retained deliverables survived an API server restart.
- Each generated drawing PDF was structurally checked: valid header, cross-reference offset resolving to the xref table, EOF marker, and one page object. The per-artifact result is recorded in the acceptance JSON.
- Numerical references: 18/54 teeth, module 2 mm, face 12 mm, 8 N·m produced tangential force **444.444444 N**, pinion Lewis bending stress **59.930481 MPa**, gear Lewis bending stress **44.709122 MPa**. The 35 N·m / 24 mm shaft reference produced **12.8945 MPa**. These checks reproduce the simplified reference equations; they do not establish safety.
- Browser run, machine-readable checks, screenshots, PDFs, ZIPs, standalone STEP files, and package inspection are under `docs/evidence/prompt6-of-7/2026-12-13T16-07-57-172Z/`. The acceptance JSON records project/revision IDs, artifact paths, byte sizes, checksums, and outcomes. ZIP inspection records each STEP solid count and each STL triangular-face count and bounds.

Measured package results:

| Family | Revision | ZIP bytes | Components | Assembly STEP solids | Assembly STL triangles | Result |
|---|---:|---:|---:|---:|---:|---|
| Spur gear pair | 2 | 844,382 | 2 | 2 | 20,144 | PASSED |
| Mechanical assembly | 3 | 320,267 | 6 | 9 | 12,492 | PASSED |
| Electric vehicle | 4 | 413,400 | 31 | 31 | 15,634 | PASSED |

Individual component STL meshes, including repeated fastener solids, are also reopened and measured; detailed per-file dimensions and triangle/solid counts are in `acceptance.json`.

## Known limitations

- Mechanical drawings use bounding rectangles, not component silhouettes or manufacturing detail. Gear drawings show reference circles and an axial envelope rather than a cutter-generated tooth drawing. EV drawings and solids are conceptual packaging envelopes only.
- Deliverables ZIPs include per-component STL, not per-component STEP; individual component STEP remains available from the revision-locked API and Studio component selector.
- No DXF, GD&T, tolerance stack, material certification, production suitability, or standards-compliance claim is provided.
- Project persistence and write coordination remain local, single-process/single-writer; this change does not add multi-process or multi-user coordination. The Windows installation path was exercised in this repository environment, not certified on a pristine Windows machine.

## Git delivery

Implementation commit: `3918b1d3a1220023347f2b4d006d05ed4b60e134`. The report records this implementation commit; the report update is committed separately so the implementation hash remains independently identifiable.
