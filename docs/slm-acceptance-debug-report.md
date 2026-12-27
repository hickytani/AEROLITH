# SLM CAD Acceptance Report

Date: 2026-12-27  
Baseline: `584b873`  
Live Studio design from the preceding workflow: `821c14f7-3626-47ca-801f-2d9a8daa6425`

## Previously demonstrated enclosure workflow

The mandatory enclosure request was entered in the running Studio UI and generated through local `qwen2.5-coder:3b` and the CAD operation engine. A same-design follow-up was proposed and approved.

- Revision 1: assembled 160 x 100 x 60 mm; body 160 x 100 x 57 mm; 3 mm wall and floor; cavity 154 x 94 x 54 mm; separate 160 x 100 x 3 mm lid at z=58.5 mm; two valid solids; zero overlap.
- Revision 2: same design, approved from revision 1; assembled 180 x 100 x 60 mm; body cavity 172 x 92 x 53 mm; 4 mm wall and floor; separate 180 x 100 x 3 mm lid at z=58.5 mm; two valid solids; zero overlap.
- The retained independent CadQuery/OpenCascade validation summary is `docs/evidence/slm-system-generation/prior-studio-enclosure-occt-validation.json`. Historical screenshots, operation traces, and STEP binaries were removed from the repository during cleanup.

This result applies to the preceding workflow. It does not validate the newer staged requirements/hierarchy pipeline documented in `docs/slm-system-generation-acceptance-report.md`.

## Generalization benchmark

The complete 20-case benchmark on 2026-12-26 finished with **0/15 original and 0/5 unseen geometrically correct**. A later rerun stopped after four cases: one preview failed OCCT geometry checks, and three ended in inference/planning failures. Valid preview status is not counted as geometric success. Raw benchmark records and the detailed new-pipeline diagnosis are preserved in `docs/evidence/slm-system-generation/`.

The 12/15 acceptance target was not met. Qwen3 0.6B had previously emitted duplicate operation IDs. A same-task CPU comparison on 2026-12-27 found Qwen2.5-Coder 3B valid for a compact requirements response in 86.99 s; Qwen2.5 0.5B took 29.45 s but omitted lid thickness as a structured requirement. Neither observation establishes general CAD reliability. The latest staged Studio attempt timed out at requirements inference.

## Diagnosis

Observed failures span model reasoning, operation schema/reference generation, and runtime capacity. The earlier direct workflow also exposed coordinate/translation mistakes and malformed cutter placement. Limited schema normalization and explicit local-coordinate rules now exist, but the complete benchmark remained 0/20. OCCT is rejecting bad geometry rather than accepting it as correct; the current generation loop does not consistently recover from that feedback.

See `docs/slm-system-generation-acceptance-report.md` for runtime details, current scope gaps, and evidence links. No whole-system, aircraft, automotive, six-system, or system-modification acceptance is claimed.
