# AEROLITH SLM system-generation acceptance report

Date: 2026-12-27  
Baseline commit: `584b873`  
Scope: the new staged general-purpose engineering-system generator requested after the baseline enclosure demo.

## Acceptance result

**Not accepted.** The new staged pipeline does not reliably complete an end-to-end generation. It timed out during requirements inference in the actual Studio workflow. The requested all-system generation, modification, and benchmark targets are not met. Do not treat valid preview solids as geometrically correct cases.

The preceding implementation did demonstrate one mandatory enclosure request in Studio and an approved same-design follow-up; that is a separate, earlier workflow and does not validate the newly added hierarchy/requirements stages. The retained independent validation summary is `docs/evidence/slm-system-generation/prior-studio-enclosure-occt-validation.json`; older screenshots, traces, and STEP binaries were trimmed from this repository.

## Measured model/runtime evidence

A same-task structured requirements comparison was run locally on CPU with Ollama 0.40.25, 2048-token context, and one parallel request:

| Model | Result | Latency | Structured result |
|---|---|---:|---|
| `qwen2.5-coder:3b` | Valid JSON | 86.99 s | Five requirements; explicit 160, 100, 60, and 3 mm values; lid 3 mm and overall-height assumption represented |
| `qwen2.5:0.5b` | Valid JSON | 29.45 s | Four requirements; numeric dimensions present, but lid thickness only appeared in free-text assumptions |

The 0.5B model is faster for this single small extraction, but omits a required value from structured requirements and has not demonstrated CAD operation reliability. It is not a qualified replacement. The 3B model's latency is too high for the current multi-stage request under this host's observed load. A CUDA attempt failed in PTX JIT with a memory-allocation error; forced CPU execution avoided that failure but did not make the staged workflow reliably finish.

The actual Studio job `ebed2148-cab2-4058-a367-46f7f8d1afa1` ended `inference_failed` at the requirements stage after a local model timeout (~242 s); no raw SLM output was returned for that attempt. Other preserved stage attempts show truncated requirements JSON, hierarchy/plan disagreement, and a lid plan that failed the explicit assumption/geometry checks. This means the bottleneck is not solely the CAD kernel: requirement extraction latency/truncation and stage-to-stage model reasoning are upstream blockers.

## CAD and benchmark diagnosis

The full 20-case reference-label-fix benchmark completed: **0/15 original and 0/5 unseen geometrically correct**. No case passed geometric acceptance. The later rerun completed only four cases: one reached preview readiness but failed OCCT geometry checks; three ended in inference or planning failures. It cannot be reported as a successful benchmark rerun.

Raw operation failures in the complete run included unresolved sketch/profile references (for example, `rectangle.profile` where an earlier Sketch operation ID is required), component ID mismatch/retry loops, and operation sequences that passed schema repair but produced geometrically incorrect solids. The per-component reference normalization and hierarchy/plan validation added in this turn address some representation errors, but they do not establish correct operation reasoning or robust whole-system generation.

Root-cause status:

- **Model reasoning:** still fails to preserve constraints and generate reliable per-component operations; hierarchy/plans may disagree.
- **Operation schemas/references:** invalid symbolic profile labels and component IDs were observed; a limited normalizer now resolves local prior-sketch references and tests cover it.
- **Coordinate conventions:** explicit local-component coordinates followed by one assembly translation are described in the pipeline, but geometric benchmark failures remain.
- **Missing operations:** no evidence that the present operation vocabulary can cover the requested general range of mechanisms and complete systems.
- **Execution/feedback:** OCCT validation rejects invalid or incorrect results; it is functioning as a gate, but the model does not yet reliably correct from feedback.
- **Frontend integration:** the prior Studio enclosure flow rendered correctly. The new staged UI job path was exercised, but its live generation failed before preview because backend inference timed out. Do not claim the new UI path passed.

## Scope explicitly not demonstrated

- Six complete multi-component system requests: not run to acceptance; 0 accepted.
- Same-project system revisions and verified downstream change impact: not demonstrated.
- Aircraft or automotive system generation and verification: not demonstrated.
- 12/15 geometric benchmark target: failed at 0/15 on the complete recorded run.
- End-to-end system STEP, component tree, review, revision, and browser acceptance for the new staged pipeline: not achieved.

## Code changes in this turn

The implementation adds structured requirements and hierarchy stages, per-component planning, parent/relationship data, stage raw-output persistence, limited operation-reference normalization, background draft jobs and stage polling in Studio, plus focused tests. These changes are partial and are not an acceptance pass.

