#!/usr/bin/env bash
# Gate A (DECOUPLE / IF-0-DECOUPLE-1): mechanical clean-room independence proof.
#
# Build a wheel, install it into an isolated venv with NO dotfiles checkout
# reachable and user-site disabled, then assert that:
#   - the runtime imports and `phase-loop --version` works (gp bridge smoke);
#   - version / status / dry-run / execute --bundle all run against that exact
#     wheel artifact;
#   - no resolved BAML / skill-root / manifest / import path points under the
#     dotfiles checkout; everything resolves under the isolated site-packages.
#
# The phase PASSES iff this script exits 0. Usable standalone or via
# tests/test_gate_a_wheel_isolation.py.
set -euo pipefail

PYTHON="${PYTHON:-python3}"
case "$PYTHON" in
  */*)
    _python_resolved="$PYTHON"
    ;;
  *)
    # Search PATH for an external executable only; never match shell builtins/functions
    # or accidentally treat a builtin name as a file in the current directory.
    _python_resolved="$(type -P -- "$PYTHON" 2>/dev/null || true)"
    ;;
esac
if [ -z "$_python_resolved" ] || [ ! -f "$_python_resolved" ] || [ ! -x "$_python_resolved" ]; then
  echo "GATE-A FAIL: Python >= 3.12 required, but PYTHON='$PYTHON' was not found" >&2
  exit 1
fi
# Resolve relative paths (including commands found via relative PATH entries) to an
# absolute path before any `cd`, using physical parent resolution (`cd -P`, empty CDPATH)
# while preserving any virtualenv symlink on the basename.
case "$_python_resolved" in
  /*) PYTHON="$_python_resolved" ;;
  *)
    _py_dir="$(dirname -- "$_python_resolved")"
    _py_base="$(basename -- "$_python_resolved")"
    _py_abs="$(CDPATH= cd -P -- "$_py_dir" >/dev/null && pwd -P)"
    PYTHON="${_py_abs%/}/$_py_base"
    unset _py_dir _py_base _py_abs
    ;;
esac
unset _python_resolved

_python_probe=""
if ! _python_probe="$(env -u PYTHONPATH "$PYTHON" -c 'import sys; print(f"GATE_A_PYTHON:{sys.version_info[0]}.{sys.version_info[1]}.{sys.version_info[2]}"); raise SystemExit(0 if sys.version_info >= (3, 12) else 1)' 2>/dev/null)"; then
  if [[ "$_python_probe" =~ ^GATE_A_PYTHON:([0-9]+\.[0-9]+\.[0-9]+)$ ]]; then
    echo "GATE-A FAIL: Python >= 3.12 required, but PYTHON='$PYTHON' is ${BASH_REMATCH[1]}" >&2
  else
    echo "GATE-A FAIL: Python >= 3.12 required, but PYTHON='$PYTHON' failed version check" >&2
  fi
  exit 1
fi
if ! [[ "$_python_probe" =~ ^GATE_A_PYTHON:([0-9]+)\.([0-9]+)\.([0-9]+)$ ]] \
   || (( BASH_REMATCH[1] < 3 || (BASH_REMATCH[1] == 3 && BASH_REMATCH[2] < 12) )); then
  echo "GATE-A FAIL: Python >= 3.12 required, but PYTHON='$PYTHON' did not report a valid >= 3.12 version" >&2
  exit 1
fi
unset _python_probe

PKG_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
REPO_ROOT="$(cd "$PKG_ROOT/.." && pwd)"

# The dotfiles checkout root (must NOT appear in any resolved runtime path).
#
# Found by searching UP for the dotfiles markers, never by assuming a depth. A
# fleet checkout nests this repo two levels under the dotfiles tree, but that is
# a coincidence of one layout: off a fleet checkout the fixed `$PKG_ROOT/../..`
# guess names some unrelated ancestor, and in the containerised offload (repo
# mounted at /src) it resolves to `/` -- at which point EVERY path is trivially
# "under the dotfiles checkout", including the isolated venv, and the probe
# fails a clean room that is in fact clean (agent-harness#536).
#
# With no dotfiles tree above the repo there is nothing to prove independence
# *of* except the source checkout itself, so the sentinel degrades to the repo
# root: strictly stronger than the old ancestor guess (which named a directory
# that merely contained the repo), and never degenerate.
is_dotfiles_root() {
  [ -d "$1/claude-config" ] && [ -f "$1/bootstrap.sh" ]
}

DOTFILES_ROOT="$REPO_ROOT"
_candidate="$REPO_ROOT"
while [ "$_candidate" != "/" ]; do
  if is_dotfiles_root "$_candidate"; then
    DOTFILES_ROOT="$_candidate"
    break
  fi
  _candidate="$(dirname "$_candidate")"
done
unset _candidate

# Installed trusted resources must not inherit a writable ancestor such as /tmp.
WORK="$("$PYTHON" "$PKG_ROOT/scripts/gate_a_workspace.py" "${HOME:?HOME required}" "$REPO_ROOT" "$DOTFILES_ROOT")"
trap 'rm -rf "$WORK"' EXIT

# Gate A's per-node evidence. It must live OUTSIDE $WORK: the EXIT trap above wipes
# that tree, and the suite runs under `env -i`, so the destination cannot travel as
# an environment variable either -- it is passed positionally into the heredoc and
# forwarded to pytest as --junitxml. Defaults beside the package so a local run also
# leaves the artifact behind; CI overrides it to a runner path it can upload.
GATE_A_JUNIT="${GATE_A_JUNIT:-$PKG_ROOT/gate-a-standalone.junit.xml}"
case "$GATE_A_JUNIT" in
  *$'\n'*|*$'\r'*|*/)
    echo "GATE-A FAIL: GATE_A_JUNIT must name a writable single-line file path, got '$GATE_A_JUNIT'" >&2
    exit 1
    ;;
