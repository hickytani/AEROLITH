# Model strategy review

**Review date:** 2026-12-13
**Scope:** `docs/model-strategy.md`, current API/model code, training package, datasets, evaluation reports and current local-model options.
**Purpose:** Establish what the model strategy is meant to achieve, what is needed to achieve it, what is obsolete or excessive, and how far the written strategy and implementation are from a credible, useful model-assisted engineering workflow.

## Executive assessment

The strategy's central idea is sound: use a local language model to make bounded, reviewable proposals while deterministic engineering code remains authoritative for design state, calculations, verification and exports. That boundary is still reflected in `services/api/aeropkmech/model_platform.py` and is the most valuable part of the strategy.

The strategy document is materially out of date and should not be used as the current status report. It describes an early October 2026 investigation and a four/eight billion parameter Qwen3 comparison. The repository contains later work: a successful Qwen3 0.6B Ollama inference report, an 89-record v2.2 dataset, a separate 54-record v3 dataset, a task-specific deterministic evaluation, and reports documenting weak fine-tuned Qwen2.5-0.5B results. Current Ollama listings also offer Qwen3.5 small models. The document's claim that successful inference remains blocked is therefore false as a general project status, though inference success on the old machine/configuration is not proof of current service health or useful model quality.

**Overall gap:** The safety architecture is in good shape for a prototype; the model strategy and evidence trail are not. The project has functioning deterministic assistance and a local inference adapter, but no demonstrated model advantage on a sufficiently representative held-out engineering benchmark. Training/promotion machinery is substantially ahead of the data and evidence needed to justify using it. Treat model assistance as an experimental optional feature, not a delivered engineering capability.

## What the strategy is for

The model is intended to help interpret natural-language requests, explain selected components, and suggest allowlisted actions. It is not intended to be an engineering solver. The intended flow is:

1. Read bounded, relevant project context.
2. Propose typed values, explanation or an allowlisted action.
3. Validate output against a strict schema and the current project revision.
4. Show the proposal and its evidence/limitations to the user.
5. Apply changes only through the existing user-confirmed, revision-conditional path.
6. Fall back to deterministic behavior when model service, output or context is unavailable or invalid.

This division is necessary for the product. A language model may help with language variability; it should not establish mechanical truth. CAD validity, calculations, verification and claims about safety require their own deterministic or independently validated engineering methods.

## Current standing from repository evidence

| Area | Current evidence | Assessment |
|---|---|---|
| Safety boundary | Model outputs are proposals; tool execution/design mutation is not delegated to the model. Strict schemas, loopback restriction, bounded requests, revision checks and deterministic fallback are in code. | Strong foundation; preserve. |
| Local inference | `ml-training/README.md` reports Qwen3 0.6B Q4_K_M working in Ollama 0.40.6 at roughly 1.5–3.0 s and about 1022 MiB VRAM. `docs/model-strategy.md` says inference is blocked based on earlier GPU OOM and Windows CPU crash. | Conflicting snapshots. The later README establishes a historical successful run, not present-day health. Re-run a small smoke check before claiming current availability. |
| Model quality | README reports 100% JSON syntax validity but only 0–10% exact typing/field accuracy for Qwen3 0.6B on engineering examples. Prompt 4 report documents Qwen2.5-0.5B base at 0% exact match/1.9% field accuracy and its LoRA at 0%/3.0%, with approximately 9.7–10.4 s latency. | No evidence that the LLM improves the user workflow. Valid JSON is not correct engineering extraction. |
| Deterministic baseline | Prompt 4 report describes 13/14 exact matches (92.86%) on the v3 task-specific test set, 96.43% field accuracy and 1.422 ms mean latency. One material alias case failed. | Promising development fixture result; too small and hand-authored to generalize. Model comparison must use the same task-specific set and report per-category results. |
| Datasets | `engineering-v2.2.0`: 89 reviewed synthetic fixtures (51/19/19). `engineering-v3.0.0`: 54 fixtures (28/12/14) across a changed set of categories. The original strategy describes only an eight-record `engineering-v2` fixture. | The strategy's dataset summary and training config no longer match current data. Synthetic fixtures are useful for regression and plumbing, not a domain corpus. |
| Training | QLoRA scripts/configs exist; the Qwen3-4B config still points to `engineering-v2.1.0` while its dataset path points to `engineering-v2`. Other configs target Qwen2.5-0.5B and v2.2. Prompt 4 says no new training was launched then and reports an old poor LoRA. | Training configs are inconsistent/version-stale. There is no repository evidence here of a successful, reproducible, currently competitive training run. |
| Evaluation/promotion | Paired Ollama evaluator scores JSON validity and exact expected-output subset accuracy, with manual approval. A separate v3 evaluator tests deterministic routing on 14 records. The local registry supports lifecycle transitions. | Useful scaffolding, but benchmark suite is too small, metrics are narrow, and training/promotion lifecycle has not been shown end-to-end. Registry is not a model-quality control by itself. |
| Hardware | Historical preflight: RTX 3050 Laptop, 6 GiB VRAM, 15.69 GiB RAM, with low free RAM at measured times. The conservative 4B training gate requires 8 GiB VRAM and 8 GiB free system RAM. | 4B QLoRA is blocked by the recorded machine profile. 0.6B inference succeeded once under Ollama quantization; that does not make 4B fine-tuning feasible. Telemetry is time-sensitive. |
| Privacy/curation | Capture is off by default, request opt-in is required, trace redaction/review/curation are separate, raw traces are local/ignored. | Necessary for future learning-data collection. The stated local-only boundary is not multi-user authorization or a secure audit system. |

