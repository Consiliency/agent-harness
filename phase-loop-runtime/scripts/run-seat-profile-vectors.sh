#!/usr/bin/env bash
set -euo pipefail

runtime="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
cd -- "$runtime"
export PYTHONPATH=src
exec timeout 240 "${SEAT_VECTOR_PYTHON:-python3}" -m pytest -p no:cacheprovider -q tests/test_release_evidence.py
