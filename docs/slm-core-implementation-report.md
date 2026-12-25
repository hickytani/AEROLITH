# AeroLith local SLM CAD implementation report

**Run date:** 2026-12-25
**Model:** `qwen2.5-coder:3b` (`f72c60cabf62`)
**Runtime:** Ollama, local HTTP on loopback
**CAD kernel:** CadQuery / Open CASCADE

## Delivered

- Added a typed CAD document and operation vocabulary for sketches and profiles, extrusions, revolutions, primitives, Boolean operations, holes, fillets, chamfers, linear/circular patterns, transformations, lofts, sweeps, named parameters and placed components. The executor accepts validated data only; it never executes model-generated Python or shell.
- Added a local SLM draft path: prompt, constrained JSON response, Pydantic validation, safe feature-tree normalization, Open CASCADE execution and shape validation. Validation/kernel errors and the invalid output are returned to the model for at most three correction attempts. Unresolved results are recorded as failures.
- Added generic feature normalization for independently proposed cuts and component references. Numeric operation dimensions are promoted to editable named parameters. The raw SLM output and normalized executable document are both retained in the draft record.
- Added Studio controls for prompt generation, generated operation/parameter inspection, parameter edits, follow-up prompts, STL previews, STEP/STL downloads, and local draft reopening. These drafts are persisted under `data/cad_drafts/` and remain separate from the active project until an import/approval pathway is implemented.
- Increased the Studio API proxy timeout to 300 seconds to cover slow local inference and correction passes.

## Launch

```powershell
$env:AEROPKMECH_OLLAMA_MODEL = 'qwen2.5-coder:3b'
npm run dev
```

Studio: `http://127.0.0.1:3000`
Local API: `http://127.0.0.1:8000`

The Studio process was started during this run and remained active at delivery.

## Operation-engine checks

Focused tests: **8 passed**. Coverage includes parameterized sketch extrusion, Boolean cuts, patterns and placements, forward-reference and parameter rejection, edge features, feature normalization, and recovery of omitted simple parameter values from explicit prompt dimensions. The full repository suite completed with **497 passed, 1 skipped**; the additional final focused test passed after that full run. `py_compile` and Node syntax checks passed.

An additional live-model mounting-plate request produced a valid 100 × 60 × 8 mm solid with four 6 mm through holes. Its volume was 47,095.2213 mm³, matching the box volume minus four cylindrical through cuts. It has 11 editable parameters. The saved STEP and STL both passed Open CASCADE round-trip validation. An 80 mm long, 30 mm diameter cylinder also generated; changing its named radius from 15 to 16 mm changed the bounds to 32 × 32 × 80 mm. The HTTP parameter-edit endpoint, preview STL endpoint and STEP endpoint returned successful responses.

CAD renders from actual Open CASCADE tessellations are in [the evidence directory](evidence/slm-core/): `render-plate.png` and `render-cylinder.png`. Exported editable files include `four-hole-plate.step`, `edited-cylinder.step`, and corresponding STL files.

## Fifteen-request benchmark

Benchmark prompts, all raw SLM responses, normalized operation documents, timings, geometry measurements, correction records and export validation results are in [benchmark-2026-12-25.json](evidence/slm-core/benchmark-2026-12-25.json). All 15 prompts used the same SLM and operation engine.

| Request | Result | Actual bounds (mm) | Assessment |
|---|---|---:|---|
| L bracket | Preview ready | 80 × 12 × 12 | Failed: generated a narrow box with holes, not the L bracket. |
| U bracket | Preview ready | 70 × 55 × 40 | Failed: feature operations did not create the open U profile. |
| Flanged pipe | Unresolved | — | Hole feature omitted after correction attempts. |
| Hollow enclosure | Unresolved | — | Extrusion failed: no pending wires. |
| Perforated plate | Preview ready | 120 × 80 × 8 | Failed: repeated/overlapping hole locations; the requested eight distinct holes were not produced. |
| Stepped shaft | Preview ready | 140 × 20 × 5 | Failed: cross-section and stepped shaft feature were wrong. |
| Ribbed pedestal | Preview ready | 65 × 60 × 8 | Failed: column and ribs were absent from final component geometry. |
| Pulley | Unresolved | — | Invalid named-parameter references. |
| Pipe reducer | Inference failed | — | Ollama returned an inference error after an invalid proposal. |
| Motor frame | Preview ready | 120 × 90 × 35 | Failed: Boolean removed only about 64 mm³ from a 378,000 mm³ blank; the center remained essentially solid. |
| Robotic arm | Unresolved | — | Operation dependency validation failed. |
| Bearing housing | Unresolved | — | Open CASCADE fillet operation failed. |
| Heat sink | Preview ready | 80 × 665 × 6 | Failed: fin pattern ran along the wrong axis and outside the requested envelope. |
| Container with lid | Unresolved | — | Multiple feature-level components were proposed for one integrated part. |
| Custom assembly | Preview ready | 152.5 × 40 × 67.5 | Failed: requested clamp parts were misrepresented as hole features. |

**Preview-ready:** 8/15. **Unresolved:** 7/15. **Geometrically correct target requests:** 0/15 under feature and dimension checks. The requested 12/15 acceptance target was missed. All eight preview-ready benchmark exports passed Open CASCADE STEP and STL round-trip validation; export validity did not imply prompt correctness. Mean request time was 27.6 s, median 14.4 s, and observed range 5.5–54.4 s.

The result confirms that local inference and safe, editable CAD execution now work for some requests, but this model is not accurate enough for general unseen-object CAD. The main errors are omitted features, incorrect feature placement/dependencies, feature results not connected to final component definitions, and partial or wrong dimensions. The simple plate and cylinder requests succeed after generic feature-tree normalization; more complex families do not.

## Runtime resources

- Physical RAM: 16.85 GB total; 3.61 GB available after benchmark, measured with Windows `GlobalMemoryStatusEx`.
- RTX 3050 Laptop GPU: 6,144 MiB total; approximately 2,271 MiB used and 3,732 MiB free after benchmark. Ollama reported the 3B model at 100% GPU during inference.
- Model download: 1.9 GB. No training or paid service was used.

## Remaining work and limits

- General geometric correctness remains 0/15 on the requested suite despite 8 valid solids. Improving the SLM's feature grounding and rerunning this exact benchmark is required before claiming the target.
- A generated draft and its parameter revisions persist locally, but approval/import into the active project store and its revision history is not implemented. Follow-up natural-language changes create a separate draft; they do not mutate the active project.
- Natural-language follow-up modification is wired in Studio but was not included in the 15-request benchmark. Do not treat it as fully verified.
- Headless Chrome on this machine exited because its GPU process was denied, so browser screenshots could not be captured. The two supplied PNGs are CAD-kernel renders of saved generated models, not Studio screenshots.
- The final small parameter-recovery test was added after the 497-test full run; it passed in the focused 8-test CAD suite.
- No engineering analysis, material properties, load verification, safety factor or certification is generated. Geometric validity is not engineering verification.

## Source and evidence

- CAD IR/executor: `services/api/aeropkmech/cad_operations.py`
- Local SLM draft and correction flow: `services/api/aeropkmech/cad_generation.py`
- Studio/API wiring: `services/api/aeropkmech/main.py`, `public/index.html`, `public/app.js`
- Benchmark runner: `scripts/benchmark_slm_cad.py`
- Focused tests: `services/api/tests/test_cad_operations.py`
- Evidence and generated CAD: `docs/evidence/slm-core/`
