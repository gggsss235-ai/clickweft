"""Save and reopen journeys. A ``.clickweft`` file is a ZIP of PNGs plus JSON."""

from __future__ import annotations

import json
import zipfile
from dataclasses import asdict
from pathlib import Path

from PIL import Image

from recorder import Step

FORMAT = 1
EXTENSION = ".clickweft"


def save(steps: list[Step], path: str | Path, columns: int = 3,
         title: str = "User Journey") -> Path:
    path = Path(path)
    partial = path.with_name(path.name + ".tmp")
    try:
        with zipfile.ZipFile(partial, "w", zipfile.ZIP_STORED) as archive:  # PNGs are compressed
            records = []
            for number, step in enumerate(steps, start=1):
                name = f"images/step-{number:04d}.png"
                archive.write(step.image_path, name)
                record = {key: value for key, value in asdict(step).items()
                          if key not in ("image_path", "original_path")}
                record["image_path"] = name
                if step.original_path:  # keep the untouched capture so "Restore original" works
                    record["original"] = f"images/original-{number:04d}.png"
                    archive.write(step.original_path, record["original"])
                records.append(record)
            data = {"format": FORMAT, "title": title, "columns": columns, "steps": records}
            archive.writestr("journey.json", json.dumps(data, ensure_ascii=False, indent=2))
        partial.replace(path)  # never leave a half-written project behind
    finally:
        partial.unlink(missing_ok=True)
    return path


def load(path: str | Path, folder: Path) -> tuple[list[Step], str, int]:
    """Unpack into ``folder`` and return (steps, title, columns)."""
    try:
        with zipfile.ZipFile(path) as archive:
            data = json.loads(archive.read("journey.json"))
            if data["format"] != FORMAT:
                raise ValueError("This project was made by a different version of ClickWeft.")
            steps = []
            for number, record in enumerate(data["steps"], start=1):
                # File names are our own, so a crafted archive cannot escape the folder.
                target = folder / f"step-{number:04d}.png"
                target.write_bytes(archive.read(record["image_path"]))
                with Image.open(target) as image:
                    width, height = image.size
                steps.append(Step(
                    image_path=target, width=width, height=height,
                    x=int(record["x"]), y=int(record["y"]),
                    screen_x=int(record["screen_x"]), screen_y=int(record["screen_y"]),
                    button=str(record["button"]), caption=str(record["caption"]),
                    window_title=str(record.get("window_title", "")),
                    taken_at=str(record.get("taken_at", "")),
                    marker=bool(record.get("marker", True)),
                    keys=str(record.get("keys", ""))))  # absent in files from before 1.4
                if record.get("original"):
                    original = folder / f"original-{number:04d}.png"
                    original.write_bytes(archive.read(record["original"]))
                    steps[-1].original_path = original
                    steps[-1].original_x = int(record.get("original_x", 0))
                    steps[-1].original_y = int(record.get("original_y", 0))
        return steps, str(data.get("title", "User Journey")), min(5, max(1, int(data.get("columns", 3))))
    except (KeyError, TypeError, zipfile.BadZipFile, OSError) as error:
        raise ValueError(f"Not a readable ClickWeft project ({error}).") from error
