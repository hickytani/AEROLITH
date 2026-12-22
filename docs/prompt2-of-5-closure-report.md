# AEROLITH Prompt 2/5 Closure Report

**Assessment date:** 2026-12-22  
**Starting revision:** `d83f39aa2628744db22632a059153e669b3232f3`  
**Budget:** ₹0; all implementation, calculation and evidence runs were local.

## Closure delivered

The keyed hub, spacer collar, catalogue, accessory insertion, BOM/export integration and existing Prompt 2 coverage remain in place. This closure adds persistent, typed relationship declarations; bounded reference diagnostics; a dependent shaft edit preview and approved apply flow; traceable key and combined shaft stress endpoints; Studio controls; and independent reference/regression coverage.

### Persistent assembly relationships

`MechanicalDesign.relationships` stores relationship IDs, kind, component IDs, reference data, interface diameters, expected axial offset and tolerance. The API supports:

| Relationship | Inputs and check | Diagnostic |
|---|---|---|
| Fixed | Declared reference points coincide within tolerance and declared axes are parallel | Point error and axis-parallel result |
| Coaxial | Nonzero declared axes are parallel; radial axis error and optional interface diameter difference satisfy tolerance | Axis parallelism, radial error and diameter difference |
| Axial offset | Declared axes are parallel and projected signed point separation matches requested offset | Axis parallelism, radial error and signed offset |
| Face alignment | Declared face points coincide and normals oppose | Face gap and normal dot product |

Reference vectors must be finite and have nonzero length where normalization is required. The relationship endpoint rejects unknown component IDs and invalid reference data. A diagnostic describes only the declared datums: there is no automatic CAD face detection, transform inference, or general-purpose solver. A nominal bore check alone is not reported as physical alignment.

### Dependency-aware shaft edit

`POST /api/v1/project/shaft-edit/preview` reports the proposed shaft diameter, affected shaft/bearing/coupling/accessory instances, stored shaft relationships, interface clearances, and outputs to regenerate. Bearings and coupling use generated bores of proposed shaft diameter + 0.1 mm. Inserted catalog bores are fixed stored parameters and must meet that clearance. Existing component-edit previews for shaft diameter now include the same dependency diagnostics and mark incompatible edits invalid.

`POST /api/v1/project/shaft-edit/apply` requires `approved: true` and the preview revision. The existing component-edit Apply action is also an explicit approval and now rechecks dependent interfaces server-side. Both paths reject incompatible interfaces without mutation. The established `/project/mechanical` PATCH remains compatible for existing API clients and also rejects incompatible dependent bores before applying. On approval, workflows regenerate candidate CAD and assembly evidence, advance exactly one revision, keep accessories and relationship records, and expose the new BOM and calculation state at the new revision. Old-revision exports receive 409.

Independent API scenarios demonstrate an accepted edit from 24.0 to 24.05 mm with an inserted collar, then reject 24.2 mm against the same 24.2 mm collar bore because 24.3 mm is required. The current revision stays unchanged on rejection. Browser acceptance applies 24.0 to 24.1 mm and reaches revision 5 after separately persisting the relationship.

### Engineering calculations and material traceability

`POST /api/v1/project/calculations/key-stress` accepts actual entered torque, shaft diameter, key width, key height and engagement length. It computes tangential force, key shear, key bearing and safety factors using traceable material yield/shear allowables. The entered geometry makes this more than the existing proportional-key estimate. Missing material or missing allowable provenance yields `UNKNOWN`, never a pass.

`GET /api/v1/project/calculations/combined-shaft` exposes nominal and local combined bending/torsion results. Its optional scalar `stress_concentration_factor` (`Kt`, default 1, allowed 1–10) supplies a conservative screening extension on the nominal stresses. Result payloads include formulas, inputs, units, assumptions, assessment state, material source and property confidence. An assumed Kt is not a shoulder/keyseat-specific concentration solution.

Independent hand calculations use the existing simple-support, centered radial load, steady torque and solid circular shaft assumptions. For the default 24 mm shaft, 35 N·m torque, 650 N radial load and 121 mm support span, references are:

