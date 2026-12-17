"""Regenerate skill/en-GB.json from voicebridge/intents.py, then refresh the copy inside setup/index.html.

Usage: python skill/build_model.py && python setup/build.py
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from voicebridge.intents import interaction_model  # noqa: E402

out = Path(__file__).with_name("en-GB.json")
out.write_text(json.dumps(interaction_model(), indent=2) + "\n", encoding="utf-8")
print(f"wrote {out}")
