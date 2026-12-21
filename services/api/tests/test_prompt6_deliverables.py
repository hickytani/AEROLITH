from __future__ import annotations

import hashlib
import io
import json
from threading import Thread
from zipfile import ZipFile

from fastapi.testclient import TestClient

from aeropkmech import store
from aeropkmech.drawings import MECHANICAL_DRAWING_VERSION, mechanical_assembly_reference_pdf
from aeropkmech.main import app
from aeropkmech.mechanical import default_mechanical_design


def test_mechanical_reference_drawing_carries_cad_envelopes_and_title_block():
    design = default_mechanical_design()
    design.revision = 8
    pdf = mechanical_assembly_reference_pdf(design)
    assert pdf.startswith(b"%PDF-")
    assert MECHANICAL_DRAWING_VERSION.encode() in pdf
    assert b"TOP VIEW \\(X-Y\\)" in pdf
    assert b"FRONT VIEW \\(X-Z\\)" in pdf
    assert b"END VIEW \\(Y-Z\\)" in pdf
    assert b"AER-MECH-" in pdf
    assert b"REVISION 8" in pdf
    assert b"SCALE" in pdf
    assert b"UNITS mm" in pdf
    assert b"NOT FOR MANUFACTURE" in pdf
    assert b'"source_revision":8' in pdf
    assert b'"component_bounds_mm"' in pdf
    assert b"CAD BOUNDING DIMENSIONS \\(mm\\) - REF" in pdf


def test_unified_drawing_rejects_stale_revision_before_generation(tmp_path, monkeypatch):
    design = default_mechanical_design()
    design.revision = 8
    monkeypatch.setattr(store, "DATA_DIR", tmp_path / "data")
    monkeypatch.setattr(store, "STATE_FILE", tmp_path / "data" / "project.json")
    store.save(design)
    monkeypatch.setattr("aeropkmech.main.ARTIFACTS", tmp_path / "artifacts")
    monkeypatch.setattr(
        "aeropkmech.main.mechanical_assembly_reference_pdf",
        lambda _design: (_ for _ in ()).throw(AssertionError("drawing must not be generated for a stale request")),
    )
    response = TestClient(app).get("/api/v1/project/drawing.pdf?expected_revision=7")
    assert response.status_code == 409
    assert response.headers["x-design-revision"] == "8"
    assert not (tmp_path / "artifacts").exists()


def test_unified_drawing_discards_revision_changed_during_generation(tmp_path, monkeypatch):
    design = default_mechanical_design()
    design.revision = 8
    monkeypatch.setattr(store, "DATA_DIR", tmp_path / "data")
    monkeypatch.setattr(store, "STATE_FILE", tmp_path / "data" / "project.json")
    store.save(design)
    monkeypatch.setattr("aeropkmech.main.ARTIFACTS", tmp_path / "artifacts")

    def generate(_design):
        updated = design.model_copy(deep=True)
        updated.revision += 1
        writer = Thread(target=store.save, args=(updated,))
        writer.start()
        writer.join(timeout=5)
        assert not writer.is_alive()
        return b"%PDF-1.4 stale-generation"

    monkeypatch.setattr("aeropkmech.main.mechanical_assembly_reference_pdf", generate)
    response = TestClient(app).get("/api/v1/project/drawing.pdf?expected_revision=8")
    assert response.status_code == 409
    assert response.headers["x-design-revision"] == "9"
    assert list((tmp_path / "artifacts").iterdir()) == []


def test_gear_deliverables_zip_contains_reopened_geometry_and_revision_manifest(tmp_path, monkeypatch):
    design = store.default_design()
    monkeypatch.setattr(store, "load", lambda: design)
    monkeypatch.setattr("aeropkmech.main.ARTIFACTS", tmp_path / "artifacts")
    response = TestClient(app).get(f"/api/v1/project/deliverables.zip?expected_revision={design.revision}")
    assert response.status_code == 200, response.text[:500]
    assert response.headers["content-type"] == "application/zip"
    assert response.headers["x-design-revision"] == str(design.revision)
    assert response.headers["x-cad-roundtrip-valid"] == "true"
    with ZipFile(io.BytesIO(response.content)) as archive:
        names = set(archive.namelist())
        assert {"assembly.step", "assembly.stl", "drawing.pdf", "bom.json", "project.json", "manifest.json"} <= names
        assert {"components/pinion.stl", "components/gear.stl"} <= names
        manifest = json.loads(archive.read("manifest.json"))
        assert manifest["project_id"] == design.id
        assert manifest["family_id"] == design.family
        assert manifest["revision"] == design.revision
        assert manifest["units"] == "mm"
        assert manifest["component_ids"] == ["pinion", "gear"]
        assert manifest["validation_status"] == "PASSED"
        assert all(item["revision"] == design.revision for item in manifest["files"])
        assert all(item["validation"]["valid"] for item in manifest["files"] if item["path"].endswith((".step", ".stl")))
        assert all(
            item["sha256"] == hashlib.sha256(archive.read(item["path"])).hexdigest()
            for item in manifest["files"]
        )
        assert archive.read("assembly.step").startswith(b"ISO-10303-21;")
        assert archive.read("drawing.pdf").startswith(b"%PDF-")


def test_component_step_route_roundtrips_and_rejects_stale_revision(tmp_path, monkeypatch):
    design = store.default_design()
    monkeypatch.setattr(store, "load", lambda: design)
    monkeypatch.setattr("aeropkmech.main.ARTIFACTS", tmp_path / "artifacts")
    client = TestClient(app)
    stale = client.get("/api/v1/geometry/pinion.step?revision=2")
    assert stale.status_code == 409
    response = client.get(f"/api/v1/geometry/pinion.step?revision={design.revision}")
    assert response.status_code == 200, response.text[:500]
    assert response.content.startswith(b"ISO-10303-21;")
    assert response.headers["x-geometry-component-id"] == "pinion"
    assert response.headers["x-geometry-revision"] == str(design.revision)
    assert response.headers["x-geometry-format"] == "step"
    assert response.headers["x-cad-roundtrip-valid"] == "true"
