# AEROLITH v0.3.0-beta.1

Release identifier: `aerolith-local-beta-2026-12`

## Beta scope

- Create and reopen separate local projects for spur gear pairs, mechanical assemblies, and conceptual electric-vehicle packaging.
- Review deterministic requirement interpretations, source evidence, assumptions, unsupported requests, and validation before committing a generated design.
- Inspect CAD meshes, select components, and submit supported edits through a revision-bound preview/approval flow.
- Run revision-tagged engineering calculations, assessments, material summaries, BOMs, and indicative INR costing.
- Generate family-specific drawing PDFs and export STEP/STL geometry. ZIP deliverables include assembly geometry, component STL files, a drawing, BOM, project snapshot, and a validation manifest with per-file checksums and validation outcomes.
- Reopen exports with Open CASCADE and reject stale deliverable requests. Persist project and conversation data in local files.
- Use the Studio without a local model. Optional local model output remains advisory and cannot authoritatively calculate, verify, or mutate a design.

## Verification basis

This beta was exercised on the current Windows development environment with CPython 3.12, local CadQuery/Open CASCADE, Node.js, and Chromium. It has not been certified on a pristine Windows machine. Historical prompt-by-prompt artifacts were removed from the repository; current local SLM generation results and limitations are in the [SLM system-generation acceptance report](./slm-system-generation-acceptance-report.md).

## Important limitations

Drawings are reference/envelope or conceptual packaging sheets, not manufacturing drawings. Gear strength checks are simplified reference equations; mechanical strength and bearing/joint checks can remain unknown or partial. The EV is packaging geometry and does not calculate achieved range or establish roadworthiness, crashworthiness, or safety. A valid CAD solid or export is not proof of engineering adequacy. No standards compliance or manufacturing readiness is claimed.

Local persistence and write coordination support one API process and one local operator, not multi-process or multi-user concurrency. Native Open CASCADE behavior is platform/runtime-sensitive. The optional local SLM has no acceptance role for authoritative engineering actions.
