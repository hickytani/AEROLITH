# AEROLITH Phase 1 Unseen-Input Benchmark Report

**Run UTC:** `2026-12-20T11:50:17.170073+00:00`
**Reference Cases:** `2/2` passed
**Unseen Scenarios:** `44/45` passed

## Category Breakdown

| Category | Passed | Total |
|---|---:|---:|
| gear | 10 | 10 |
| mechanical | 10 | 10 |
| ev | 10 | 10 |
| ambiguous | 5 | 5 |
| invalid | 5 | 5 |
| modification | 4 | 5 |

## Scenario Outcomes

| ID | Category | Expected | Result | Notes |
|---|---|---|---|---|
| GEAR-01 | gear | valid_project_and_cad | **PASS** | STEP solids=2, STL ok=True |
| GEAR-02 | gear | valid_project_and_cad | **PASS** | STEP solids=2, STL ok=True |
| GEAR-03 | gear | valid_project_lewis_unsupported_angle | **PASS** | STEP solids=2, STL ok=True |
| GEAR-04 | gear | valid_project_with_undercut_warning | **PASS** | STEP solids=2, STL ok=True |
| GEAR-05 | gear | valid_project_and_cad | **PASS** | STEP solids=2, STL ok=True |
| GEAR-06 | gear | valid_project_lewis_unsupported_z_lt_12 | **PASS** | STEP solids=2, STL ok=True |
| GEAR-07 | gear | valid_project_and_cad | **PASS** | STEP solids=2, STL ok=True |
| GEAR-08 | gear | valid_boundary_max_module | **PASS** | STEP solids=2, STL ok=True |
| GEAR-09 | gear | valid_project_and_cad | **PASS** | STEP solids=2, STL ok=True |
| GEAR-10 | gear | unsupported_scope_rejected | **PASS** | REJECTED_UNSUPPORTED |
| MECH-01 | mechanical | valid_project_and_cad | **PASS** | STEP solids=9, STL ok=True |
| MECH-02 | mechanical | valid_project_and_cad | **PASS** | STEP solids=9, STL ok=True |
| MECH-03 | mechanical | valid_project_and_cad | **PASS** | STEP solids=9, STL ok=True |
| MECH-04 | mechanical | valid_project_and_cad | **PASS** | STEP solids=9, STL ok=True |
| MECH-05 | mechanical | valid_project_high_stress_fails_with_recommendation | **PASS** | STEP solids=9, STL ok=True |
| MECH-06 | mechanical | valid_project_zero_radial_load | **PASS** | STEP solids=9, STL ok=True |
| MECH-07 | mechanical | valid_project_and_cad | **PASS** | STEP solids=9, STL ok=True |
| MECH-08 | mechanical | valid_project_unknown_bearing_l10 | **PASS** | STEP solids=9, STL ok=True |
| MECH-09 | mechanical | valid_project_and_cad | **PASS** | STEP solids=9, STL ok=True |
| MECH-10 | mechanical | unsupported_scope_rejected | **PASS** | REJECTED_UNSUPPORTED |
| EV-01 | ev | valid_project_and_cad | **PASS** | STEP solids=31, STL ok=True |
| EV-02 | ev | valid_project_and_cad | **PASS** | STEP solids=31, STL ok=True |
| EV-03 | ev | valid_project_and_cad | **PASS** | STEP solids=31, STL ok=True |
| EV-04 | ev | valid_project_and_cad | **PASS** | STEP solids=31, STL ok=True |
| EV-05 | ev | valid_project_and_cad | **PASS** | STEP solids=31, STL ok=True |
| EV-06 | ev | valid_project_and_cad | **PASS** | STEP solids=31, STL ok=True |
| EV-07 | ev | valid_project_and_cad | **PASS** | STEP solids=31, STL ok=True |
| EV-08 | ev | valid_project_and_cad | **PASS** | STEP solids=31, STL ok=True |
| EV-09 | ev | valid_project_and_cad | **PASS** | STEP solids=31, STL ok=True |
| EV-10 | ev | partial_with_unsupported_requests_blocked | **PASS** | PARTIAL_UNSUPPORTED |
| AMB-01 | ambiguous | incomplete_clarification_required | **PASS** | CLARIFICATION_OR_REJECTED |
| AMB-02 | ambiguous | unsupported_or_incomplete | **PASS** | CLARIFICATION_OR_REJECTED |
| AMB-03 | ambiguous | incomplete_clarification_required | **PASS** | CLARIFICATION_OR_REJECTED |
| AMB-04 | ambiguous | incomplete_clarification_required | **PASS** | CLARIFICATION_OR_REJECTED |
| AMB-05 | ambiguous | contradiction_rejected | **PASS** | CLARIFICATION_OR_REJECTED |
| INV-01 | invalid | invalid_rejected | **PASS** | INVALID_REJECTED |
| INV-02 | invalid | invalid_rejected | **PASS** | INVALID_REJECTED |
| INV-03 | invalid | invalid_rejected | **PASS** | INVALID_REJECTED |
| INV-04 | invalid | invalid_rejected | **PASS** | INVALID_REJECTED |
| INV-05 | invalid | invalid_rejected | **PASS** | INVALID_REJECTED |
| MOD-01 | modification | revision_and_cad_regenerated | **PASS** | PASS |
| MOD-02 | modification | assessment_and_recommendation_updated | **PASS** | PASS |
| MOD-03 | modification | mechanical_edit_and_restore_verified | **FAIL** | ValueError: "MechanicalDesign" object has no field "parameter_quantities" |
| MOD-04 | modification | ev_edit_and_solids_regenerated | **PASS** | PASS |
| MOD-05 | modification | stale_revision_rejected_409 | **PASS** | PASS |
