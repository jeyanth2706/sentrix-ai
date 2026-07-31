#!/usr/bin/env python3
"""CI gate: the OpenAPI schema must build and must not silently shrink."""
import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from app.main import app

schema = app.openapi()
methods = ("get", "post", "put", "patch", "delete")
ops = sum(len([m for m in v if m in methods]) for v in schema["paths"].values())

print(f"{len(schema['paths'])} paths, {ops} operations")

if ops < 80:
    print(f"ERROR: API surface dropped to {ops} operations (expected 80+)", file=sys.stderr)
    sys.exit(1)

with open("/tmp/openapi.json", "w") as fh:
    json.dump(schema, fh, indent=2)
print("OpenAPI schema valid")