| Quantity | Independent reference |
|---|---:|
| Key tangential force, 8 × 6 × 27.2 mm key | 2,916.6667 N |
| Key shear stress | 13.403799 MPa |
| Key bearing stress | 35.743464 MPa |
| Shaft bending stress | 14.487889 MPa |
| Shaft torsional shear | 12.894498 MPa |
| Shaft von Mises, Kt = 1 | 26.621479 MPa |
| Shaft von Mises, Kt = 1.5 screening | 39.932219 MPa |

Built-in material records already carry source and property statuses. This closure added explicit `shear_yield_MPa` provenance, and custom materials now mark user-entered shear yield separately from missing data. Calculations report `verified-reference`, `user-provided`, `illustrative-estimate`, or `missing` confidence as stored. Material changes advance revision, recalculate from the newly assigned material and refresh BOM revision; no new material grade or property value was invented.

### Studio

The mechanical Studio can add a persistent shaft/coupling coaxial diagnostic from declared reference data, display relationship states and reasons, preview a shaft diameter change, review affected interfaces, and explicitly approve a compatible change. It shows what the backend will regenerate. It exposes key shear/bearing and shaft combined stress, Kt input, assumptions, material source and confidence. The controls call the actual API operations.

## Validation and evidence

| Validation | Result |
|---|---|
| Prompt 2 closure + original Prompt 2 tests + four compatibility failures rechecked | 83 passed in 423.47 seconds; after final axis normalization, closure tests passed 19/19 |
| Existing Prompt 2 advanced + API tests | Included in the same focused command (44 advanced scenarios plus existing Prompt 2 tests) |
| Prompt 1 regression | 45/45 scenarios and 2/2 independent references passed. Machine outputs: `docs/evidence/prompt2-of-5-closure/prompt1-regression/` |
| Frontend contracts | 31 passed |
| Next.js production build | Passed |
| Full backend suite | 466 passed, 1 skipped in 1046.99 seconds, before the final axis-vector normalization; the final closure suite passed 19/19 after that isolated change |
| Focused Chrome acceptance | Passed Studio relationship storage, dependency preview, explicit approval, revision 5 geometry refresh, calculation displays; 0 unexpected browser errors. Record and screenshots: `docs/evidence/prompt2-of-5-closure/browser/2026-12-22T17-19-27-087Z/` |
| STEP/STL geometry | Existing Prompt 2 tests reopen STEP/STL with OCCT. Closure tests check current-revision shaft STEP round-trip and reject stale revision export. Browser also checked current collar STEP/STL round trips. |

The browser evidence retains earlier failed harness attempts with their errors. Only the final run above is counted as passing. The benchmark reuses the retained Prompt 1 scenario suite and leaves prior Prompt 2 evidence untouched.

## Unsupported and unresolved

- Relationship references are explicitly declared by the user/API caller; the software does not discover geometric faces or solve unknown placements.
- Fixed reference checks validate the submitted datum coincidence/parallelism contract; they do not derive or persist a six-degree-of-freedom transform solution.
- There is no tolerance stack, contact/interference, load-transfer, key fit, bearing selection, joint preload, fatigue, FEA or service-life analysis.
- Kt is one scalar applied to nominal bending and torsion for screening. Exact concentration requires shoulder/keyseat radii and a validated geometry-specific factor, which the current project model does not contain.
- Key bearing allowable is represented with material yield strength under a stated nominal model; key and hub material pairing, hardness, local crushing criteria and validated standards are not modeled.
- Stress PASS/FAIL is a screening result only when the required, traceable allowables exist. Material assignment does not certify a supplier condition.
- Existing accessory placement remains local-frame and can overlap other parts; this closure does not turn the Studio into a general CAD solver.

## Reproduction

```powershell
$env:PYTHONPATH = 'services/api'
uv run --group dev pytest services/api/tests/test_prompt2_closure.py services/api/tests/test_prompt2_advanced.py services/api/tests/test_prompt2.py -q -p no:cacheprovider
node --test tests/frontend-contract.test.mjs
npm run build:web
uv run --group dev python -m benchmarks.run_benchmark --out docs/evidence/prompt2-of-5-closure/prompt1-regression
```

## Git and local data

The expected starting commit and remote were both `d83f39aa2628744db22632a059153e669b3232f3`. Closure source, tests, report and new closure evidence were committed and pushed as `062fea545fd873d4b1b860686fdcc6cb9ee88e2c`; local `HEAD` matched `origin/main` after push. The two pre-existing modified fixtures, other untracked local projects and unrelated prior evidence are preserved.
