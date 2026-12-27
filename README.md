# AEROLITH Engineering Studio

**Local beta release:** `v0.3.0-beta.1` · release identifier `aerolith-local-beta-2026-12`

AEROLITH is a local-first engineering CAD beta for three supported families: an external spur gear pair, a parametric mechanical assembly, and a conceptual electric-vehicle packaging assembly. Its Studio workflow is requirements review → CAD generation → deterministic calculations and bounded assessments → approved revision edits → drawing/BOM/costing → revision-locked exports → persistence and reopening. The CAD and engineering scope is intentionally limited; this is not a manufacturing, safety, certification, or standards-compliance system.

## Windows-first installation and startup

The Python project is pinned to CPython `>=3.12,<3.13`; use 64-bit CPython 3.12 on Windows. Install Node.js 20.9+ (npm included), Git, and `uv` first. The commands below use the repository's `uv.lock` and `package-lock.json`; no paid API or hosted service is required.

Open PowerShell in the repository root and check the prerequisites:

```powershell
git --version
node --version
npm --version
uv --version
py -3.12 --version
```

Install the selected Python runtime if it is not already installed, create/synchronize the project-local `.venv`, and install the locked web dependencies:

```powershell
uv python install 3.12
uv sync --group dev
npm ci
```

Start the local API and Studio together:

```powershell
npm run dev
Invoke-RestMethod http://127.0.0.1:8000/api/v1/health
# Open http://127.0.0.1:3000
```

Keep the startup command in its terminal. For a safe shutdown, press **Ctrl+C once** and wait for the command to return to the PowerShell prompt before closing the terminal. The launcher stops both local services. For production mode, build and start with:

```powershell
npm run build:web
npm start
Invoke-RestMethod http://127.0.0.1:8000/api/v1/health
Invoke-WebRequest http://127.0.0.1:3000 -UseBasicParsing
```

Stop production mode with **Ctrl+C** in that same terminal. Do not terminate arbitrary `node` or Python processes by name. If a port is already in use, identify and stop only the process you started before retrying.

### CadQuery / Open CASCADE on Windows

CadQuery and its Open CASCADE bindings are installed as Python dependencies through `uv sync`; the supported Python range is constrained because native CAD wheels are runtime-specific. Do not mix a separately installed OCCT runtime or another Python environment into `.venv`. Verify installation with `uv run --group dev python -c "import cadquery, OCP; print(cadquery.__version__)"` and the focused geometry test `uv run --group dev pytest services/api/tests/test_gear_drawing_unit.py -q`. If dependency resolution reports no compatible wheel or the import fails, stop and follow the official CadQuery installation guidance for the installed Windows/Python combination; do not report the app as CAD-ready based on a successful web build alone. Native OCCT access violations have occurred in the full test suite on Windows and are documented as environment/runtime failures, not passing tests.

This setup has been exercised in the repository's current Windows/Python 3.12 environment. A pristine Windows machine installation is not independently certified by that fact; run the prerequisite, import, startup, and health checks on the target machine.

### Local data, sample projects, and backup

The active project snapshot is `data/project.json`; named projects are stored separately under `data/projects/`. Conversations are under `data/conversations/`, generated files and their checksum index are under `artifacts/`, and optional model/learning data use `data/models/` and `data/learning/`. These are local files, not a hosted service. Project candidates are schema-validated and atomically replaced; the current deployment supports one API process and does not provide multi-process or multi-user write safety.

Create three non-overwriting example projects with:

```powershell
uv run --group dev python scripts/create-sample-projects.py
```

The checked-in samples are under `examples/projects/`; the script creates all three only when none of the target files already exist and refuses to replace any existing file. To use one in the Studio, copy it to `data/projects/` using a unique filename matching its `id` (for example `data/projects/sample-spur-gear.json`) and choose it in the project switcher. Never copy a sample over an existing project. To back up, stop AEROLITH first, then copy `data/` and `artifacts/` to a separate location; restore by copying them back while the services remain stopped. Keep backups private if project or conversation data is sensitive.

`npm test` runs the backend and frontend contract suites; `npm run build:web` checks the production frontend build.

### Mechanical catalog parts