### Important interpretation of the numbers

The 14-record v3 result, 19-record v2.2 test split and other small held-out results are smoke/regression evidence. They are not statistically stable estimates of performance. The zero exact-match result for `extract_local` on mixed v2.2 tasks is also not a fair measure of the whole deterministic assistant: the Prompt 4 report says that evaluator invoked only the gear extractor on those categories. Avoid comparing those numbers as if they came from one consistent benchmark.

The README's `100% JSON syntactic validity` figure is a format metric. The same README reports near-zero exact typing accuracy, so it cannot support a usefulness or correctness claim. The Prompt 4 evaluation is deterministic-only; it does not show that an LLM beats that deterministic baseline.

## Necessary work

Priority order for the stated aim (useful, safe, local language assistance):

1. **Make one authoritative status page.** Update the strategy to distinguish historical inference success, current service status, quality evidence, training state, and promotion state. Link the dated source reports and name which dataset/evaluator produced each metric.
2. **Choose the actual task boundary.** Decide whether the first supported model task is only gear requirement extraction, selected-component Q&A, or the broader assistant intents. Start with one task whose correct outputs can be judged. Do not train a general engineering assistant against a handful of synthetic records.
3. **Use one versioned benchmark end-to-end.** Freeze representative, permissioned examples and labels; keep near-duplicates and paraphrases grouped across splits. Compare deterministic baseline, base model and candidate on the exact same held-out tasks. Include exact/schema-valid rates, per-field and per-category precision/recall, unsupported/invented-value rate, abstention/missing-field handling, latency, peak memory, and fallback rate. Have an independent reviewer verify labels. Keep a final test set untouched while tuning.
4. **Recheck actual hardware and current runtime.** Record date, OS/WSL, Ollama/runtime version, exact model tag/digest/quantization, context length, GPU and RAM available, latency, failure categories, and output metrics. Test a short context first. Do not infer feasibility from repository size or an Ollama “ready” probe.
5. **Compare a current small candidate before training.** The original Qwen3-4B/8B comparison is stale for a local-first plan. Qwen's official model repository now documents Qwen3.8 and Qwen4, while Ollama lists Qwen3.5 0.8B, 2B and 4B variants. Its Q4_K_M 4B package is listed at 3.3 GB, and Qwen/Qwen3.5-4B is listed as Apache-2.0. This makes it a reasonable candidate for a controlled inference comparison on 6 GiB VRAM, not a guarantee that it will fit at the desired context or run acceptably on this machine. The latest documented Qwen4 release is 35B-A3B, far beyond the recorded laptop's comfortable local budget; a newer family name alone is not a useful model choice. Verify exact licenses, tags, hardware use and behavior before adoption. The smaller Qwen3.5 0.8B/2B options may be more realistic where RAM headroom is low.
6. **Train only if a measured gap justifies it.** The existing failures indicate that tiny-model fine-tuning has not solved field accuracy. First improve the benchmark, prompts, constrained decoding, deterministic parser and abstention behavior. Run QLoRA only on hardware that passes a model-specific preflight and only after enough clean, licensed examples exist. Keep the candidate gated behind baseline comparison and human approval.
7. **Close operational gaps if capture is used by multiple people.** Add authenticated identity/authorization, retention and deletion controls, and audit integrity before representing trace capture as secure or organization-ready.

## Unnecessary or premature work

These items are not inherently wrong, but are not the current bottleneck and should not lead the roadmap:

