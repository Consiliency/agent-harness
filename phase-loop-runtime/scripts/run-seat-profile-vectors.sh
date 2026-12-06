#!/usr/bin/env bash
set -euo pipefail

runtime="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
cd -- "$runtime"
if [[ ! -f pyproject.toml || ! -f scripts/seat_profile_receipt.py || ! -d src/phase_loop_runtime ]]; then
  echo "Seat profile vectors require the matching repository checkout." >&2
  exit 1
fi
export PYTHONPATH=src
exec timeout 240 "${SEAT_VECTOR_PYTHON:-python3}" -m pytest -p no:cacheprovider -q tests/test_release_evidence.py