Focused tests: `services/api/tests/test_cad_system_generation.py` passed 4/4 during this turn. Syntax checks also passed earlier in the turn. The full repository suite was not rerun after these changes.

## Reproduction and evidence

- `model-comparison-structured-requirements.json`: raw outputs and latency for both local models.
- `failed-ui-requirements-timeout.json`: actual Studio job record for the timeout.
- `failed-requirements-truncation.json`: raw stage attempts ending in invalid/truncated requirements output.
- `failed-hierarchy-component-planning.json`: preserved staged planning outputs and validation failure.
- `benchmark-20-complete-baseline.json`: complete 20-case benchmark, 0 geometric passes.
- `benchmark-20-partial-rerun.json`: four-case incomplete rerun.
- `prior-studio-enclosure-occt-validation.json`: independent validation from the separate preceding enclosure demonstration.

The app was previously served at `http://127.0.0.1:3000/`. Open Studio and use “Local prompt to editable CAD.” The newly staged route currently cannot be recommended as a successful generator because the live inference attempt timed out.

## Recovery follow-up (2026-12-29)

The Studio generation and modification endpoints now use a constrained typed tool plan as the primary path. The model selects reusable component shapes and hole features; deterministic code assigns operation IDs, creates editable parameters, compiles to the existing CAD document, and checks geometry with Open CASCADE. The earlier multistage requirements/hierarchy route remains experimental.

### Mandatory enclosure demonstration

The exact requested enclosure prompt completed through local `qwen2.5-coder:3b` and the primary Studio route. The accepted first revision used a 160 x 100 x 57 mm open shell with 3 mm walls/floor plus a separate 160 x 100 x 3 mm lid placed at Z=57. Its documented 3 mm lid thickness is included in the 60 mm overall height. The generated plan and validation feedback are retained in `electronics-enclosure-revisions.json` and `electronics-enclosure-raw-tool-plans.json`.

The follow-up request was generated as a proposal for the same draft ID, validated, and approved into revision 2. It changed the body length to 180 mm and wall/floor thickness to 4 mm, retained the 3 mm lid and 60 mm overall height, and recorded the prior document in revision history. It was not counted as an unrelated draft.

Independent STEP reimport with CadQuery/Open CASCADE passed for both revisions:

| Revision | Assembly bounds | Body | Hollow interior | Wall/floor | Solids | Overlap |
|---|---|---|---|---:|---:|---:|
| 1 | 160 x 100 x 60 mm | 160 x 100 x 57 mm | 154 x 94 x 54 mm | 3 mm | 2 valid | 0 mm3 |
| 2 | 180 x 100 x 60 mm | 180 x 100 x 57 mm | 172 x 92 x 53 mm | 4 mm | 2 valid | 0 mm3 |

Material probes through both cavity centers reported empty, while wall/floor probes reported material. Original and modified STEP files are `electronics-enclosure-original.step` and `electronics-enclosure-modified.step`; checksums and probe evidence are in `electronics-enclosure-independent-occt.json`.

The running Studio was opened in Chrome with SwiftShader. Screenshots show the prompt, actual Studio viewport, component tree and editable parameters at `studio-live-generated-enclosure-and-original-prompt.png` and `studio-live-component-tree-and-editable-parameters.png`. Browser evidence is in `studio-browser-acceptance.json`. The shown viewport is revision 2; the revision 1 dimensions and STEP are independently preserved above.

### Benchmark and model results

The first 20-case rerun exercised the typed tool-plan path and performed CAD/STEP checks. It produced **1/15 geometrically correct original cases** and **0/5 geometrically correct unseen cases**. Eight valid-looking preview solids were geometrically incorrect and were not counted. The subsequent constraint-count rerun and its final result are recorded below. Frequent failures include missing or under-counted holes, wrong component counts, unsupported geometry composition, and incorrect overall dimensions.

On the exact enclosure task, `qwen2.5:0.5b` returned a clarification with invalid geometry despite roughly 20 seconds. `qwen3:0.6b` remained geometrically wrong after roughly 49 seconds. `qwen2.5-coder:3b` is the best of the tested installed models, but its first exact-task response needed explicit constraint feedback and the original 15-case benchmark is still far below acceptance. This comparison does not qualify a replacement model. Raw results are in `model-eval-qwen2.5-0.5b.json` and `model-eval-qwen3-0.6b.json`.

The four requested system prompts were also run through the same local tool-plan generator. Aircraft and conveyor prompts failed explicit geometry checks; the robot-arm prompt failed its requested holes; the automotive prompt produced one valid solid but not the requested multicomponent assembly. These are recorded without claiming engineering analyses or assembly acceptance in `four-system-prompt-evaluation-2026-12-29.json`.