- **Qwen3-8B as a comparison target** on the recorded 6 GiB laptop GPU. The original strategy already says it is not downloaded; the current risk is not lack of a larger model comparison, but lack of a valid same-task benchmark.
- **4B QLoRA on the current recorded hardware.** Its committed config is a five-step smoke run and the preflight blocks the machine; even a passing run would not establish useful training quality.
- **More registry lifecycle features or automatic training capture** before a candidate wins on a defensible benchmark. Registry bookkeeping cannot compensate for weak labels or inadequate test coverage.
- **Treating larger fixture count as corpus readiness.** Moving from 8 to 89 or 54 authored examples improves coverage, but remains small synthetic evaluation data. It does not establish broad engineering understanding.
- **Calling syntactically valid JSON “model success.”** Keep it as a reliability metric, separate from semantic field accuracy and safe abstention.
- **Broad open-ended engineering-agent scope.** CAD creation, arbitrary tool execution, safety decisions and simulation should remain out of scope unless backed by dedicated validated systems.

## How far behind is it?

This is a product-relative assessment, not a claim that the code is a fixed number of months behind a particular vendor release.

| Dimension | Gap | Why |
|---|---|---|
| Safety/proposal architecture | **Low** | The core human confirmation, schema validation, revision binding and deterministic fallback are present. |
| Runtime/model selection | **Moderate to high** | Documentation is anchored on Qwen3-4B/8B despite smaller newer Qwen3.5 local options; no current candidate comparison is recorded. |
| Engineering quality evidence | **High** | LLM results are weak or format-only; benchmark sets are tiny/synthetic; no fair current LLM-vs-deterministic result is documented. |
| Training readiness | **High** | Current hardware is below the 4B training gate, data/config versions drift, and reported LoRA results did not help. |
| Documentation/status accuracy | **Very high** | The main strategy contradicts later README/reports and omits newer datasets and experiments. |
| Production readiness | **Very high / intentionally incomplete** | No independent benchmark, robust user identity controls for local capture, or evidence for safety-critical use. |

In practical terms, the project is **not behind on the basic safe integration pattern**. It is **behind on deciding whether an LLM provides measurable value, keeping model/data/evaluation records current, and validating that value**. The model-choice section is stale by at least one model release cycle: Qwen now lists Qwen3.8 and Qwen4, and the Qwen3.5 small variants remain the more plausible local inference candidates for this laptop. The newer family releases do not remove the project's main bottleneck: evidence quality.

## Recommended next milestone

**Milestone: “One measured, optional local proposal task.”**

- Select requirement extraction as the first model task, or explicitly choose another single bounded task.
- Reconcile and freeze the dataset version used by the evaluator and training configuration.
- Build a reviewed, permissioned test set materially larger and more varied than the current 14–19 example splits; preserve the test split from tuning.
- Run deterministic baseline and at least one current small Ollama model on the same test examples with exact prompts and model digest recorded.
- Record semantic accuracy, abstention, unsupported values, latency and resource use; publish failure examples, not only aggregates.
- Keep model output optional and uncommitted unless it meets or exceeds agreed thresholds and human review confirms no safety regressions.
- Update `docs/model-strategy.md`, `ml-training/README.md`, dataset manifests/configs and the evaluation report together so they tell one consistent story.

Do not schedule a 4B fine-tune or activate/promote a model as the next milestone. The evidence currently supports a benchmark-and-inference comparison first.

## Sources and limits

Repository findings are from the files named above, especially `docs/model-strategy.md`, `ml-training/README.md`, `docs/prompt4-implementation-report.md`, `docs/prompt5-implementation-report.md`, the v2.2/v3 manifests, `ml-training/scripts/evaluate_models.py`, `ml-training/scripts/evaluate_prompt4.py`, and `services/api/aeropkmech/model_platform.py`. The working tree contains unrelated modified/untracked project fixtures; this review did not modify them.

For time-sensitive model availability, the review checked the [official Qwen model repository](https://github.com/QwenLM/qwen4), [Ollama Qwen3.5 library](https://ollama.com/library/qwen3.5), [Qwen3.5 Ollama tags and quantizations](https://ollama.com/library/qwen3.5/tags), and the [Qwen3.5-4B Hugging Face model page](https://huggingface.co/Qwen/Qwen3.5-4B). Listings establish that a candidate is available and its published package size/license metadata; they do not establish performance, compatibility, or memory headroom on this machine. No model was downloaded and no inference or tests were run during this review.
