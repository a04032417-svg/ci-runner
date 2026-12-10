"""Writes openapi.json for API marketplaces (RapidAPI imports it directly)."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from runtimes.api.app import app  # noqa: E402

Path(__file__).with_name("openapi.json").write_text(json.dumps(app.openapi(), indent=2))
print("openapi.json written")
