# AEROLITH — Prompt 2/7: Real Browser E2E Acceptance Report

**Date:** 2026-12-12  
**Workspace:** `C:\Users\prasu\Downloads\aeromech`  
**Repository:** `hickytani/AEROLITH`  
**Target URLs:** `http://127.0.0.1:3000` (Next.js 16.4.6) · `http://127.0.0.1:8000` (FastAPI + CadQuery / Open CASCADE)

---

## 1. Starting and Final Git Commits

- **Starting Commit (`HEAD` & `origin/main`):** `af5cc674cc5e66c0c038019ca720be0d3c641481` (`docs: Prompt 1/7 master project recovery and remaining work audit`)
- **Branch:** `main`
- **Modified / Added Files for Prompt 2/7:**
  - `public/app.js` (browser release-blocker fixes across `mechanical_assembly`, `electric_vehicle`, project switching, and viewport state reset)
  - `tests/frontend-contract.test.mjs` (added 2 regression tests covering the Prompt 2/7 UI fixes)
  - `docs/prompt2-of-7-browser-acceptance.md` (this acceptance report)
- **Final Commit:** Created on `main` immediately following verification of this report and pushed to `origin/main` (exact commit hash recorded in the Prompt 2/7 delivery summary and Git history).
- **Preserved Files:** Original fixtures (`data/projects/demo-gearbox.json`, `data/projects/integ_test_mech_01.json`, `data/projects/mech_api_fixture.json`, `data/projects/asst_confirm_test.json`, `data/projects/gear_costing_test.json`), `apps/web/next-env.d.ts`, active `data/project.json` (`demo-gearbox`, revision `10`), and `.local-models` artifacts were preserved. All temporary acceptance test projects (`accept-p2-*`) were cleaned up after testing.

---

## 2. Browser and Automation Method

- **Browser Engine:** Headless Google Chrome launched with isolated temporary user-data profile (`--headless=new --enable-webgl --use-angle=swiftshader --window-size=1440,960`) controlled directly over Chrome DevTools Protocol (CDP) WebSocket from a dedicated Node.js acceptance driver (`scratch/browser_p2_multidomain.mjs`).
- **Why CDP Directly:** The built-in desktop Chrome DevTools MCP bridge requires an already-attached interactive Chrome debugging session, which was unavailable (`BLOCKED` in Prompt 1/7). Using headless Chrome with `--use-angle=swiftshader` rendered genuine WebGL/Three.js `<canvas>` frames from live CadQuery STL meshes served by FastAPI without altering any user browser profile.
- **Run History:**
  - **Initial Verification Run (`task-7325`, 8/12 steps passed):** Identified 4 genuine browser release blockers (details in Section 12).
  - **Post-Fix Acceptance Run (`task-7367`, 12/12 steps passed):** Re-tested every flow on live `http://127.0.0.1:3000` and `http://127.0.0.1:8000` after fixing `public/app.js`.

---

## 3. Actual Visual Inspection

- **Completed:** **YES** — Screenshot PNG captures were inspected visually (via image inspection on rendered artifacts), verifying actual 3D WebGL CAD geometry, UI text hierarchy, badges, control states, error banners, and hover tooltips rather than relying solely on HTTP status codes or DOM text.

---

## 4. Screenshots / Evidence