esac
_junit_dir="$(dirname -- "$GATE_A_JUNIT")"
if ! mkdir -p -- "$_junit_dir" 2>/dev/null || [ ! -d "$_junit_dir" ] || [ ! -w "$_junit_dir" ] || [ ! -x "$_junit_dir" ]; then
  echo "GATE-A FAIL: cannot prepare writable junit output directory '$_junit_dir' for GATE_A_JUNIT='$GATE_A_JUNIT'" >&2
  exit 1
fi
if ! _junit_abs_raw="$(CDPATH= cd -P -- "$_junit_dir" 2>/dev/null && pwd -P && printf x)"; then
  echo "GATE-A FAIL: cannot resolve writable junit output directory '$_junit_dir' for GATE_A_JUNIT='$GATE_A_JUNIT'" >&2
  exit 1
fi
_junit_abs_dir="${_junit_abs_raw%$'\n'x}"
case "$_junit_abs_dir" in
  *$'\n'*|*$'\r'*)
    echo "GATE-A FAIL: GATE_A_JUNIT parent directory must not contain newline characters" >&2
    exit 1
    ;;
esac
_junit_base="$(basename -- "$GATE_A_JUNIT")"
if [ -z "$_junit_base" ] || [ "$_junit_base" = "." ] || [ "$_junit_base" = ".." ] || [ "$_junit_base" = "/" ] || [ -d "${_junit_abs_dir%/}/$_junit_base" ]; then
  echo "GATE-A FAIL: GATE_A_JUNIT must name a writable single-line file path, got '$GATE_A_JUNIT'" >&2
  exit 1
fi
GATE_A_JUNIT="${_junit_abs_dir%/}/$_junit_base"
unset _junit_dir _junit_abs_raw _junit_abs_dir _junit_base

# The heavy CONFORM chronology node (~50 min; ~88% of a per-PR CI run). Gate A
# retains it by default. GATE_A_DESELECT_CHRONOLOGY=1 deselects it for the
# executions whose diff cannot change its verdict -- the caller decides that with
# ci/chronology-scope.sh, never this script -- and the junit evidence must then
# WITNESS the deselection (node absent), exactly as it witnesses the run (node
# present) otherwise. Anything other than "1" retains the node: the default is
# the expensive-but-correct answer.
CHRONOLOGY_NODE="tests/test_outside_agent_conform_evidence.py::test_mutation_definitions_are_frozen_but_not_executed_preimplementation"
if [ "${GATE_A_DESELECT_CHRONOLOGY:-0}" = "1" ]; then
  CHRONOLOGY_EXPECT=absent
