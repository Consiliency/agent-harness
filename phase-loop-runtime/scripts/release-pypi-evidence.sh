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

evaluate() {
  local evaluator="$RUNNER_TEMP/seat-profile-evaluator"
  local base
  base="$("$evaluator/bin/python" -I -c 'import sys; print(sys.base_prefix)')"
  (
    ulimit -v 786432
    timeout -k 2 30 bwrap --unshare-all --die-with-parent --new-session --cap-drop ALL \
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
      --wheel /candidate.whl --fixed-mounts-json /mounts.json
  )
}

assemble() (
  local receipt status
  receipt="$(mktemp "$RUNNER_TEMP/seat-profile-receipt.XXXXXX")"
  trap 'rm -f -- "$receipt"' EXIT
  if evaluate > "$receipt"; then
    "$RUNNER_TEMP/seat-profile-evaluator/bin/python" "$scripts/release_bundle.py" \
      assemble "$GATE_A_WHEEL" "$receipt"
  else
    status=$?
    if [[ $status == 124 ]]; then
      printf '%s\n' '{"error":"evaluator_timeout"}' >&2
    else
      cat -- "$receipt" >&2
    fi
    exit "$status"
  fi
  printf 'name=phase-loop-runtime-dist-%s\n' "$GITHUB_RUN_ATTEMPT" >> "$GITHUB_OUTPUT"
)

verify() (
  local bundle="$1"
  python "$scripts/release_bundle.py" verify "$bundle"
  cd -- "$bundle"
  sha256sum --check release/SHA256SUMS
)

record() (
  local bundle="$1"
  local staging version name recovery
  staging="$(mktemp -d)"
  trap 'rm -rf -- "$staging"' EXIT
  mkdir "$staging/assets"
  cp -- "$bundle"/dist/* "$bundle"/release/*.json "$bundle"/release/*.py "$staging/assets/"
  cp -- "$bundle/release/SHA256SUMS.release" "$staging/assets/SHA256SUMS"
  cd -- "$staging/assets"
  sha256sum --check SHA256SUMS
  local assets=(*)

  # A failed release-record job can be rerun without republishing to PyPI.
  if gh release view "$GITHUB_REF_NAME" --repo "$GITHUB_REPOSITORY" \
      --json isDraft > "$staging/existing.json"; then
    recovery="Inspect $GITHUB_REF_NAME: restore missing or mismatched assets from this run's distribution artifact, publish the draft if appropriate, then rerun only this failed job. Do not republish to PyPI."
    if ! jq -e '.isDraft == false' "$staging/existing.json" > /dev/null; then
      echo "::error::Existing release is still a draft. $recovery"
      exit 1
    fi
    for name in "${assets[@]}"; do
      if ! gh release download "$GITHUB_REF_NAME" --repo "$GITHUB_REPOSITORY" \
          --pattern "$name" --dir "$staging"; then
        echo "::error::Cannot verify existing asset $name. $recovery"
        exit 1
      fi
      if ! cmp --silent "$name" "$staging/$name"; then
        echo "::error::Existing asset $name differs from the verified publication artifact. $recovery"
        exit 1
      fi
    done
    echo "Published GitHub Release and every expected asset verified for $GITHUB_REF_NAME"
    exit 0
  fi

  version="${GITHUB_REF_NAME#v}"
  {
    printf 'phase-loop-runtime %s.\n\n' "$version"
    printf 'Published through GitHub Actions trusted publishing to [PyPI](https://pypi.org/project/phase-loop-runtime/%s/).\n\n' "$version"
    printf '[Publication run](%s/%s/actions/runs/%s). The attached wheel and sdist are the verified publication artifacts; nothing was rebuilt.\n' \
      "$GITHUB_SERVER_URL" "$GITHUB_REPOSITORY" "$GITHUB_RUN_ID"
  } > "$staging/NOTES.md"
  gh release create "$GITHUB_REF_NAME" --repo "$GITHUB_REPOSITORY" \
    --verify-tag --title "phase-loop-runtime $version" \
    --notes-file "$staging/NOTES.md" "${assets[@]}"
)

case "$1" in
  gate|provision|evaluate|assemble|verify|record) "$@" ;;
  *) echo 'Expected gate, provision, evaluate, assemble, verify or record.' >&2; exit 2 ;;
esac
