# Prompt 5/7 implementation report: Engineering intelligence, verification, materials and BOM

**Project:** AEROLITH  
**Starting revision:** `cca9881255d7c4d51e4b121876b387cbe4ba202b`  
**Implementation date:** 2026-12-13  
**Scope:** Prompt 5/7

## Summary

Prompt 5 adds a normalized, revision-bound project BOM and an engineering summary API across spur gear, mechanical assembly and EV projects. Calculation inputs now retain source labels, SI values, load-case IDs and assigned material IDs. Missing material and bearing data remain unknown; unconfigured EV prices are not inserted into estimates. The Studio exposes the unified BOM and labels estimates with unpriced lines. PDF reports include calculation method references, verification outcomes, BOM identity/material/mass, cost assumptions and missing-price notes.

This work improves evidence and interfaces around the existing engines. It does not establish that any generated design is safe, standards-compliant or ready to manufacture.

## Existing calculation methods and numerical checks

The existing Pint-backed spur-gear method remains the source of gear geometry and static Lewis results. The method uses `F_t = 2000 T / d`, `F_r = F_t tan(alpha)` and the 20-degree full-depth Shigley Table 14-2 form-factor interpolation. Lewis inputs now reject non-finite or physically invalid values rather than returning a plausible zero. Material assignment at component level is honored; pinion and gear yield margins use their respective material properties, and contact compliance uses both assigned elastic property sets.

Independent regression values for the baseline `18/54` tooth, `m=2 mm`, `b=12 mm`, `T=8 N·m` case:

| Quantity | Reference calculation | Result |
| --- | --- | ---: |
| Pinion pitch diameter | `m z₁` | 36 mm |
| Tangential tooth load | `2000 × 8 / 36` | 444.444 N |
| Lewis form factor, 18 teeth | Shigley Table 14-2 | 0.309 |
| Pinion Lewis stress | `444.444 / (12 × 2 × 0.309)` | 59.930 MPa |
| Lewis form factor, 54 teeth | Linear interpolation, 50–60 teeth | 0.4142 |
| Gear Lewis stress | `444.444 / (12 × 2 × 0.4142)` | 44.709 MPa |

The existing mechanical hand case checks the shaft torsional stress at **12.8947 MPa** for `T=35 N·m`, `d=24 mm`. Its bearing-life check now supplies `C=14 kN` explicitly in test setup; the application default no longer silently assigns that bearing rating. Bearing life uses the ISO 281 basic ball-bearing relation, `L10 = (C/P)^3` million revolutions and `L10h = L10 × 10^6 / (60 n)`, under the stated two-support radial-load model.

Reference applicability and prior checks are recorded in [engineering-reference-validation.md](engineering-reference-validation.md). These simplified Lewis and beam calculations are preliminary models; they are not full AGMA/ISO gear-life, fatigue, FEA, or certification analyses.

## Material data and provenance

The existing catalog remains in place. Entries carry density, elastic modulus, Poisson ratio, yield and ultimate strength where present, optional shear/thermal fields, property status, source text, cost provenance and missing-data notes. Catalog references include Shigley tables and ASM/MatWeb sources (depending on alloy). The application preserves each entry's stated provenance and does not treat user custom-material values as certified supplier data.

Gear calculations honor per-component material IDs before the project-level assignment. An assigned gear material can change the yield safety-factor check. Unassigned gear materials do not receive an implicit 1045 steel assignment. Mechanical assemblies retain their explicit example assignment to normalized AISI 1045 steel, now called out in the design assumptions. Material properties and source labels are also included in calculation inputs where used.

Catalog limitations remain: source statements are not linked to individual datasheet revisions or purchase certificates; heat treatment, surface condition and product form affect allowables; hardness-based fatigue/contact allowables are not established. Custom materials have no default price; a custom price must be entered explicitly. Missing required allowables stay UNKNOWN.

## Verification and load cases

Assessment records now include revision, component, load-case ID/conditions and material ID. Calculation results include revision, calculation method/formula/reference, input values with units and source, SI conversions, material IDs and a nominal-static (or EV cruise) load-case ID.

The revision-checked `POST /api/v1/project/material` endpoint supports either a project material or a component-specific material ID for gear/mechanical components. The end-to-end browser case assigned AISI 1045 (310 MPa catalog yield) to the pinion and changed torque from 8 to 60 N·m. Its calculated Lewis static SF changed from approximately **5.17 (PASS)** to **0.69 (FAIL)** against the app's declared 1.50 screening threshold. Before assignment, the yield check was **UNKNOWN**. Mechanical assessments report UNKNOWN for missing bearing ratings, key allowables, coupling fastener rating/preload, and mounting-fastener grade/preload. They remain PARTIAL when fatigue/FEA checks are unsupported.

The 120 MPa coupling bolt shear value remains an explicitly labelled illustrative assumption for a theoretical capacity quantity. It is not used to grant a PASS and is not presented as a sourced bolt allowable or verified coupling rating. The derived shear-modulus relation `G=E/[2(1+nu)]` is identified as an isotropic linear-elastic assumption.

EV assessment remains conceptual: the supported envelope and simplified cruise calculations do not verify crashworthiness, range in service, thermal safety, regulatory compliance or vehicle structural adequacy.

## Unified BOM and costing

`GET /api/v1/project/bom` returns a stable schema with project/family/revision, stable item IDs, source component IDs/references, quantities, material state, mass state and unresolved items. An optional `expected_revision` returns HTTP 409 when it does not match the active saved revision.

