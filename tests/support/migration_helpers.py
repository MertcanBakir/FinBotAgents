"""Utilities for isolated migration planning tests."""

import hashlib
import json
import shutil

from deploy.personal import migrate
from tests.support.paths import PROJECT_ROOT

SOURCE = PROJECT_ROOT / "deploy/migrations"


def bundle(tmp_path):
    destination = tmp_path / "migrations"
    shutil.copytree(SOURCE, destination)
    # Synthetic migrations remain independent of future real production files.
    manifest = destination / "manifest.json"
    data = json.loads(manifest.read_text())
    for entry in data["migrations"]:
        (destination / entry["file"]).unlink()
    data["migrations"] = []
    manifest.write_text(json.dumps(data))
    return destination


def add_file(directory, text, name="20261030000000_add_optional_note.sql", **metadata):
    raw = text.encode()
    (directory / name).write_bytes(raw)
    manifest = directory / "manifest.json"
    data = json.loads(manifest.read_text())
    data["migrations"].append({"file": name, "sha256": hashlib.sha256(raw).hexdigest(),
                               "backwards_compatible": True, **metadata})
    manifest.write_text(json.dumps(data))
    return migrate.load(directory)