Mechanical projects include a small parametric catalog for conceptual keyed hubs and spacer collars. The Studio can preview and insert these into the current mechanical revision; each inserted part is available to assembly exports and the BOM. Inserted geometry remains in its local reference frame and is not positioned by a general assembly solver. Interface checks report nominal dimensional compatibility only; strength and tolerance fit remain unknown. Run `uv run --group dev pytest services/api/tests/test_prompt2_advanced.py -q -p no:cacheprovider` for the new parameter, geometry, API, revision and export scenarios.

### Independent Phase 1 generalization benchmark

The fixed unseen-input matrix and its independent gear/shaft references are in `benchmarks/unseen_input_scenarios.json`. Run the API, modification/history, STEP and STL round-trip checks with:

```powershell
$env:PYTHONPATH = 'services/api'
uv run --group dev python -m benchmarks.run_benchmark --out docs/evidence/prompt1-of-5/runs/manual
```

The runner exits nonzero if any scenario or numeric reference fails. It writes machine-readable `benchmark_results.json`, a compact `benchmark_report.md`, and representative CAD exports. See [the Phase 1 generalization report](docs/prompt1-of-5-phase1-generalization-report.md) for the current measured results and limits.

## Demonstration

Create a design from explicit requirements in **New Design**. Review parsed values, sources, assumptions, missing inputs, and limitations before creating the project. Open the saved project in Studio, select a component in the list or viewport, preview and approve supported edits, then inspect the incremented revision and regenerated geometry. The Studio can load revision-bound calculations, assessment, materials, BOM, and indicative INR costing; create a family drawing PDF; export assembly STEP/STL and component STEP/STL; and retrieve a validated deliverables ZIP. Reopen saved projects from the project switcher. Artifact and API errors are shown rather than treated as success.

The local assistant can interpret deterministic requests and explain project metadata. Natural-language mutations remain proposals until explicitly approved against their source revision. Optional Ollama output is advisory only; local SLM output is not authoritative for engineering calculations, CAD, or verification. The Studio works without a configured model.

### Experimental local SLM CAD generation

Studio includes an experimental **Local prompt to editable CAD** workflow backed by a staged requirements, assembly, and CAD-operation pipeline. It records model outputs and validates generated solids with the CAD kernel. This workflow is not generally reliable yet: the latest complete 20-design benchmark produced **0/15 original and 0/5 unseen geometrically correct designs**, and the newer staged live run timed out during requirements inference. A separate enclosure demonstration and approved revision passed independent STEP/OCCT checks, but that single result is not a generalization result. Do not use SLM-generated output as verified engineering without independent review.

See the [SLM system-generation acceptance report](docs/slm-system-generation-acceptance-report.md), [failure and model evidence](docs/evidence/slm-system-generation/), and [prior enclosure validation evidence](docs/evidence/slm-acceptance/).

## Current API