| Family | Browser/API BOM evidence | Quantity and material treatment |
| --- | --- | --- |
| Spur gear pair | 2 items, `gear:pinion` and `gear:gear` | One each; mass unknown without assigned density/material; assigned-material mass is explicitly an approximate root-cylinder model. |
| Mechanical assembly | 6 items | Actual canonical component IDs; fastener set aggregates to quantity 4; simplified envelope masses are marked approximate; hardware and insert pricing is incomplete. |
| Electric vehicle | 16 aggregated items from the 31 generated geometry IDs | Repeated tires/rims/hubs/suspension links/brake discs aggregate by type with source IDs retained; mass and material remain unknown. |

`GET /api/v1/project/engineering-summary` returns calculations, assessment, assigned materials, BOM, cost and assumptions for one revision. Existing family-specific artifact routes remain intact.

Cost estimates are denominated in INR because the configured material/shop rate inputs are INR-based; unsupported currency requests are rejected. Gear and mechanical material rates are identified as catalog illustrative estimates or user-entered values. Catalog/custom price dates are not asserted when no dated source exists. Purchased components without a configured override are excluded from the known-cost subtotal and listed in `missing_prices`. The EV path now contains no unconfigured battery, e-axle, chassis or wheel supplier-price assumptions; only explicit user-entered overrides contribute. `estimate_status` distinguishes COMPLETE from PARTIAL, and reports/UI say the estimate is not a supplier quote.

## Reports and Studio

`GET /api/v1/report.pdf` now checks the saved revision again before publishing. PDF outputs include calculation inputs/requirements, calculation methods and references, assessment checks, BOM quantities/material/mass state, cost assumptions and missing prices. The EV report identifies conceptual unknowns. A browser-generated EV PDF returned `%PDF-1.4` and the same revision as the active project.

The Studio has a project-wide BOM panel. Rows show part quantities by default; component identity, material, mass confidence and source reference are available in expandable details. Assessment and cost views distinguish UNKNOWN/partial information.

## Validation evidence

The focused Prompt 5 suite covers all family BOM shapes, quantities and provenance, explicit missing-price treatment, material-dependent state change, stale revision conflict, and summary revision consistency. Its latest result was **13 passed**. The existing mechanical/model-API/Prompt 3 regression group passed **63 tests**.

The focused Prompt 5/BOM integration run passed **47 tests with 1 skipped**. The frontend contract suite passed **28/28**, and the production Next build completed successfully on Next.js 16.4.6.

A broad all-backend run reached **383 passed and 1 skipped**, but did not complete cleanly in this shared Windows environment: an existing CadQuery gear-edit test triggered a native OCCT access violation, and later test-temp setup reported Windows insufficient-resource errors. The dedicated engineering, BOM, mechanical and Prompt 5 suites remained green.

Browser acceptance evidence and screenshots:

- [Gear UNKNOWN assessment](evidence/prompt5-of-7/2026-12-13T14-44-53-116Z/gear-unknown-assessment.png)
- [Gear material/torque recalculation](evidence/prompt5-of-7/2026-12-13T14-44-53-116Z/gear-recalculated-revision.png)
- [Mechanical BOM and cost](evidence/prompt5-of-7/2026-12-13T14-44-53-116Z/mechanical_assembly-bom-cost.png)
- [EV BOM and cost](evidence/prompt5-of-7/2026-12-13T14-44-53-116Z/electric_vehicle-bom-cost.png)
- [Browser acceptance JSON](evidence/prompt5-of-7/2026-12-13T14-44-53-116Z/acceptance.json)

The browser run verified that a component-specific gear material assignment enabled the supported yield check, the assessment changed PASS→FAIL after the torque edit, UNKNOWN appeared before assignment, mechanical BOM quantity aggregation and partial pricing were visible, EV rows aggregated to 16 with unknown mass/prices, PDF revision was current, and both family projects retained their revisions after reload.
The acceptance runner rebuilds the Next.js production app with the isolated browser-test API origin, preventing stale rewrite configuration from targeting the default port.

## Remaining limitations

- Lewis bending is an educational static single-tooth estimate; dynamic/fatigue rating, tooth-root stress concentration, contact fatigue allowables and full ISO/AGMA rating remain unsupported.
- The mechanical assembly is a simplified envelope. Bearing life requires a user-provided bearing rating and load model; joint preload, fastener grade, key material/allowables, coupling validation, fatigue and FEA remain unresolved.
- The 5000-hour L10 and L/1000 deflection thresholds are explicit project screening targets/rules of thumb, not universal ISO acceptance limits. Static bearing safety remains UNKNOWN until an application-specific criterion is defined.
- Analytic BOM mass is approximate and excludes CAD-level removed material, teeth, fillets, inserts and fastener geometry as applicable. EV BOM dimensions describe conceptual packaging geometry only.
- Cost uses configured/default illustrative process rates and catalog illustrative material prices. It is not an RFQ, quote or actual manufacturing cost; unknown purchases remain excluded from the subtotal.
- EV performance outputs depend on simplified assumptions and remain separate from a validated vehicle design.
- The CAD and assistant architecture from Prompts 1–4 was retained; this report does not claim broader physical validation.

## Delivery

Implementation commit: `61690ce1c286bac3c10dd296bc9bb77fe5197815`.

Pre-existing local modifications and untracked project fixtures were kept out of the Prompt 5 change set. Push verification is recorded in the delivery commit and will be confirmed against `origin/main`.
