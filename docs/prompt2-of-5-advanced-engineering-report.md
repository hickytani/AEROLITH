# AEROLITH Prompt 2/5 — Advanced Engineering and Parametric Parts

**Assessment date:** 2026-12-21

**Starting revision:** `601b522f2e17fb4c79b3c3b9df8dc47faa414b3c`

**Scope delivered:** typed catalog parts, mechanical project integration, nominal interface diagnostics, BOM/export integration, Studio insertion workflow and independent scenario tests.

## Result

The mechanical project now supports two additional real CadQuery/Open CASCADE parts: a keyed hub and a spacer collar. Both have typed millimetre parameter models, finite/range/cross-field validation, solid validation, bounds and actual component STEP/STL export. Projects can preview either part without mutation or insert it as a revisioned accessory. Insertion validates a nominal bore clearance against the project shaft, regenerates current assembly evidence, includes the part in the mechanical BOM and exposes it in the Studio component list and component exporter.

These are conceptual local-frame parts. The insertion path does not solve a transform or claim a physical mate. The interface endpoint performs narrowly named nominal diameter checks; it is not an assembly solver. Part structural adequacy, tolerances, key sizing, contact and manufacturing readiness remain unverified. Catalog engineering status is explicitly `UNKNOWN`.

## Capabilities

| Area | Implemented and exercised | Boundary |
|---|---|---|
| `keyed_hub` | Annular solid, through bore, axial keyseat, parameter schema and dimension checks | No standard key selection, key stress, torque rating or tolerance fit |
| `spacer_collar` | Annular solid and bore/outer/length validation | No thrust, wear or retention calculation |
| Component catalog | `GET /api/v1/component-catalog`, read-only `POST /api/v1/component-catalog/preview` | Catalog is limited to the two types above |
| Project insertion | `POST /api/v1/project/accessories`, expected revision, candidate validation, revision increment and assembly evidence regeneration | Added parts stay in their local frame and can overlap other geometry; no general placement solve |
| Interface diagnostics | `POST /api/v1/project/constraints/validate`: shaft/bearing, shaft/coupling, baseplate/fastener nominal clearance | No transform solving, tolerance stack, contact/interference or load checks; `can_resolve=false` |
| Export | Current-revision component STEP and STL endpoints validate OCCT round trips | Export proves exchange geometry, not function |
| BOM | Accessory type, local dimensions, material assignment and CAD-volume mass estimate when density is known | No accessory part number or price; estimated mass is not certified |
| Studio | Mechanical accessory insertion, visible revision status and component export selection | UI reports verification as unknown and mating as not performed |

Existing shafts, bearings, coupling, fasteners, gear calculations, material catalog and drawing systems were retained. This change did not add material property values or new material-source claims. Existing materials remain subject to their stored source and confidence metadata. No bearing catalog ratings were invented.

## Dependency and assessment behavior

The inserted part must declare a bore at least 0.1 mm larger than the current nominal shaft diameter. The API rejects insufficient clearance and reports the dimensional reason. Accepted insertion advances exactly one revision, regenerates assembly evidence and makes current-revision exports available. The previous revision remains subject to the existing stale-artifact behavior.

The new catalog parts do not have a strength model. Geometry validity therefore does not create a green engineering assessment. Their engineering state is `UNKNOWN`; nominal dimensional interface checks use `PASSED` or `FAILED` only for the stated clearance criterion. They do not claim the interface is physically aligned.

## Independent scenarios and regression

`services/api/tests/test_prompt2_advanced.py` contains **44 new parameterized scenarios**: 10 spacer volume/bounds variations, 10 invalid spacer inputs, 5 valid keyed-hub geometry variations, 5 invalid keyed-hub relationships, catalog preview valid/invalid cases, five valid/failed interface checks, four revisioned insertion/BOM cases, stale revision rejection, STEP/STL round trips, and an independently calculated shaft-torsion reference.

The shaft reference uses `16 T / (pi d^3)` with 35 N·m converted to 35,000 N·mm and d = 24 mm, giving **12.8944977 MPa**. Spacer reference volume is independently computed from the annulus equation `pi (Do² − Di²) L / 4`.

| Validation | Result |
|---|---|
| New Prompt 2 scenarios + existing Prompt 2 CAD/API tests | 61 passed |
| Frontend contract tests | 30 passed |
| Next.js production build | Passed |
| Prompt 1 unseen-input benchmark regression | 45/45 scenarios; 2/2 references. See machine results and representative STEP/STL files under `docs/evidence/prompt2-of-5/prompt1-regression/` |
| Full backend suite | 448 passed, 1 skipped in 902.98 seconds |
| Browser acceptance | Passed isolated mechanical project creation, 3D load, accessory insertion at revision 3, visible Studio row, and current-revision STEP/STL round trips; 0 unexpected browser errors. See `docs/evidence/prompt2-of-5/browser/2026-12-21T18-33-40-934Z/acceptance.json`. |

The 61-test run includes the 44 new scenarios and 17 existing Prompt 2 tests. Exports are independently reopened with the existing OCCT round-trip validator. The final browser run created a mechanical project in the Studio, inserted a spacer collar at revision 3, and saved screenshots of the requirement review and accessory list. Earlier browser attempts are retained with their harness/port failures recorded in their own acceptance files; they are superseded by the green final run and are not counted as passing evidence. The browser harness now accepts an evidence-directory override and a focused accessory mode.

## Defects found during validation

The first focused run exposed an assembly-evidence `NameError` because the accessory classification was referenced before assignment. That is fixed, and the combined focused Prompt 2 regression passed. The first run also compared an independently calculated full-precision annulus value against an API volume rounded to three decimal places; the test now uses the API’s documented display precision. Follow-up compatibility tests caught a fixture with a zero-clearance bore; the insertion endpoint now rejects that condition with an explicit message. Browser harness runs exposed a controlled-input project-ID helper that did not update React state, an API port collision between attempts, and catalog-only bookkeeping that omitted its revision. The harness fixes resolved those issues; the final focused catalog acceptance passed. Several failed/incomplete attempt records are retained and excluded from the final pass claim.

## Remaining gaps

This is a bounded extension to the local beta. It does not implement a generic component-instance transform graph, general-purpose constraint solver, face reference model, automatic accessory placement, gear/pulley/sprocket expansion, material-certified design checks, accessory strength or fatigue, bearing selection, joint preload/slip, manufacturing tolerances, or production drawings for the new parts. The current mechanical assembly’s core placements and pre-existing engineering estimates retain their Prompt 1 limitations.

## Reproduction

```powershell
$env:PYTHONPATH = 'services/api'
uv run --group dev pytest services/api/tests/test_prompt2_advanced.py services/api/tests/test_prompt2.py -q -p no:cacheprovider
node --test tests/frontend-contract.test.mjs
npm run build:web
uv run --group dev python -m benchmarks.run_benchmark --out docs/evidence/prompt2-of-5/prompt1-regression
```

## Git delivery

The implementation and evidence were committed as `d2473837bba88d9505ce4aa08c38bbee16cd3d4c` and pushed to `origin/main`. This delivery note is a follow-up report-only commit. The unrelated modified local project fixture JSON files remain unstaged and preserved.