else
  CHRONOLOGY_EXPECT=present
fi

echo "== Gate A clean-room =="
echo "package root : $PKG_ROOT"
echo "dotfiles root: $DOTFILES_ROOT"
echo "workdir      : $WORK"

# --- 1. Build the wheel -----------------------------------------------------
DIST="$WORK/dist"
mkdir -p "$DIST"
if [ -n "${GATE_A_WHEEL:-}" ]; then
  case "$GATE_A_WHEEL" in
    /*.whl) ;;
    *)
      echo "GATE-A FAIL: GATE_A_WHEEL must be an absolute .whl path" >&2
      exit 1
      ;;
  esac
  if [ ! -f "$GATE_A_WHEEL" ] || [ -L "$GATE_A_WHEEL" ]; then
    echo "GATE-A FAIL: GATE_A_WHEEL must name one regular, non-symlink wheel" >&2
    exit 1
  fi
  WHEEL="$DIST/$(basename "$GATE_A_WHEEL")"
  cp -- "$GATE_A_WHEEL" "$WHEEL"
  if ! cmp -s "$GATE_A_WHEEL" "$WHEEL"; then
    echo "GATE-A FAIL: copied prebuilt wheel differs from its release artifact" >&2
    exit 1
  fi
  echo "wheel mode   : prebuilt release artifact"
  "$PYTHON" - "$WHEEL" <<'PYEOF'
import hashlib
import sys
from pathlib import Path

wheel = Path(sys.argv[1])
print(f"wheel sha256 : {hashlib.sha256(wheel.read_bytes()).hexdigest()}")
PYEOF
else
  ( cd "$PKG_ROOT" && "$PYTHON" -m build --wheel --outdir "$DIST" ) >/dev/null
  WHEEL="$(ls "$DIST"/*.whl | head -1)"
fi
echo "wheel        : $WHEEL"

# --- 2. Isolated venv (no user-site, no dotfiles on sys.path) ---------------
VENV="$WORK/venv"
"$PYTHON" -m venv "$VENV"
# shellcheck disable=SC1091
PY="$VENV/bin/python"
# Drop PYTHONPATH for pip: a source-tree PYTHONPATH (e.g. PYTHONPATH=src under
# pytest) makes pip treat phase_loop_runtime as already-satisfied and SKIP the
# wheel install, leaving the venv empty.
env -u PYTHONPATH "$PY" -m pip install --quiet --upgrade pip >/dev/null
# Install the wheel plus its declared runtime deps from the ambient environment
# cache. The clean-room invariant is enforced by env at *run* time, not by a
# locked-down index here. Pull in the `visual` extra (Pillow) too -- the full
# standalone suite run below (step 4) includes the FAV visual-evidence gate's
# decode-requiring tests, which need Pillow installed in THIS venv or they'd
# error at test time (agent-harness#91 round-4 CR).
env -u PYTHONPATH "$PY" -m pip install --quiet --no-compile "${WHEEL}[visual]" >/dev/null

# The non-empty profile_commands group must now actually ship in the installed
# dist-info (empty groups were dropped by setuptools before Option A).
# env -u PYTHONPATH + PYTHONNOUSERSITE so this resolves the VENV's dist-info, not a
# source-tree .egg-info (PYTHONPATH=src under pytest) or the stale ~/.local install.
DISTINFO_EP="$(env -u PYTHONPATH PYTHONNOUSERSITE=1 "$PY" - <<'PYEOF'
import importlib.metadata as m
d = m.distribution("phase-loop-runtime")
print(d.locate_file(f"{d._path.name}/entry_points.txt"))
PYEOF
)"
if ! grep -q "phase_loop_runtime.profile_commands" "$DISTINFO_EP" 2>/dev/null; then
  echo "GATE-A FAIL: installed dist-info has no phase_loop_runtime.profile_commands group ($DISTINFO_EP)" >&2
  exit 1
fi
echo "entry_points : $DISTINFO_EP (profile_commands group present)"

# --- 3. Minimal valid repo OUTSIDE the dotfiles checkout --------------------
CLEAN_HOME="$WORK/home"
mkdir -p "$CLEAN_HOME"
PROBE="$PKG_ROOT/scripts/_gate_a_probe.py"
BUNDLE="$PKG_ROOT/tests/fixtures/phase_loop_pipeline_bundle/minimal-phase-source-bundle.json"

make_rundir() {
  local rd="$1"
  mkdir -p "$rd/specs" "$rd/plans"
  git -C "$rd" init -q
  git -C "$rd" config user.email "gate-a@example.com"
  git -C "$rd" config user.name "Gate A"
  git -C "$rd" config commit.gpgsign false
  cat > "$rd/specs/phase-plans-v1.md" <<'ROADMAP'
# Phase Plan v1

## GATEA — Clean-room smoke phase

- Depends on: (none)
ROADMAP
  cat > "$rd/plans/phase-plan-v1-GATEA.md" <<'PLAN'
---
phase: GATEA
roadmap: specs/phase-plans-v1.md
---
# GATEA
PLAN
  git -C "$rd" add -A
  git -C "$rd" commit -qm "gate-a fixture"
}

# --- Falsifier imports (agent-harness#1357) -----------------------------------
# The seat jail's qualification runs a real falsifier run whose wrapper imports pytest, and the
# run copies its dependencies from the runtime's own environment. Prove, in the venv made from the
# wheel and its declared dependencies ALONE (the full-suite step below installs pytest itself, which
# is what hid a missing runtime dependency), that those imports resolve and the snapshot stages them.
echo "-- falsifier imports resolve from the wheel alone --"
env -i \
  HOME="$CLEAN_HOME" \
  PATH="$VENV/bin:/usr/bin:/bin:/usr/sbin:/sbin" \
  PYTHONNOUSERSITE=1 \
  "$PY" "$PKG_ROOT/scripts/_gate_a_falsifier_probe.py"

run_probe() {  # $1=rundir  $2=expect(present|absent)
  # Hard clean-room env: empty HOME (stale ~/.local cannot leak), PYTHONNOUSERSITE,
  # PATH/PYTHONPATH cleared, cwd outside dotfiles. PHASE_LOOP_PROFILE_PLUGINS is
  # deliberately NOT set: command presence must come from the installed dist-info
  # entry point, not an env opt-in.
  env -i \
    HOME="$CLEAN_HOME" \
    PATH="$VENV/bin:/usr/bin:/bin:/usr/sbin:/sbin" \
    PYTHONNOUSERSITE=1 \
    DOTFILES_ROOT="$DOTFILES_ROOT" \
    GATE_A_BUNDLE="$BUNDLE" \
    GATE_A_RUNDIR="$1" \
    GATE_A_EXPECT_COMMANDS="$2" \
    "$PY" "$PROBE"
}

# --- Config 2 (default fleet install): commands PRESENT, paths clean ----------
RUNDIR_PRESENT="$WORK/run-present"
make_rundir "$RUNDIR_PRESENT"
echo "-- config: profile plugin registered (fleet install) --"
run_probe "$RUNDIR_PRESENT" present

# --- Full standalone test suite (TESTDECOUPLE) -------------------------------
# After the import/execute/bridge smoke, run the FULL runtime test suite against
# the INSTALLED wheel with no dotfiles tree reachable. The tests/ tree is copied
# under $WORK (whose parents are not a dotfiles checkout), so any test that still
# resolves `parents[3]` overshoots to a marker-less dir and the dotfiles tree
# detector reports absent. `-m "not dotfiles_integration"` deselects the
# integration bucket (which legitimately needs the fleet skill-source/profile
# overlay); the module-level skip guards keep import-time fleet readers from
# erroring collection. The gate FAILS on any non-integration failure.
#
# Skippable via PHASE_LOOP_SKIP_GATE_A_SUITE=1 for the rare host without pytest
# (recorded, not silent) — the smoke above still runs.
if [ "${PHASE_LOOP_SKIP_GATE_A_SUITE:-0}" = "1" ]; then
  echo "-- full standalone suite: SKIPPED (PHASE_LOOP_SKIP_GATE_A_SUITE=1) --"
else
  echo "-- full standalone suite: pytest -m 'not dotfiles_integration' vs installed wheel --"
  # The base-install probes above must run before adding optional SDK test
  # dependencies. Install the extras from this same wheel for the SDK suite and the grok
  # release-catalog signature test (GROKROLL §2.2), which has no skip path.
  env -u PYTHONPATH "$PY" -m pip install --quiet "${WHEEL}[claude-sdk,grok-catalog]" pytest build "setuptools>=68" >/dev/null
  set +e
  env -u PYTHONPATH PYTHONNOUSERSITE=1 "$PY" - <<'PYEOF'
import importlib.util
raise SystemExit(
    0
    if importlib.util.find_spec(
        "phase_loop_runtime.conformance.outside_agent_conform_evidence"
    ) is not None
    else 10
)
PYEOF
  CONFORM_CAPABILITY_STATUS=$?
  set -e
  # Seeded unconditionally: the capability-absent branch below never repopulates
  # this array, and the junit evidence must be emitted in either posture.
  CONFORM_STANDALONE_DESELECTS=("--junitxml=$GATE_A_JUNIT")
  LEGIBLE_AUTHORITY_ENV=()
  if [ "$CONFORM_CAPABILITY_STATUS" -eq 0 ]; then
    # CONFORM's final mutation/lifecycle proof needs source and Git history as
    # immutable data. A sparse private clone supplies those bytes while scripts
    # stay absent and PYTHONPATH still resolves production from the installed wheel.
    # Standalone evidence and qualification validators are supplied by path for
    # their contract tests (never via the runtime package), like the plan validator.
    STANDALONE_ROOT="$WORK/standalone"
    SOURCE_REPO="$PKG_ROOT/.."
    SOURCE_HEAD="$(git -C "$SOURCE_REPO" rev-parse HEAD)"
    git clone --quiet --no-local --no-checkout "$SOURCE_REPO" "$STANDALONE_ROOT"
    git -C "$STANDALONE_ROOT" sparse-checkout init --no-cone
    git -C "$STANDALONE_ROOT" sparse-checkout set \
      /phase-loop-runtime/tests/ \
      /phase-loop-runtime/src/ \
      /phase-loop-runtime/protocol/ \
      /phase-loop-runtime/pyproject.toml \
      /phase-loop-runtime/MANIFEST.in \
      /phase-loop-runtime/README.md \
      /docs/ \
      /specs/ \
      /plans/phase-plan-v10-CONFORM.md \
      /plans/phase-plan-v10-FABPUB.md \
      /plans/phase-plan-v10-GOVLEAN.md \
      /plans/phase-plan-v10-PROOFGATE.md \
      /plans/decision-claude-print-subscription-route-20261008.md \
      /skills-src/codex/codex-execute-phase/ \
      /skills-src/claude/claude-plan-phase/scripts/validate_plan_doc.py \
      '/skills-src/*/*-skill-improvement-planner/' \
      '/skills-src/*/*-skill-editor/' \
      /phase-loop-runtime/scripts/verify_harden_evidence.py \
      /phase-loop-runtime/scripts/qualify_gemini_heartbeat.py \
      /phase-loop-runtime/scripts/gate_a_workspace.py \
      /phase-loop-runtime/scripts/gate_a_verdict.py \
      /phase-loop-runtime/scripts/convert_agy_record_v2.py \
      /phase-loop-runtime/scripts/verify_qualified_agy_image.py \
      '/plans/evidence/agy-*-qualification.json' \
      /phase-loop-runtime/scripts/emit_placement_contract.py \
      /phase-loop-runtime/scripts/emit_laneexec_vectors.py \
      /phase-loop-runtime/scripts/verify_supervised_contract_publication.py \
      /plans/artifacts/v12-SCHEMA-inputs.md \
      /plans/evidence/supervised-worker/SCHEMA.md \
      /plans/artifacts/v12-CLOSEOUT-inputs.md \
      /plans/artifacts/v12-CLOSEOUT-landed-binding.md \
      /plans/artifacts/v12-v13-replan-ownership.md \
      /plans/artifacts/v12-CLOSEOUT-binding-location.md \
      /plans/evidence/supervised-worker/CLOSEOUT.md \
      /plans/phase-plan-v12-CLOSEOUT.md \
      /plans/evidence/supervised-worker/ENVELOPE.md \
      /plans/evidence/supervised-worker/JOURNAL.md \
      /plans/evidence/supervised-worker/WORKER.md \
      /plans/artifacts/v12-JOURNAL-interface.md \
      /plans/artifacts/v13-PLACECLI-contract-v1.schema.json \
      /phase-loop-runtime/scripts/verify_supervised_v2.sh \
      /phase-loop-runtime/scripts/verify_supervised_v2_evidence.py \
      /plans/evidence/seat-qualification/claude-w0/ \
      /plans/evidence/seat-qualification/claude-w0-tui-digests.json \
      /phase-loop-runtime/images/review-runner/Containerfile \
      /plans/detailed-remote-seat-placement-896-20261010.md \
      /config/agy-rollout-attestation.json \
      /.agent-harness/advisor-boards.toml \
      /CHANGELOG.md
    git -C "$STANDALONE_ROOT" checkout --quiet --detach "$SOURCE_HEAD"
    # A Claude W0 record's head must be on main. The clone's origin/main is the source's local
    # main: absent in a checkout of another ref, and possibly older than what landed. Give it
    # the source's own origin/main. A source without one leaves the clone as it is.
    if git -C "$SOURCE_REPO" rev-parse --verify --quiet refs/remotes/origin/main >/dev/null; then
      git -C "$STANDALONE_ROOT" fetch --quiet --no-tags origin \
        +refs/remotes/origin/main:refs/remotes/origin/main
    fi
    # PROOFGATE's known-bad agent-harness#358 corpus is pinned to an exact commit
    # that lives on a historical plan branch rather than the candidate ancestry.
    # A clone of a CI checkout advertises only its local branch refs, so transfer
    # the four immutable objects needed for commit:path lookup explicitly. This
    # retains the exact Git identity without exposing the outer source tree to the
    # installed-wheel process or depending on network access during Gate A.
    PROOFGATE_358_COMMIT="0196f19c7e9fd90e9a707de076271057b521e1d1"
    PROOFGATE_358_PATH="plans/detailed-board-silent-degradation-358-20260728.md"
    if ! git -C "$SOURCE_REPO" cat-file -e "$PROOFGATE_358_COMMIT:$PROOFGATE_358_PATH"; then
      echo "GATE-A FAIL: pinned agent-harness#358 PROOFGATE corpus is absent from the source object store" >&2
      exit 1
    fi
    printf '%s\n' \
      "$PROOFGATE_358_COMMIT" \
      "$(git -C "$SOURCE_REPO" rev-parse "$PROOFGATE_358_COMMIT^{tree}")" \
      "$(git -C "$SOURCE_REPO" rev-parse "$PROOFGATE_358_COMMIT:plans")" \
      "$(git -C "$SOURCE_REPO" rev-parse "$PROOFGATE_358_COMMIT:$PROOFGATE_358_PATH")" \
      | git -C "$SOURCE_REPO" pack-objects --stdout \
      | git -C "$STANDALONE_ROOT" unpack-objects -q
    if ! git -C "$STANDALONE_ROOT" cat-file -e "$PROOFGATE_358_COMMIT:$PROOFGATE_358_PATH"; then
      echo "GATE-A FAIL: pinned agent-harness#358 PROOFGATE corpus transfer failed" >&2
      exit 1
    fi
    LEGIBLE_AUTHORITY_MANIFEST="$WORK/legible-authority-manifest.json"
    git -C "$STANDALONE_ROOT" show \
      "$SOURCE_HEAD:plans/manifest.json" > "$LEGIBLE_AUTHORITY_MANIFEST"
    LEGIBLE_AUTHORITY_ENV=(
      "PHASE_LOOP_LEGIBLE_AUTHORITY_MANIFEST=$LEGIBLE_AUTHORITY_MANIFEST"
    )
    SUITE_TREE="$STANDALONE_ROOT/phase-loop-runtime"
    # tests/__init__.py prepends a sibling src tree unless that exact path is
    # already present. Add it after site-packages so candidate source remains
    # immutable evidence while the installed wheel retains import authority in
    # the outer suite process. Test-owned mutation and EC children deliberately
    # execute candidate or mutant source and bind that source identity as evidence.
    env -u PYTHONPATH "$PY" - "$SUITE_TREE/src" <<'PYEOF'
import site
import sys
from pathlib import Path

source = Path(sys.argv[1]).resolve()
site_packages = Path(site.getsitepackages()[0]).resolve()
(site_packages / "gate_a_candidate_source_data.pth").write_text(
    str(source) + "\n", encoding="utf-8"
)
PYEOF
    if ! env -i \
        HOME="$CLEAN_HOME" \
        PATH="$VENV/bin:/usr/bin:/bin:/usr/sbin:/sbin" \
        PYTHONNOUSERSITE=1 \
        PYTHONDONTWRITEBYTECODE=1 \
        PYTHONPATH="$SUITE_TREE/tests" \
        "$PY" - "$SUITE_TREE" <<'PYEOF'
import site
import sys
from pathlib import Path

suite = Path(sys.argv[1]).resolve()
source = (suite / "src").resolve()
site_packages = Path(site.getsitepackages()[0]).resolve()
import phase_loop_runtime

runtime_file = Path(phase_loop_runtime.__file__).resolve()
if runtime_file.is_relative_to(suite):
    raise SystemExit("candidate source shadowed the installed wheel")
if str(source) not in sys.path:
    raise SystemExit("candidate source evidence path is absent")
if sys.path.index(str(site_packages)) >= sys.path.index(str(source)):
    raise SystemExit("candidate source precedes installed site-packages")
PYEOF
    then
      echo "GATE-A FAIL: CONFORM candidate source can shadow the installed wheel" >&2
      exit 1
    fi
    # The four final-document nodes consume runner-owned B0/B2 evidence that a
    # standalone wheel gate cannot manufacture. CONFORM's frozen A2 selector
    # excludes the same exact identities; every other non-integration test runs.
    CONFORM_STANDALONE_DESELECTS=(
      "${CONFORM_STANDALONE_DESELECTS[@]}"
      "--rootdir=$SUITE_TREE"
      "--deselect=tests/test_outside_agent_contract_drift.py::test_documented_consumer_mirror_policy_allows_only_pinned_contract_bytes"
      "--deselect=tests/test_outside_agent_release_surface.py::test_v7_disposition_records_merged_contract_and_final_installed_behavior"
      "--deselect=tests/test_outside_agent_release_surface.py::test_release_handoff_records_metadata_only_package_contract_and_dispatch_boundary"
      "--deselect=tests/test_outside_agent_release_surface.py::test_public_docs_point_to_handoff_without_claiming_release_dispatch"
    )
    # Only here, under --rootdir=$SUITE_TREE, is the node id above guaranteed to
    # be the rootdir-relative id pytest matches --deselect against. The
    # capability-absent posture below has no conformance module to prove and is
    # left untouched.
    if [ "$CHRONOLOGY_EXPECT" = absent ]; then
      CONFORM_STANDALONE_DESELECTS+=("--deselect=$CHRONOLOGY_NODE")
      echo "-- chronology node DESELECTED (GATE_A_DESELECT_CHRONOLOGY=1) --"
    fi
    CHRONOLOGY_WITNESS=1
    echo "-- full standalone suite: CONFORM repository evidence staged at $SOURCE_HEAD --"
  elif [ "$CONFORM_CAPABILITY_STATUS" -eq 10 ]; then
    SUITE_TREE="$WORK/standalone/phase-loop-runtime"
    mkdir -p "$SUITE_TREE"
    cp -r "$PKG_ROOT/tests" "$SUITE_TREE/tests"
    # Repo-contract tests resolve canonical roadmap fixtures from the monorepo
    # root (tests/../..). Keep those immutable inputs available without exposing
    # the source package tree to the installed-wheel test process.
    cp -r "$PKG_ROOT/../specs" "$WORK/standalone/specs"
    # The repository-level president ladder is immutable repo data a contract test reads.
    mkdir -p "$WORK/standalone/.agent-harness"
    cp -- "$PKG_ROOT/../.agent-harness/advisor-boards.toml" "$WORK/standalone/.agent-harness/"
  else
    echo "GATE-A FAIL: CONFORM capability probe errored ($CONFORM_CAPABILITY_STATUS)" >&2
    exit 1
  fi
  # Sanity: the copied tree's parents[3] must NOT be a dotfiles checkout.
  if env -i "$PY" - "$SUITE_TREE/tests" <<'PYEOF'
import sys
from pathlib import Path
root = Path(sys.argv[1], "x").resolve().parents[3]
present = (root / "claude-config").is_dir() and (root / "bootstrap.sh").is_file()
sys.exit(1 if present else 0)
PYEOF
  then
    :
  else
    echo "GATE-A FAIL: standalone suite tree resolves a dotfiles checkout at parents[3] -- not a clean room" >&2
    exit 1
  fi
  # Remove any stale junit file from a prior run so a crash before XML output
  # cannot inherit an old verdict (Consiliency/agent-harness#618).
  if ! rm -f -- "$GATE_A_JUNIT"; then
    echo "GATE-A FAIL: cannot remove stale junit artifact at '$GATE_A_JUNIT'" >&2
    exit 1
  fi
  # Clean env: empty HOME, user-site disabled, only the tests dir + the installed
  # wheel on the path. No PYTHONPATH to a source tree (would shadow the wheel).
  set +e
  env -i \
      HOME="$CLEAN_HOME" \
      PATH="$VENV/bin:/usr/bin:/bin:/usr/sbin:/sbin" \
      PYTHONNOUSERSITE=1 \
      PYTHONDONTWRITEBYTECODE=1 \
      "${LEGIBLE_AUTHORITY_ENV[@]}" \
      PYTHONPATH="$SUITE_TREE/tests" \
      "$PY" - "$SUITE_TREE" "${CONFORM_STANDALONE_DESELECTS[@]}" <<'PYEOF'
import os
import sys
from pathlib import Path

suite = Path(sys.argv[1]).resolve()
extra_pytest_args = sys.argv[2:]
os.chdir(suite.parent)
import phase_loop_runtime

runtime_file = Path(phase_loop_runtime.__file__).resolve()
if runtime_file.is_relative_to(suite):
    raise SystemExit("candidate source shadowed the installed wheel before pytest")

import pytest

raise SystemExit(
    pytest.main(
        [
            str(suite / "tests"),
            "-q",
            "-p",
            "no:cacheprovider",
            "-m",
            "not dotfiles_integration",
            *extra_pytest_args,
        ]
    )
)
PYEOF
  SUITE_RC=$?
  set -e
  if ! "$PY" "$PKG_ROOT/scripts/gate_a_verdict.py" --exit-code "$SUITE_RC" --junit "$GATE_A_JUNIT"; then
    exit 1
  fi
  if [ "${CHRONOLOGY_WITNESS:-0}" = "1" ]; then
    # A deselect that matched nothing (node renamed/moved) or a retain that never
    # collected it must fail HERE, against the evidence, not stay invisible.
    if ! "$PY" "$PKG_ROOT/scripts/chronology_witness.py" \
        --junit "$GATE_A_JUNIT" --node "$CHRONOLOGY_NODE" --expect "$CHRONOLOGY_EXPECT"; then
      echo "GATE-A FAIL: chronology witness did not hold (see above)" >&2
      exit 1
    fi
  fi
  echo "-- full standalone suite: GREEN --"
fi

# --- Config 1 (the seam): strip the group from the venv -> commands ABSENT ----
# Prove the seam against the ARTIFACT: removing the profile_commands group from the
# installed entry_points.txt makes the dotfiles commands disappear (env unset alone
# would not, since they load from dist-info, not the env).
"$PY" - "$DISTINFO_EP" <<'PYEOF'
import sys, configparser, io
path = sys.argv[1]
cp = configparser.ConfigParser()
cp.read(path)
if cp.has_section("phase_loop_runtime.profile_commands"):
    cp.remove_section("phase_loop_runtime.profile_commands")
buf = io.StringIO()
cp.write(buf)
open(path, "w").write(buf.getvalue())
PYEOF
RUNDIR_ABSENT="$WORK/run-absent"
make_rundir "$RUNDIR_ABSENT"
echo "-- config: profile_commands group stripped (seam) --"
run_probe "$RUNDIR_ABSENT" absent

echo "== Gate A PASSED =="
