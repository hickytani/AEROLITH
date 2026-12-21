from __future__ import annotations

import argparse
import json
from pathlib import Path

from aeropkmech.families import get_family


SAMPLES = (
    ("sample-spur-gear", "spur_gear_pair", "18/54-tooth spur gear reference example."),
    ("sample-mechanical-assembly", "mechanical_assembly", "Shaft and pillow-block assembly example."),
    ("sample-electric-vehicle", "electric_vehicle", "Conceptual electric vehicle packaging example."),
)


def main() -> None:
    parser = argparse.ArgumentParser(description="Create non-overwriting AEROLITH sample project JSON files.")
    parser.add_argument("--output-dir", type=Path, default=Path("examples/projects"))
    args = parser.parse_args()

    output_dir = args.output_dir
    targets = [output_dir / f"{project_id}.json" for project_id, _, _ in SAMPLES]
    existing = [path for path in targets if path.exists()]
    if existing:
        raise SystemExit(
            "Refusing to overwrite existing sample/project data: "
            + ", ".join(str(path) for path in existing)
        )

    designs = []
    for project_id, family_id, prompt in SAMPLES:
        design = get_family(family_id, "1.0").default_design()
        data = design.model_dump(mode="json")
        data["id"] = project_id
        data["revision"] = 1
        if "source_prompt" in data:
            data["source_prompt"] = prompt
        designs.append((project_id, data))

    output_dir.mkdir(parents=True, exist_ok=True)
    for project_id, data in designs:
        target = output_dir / f"{project_id}.json"
        with target.open("x", encoding="utf-8", newline="\n") as stream:
            json.dump(data, stream, indent=2, ensure_ascii=False)
            stream.write("\n")
        print(target)


if __name__ == "__main__":
    main()