Rendered Chrome screenshots saved in session artifact storage (`C:\Users\prasu\.gemini\antigravity\brain\8d5a1014-6048-458b-9988-a97d52ac7c7e\`):

| Artifact | Screen / State Observed |
|---|---|
| `p2_01_gear_initial.png` | `demo-gearbox` (`SPUR GEAR PAIR · SCHEMA 1.0`, `REVISION 10`): clean 2-gear 3D WebGL mesh, `3.00:1`, `72.0 mm`, `300 rpm`, `24.0 N·m`, `444.4 N`, `59.9 MPa`, `44.7 MPa`. |
| `p2_02_gear_rotated.png` | Post-orbit drag on `demo-gearbox` with live hover tooltip (`Driven gear [gear]`). |
| `p2_03_gear_zoomed.png` | Post-wheel zoom camera state (distinct PNG SHA-256 `d3b7fe74950b`). |
| `p2_04_gear_panned.png` | Post-right-drag pan camera state (distinct PNG SHA-256 `68b5b62f4fa3`). |
| `p2_05_mechanical_assembly.png` | Disposable `accept-p2-mech` (`MECHANICAL ASSEMBLY · SCHEMA 1.0`, `REVISION 01`): 6-component OCCT shaft/pillow-block/coupling/baseplate/fastener assembly, `11.64 SF`, `Span 121.0 mm`, zero console errors or stale tooltips. |
| `p2_06_electric_vehicle.png` | Disposable `accept-p2-ev` (`ELECTRIC VEHICLE · SCHEMA 1.0`, `REVISION 01`): 31-mesh EV packaging model rendered cleanly with zero error banners. |
| `p2_07_ev_exploded.png` | Disposable `accept-p2-ev` after clicking `EXPLODE`: visible Z/X/Y separation across body (`+Z`), battery pack (`-Z`), drivetrain, and 4 wheel/brake corners (`COLLAPSE` button active). |
| `p2_08_designs_new.png` | `/designs/new` initializer page displaying all 3 family cards; also revealed leftover `AeroPKmech` header brand and stale single-project notice text. |

---

## 5. Common UI Workflow Results

| Acceptance Check | Status | Observed Evidence |
|---|---|---|
| Application loads without blank screen or runtime crash | **PASS** | `http://127.0.0.1:3000` rendered full Studio workspace; `consoleErrors: []`, `pageErrors: []`. |
| Main workspace & project switcher (`demo-gearbox`) | **PASS** | `#project-switcher` populated and opened `demo-gearbox` at `REVISION 10`. |
| `+ New` project creation workflow across all 3 families | **PASS** | Created `accept-p2-mech` (`mechanical_assembly`), `accept-p2-ev` (`electric_vehicle`), and `accept-p2-gear` (`spur_gear_pair`); `#project-switcher` updated immediately to each newly created project. |
| Project switching state & chat isolation | **PASS** | Switching between `spur_gear_pair`, `mechanical_assembly`, and `electric_vehicle` cleared previous meshes, `#error` banners, hover tooltips, selection/isolation state, and prior AI chat turns (`chatCount=0` on reopened `accept-p2-mech`). |
| `/designs/new` page renders supported engineering families | **PASS** | Navigated to `/designs/new`; rendered all 3 family cards (`External spur gear pair`, `Concept electric vehicle packaging assembly`, `Parametric mechanical shaft & pillow-block assembly`). |
| `/designs/new` `"Initialize with validated defaults"` button click | **NOT TESTED** | Page visual render was verified (`p2_08_designs_new.png`); button action was not clicked directly because multi-project creation was executed via Studio `+ New`. |
| Browser reload preserves project, revision & chat history | **PASS** | Full page reload on `accept-p2-gear` (`REVISION 02`) restored `#project-switcher=accept-p2-gear`, `module=2.5`, `REVISION 02`, and `turns=6` conversation history. |
| Multi-route navigation (`Learn`, `Platform` pages interactive clicks) | **NOT TESTED** | Prompt 2/7 focused on `/`, `+ New`, and `/designs/new`; `/learn` and `/platform` live browser clicks remain for final sweep if needed. |

---

## 6. Spur Gear (`spur_gear_pair`) Acceptance Results

| Acceptance Check | Status | Observed Evidence |
|---|---|---|
| Open `demo-gearbox` & verify 3D CAD geometry renders | **PASS** | `2 COMPONENT MESHES · REVISION 10` (`pinion` and `gear`) rendered clearly in Three.js WebGL canvas (`p2_01_gear_initial.png`). |
| Inspect both gears, dimensions & calculated metrics | **PASS** | UI displayed `3.00:1`, `72.0 mm` center distance, `300 rpm`, `24.0 N·m`, `444.4 N`, Lewis bending stresses (`59.9 MPa` pinion, `44.7 MPa` gear). |
| Project ID & revision badge consistency | **PASS** | Header and stage metadata matched `demo-gearbox` / `REVISION 10`; creating disposable `accept-p2-gear` showed `REVISION 01` and advanced to `REVISION 02` after approved edit. |
| Export links (STEP / STL / PDF / BOM) visible in Studio | **NOT TESTED** | Visible on spur gear UI; binary file download/content inspection was outside Prompt 2/7's browser-UI scope (previously checked via API and scheduled for Prompt 3 end-to-end download validation). |

---

## 7. Mechanical Assembly (`mechanical_assembly`) Acceptance Results

| Acceptance Check | Status | Observed Evidence |
|---|---|---|
| Create & load disposable `mechanical_assembly` (`accept-p2-mech`) | **PASS** | Initialized at `REVISION 01`, `MECHANICAL ASSEMBLY · SCHEMA 1.0`. After bug fix, zero crashes (`fill()` rendered cleanly). |
| Viewport renders real 6-part assembly geometry | **PASS** | `6 COMPONENT MESHES · REVISION 1` (`baseplate`, `fasteners`, `pillow_left`, `pillow_right`, `shaft`, `coupling`) visibly rendered in `p2_05_mechanical_assembly.png`. |
| Displays family-specific data (not stale gear data) | **PASS** | Showed `11.64 SF`, `Span 121.0 mm`, `SHAFT Ø25 mm · 40 N·m`, `Von Mises`, `Key shear`, `L10`, `Coupling`, shaft torsion/bending/twist/deflection, and 6 component toggles. Gear-only inputs and spur-gear export links were hidden. |
| Component visibility toggle & restore | **PASS** | Toggling `baseplate` eye button hid/restored the component cleanly. |
| Assistant contextual explanation for `mechanical_assembly` | **PASS** | Assistant explanation referenced `bearing_span_mm=121.0...` grounded in the loaded assembly. |

---

## 8. Electric Vehicle (`electric_vehicle`) Acceptance Results

| Acceptance Check | Status | Observed Evidence |
|---|---|---|
| Create & load disposable `electric_vehicle` (`accept-p2-ev`) | **PASS** | Loaded `ELECTRIC VEHICLE · SCHEMA 1.0`, `REVISION 01`, with `17` EV editor inputs and zero error banners (`errorBox: ""`). |
| Vehicle & subsystem geometry render in viewport | **PASS** | `31 COMPONENT MESHES · REVISION 1` rendered frame rails, crossmembers, body envelope, wheels, tires, hubs, suspension links, motor/inverter envelopes (`p2_06_electric_vehicle.png`). |
| Battery pack, brakes & corner components present | **PASS** | Confirmed `battery-pack-envelope` and all 4 `brake-disc-*` meshes present in scene and component list. |
| EV subsystem `EXPLODE` & `COLLAPSE` | **PASS** | Fixed hyphenated ID map; clicking `EXPLODE` visibly separated body, battery enclosure, drivetrain, and wheels (`p2_07_ev_exploded.png`), and `COLLAPSE` restored packaging. |
| Live EV parameter edit mutation via `#vehicle-apply` | **NOT TESTED** | All 17 editable EV fields rendered; end-to-end EV parameter mutation + assessment refresh in browser remains for Prompt 3/final sweep. |

---

## 9. Assistant Approval / Rejection Workflow Results (on disposable `accept-p2-gear`)

| Step | Status | Observed Evidence |
|---|---|---|
| 1. Ask assistant to explain current design | **PASS** | Assistant returned explanation grounded in `accept-p2-gear` (`REVISION 01`). |
| 2. Request parameter modification (`module 3 mm`) | **PASS** | Proposal confirmation card surfaced requiring explicit user action (`Confirm` / `Reject`) without mutating CAD state. |
| 3. Reject proposal & verify project remains unchanged | **PASS** | Clicking reject left `accept-p2-gear` untouched at `REVISION 01` (module stayed `2 mm`). |
| 4. Submit second proposal (`module 2.5 mm`) & accept it | **PASS** | Clicking accept advanced revision `REVISION 01` -> `REVISION 02`, regenerated 3D CAD meshes, and updated parameter inputs (`module=2.5`). |
| 5. Reload browser & verify persistence | **PASS** | Reloading `http://127.0.0.1:3000` restored `accept-p2-gear`, `REVISION 02`, `module=2.5`, and all `6` conversation turns. |

---

## 10. Real 3D CAD Interaction Results

| Interaction Control | Status | Observed Evidence |
|---|---|---|
| Mouse left-drag Orbit Rotate | **PASS** | Rendered WebGL frame changed (`0751177cb821` vs initial frame hash). |
| Mouse wheel Zoom | **PASS** | Rendered WebGL frame changed (`d3b7fe74950b`). |
| Mouse right-drag Pan | **PASS** | Rendered WebGL frame changed (`68b5b62f4fa3`). |
| Hover tooltip (`Driven gear [gear]`) | **PASS** | Raycast hover rendered component tooltip; cleared on project switch (`disposeMeshes()`). |
| Component selection & highlight | **PASS** | Component selection updated active selection state and assembly inspector (`sel=true`). |
| `ISOLATE` & `RESTORE` | **PASS** | Selecting/isolating `gear` hid `pinion` (`isolatedPinion=false`); restore brought `pinion` back (`restored=true`). |
| Visibility toggle (Eye control) | **PASS** | Tested and verified on `mechanical_assembly` (`baseplate` hide/show). |
| `EXPLODE` / `COLLAPSE` | **PASS** | Verified on both `spur_gear_pair` (`explode=true`) and `electric_vehicle` (`p2_07_ev_exploded.png`). |
| `FIT` / `ISO` / `TOP` / `FRONT` presets | **PASS** (partial programmatic, fit guarded) | `fitView()` crash fixed for `mechanical_assembly`; `FIT`/`ISO` rendered framed geometry across all 3 families (`TOP`/`FRONT` discrete clicks not asserted separately in Run 2). |

---

## 11. Browser Console Errors and Failed Network Requests

- **Console `error` events (Post-Fix Run 2):** **0** (`consoleErrors: []`)
- **Uncaught `pageerror` exceptions (Post-Fix Run 2):** **0** (`pageErrors: []`)
- **Failed network requests (`requestfailed`):** **0** (`failedRequests: []`)
- **HTTP >= 400 telemetry observed during Run 2:**
  - `404 /favicon.ico` (non-blocking missing static icon asset).
  - Transient `404 fasteners.stl?revision=1` and `409 coupling.stl?revision=1` emitted once during rapid automated step `E_reopen_mech_no_leak` when the driver switched immediately to `demo-gearbox` while reopened mechanical STL fetches were still in flight; these aborts/supersedes did not trigger UI error banners and `demo-gearbox` rendered cleanly at `REVISION 10`.

---

## 12. Bugs Found and Fixes Made

All 4 genuine browser release blockers uncovered in Initial Run 1 were fixed in [public/app.js](file:///C:/Users/prasu/Downloads/aeromech/public/app.js):

1. **`mechanical_assembly` UI crash & missing workspace branch (`public/app.js`):**
   - **Bug:** `fill()` assumed `spur_gear_pair` numeric fields (`toFixed` on `undefined`) and `build()` read `project.derived.components` instead of `project.components`, crashing `fill()` and leaving stale spur-gear 3D meshes on screen whenever a `mechanical_assembly` project loaded.
   - **Fix:** Added dedicated `if (project.family === 'mechanical_assembly')` rendering branch in `fill()` (component toggles, shaft/key/bearing/coupling metrics, checks, calculation details, hiding spur-gear/EV-only sections), updated `build()` to `project.derived?.components || project.components || []`, guarded `fitView()`, `handlePointerMove()`, and `renderAssemblyInspector()`.
2. **Mismatched EV subsystem & explode component IDs (`public/app.js`):**
   - **Bug:** `EV_SUBSYSTEMS` and `getExplodedOffset()` used underscored keys (`battery_pack`, `front_left_wheel`), whereas `automotive.py` emits hyphenated IDs (`battery-pack-envelope`, `tire-front-left`, `brake-disc-front-left`, `body-envelope`), preventing subsystem grouping and `EXPLODE` translation on EVs.
   - **Fix:** Replaced `getExplodedOffset()` and `EV_SUBSYSTEMS` with exact hyphenated EV IDs plus `mechanical_assembly` component offsets.
3. **Stale tooltip, selection, and error banner across project switches (`public/app.js`):**
   - **Bug:** Switching or creating projects could leave `#viewport-tooltip`, `hoveredId`/`selectedId`/`isolatedId`, or `#error` banners from the previous project visible.
   - **Fix:** Added `resetWorkspaceSelection()`, hid `#viewport-tooltip` in `disposeMeshes()`, and cleared `#error` on `fill()`, switcher change, and `+ New` creation.
4. **Project switcher desync right after `+ New` creation (`public/app.js`):**
   - **Bug:** `#new-project-btn` called `fill()` before `await refreshProjectList()`, causing `#project-switcher` to stay set to the prior project immediately after creation.
   - **Fix:** Awaited `refreshProjectList()` before `fill()` after project creation.

**Regression Tests Added ([tests/frontend-contract.test.mjs](file:///C:/Users/prasu/Downloads/aeromech/tests/frontend-contract.test.mjs)):**
- Added 2 regression contract tests verifying the `mechanical_assembly` UI branch/project-switch reset sequence and hyphenated EV component IDs.

---

## 13. Verification & Test Results (Post-Fix)

| Check | Scope / Timing | Result |
|---|---|---|
| `node --test tests/frontend-contract.test.mjs` | Re-run after final test/code edit | **23 passed, 0 failed** (`264.33 ms`) |
| `npm run build:web` | Re-run after final edit (`Next.js 16.4.6`) | **PASS** (Exit code `0`, 5 routes built) |
| Headless Chrome E2E (`browser_p2_multidomain.mjs`) | Run against live servers after `public/app.js` fixes | **12/12 steps PASS**, `0` console/page errors |
| Live server health probes (`127.0.0.1:8000/api/v1/health`, `127.0.0.1:3000`) | Verified live after build | **200 OK** (`AeroPKmech API`, `CadQuery / Open CASCADE`) |
| Backend suite (`pytest services/api/tests/ -q`) | Prompt 1/7 baseline (no backend Python code changed in Prompt 2/7) | **363 passed, 1 skipped** (baseline `2026-12-12`) |

---

## 14. Remaining Blockers / Items for Prompt 3

1. **In-flight STL request cancellation on rapid project switch (`public/app.js`):** Rapidly switching projects before prior component STLs finish downloading can emit transient `404`/`409` responses for the abandoned project's STL URLs. Add an `AbortController` or ignore aborted requests on project switches.
2. **Unified `AeroPKmech` -> `AEROLITH` branding & `/designs/new` copy (`apps/web/app/components/ProductHeader.tsx`, `apps/web/app/designs/new/page.tsx`):** `/designs/new` screenshot (`p2_08_designs_new.png`) confirmed the header still renders `AeroPKmech ENGINEERING STUDIO` and the notice banner still claims `"single local project... does not create independent project workspaces"`, contradicting live multi-project support.
3. **Missing `/favicon.ico` asset:** Produces benign `404 /favicon.ico` console/network telemetry on initial page load.
4. **Remaining E2E checks outside Prompt 2/7 scope:** Direct click test of `/designs/new` `"Initialize with validated defaults"`, live EV parameter edit submission in browser, interactive clicks on `/learn` and `/platform`, and unified BOM / `/api/v1/mechanical/layout.pdf` + downloadable STEP/STL/PDF binary inspection.
