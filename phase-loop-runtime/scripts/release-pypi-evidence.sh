#!/usr/bin/env bash
set -euo pipefail

scripts="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"

gate() {
  shopt -s nullglob
  local wheels=(dist/*.whl)
  if [ "${#wheels[@]}" -ne 1 ]; then
    echo "::error::expected exactly one release wheel, found ${#wheels[@]}"
    exit 1
  fi
  if [[ ! -f ${wheels[0]} || -L ${wheels[0]} ]]; then
    echo "::error::expected a regular release wheel"
    exit 1
  fi
  GATE_A_WHEEL="$(realpath "${wheels[0]}")"
  export GATE_A_WHEEL
  bash "$scripts/gate_a_cleanroom.sh"
  printf 'GATE_A_WHEEL=%s\n' "$GATE_A_WHEEL" >> "$GITHUB_ENV"
}

provision() {
  python -m venv "$RUNNER_TEMP/seat-profile-evaluator"
  "$RUNNER_TEMP/seat-profile-evaluator/bin/python" -I -m pip --isolated install \
    --disable-pip-version-check --only-binary=:all: --require-hashes \
    -r "$scripts/seat-profile-receipt.requirements.txt"
}

sandbox_launch_failed() {
  printf '%s\n' '{"error":"evaluator_sandbox_launch_failed"}'
}

evaluate() (
  local evaluator="$RUNNER_TEMP/seat-profile-evaluator"
  local base output status wheel_sha256
  if ! base="$("$evaluator/bin/python" -I -c 'import sys; print(sys.base_prefix)')" || [[ ! -d $base ]]; then
    sandbox_launch_failed
    exit 1
  fi
  if ! output="$(mktemp "$RUNNER_TEMP/seat-profile-evaluate.XXXXXX")"; then
    sandbox_launch_failed
    exit 1
  fi
  trap 'rm -f -- "$output"' EXIT
  wheel_sha256="$(sha256sum < "$GATE_A_WHEEL")"
  wheel_sha256="${wheel_sha256%% *}"
  if ! ulimit -v 786432; then
    sandbox_launch_failed
    exit 1
  fi
  if timeout -k 2 30 bwrap --unshare-all --die-with-parent --new-session --cap-drop ALL \
      --clearenv --setenv HOME /home/evaluator --setenv LC_ALL C.UTF-8 \
      --setenv LD_LIBRARY_PATH "$base/lib" \
      --ro-bind /usr/lib /usr/lib --symlink usr/lib /lib \
      --ro-bind /usr/lib64 /usr/lib64 --symlink usr/lib64 /lib64 \
      --ro-bind "$base" "$base" --ro-bind "$evaluator" "$evaluator" \
      --ro-bind "$scripts/seat_profile_receipt.py" /seat_profile_receipt.py \
      --ro-bind "$scripts/seat-fixed-system-mounts.v1.json" /mounts.json \
      --ro-bind "$GATE_A_WHEEL" /candidate.whl \
      --dev /dev --dir /home/evaluator --size 402653184 --tmpfs /tmp --chdir /tmp \
      -- "$evaluator/bin/python" -I -B /seat_profile_receipt.py \
      --wheel /candidate.whl --fixed-mounts-json /mounts.json \
      --expected-wheel-sha256 "$wheel_sha256" > "$output"
  then
    cat -- "$output"
  else
    status=$?
    if [[ $status == 124 ]]; then
      printf '%s\n' '{"error":"evaluator_timeout"}'
    elif [[ -s $output ]]; then
      cat -- "$output"
    elif [[ $status == 137 ]]; then
      # Killed after starting: the forced stop that follows a timeout, or a memory kill.
      printf '%s\n' '{"error":"evaluator_compute_failed"}'
    else
      sandbox_launch_failed
    fi
    exit "$status"
  fi
)

assemble() (
  local receipt status
  receipt="$(mktemp "$RUNNER_TEMP/seat-profile-receipt.XXXXXX")"
  trap 'rm -f -- "$receipt"' EXIT
  if evaluate > "$receipt"; then
    "$RUNNER_TEMP/seat-profile-evaluator/bin/python" "$scripts/release_bundle.py" \
      assemble "$GATE_A_WHEEL" "$receipt"
  else
    status=$?
    cat -- "$receipt" >&2
    exit "$status"
  fi
  printf 'name=phase-loop-runtime-dist-%s\n' "$GITHUB_RUN_ATTEMPT" >> "$GITHUB_OUTPUT"
)

provision_verifier() {
  provision
  printf 'RELEASE_EVIDENCE_PYTHON=%s\n' "$RUNNER_TEMP/seat-profile-evaluator/bin/python" >> "$GITHUB_ENV"
}

bind() {
  "$RUNNER_TEMP/seat-profile-evaluator/bin/python" "$scripts/release_bundle.py" bind
}

bundle_tool() {
  local python="${RELEASE_EVIDENCE_PYTHON:-}"
  if [[ ! -x $python ]]; then
    echo '::error::Bundle verification requires the configured Python interpreter.' >&2
    exit 1
  fi
  "$python" "$scripts/release_bundle.py" "$@"
}

verify() (
  local bundle="$1"
  bundle_tool verify "$bundle"
  cd -- "$bundle"
  sha256sum --check release/SHA256SUMS
)

record() (
  local bundle="$1"
  local staging
  staging="$(mktemp -d)"
  trap 'rm -rf -- "$staging"' EXIT
  mkdir "$staging/assets"
  cp -- "$bundle"/dist/* "$bundle"/release/*.json "$bundle"/release/*.py "$staging/assets/"
  cp -- "$bundle/release/SHA256SUMS.release" "$staging/assets/SHA256SUMS"
  (cd -- "$staging/assets" && sha256sum --check SHA256SUMS)
  if ! bundle_tool record "$bundle" "$staging"; then
    echo "::error::GitHub release recording failed. For a draft conflict, inspect it and delete the offending asset or the draft. Rerun only the failed recorder. Conflicting assets on a published release require a new version." >&2
    exit 1
  fi
)

case "$1" in
  gate|provision|evaluate|assemble|bind|verify|record) "$@" ;;
  provision-verifier) provision_verifier ;;
  fetch|prepare-attestation) bundle_tool "$@" ;;
  *) echo 'Unknown release evidence command.' >&2; exit 2 ;;
esac