- `GET /api/v1/health`
- `GET /api/v1/project`
- `GET /api/v1/projects`, `POST /api/v1/projects`, `POST /api/v1/projects/{project_id}/activate`
- `GET /api/v1/project/engineering-summary` (calculations, assessment, assigned materials, BOM, cost, assumptions)
- `PATCH /api/v1/project` with numeric fields `pinion_teeth`, `gear_teeth`, `module_mm`, `pressure_angle_deg`, `face_width_mm`, `input_torque_Nm`, `input_speed_rpm`
- `GET /api/v1/design-families`, `POST /api/v1/project/initialize`, and `POST /api/v1/project/demo`
- `POST /api/v1/project/interpret` returns a deterministic typed proposal by default; opt-in local model proposals pass the same schema and remain uncommitted
- `POST /api/v1/specifications/propose` returns a versioned reviewable spur-gear or EV packaging specification
- `POST /api/v1/project/vehicle/generate` commits reviewed EV parameters with an optimistic revision guard
- `POST /api/v1/cad/drafts/jobs` starts an experimental staged local SLM CAD draft; a 202 response means generation started, not that geometry passed validation
- `PATCH /api/v1/project/vehicle` regenerates and verifies supported EV geometry parameters before a revision-conditional commit
- `GET /api/v1/vehicle/layout.pdf`, `/api/v1/vehicle/manifest.json`, `/api/v1/vehicle/bom.json` generates revision-linked vehicle artifacts
- `POST /api/v1/learn/spur-gear/experiment` calculates uncommitted lesson inputs with the same engineering core
- `GET /api/v1/export/stl`
- `GET /api/v1/export/step`
- `GET /api/v1/geometry/{component_id}.stl?revision=...`
- `GET /api/v1/geometry/{component_id}.step?revision=...`
- `GET /api/v1/project/drawing.pdf?expected_revision=...` (gear, mechanical assembly, and conceptual EV)
- `GET /api/v1/project/deliverables.zip?expected_revision=...` (assembly STEP/STL, component STL files, drawing PDF, BOM, project snapshot, and validation manifest)
- `GET /api/v1/report`
- `GET /api/v1/report.pdf`
- `GET /api/v1/artifacts` lists retained artifacts and stale revisions
- `GET /api/v1/artifacts/{filename}` checksum-verifies and downloads a retained artifact
- `GET /api/v1/model/status`, `POST /api/v1/components/explain`, and `POST /api/v1/project/change-impact` provide optional local model assistance and read-only component/change analysis
- `/api/v1/learning/*` provides opt-in redacted trace capture, human review/curation, and split validation; capture is disabled by default
- `/api/v1/models/registry*` provides checksummed candidate lifecycle, approval, activation, and rollback
- `POST /api/v1/assistant/chat` — natural-language engineering assistant; pass `session_id` to continue a persistent conversation session
- `POST /api/v1/assistant/confirm` — apply an approved mutating action with optimistic revision check (`409` on stale revision); records accepted decision in conversation session
- `POST /api/v1/assistant/reject` — record a rejected modification proposal without altering the design; persists rejection in conversation session
- `POST /api/v1/assistant/conversation/start` — create or resume a project-scoped conversation session
- `GET /api/v1/assistant/conversation/{session_id}` — retrieve turns and proposal decisions for a session
- `GET /api/v1/assistant/conversations` — list sessions for the active project
- `POST /api/v1/assistant/classify-intent` — classify and extract entities from a natural-language request
- `GET /api/v1/assistant/tools` — list registered engineering tools and allowlisted mutating actions
- `GET /api/v1/assistant/model-preflight` — SLM availability and fallback status

Conversation sessions are **disk-persistent** (stored in `data/conversations/{project_id}.json`) and survive backend restarts. Each project holds up to 5 sessions. All conversation files are written atomically. Session content is redacted of sensitive tokens before storage.

PATCH errors use HTTP 422 with validation messages. Each accepted PATCH increments the revision and retains the prior full state in `history`.

## Limits

* Gear geometry uses sampled involute flanks for ordinary unshifted external spur gears, with an approximate straight radial root connector. Drawings are reference sheets, not manufacturing drawings. Contact, interference, backlash fit, tolerances, fatigue, and thermal capacity are not established.
* Mechanical assembly drawings project CAD envelopes, not detailed component silhouettes. Some load-bearing checks are calculated, but fatigue, FEA, verified bearing/joint/material allowables, and complete physical assembly behavior remain unknown or partial.
* The EV is a conceptual packaging envelope. A requested range is a target, not a calculated result. Mass, crashworthiness, road legality, safety, thermal performance, and production suitability are unsupported.
* STEP/STL exports are valid geometric deliverables for the generated model; geometric validity is not proof of engineering adequacy. ZIPs contain assembly STEP/STL, component STL, drawings, BOM, project snapshot, and validation manifest; standalone component STEP is available through the Studio/API.
* Assessment results are scoped to named checks and retain PASS, FAIL, PARTIAL, and UNKNOWN distinctions. A PASS for one calculation or geometry criterion does not establish overall safety.
* Persistence is local and single-process/single-writer. There is no authentication, multi-user isolation, database, cloud service, or production security boundary. Ollama is optional and its output is advisory.

## Verification and release notes

See [docs/release-notes-v0.3.0-beta.1.md](docs/release-notes-v0.3.0-beta.1.md), [docs/api.md](docs/api.md), [docs/engineering-methods.md](docs/engineering-methods.md), [docs/engineering-reference-validation.md](docs/engineering-reference-validation.md), and [docs/architecture.md](docs/architecture.md). Final release acceptance evidence is recorded in [docs/prompt7-of-7-final-acceptance-report.md](docs/prompt7-of-7-final-acceptance-report.md).
