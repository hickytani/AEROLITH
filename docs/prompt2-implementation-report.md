# AEROLITH — Prompt 2/5 Implementation Report
## Parametric CAD Engine & Multi-Domain Engineering System Generation

### 1. Reusable Parametric CAD Engine (`services/api/aeropkmech/cad_engine.py`)
Implemented typed geometric parameters, assembly constraint models, reusable feature-based CadQuery builders, and Open CASCADE validation:
- **Typed Models**: `GeometricParameter`, `CoordinateFrame`, `AssemblyConstraint`, `SolidValidationResult`, `IntersectionCheckResult`, `GearMeshValidationResult`, `CADValidationReport`.
- **Feature-Based Builders**:
  - `chamfered_plate_with_holes()` — rectangular mounting plate with corner chamfers, primary bolt holes, and optional extra hole groups.
  - `pillow_block_housing()` — flanged bearing housing seated on baseplate with pedestal, bore, and mounting ear holes.
  - `stepped_shaft_with_keyway()` — stepped drive shaft along X with central collar and DIN 6885 keyway at coupling end.
  - `flanged_coupling()` — shaft coupling with hub boss, flange collar, bore, and bolt circle.
  - `hex_fastener()` — hex-head bolt with washer seated at Z datum.
  - `gusseted_bracket()` — L-bracket with triangular stiffening gusset and mounting holes.
  - `brake_rotor_disc()` — vehicle disc-brake rotor oriented on XZ wheel plane.
- **Validation & Dependency Utilities**:
  - `validate_solid()` — OCCT BRep validity (`isValid()`), positive finite volume, and bounding box measurement.
  - `validate_assembly_intersections()` — bounding-box overlap detection and optional OCCT boolean intersection checks distinguishing expected mating pairs from non-mating interference.
  - `validate_gear_mesh()` — nominal center distance check, transverse contact ratio calculation, undercut risk check, and optional OCCT solid intersection check.
  - `compute_affected_components()` — deterministic dependency-aware regeneration mapping.

### 2. Mechanical Power Transmission & General Mechanical (`services/api/aeropkmech/mechanical.py`, `assemblies.py`, `modifications.py`)
- Upgraded `mechanical_component_solids()` to build all 6 components (`baseplate`, `pillow_left`, `pillow_right`, `shaft`, `coupling`, `fasteners`) using `cad_engine` feature builders.
- Adjusted `_bearing_positions_x()` to prevent axial interference between `pillow_right` and `coupling` (caught by `validate_assembly_intersections()`).
- Added `mechanical_assembly_constraints()` returning 6 typed `AssemblyConstraint` records (`planar_mate`, `coaxial`, `bolted_joint`).
- Added `mechanical_cad_validation()` returning `CADValidationReport`.
- Added `_mechanical_assembly()` in `assemblies.py` and wired `build_assembly_evidence()` and `main.py:response()` so `mechanical_assembly` returns real assembly evidence instead of a `PARTIAL` placeholder.
- Extended `modifications.py` (`MECHANICAL_COMPONENT_PARAMETER_MAP`, `_preview_mechanical_edit`) and `POST /api/v1/project/component-edit/apply` in `main.py` to support component-level preview and revision-safe modification for `mechanical_assembly`.

### 3. Electric Vehicle System (`services/api/aeropkmech/automotive.py`)
- Added editable `SourcedValue` parameters to `VehicleParameters`, `VehicleParameterEditRequest`, `VEHICLE_EDITABLE_PARAMETERS`, and `VEHICLE_COMPONENT_PARAMETER_DEPENDENCIES`:
  - `battery_pack_length_mm` (default 1250 mm)
  - `battery_pack_width_mm` (default 1050 mm)
  - `battery_pack_height_mm` (default 150 mm)
  - `brake_rotor_diameter_mm` (default 310 mm)
- Connected `battery-pack-envelope` dimensions directly to `battery_pack_*` parameters.
- Added 4 brake rotor solids (`brake-disc-front-left`, `brake-disc-front-right`, `brake-disc-rear-left`, `brake-disc-rear-right`) built with `cad_engine.brake_rotor_disc()`, bringing EV component count from 27 to 31.

### 4. CAD Validation API Endpoints (`services/api/aeropkmech/main.py`)
- `GET /api/v1/project/cad-validation` — runs family-specific solid, intersection, and gear-mesh validation across `spur_gear_pair`, `mechanical_assembly`, and `electric_vehicle`.
- `GET /api/v1/gear/validate` — runs `cad_engine.validate_gear_mesh()` on the active `spur_gear_pair` design.

### 5. Example Projects (`data/examples/`)
- `example_spur_gear_pair.json`
- `example_mechanical_shaft_assembly.json`
- `example_ev_compact.json`

### 6. Explicit Limitations & Next Phase (Prompt 3)
- **What remains conceptual / unverified**:
  - Finite element analysis (FEA), contact stress / Hertzian pitting analysis, dynamic tooth-root interference kinematics, fatigue life with Kt/surface finish factors, and thermal/range vehicle simulation are **not** claimed or implemented.
  - EV components remain packaging envelopes and interface primitives rather than detailed structural or crashworthy assemblies.
- **Prompt 3 Focus**:
  - Deepen engineering calculation engine, material-allowable verification, fatigue/safety factor workflows, and technical drawing/documentation generation.
