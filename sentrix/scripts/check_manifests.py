#!/usr/bin/env python3
"""CI gate: every Kubernetes manifest must parse and be well-formed."""
import glob
import sys

import yaml

total = 0
for path in sorted(glob.glob("infra/k8s/*.yaml")):
    docs = [d for d in yaml.safe_load_all(open(path)) if d]
    for doc in docs:
        if "kind" not in doc or "metadata" not in doc:
            print(f"ERROR: {path} has a malformed document", file=sys.stderr)
            sys.exit(1)
    total += len(docs)
    print(f"{path}: {len(docs)} resources")

if total < 15:
    print(f"ERROR: only {total} resources found; manifest set looks incomplete", file=sys.stderr)
    sys.exit(1)
print(f"TOTAL: {total} resources valid")
