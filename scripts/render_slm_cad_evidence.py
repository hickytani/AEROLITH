"""Render persisted generated CAD drafts for inspection using their real OCCT tessellation."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from mpl_toolkits.mplot3d.art3d import Poly3DCollection

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "services" / "api"))
from aeropkmech.cad_generation import geometry  # noqa: E402

OUT = ROOT / "docs" / "evidence" / "slm-core"
CASES = [
    ("5f6a9929-621f-4afa-a29f-8be700c9bcd3", "Perforated mounting plate · SLM CAD"),
    ("7a9363a1-ce39-49bd-8093-c4d00af5ea05", "Edited cylinder · named radius +1 mm"),
]

for draft_id, title in CASES:
    draft, result = geometry(draft_id)
    shape = result["assembly"].val()
    vertices, triangles = shape.tessellate(0.15, 0.15)
    xyz = [(v.x, v.y, v.z) for v in vertices]
    faces = [[xyz[index] for index in tri] for tri in triangles]
    fig = plt.figure(figsize=(10, 7), dpi=150, facecolor="#f7fafc")
    ax = fig.add_subplot(111, projection="3d", facecolor="#f7fafc")
    collection = Poly3DCollection(faces, facecolor="#2086a2", edgecolor="#17475a", linewidth=0.12, alpha=1.0)
    ax.add_collection3d(collection)
    bounds = result["bounds_mm"]
    center = [(max(v[i] for v in xyz) + min(v[i] for v in xyz)) / 2 for i in range(3)]
    span = max(bounds.values()) * 0.65
    ax.set_xlim(center[0] - span, center[0] + span); ax.set_ylim(center[1] - span, center[1] + span); ax.set_zlim(center[2] - span, center[2] + span)
    ax.set_box_aspect((max(bounds["x"], 1), max(bounds["y"], 1), max(bounds["z"], 1)))
    ax.view_init(elev=27, azim=-48); ax.set_axis_off()
    fig.suptitle(title, x=0.04, y=0.96, ha="left", fontsize=15, weight="bold", color="#172b3a")
    fig.text(0.045, 0.89, f"{bounds['x']:.1f} × {bounds['y']:.1f} × {bounds['z']:.1f} mm  ·  {draft['geometry']['solid_count']} solid  ·  generated with {len(draft['document']['operations'])} operations", color="#365264", fontsize=10)
    fig.text(0.045, 0.04, "Open CASCADE tessellation of saved SLM CAD draft. Geometric visualization only; no engineering verification.", color="#536975", fontsize=8)
    fig.savefig(OUT / ("render-" + ("plate" if "Perforated" in title else "cylinder") + ".png"), bbox_inches="tight", facecolor=fig.get_facecolor())
    plt.close(fig)

print(json.dumps({"rendered": ["render-plate.png", "render-cylinder.png"]}))