The existing `qwen2.5:0.5b` LoRA evaluation is a prior held-out result, not a new CAD training run: exact match remained 0%, mean field accuracy moved only from 1.9% to 3.0%, schema validity fell from 94.7% to 78.9%, and latency increased from 9.68 s to 10.42 s on 19 examples. All four current datasets validate, but the largest has only 28 training records and its categories do not include compositional CAD operation targets. The 0.6B training preflight passes on this machine (6 GiB GPU, 5.73 GiB free, 15.69 GiB RAM, 2.49 GiB currently available, 336 GiB free disk), but that preflight does not prove training compatibility. No new QLoRA run was started because the available targets do not cover the measured geometry failures and the prior adapter degraded held-out schema validity. The raw dataset, preflight, and prior LoRA metrics are summarized in `model-training-evaluation-2026-12-29.json`.

Focused recovery tests cover deterministic reference compilation, hollow-shell bounds, sequential typed hole cuts, explicit constraint extraction, primary generation persistence, and same-design modification context. Validation completed with `pytest --basetemp=.pytest-recovery-20261229`: **508 passed, 1 skipped**; `node --test tests/frontend-contract.test.mjs`: **31 passed**. The initial default-temp run hit locked-directory cleanup errors and was replaced by the clean-basetemp run. The generated enclosure workflow works end to end, but the broader SLM geometry acceptance target remains failed; this report does not claim full system-generation acceptance.

### Final benchmark rerun and current code state

The latest complete 20-case run on December 29 used typed hole counts and locations, overall-bound scoping, face-aware holes, a rectangular-grid tool with deterministic face coordinates, and OCCT checks that reject ineffective or non-through hole cuts. It completed all cases: **3/15 original cases geometrically correct and 0/5 additional unseen cases geometrically correct**. The U bracket, electronics enclosure, and perforated plate passed; twelve other original cases did not. Ten cases reached a preview, and seven previews were geometrically wrong and excluded. The 12/15 target remains short by nine original cases; all five unseen cases failed. Full raw attempts and per-case geometry checks are in `benchmark-recovery-15-plus-5-2026-12-29.json`.

The plate tool was also exercised separately through the live local SLM after the repeated-hole schema changes. One Qwen2.5-Coder 3B Studio-path call completed in **37.31 s** and selected a `z_min` face, four columns by two rows, 10 mm edge margin, and 6 mm diameter. A direct Ollama measurement with the same prompt/schema recorded 605 prompt tokens at **444.14 tokens/s**, 224 generated tokens at **19.30 tokens/s**, 14.74 s model-load time, and 28.02 s Ollama total duration. The compiled design passed actual OCCT cut-effect and through-depth checks. STEP reimport independently measured 120 x 80 x 8 mm, one valid solid, eight empty through-hole center probes, and a material probe between holes. The STEP round-trip passed; binary and probe evidence are `perforated-plate-exact-grid.step` and `perforated-plate-step-independent-occt.json`; raw model output is in `perforated-plate-exact-grid-live-2026-12-29.json` and `local-token-throughput-perforated-plate-2026-12-29.json`.

The plate experiments also captured failures that explain the interface changes: the SLM first returned two holes instead of four for the bracket; it returned missing or under-counted hole data for a plate; it then placed 3D holes on the wrong axis and chose grids on faces too small to hold the requested margin. Raw failed outputs are preserved in `targeted-hole-constraints-2026-12-29.json`, `perforated-plate-face-tool-live-2026-12-29.json`, and `perforated-plate-grid-tool-live-2026-12-29.json`. A dynamically constrained typed grid schema, explicit row/column counts, and face-coordinate compilation produced the accepted plate. This proves one formerly failing benchmark case, not general feature or system reliability.

A three-attempt latency trial was stopped after six original cases: **1/6** was geometrically correct, and the stepped-shaft case took about 137 seconds without passing. The extra attempt increased latency without improving that trial's score, so the primary route uses two attempts. This does not establish a general performance improvement; the completed two-attempt run is the reported result.

The latest tested local model remains `qwen2.5-coder:3b`. Its exact enclosure path succeeds with structured constraints and CAD feedback, and its grid tool now generates the perforated plate correctly. Broad operation planning still fails 12/15 original requests and all five unseen requests. Alternative installed small models failed the enclosure task more quickly. No alternative has passed the broader benchmark, and no finetune is claimed. The typed CAD suite passes **15/15**. The full repository suite after these edits passes **513**, skips **1**, and reports two warnings (the existing Starlette/httpx deprecation and pytest cache write permission warning).
