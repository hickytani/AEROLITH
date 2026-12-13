# AeroPKmech

An early, local engineering design environment for an educational external spur gear pair and a conceptual EV packaging assembly. It includes revisioned canonical state, deterministic gear calculations, a browser CAD mesh preview, a vector vehicle layout drawing, revision-bound artifacts, an interactive engineering lesson, and a local developer portal.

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

Keep the startup command in its terminal. Press **Ctrl+C** there to stop the Next.js and API child processes together. For production mode, run `npm run build:web` and then `npm start`; use the same health check.

### CadQuery / Open CASCADE on Windows

CadQuery and its Open CASCADE bindings are installed as Python dependencies through `uv sync`; the supported Python range is constrained because native CAD wheels are runtime-specific. Do not mix a separately installed OCCT runtime or another Python environment into `.venv`. Verify installation with `uv run --group dev python -c "import cadquery, OCP; print(cadquery.__version__)"` and the focused geometry test `uv run --group dev pytest services/api/tests/test_gear_drawing_unit.py -q`. If dependency resolution reports no compatible wheel or the import fails, stop and follow the official CadQuery installation guidance for the installed Windows/Python combination; do not report the app as CAD-ready based on a successful web build alone. Native OCCT access violations have occurred in the full test suite on Windows and are documented as environment/runtime failures, not passing tests.

This setup has been exercised in the repository's current Windows/Python 3.12 environment. A pristine Windows machine installation is not independently certified by that fact; the checks above are required on the target machine.

The app writes its one active project to `data/project.json` and generated CAD/report outputs plus `artifact-index.json` to `artifacts/`. Project writes validate the full candidate and replace the JSON file atomically. Artifact metadata records revision, generator/report version and SHA-256; older artifacts are retained and marked stale in `GET /api/v1/artifacts`. Persistence is single-process/single-writer and is not multi-writer safe. `npm test` runs API, engineering-reference, persistence, geometry, and frontend contract tests; `npm run build:web` checks the production Next.js build.

## Demonstration

Submit a supported gear prompt or the two-seat EV prompt. Review source-tagged inputs and assumed packaging defaults before committing. The EV creates separate frame, wheel/tire, body and propulsion packaging solids in CadQuery, with a shared project revision. Its Studio parameter panel edits supported geometry dimensions against the current revision, regenerates and verifies candidate solids, then commits or displays validation/conflict errors. Generate family drawings, assembly STEP/STL, individual component STEP/STL, or the revision-locked ZIP package from the artifact panel. The EV is conceptual packaging geometry: the 300 km value remains a target; mass, range calculation, strength, crashworthiness, safety, thermal design and production suitability are unsupported. Gear inputs keep their existing edit flow. Learn progress is browser-local. Optional local Ollama integration can propose uncommitted extraction results and answer selected-component questions using project context; deterministic calculations and CAD stay authoritative.

## Current API

- `GET /api/v1/health`
- `GET /api/v1/project`
- `PATCH /api/v1/project` with numeric fields `pinion_teeth`, `gear_teeth`, `module_mm`, `pressure_angle_deg`, `face_width_mm`, `input_torque_Nm`, `input_speed_rpm`
- `GET /api/v1/design-families`, `POST /api/v1/project/initialize`, and `POST /api/v1/project/demo`
- `POST /api/v1/project/interpret` returns a deterministic typed proposal by default; opt-in local model proposals pass the same schema and remain uncommitted
- `POST /api/v1/specifications/propose` returns a versioned reviewable spur-gear or EV packaging specification
- `POST /api/v1/project/vehicle/generate` commits reviewed EV parameters with an optimistic revision guard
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
- `GET /api/v1/model/status`, `POST /api/v1/components/explain`, and `POST /api/v1/project/change-impact` provide optional local-model assistance and read-only component/change analysis
- `/api/v1/learning/*` provides opt-in redacted trace capture, human review/curation, and split validation; capture is disabled by default
- `/api/v1/models/registry*` provides checksummed candidate lifecycle, approval, activation, and rollback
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

Gear geometry uses spline-interpolated mathematical involute flanks for ordinary unshifted external spur gears, with editable pressure angle (14–30°, assumed 20° when omitted), addendum `m`, dedendum `1.25m`, zero nominal backlash, and an explicitly approximate straight radial root connector. CadQuery/Open CASCADE builds the solids and STEP/STL artifacts. The profile is not manufacturing-ready. Contact, interference, backlash fit, tolerances, material strength, fatigue, thermal behavior, and solver-based performance are not established. Persistence remains one local JSON project with no authentication, multi-user isolation, database, object store, or production security controls. Deterministic extraction remains the default; optional local-model inference has not passed a live smoke test on this machine.

## Development status

See [docs/api.md](docs/api.md), [docs/model-strategy.md](docs/model-strategy.md), [docs/feature-status.md](docs/feature-status.md), [docs/engineering-methods.md](docs/engineering-methods.md), [docs/engineering-reference-validation.md](docs/engineering-reference-validation.md), [docs/architecture.md](docs/architecture.md), [docs/security.md](docs/security.md), [docs/roadmap.md](docs/roadmap.md), [docs/sprint-3-audit.md](docs/sprint-3-audit.md), [docs/sprint-4-geometry-readability.md](docs/sprint-4-geometry-readability.md), [docs/completion-analysis-report.md](docs/completion-analysis-report.md), [docs/product-completion-matrix.md](docs/product-completion-matrix.md), [data/learning/README.md](data/learning/README.md), and [ml-training/README.md](ml-training/README.md). Tooth strength and complete physical verification remain out of scope; successful model inference and training have not been established.
