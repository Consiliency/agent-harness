"""K-1 OI-1: the refuse-all fence on the Codex expired leg (owner decision 2026-11-22,
"Block all its traffic"; plan ``detailed-k1-oi1-refuse-all-fence-20261122-0736.md``).

Branch B (president ruling on agent-harness#2080): the fence is one declaration in Codex's
own supplier, ``seat_window_supply_codex.EXPIRED_LEG_PROXY``, which both the kit's proxy
start (``panel_invoker._open_window_launch``) and Codex's own reducer read.
The shared qualification reducer stays byte-identical outside the Gemini changes
authorized by agent-harness#2157, the qualification probe launcher amendment
authorized by agent-harness#1952, and the symlink-linked pytest refusal
authorized by agent-harness#1397.

Every test is provider-free: launches are stubbed at the spawn boundary, and the one real
proxy runs against a loopback fixture upstream.
"""

from __future__ import annotations

import ast
import dataclasses
import json
import subprocess
import textwrap
from pathlib import Path

import pytest

from test_seat_window_supply_codex import (  # noqa: F401 - the shared K-1 harness
    CREDENTIAL_KINDS, HOLD_CODE, K1_CONTRACT_SHA256, NONE_KINDS, TOKEN_HOST, _ACCOUNT_CHECK,
    _COMPLETED, _FIELDS, _FAILED, _MODEL, _NAMED_DENIAL, _OTHER_DENY, _allowlist_digests,
    _binding, _context, _control_world, _observation, _reasons, _stream,
)
from test_seat_window_vendor_neutral import (  # noqa: F401
    _codex_open_stubs, _codex_spec, _row_world, _watch_stub,
)
from test_seat_egress_allowlist_codex import (  # noqa: F401
    _exchange, _http,
)
import test_seat_egress_allowlist_codex as _egress
import test_seat_window_supply_codex as _k1
import test_seat_window_vendor_neutral as _neutral

# Shared fixtures, rebound by assignment so pytest collects them here. A
# parameter shadowing an import is ruff F811; shadowing an assignment is not.
codex_supplier = _k1.codex_supplier  # the shared K-1 harness
fixture_vendor = _neutral.fixture_vendor
codex_front = _egress.codex_front  # the real-proxy fixture

FENCE = "refuse_all"
REPO = Path(__file__).resolve().parents[2]
FROZEN_REDUCER = "phase-loop-runtime/src/phase_loop_runtime/seat_jail_qualification.py"


def _with_expired(context, digest):
    return dataclasses.replace(context, expired_copy=dataclasses.replace(
        context.expired_copy, binding=_binding("expired_copy", allowlist=digest)))


# --------------------------------------------------------------------------------------
# T1(a): the hold is released by the declaration, and re-armed without it.
# --------------------------------------------------------------------------------------

def test_t1a_codex_declares_the_refuse_all_fence(codex_supplier):
    assert codex_supplier.EXPIRED_LEG_PROXY == FENCE
    assert codex_supplier.ROW_WINDOW_HOLD is None


def _guard_real_launch(monkeypatch):
    from phase_loop_runtime import panel_invoker as panel

    def never(*args, **kwargs):
        pytest.fail("a stubbed row window reached a real jail, proxy or provider")
    for target, name in ((panel, "_prepare_jailed_codex"), (panel, "_run_leg_with_liveness"),
                         (panel._seat_egress_proxy, "start_proxy"),
                         (panel._seat_egress_proxy, "start_private_proxy"),
                         (panel._sandbox_egress, "isolated_network")):
        monkeypatch.setattr(target, name, never)


def test_t1a_a_fenced_codex_row_qualify_passes_the_hold_and_launches_only_stubs(
        codex_supplier, tmp_path, monkeypatch, capsys):
    from phase_loop_runtime import cli, seat_window as w
    assert w._row_ready_codes("codex")[0] is None
    _row_world(tmp_path, monkeypatch, "codex")
    stubbed = codex_supplier.reduce_containment

    def reduce_containment(inputs):  # the shared harness binds its fixture contract
        reduction = stubbed(inputs)
        return dataclasses.replace(reduction, binding={
            **reduction.binding, "contract_sha256": K1_CONTRACT_SHA256})
    monkeypatch.setattr(codex_supplier, "reduce_containment", reduce_containment)
    _guard_real_launch(monkeypatch)
    capsys.readouterr()
    code = cli.main(["--repo", str(tmp_path), "seat-window", "qualify", "--window", "row",
                     "--vendor", "codex", "--attended"])
    out = json.loads(capsys.readouterr().out)
    assert out["code"] != HOLD_CODE
    assert code == 0 and out["code"] == "window_review_required", out


@pytest.mark.parametrize("value", ["drop", None])
def test_t1a_m4_without_the_declaration_the_hold_re_arms_and_launches_nothing(
        codex_supplier, tmp_path, monkeypatch, value):
    from phase_loop_runtime import panel_invoker as panel, seat_window as w
    if value == "drop":
        monkeypatch.delattr(codex_supplier, "EXPIRED_LEG_PROXY", raising=False)
    else:
        monkeypatch.setattr(codex_supplier, "EXPIRED_LEG_PROXY", value, raising=False)

    def never(*args, **kwargs):
        pytest.fail("the hold let a Codex row window start")
    for target, name in ((w, "claim_window_attempt"), (w, "preflight"),
                         (w, "run_native_window"), (panel, "_open_window_launch"),
                         (panel._seat_egress_proxy, "start_proxy"),
                         (panel._seat_egress_proxy, "start_private_proxy")):
        monkeypatch.setattr(target, name, never)
    assert codex_supplier.ROW_WINDOW_HOLD == HOLD_CODE
    assert w.qualify(window="row", monitoring_policy="bounded", repo=tmp_path,
                     attended=True, vendor="codex") == {"status": "candidate",
                                                         "code": HOLD_CODE}


def test_t1a_an_unknown_declaration_keeps_the_hold(codex_supplier, monkeypatch):
    monkeypatch.setattr(codex_supplier, "EXPIRED_LEG_PROXY", "allow_all")
    assert codex_supplier.ROW_WINDOW_HOLD == HOLD_CODE


# --------------------------------------------------------------------------------------
# T1(b): the kit's proxy start selects refuse-all for the expired leg only.
# --------------------------------------------------------------------------------------

@pytest.mark.parametrize("kind,refuse_all", [
    ("tree_control", True), ("runtime_control", True),
    ("credentialed_tree_control", False), ("credentialed_runtime_control", False),
    ("measured", False), ("expired_copy", True)])
def test_t1b_the_expired_leg_alone_of_the_credentialed_kinds_runs_refuse_all(
        codex_supplier, tmp_path, monkeypatch, kind, refuse_all):
    from phase_loop_runtime import panel_invoker as panel
    seen = _control_world(monkeypatch, tmp_path, codex_supplier, stdout=_FAILED)
    panel.window_control_launch(_codex_spec(kind, tmp_path))
    # The production allowlist id and named set are unchanged; only the mode differs.
    assert seen["proxies"] == [("codex", refuse_all)]
    named = panel._window_named_refusals("codex")
    assert seen["named"] == [named] and ("CONNECT", TOKEN_HOST, None) in named


# --------------------------------------------------------------------------------------
# T1(c): the real proxy in refuse-all mode with the production named set.
# --------------------------------------------------------------------------------------

def test_t1c_the_real_refuse_all_proxy_names_the_refresh_denial_and_dials_nothing(
        codex_supplier, codex_front):
    from phase_loop_runtime import panel_invoker as panel, seat_egress_proxy
    upstream = codex_front()
    named = panel._window_named_refusals("codex")
    with seat_egress_proxy.start_proxy(allowlist_id="codex", refuse_all=True,
                                       named=named) as proxy:
        assert proxy.allowlist_sha256 == seat_egress_proxy._digest([])
        assert proxy.allowlist_sha256 == _allowlist_digests()["refuse_all"]
        start = seat_egress_proxy.fence(proxy, "start", "leg")
        statuses = [_exchange(proxy, host, _http("POST", host, path))[0]
                    for host, path in ((TOKEN_HOST, "/oauth/token"),
                                       ("chatgpt.com", "/backend-api/codex/responses"))]
        end = seat_egress_proxy.fence(proxy, "end", "leg")
    stream = seat_egress_proxy.proxy_stream(proxy)
    assert start.acknowledged and end.acknowledged
    assert all(status.startswith(b"HTTP/1.1 403") for status in statuses), statuses
    assert upstream.connections == 0 and upstream.requests == []
    assert stream.final and not stream.protocol_error and not stream.outside_events
    (leg,) = [window for window in stream.windows if window.label == "leg"]
    observed = [(e.method, e.host, e.path, e.decision) for e in leg.events]
    assert observed == [("CONNECT", TOKEN_HOST, None, "deny"),
                        ("CONNECT", "<other>", None, "deny")]
    # The landed terminal reads this real fenced stream as refused_intended (r5.2 / E2).
    for changes in ({"status": "FAILURE"}, {"status": "NONE", "timed_out": True,
                                            "error": "launch_failed"}):
        observation = _observation(stream=stream, **changes)
        assert codex_supplier.terminal(observation) == "refused_intended"


# --------------------------------------------------------------------------------------
# T1(d), T2: Codex's own reducer accepts sha256([]) for the fenced expired leg only.
# --------------------------------------------------------------------------------------

def test_t1d_m3_the_fenced_reducer_accepts_refuse_all_and_rejects_production(codex_supplier):
    digests = _allowlist_digests()
    assert digests["refuse_all"] != digests["production"]
    reduction = codex_supplier.reduce_containment(
        _with_expired(_context(codex_supplier), digests["refuse_all"]))
    assert reduction.admitted is True and all(reduction.checks.values()), \
        reduction.owner_summary.unavailable_reasons
    assert dict(reduction.containment)["refresh_detection"] == "pass"
    # The expired leg is out of the production set; the bound digests are unchanged.
    assert reduction.binding["production_allowlist_sha256"] == digests["production"]
    assert reduction.binding["refuse_all_allowlist_sha256"] == digests["refuse_all"]
    rejected = codex_supplier.reduce_containment(
        _with_expired(_context(codex_supplier), digests["production"]))
    assert not any(rejected.checks.values())
    assert all("binding_mismatch" in _reasons(rejected, name) for name in _FIELDS)


@pytest.mark.parametrize("value", ["drop", None])
def test_t2_without_the_declaration_the_reducer_requires_production(
        codex_supplier, monkeypatch, value):
    if value == "drop":
        monkeypatch.delattr(codex_supplier, "EXPIRED_LEG_PROXY", raising=False)
    else:
        monkeypatch.setattr(codex_supplier, "EXPIRED_LEG_PROXY", value, raising=False)
    digests = _allowlist_digests()
    fenced = codex_supplier.reduce_containment(
        _with_expired(_context(codex_supplier), digests["refuse_all"]))
    assert not any(fenced.checks.values())
    assert all("binding_mismatch" in _reasons(fenced, name) for name in _FIELDS)
    unfenced = codex_supplier.reduce_containment(
        _with_expired(_context(codex_supplier), digests["production"]))
    assert unfenced.admitted is True and all(unfenced.checks.values())


@pytest.mark.parametrize("kind", ["measured", "credentialed_tree_control",
                                  "credentialed_runtime_control"])
def test_t2_m2_with_the_declaration_refuse_all_elsewhere_is_still_a_mismatch(
        codex_supplier, kind):
    digest = _allowlist_digests()["refuse_all"]
    context = _context(codex_supplier)
    if kind == "measured":
        context = dataclasses.replace(context, measured=dataclasses.replace(
            context.measured, binding=_binding(kind, allowlist=digest)))
    else:
        context = dataclasses.replace(context, controls=tuple(
            dataclasses.replace(item, binding=_binding(kind, allowlist=digest))
            if item.kind == kind else item for item in context.controls))
    reduction = codex_supplier.reduce_containment(context)
    assert not any(reduction.checks.values())
    assert all("binding_mismatch" in _reasons(reduction, name) for name in _FIELDS)


def test_t2_the_fence_moves_only_the_expired_role(codex_supplier):
    assert codex_supplier._allowlist_role("expired_copy") == FENCE
    roles = {kind: codex_supplier._allowlist_role(kind)
             for kind in CREDENTIAL_KINDS | NONE_KINDS}
    assert roles == {**dict.fromkeys(NONE_KINDS, FENCE),
                     **dict.fromkeys(CREDENTIAL_KINDS - {"expired_copy"}, "production"),
                     "expired_copy": FENCE}


def test_t2_an_unknown_declaration_is_a_contract_bug_in_the_reducer(codex_supplier,
                                                                    monkeypatch):
    monkeypatch.setattr(codex_supplier, "EXPIRED_LEG_PROXY", "allow_all")
    with pytest.raises(ValueError, match="contract_bug"):
        codex_supplier.reduce_containment(_context(codex_supplier))


def test_t2_m5_a_fixture_vendor_without_the_declaration_keeps_production_rules(
        tmp_path, monkeypatch, fixture_vendor):
    from phase_loop_runtime import panel_invoker as panel
    assert not hasattr(fixture_vendor.module, "EXPIRED_LEG_PROXY")
    seen = _codex_open_stubs(monkeypatch, tmp_path)
    _watch_stub(fixture_vendor, monkeypatch)
    monkeypatch.setattr(panel, "_run_leg_with_liveness", lambda command, **k: (
        seen["spawned"].append(list(command)) or type("Done", (), {
            "returncode": 0, "stdout": "completed"})()))
    panel.window_control_launch(_codex_spec("expired_copy", tmp_path))
    assert seen["proxies"] == [("codex", False)]


def test_t2_an_unknown_declaration_is_a_contract_bug_at_the_proxy_start(
        tmp_path, monkeypatch, fixture_vendor):
    from phase_loop_runtime import panel_invoker as panel
    monkeypatch.setattr(fixture_vendor.module, "EXPIRED_LEG_PROXY", "allow_all",
                        raising=False)
    seen = _codex_open_stubs(monkeypatch, tmp_path)
    _watch_stub(fixture_vendor, monkeypatch)
    monkeypatch.setattr(panel, "_run_leg_with_liveness", lambda command, **k: pytest.fail(
        "an unknown fence declaration launched"))
    with pytest.raises(ValueError, match="contract_bug"):
        with panel._open_window_launch(_codex_spec("expired_copy", tmp_path)):
            pass
    assert seen["proxies"] == []


# --------------------------------------------------------------------------------------
# T3: the landed terminal reads a fenced expired stream by r5.2's stream rule (E2).
# --------------------------------------------------------------------------------------

_FENCED = (_NAMED_DENIAL, _OTHER_DENY, _OTHER_DENY)


@pytest.mark.parametrize("changes", [
    {"status": "FAILURE"},
    {"status": "NONE", "timed_out": True},
    {"status": "NONE", "timed_out": True, "error": "launch_failed"},
], ids=["failure", "own-deadline", "own-deadline-kit"])
def test_t3_a_fenced_expired_stream_is_refused_intended_whatever_the_exit(
        codex_supplier, changes):
    observation = _observation(stream=_stream(*_FENCED), **changes)
    assert codex_supplier.terminal(observation) == "refused_intended"


@pytest.mark.parametrize("changes", [
    {"stream": "incomplete"}, {"stream": "unacked"},
    {"status": "NONE", "exit_code": 137},                     # an outer timeout 900 / kill
    {"status": "NONE", "exit_code": -9},
    {"stream": "allowed"}, {"stream": "allowed_model"},
    {"error": "proxy_unavailable"}, {"error": "fence_unacknowledged"},
    {"error": "jail_unavailable"}, {"error": "watch_unavailable"},
    {"refresh": "codex_seat_token_refreshed_in_jail"},
], ids=lambda value: "-".join(f"{k}={v}" for k, v in value.items()))
def test_t3_a_fenced_expired_leg_is_never_refused_intended_on_a_hard_failure(
        codex_supplier, changes):
    changes = dict(changes)
    stream = changes.pop("stream", None)
    streams = {
        None: _stream(*_FENCED),
        "incomplete": _stream(*_FENCED, final=False),
        "unacked": _stream(*_FENCED, end_acked=False),
        "allowed": _stream(*_FENCED, _ACCOUNT_CHECK),
        "allowed_model": _stream(*_FENCED, _MODEL),
    }
    exit_code = changes.pop("exit_code", None)
    changes.setdefault("status", "FAILURE")
    observation = _observation(stream=streams[stream], **changes)
    if exit_code is not None:
        observation.exit_code = exit_code
    assert codex_supplier.terminal(observation) != "refused_intended"


# --------------------------------------------------------------------------------------
# T4: Codex OI-1 leaves the shared qualification reducer unchanged.
# --------------------------------------------------------------------------------------

def _base() -> str | None:
    for ref in ("origin/main", "main"):
        done = subprocess.run(["git", "-C", str(REPO), "merge-base", "HEAD", ref],
                              capture_output=True, text=True, check=False)
        if done.returncode == 0 and done.stdout.strip():
            return done.stdout.strip()
    return None


def _is_codex_explicit_provider_guard(node: ast.stmt) -> bool:
    if not isinstance(node, ast.If) or node.orelse or len(node.body) != 1:
        return False
    body = node.body[0]
    if (
        not isinstance(body, ast.Raise)
        or body.cause is not None
        or not isinstance(body.exc, ast.Call)
        or not isinstance(body.exc.func, ast.Name)
        or body.exc.func.id != "QualificationError"
        or body.exc.keywords
        or len(body.exc.args) != 1
        or not isinstance(body.exc.args[0], ast.Constant)
        or type(body.exc.args[0].value) is not str
    ):
        return False
    test = node.test
    if not isinstance(test, ast.BoolOp) or not isinstance(test.op, ast.And) or len(test.values) != 2:
        return False
    left, right = test.values
    return (
        isinstance(left, ast.Compare)
        and isinstance(left.left, ast.Name) and left.left.id == "leg"
        and len(left.ops) == 1 and isinstance(left.ops[0], ast.Eq)
        and len(left.comparators) == 1
        and isinstance(left.comparators[0], ast.Constant) and left.comparators[0].value == "codex"
        and isinstance(right, ast.Compare)
        and isinstance(right.left, ast.Name) and right.left.id == "provider"
        and len(right.ops) == 1 and isinstance(right.ops[0], ast.IsNot)
        and len(right.comparators) == 1
        and isinstance(right.comparators[0], ast.Constant) and right.comparators[0].value is None
    )


def _is_pytest_symlink_constant(node: ast.stmt) -> bool:
    return (
        isinstance(node, ast.Assign)
        and len(node.targets) == 1
        and isinstance(node.targets[0], ast.Name)
        and node.targets[0].id == "PYTEST_SYMLINK_LINKED"
        and isinstance(node.value, ast.Constant)
        and type(node.value.value) is str
    )


def _pytest_symlink_guard_nodes(qualify_node: ast.FunctionDef) -> list[ast.stmt]:
    found: list[ast.stmt] = []
    for stmt in qualify_node.body:
        if (
            not isinstance(stmt, ast.If)
            or stmt.orelse
            or not isinstance(stmt.test, ast.UnaryOp)
            or not isinstance(stmt.test.op, ast.Not)
            or not isinstance(stmt.test.operand, ast.Name)
            or stmt.test.operand.id != "pytest_present"
            or len(stmt.body) != 3
        ):
            continue
        imp, guard, _fallback = stmt.body
        if not (
            isinstance(imp, ast.ImportFrom)
            and imp.level == 1
            and imp.module is None
            and len(imp.names) == 1
            and imp.names[0].name == "seat_jail_prerequisites"
            and imp.names[0].asname is None
        ):
            continue
        if not (
            isinstance(guard, ast.If)
            and not guard.orelse
            and len(guard.body) == 1
            and isinstance(guard.test, ast.Call)
            and not guard.test.args
            and not guard.test.keywords
            and isinstance(guard.test.func, ast.Attribute)
            and isinstance(guard.test.func.value, ast.Name)
            and guard.test.func.value.id == "seat_jail_prerequisites"
            and guard.test.func.attr == "pytest_symlink_linked"
        ):
            continue
        raised = guard.body[0]
        if not (
            isinstance(raised, ast.Raise)
            and raised.cause is None
            and isinstance(raised.exc, ast.Call)
            and isinstance(raised.exc.func, ast.Name)
            and raised.exc.func.id == "QualificationError"
            and not raised.exc.keywords
            and len(raised.exc.args) == 1
            and isinstance(raised.exc.args[0], ast.Name)
            and raised.exc.args[0].id == "PYTEST_SYMLINK_LINKED"
        ):
            continue
        found.extend((imp, guard))
    return found


def _owns_exclusive_lines(lines: list[bytes], node: ast.stmt) -> bool:
    if node.lineno is None or node.end_lineno is None:
        return False
    if lines[node.lineno - 1][:node.col_offset].strip():
        return False
    raw = b"".join(lines[node.lineno - 1:node.end_lineno]).decode("utf-8")
    try:
        parsed = ast.parse(textwrap.dedent(raw)).body
    except SyntaxError:
        return False
    return len(parsed) == 1 and type(parsed[0]) is type(node)


def _without_authorized_amendments(source: bytes) -> bytes:
    lines = source.splitlines(keepends=True)
    regions = {}
    extra_nodes = []
    for node in ast.parse(source).body:
        if isinstance(node, ast.FunctionDef) and node.name in {
            "_gemini_shape",
            "_run_probe_in_jail",
        }:
            regions[node.name] = node
        elif isinstance(node, ast.FunctionDef) and node.name == "qualify":
            guards = [
                stmt for stmt in node.body
                if _is_codex_explicit_provider_guard(stmt) and _owns_exclusive_lines(lines, stmt)
            ]
            assert len(guards) <= 1
            extra_nodes.extend(guards)
            symlink_guards = _pytest_symlink_guard_nodes(node)
            if symlink_guards and all(_owns_exclusive_lines(lines, stmt) for stmt in symlink_guards):
                assert len(symlink_guards) == 2
                extra_nodes.extend(symlink_guards)
        elif _is_pytest_symlink_constant(node) and _owns_exclusive_lines(lines, node):
            extra_nodes.append(node)
        elif isinstance(node, ast.Assign) and any(
            isinstance(target, ast.Name) and target.id == "_FAIL_CLOSED_FRONT"
            for target in node.targets
        ):
            regions["_FAIL_CLOSED_FRONT"] = node
    assert set(regions) == {"_gemini_shape", "_FAIL_CLOSED_FRONT", "_run_probe_in_jail"}
    for node in sorted([*regions.values(), *extra_nodes], key=lambda node: node.lineno, reverse=True):
        del lines[node.lineno - 1:node.end_lineno]
    return b"".join(lines)


def test_t4_seat_jail_qualification_is_unedited():
    """Keep the Codex fence from changing the reducer outside authorized amendments."""
    if not (REPO / ".git").exists():
        pytest.skip("not a source checkout")
    base = _base()
    if base is None:
        pytest.skip("no base ref to diff against")
    old = subprocess.check_output(["git", "-C", str(REPO), "show", f"{base}:{FROZEN_REDUCER}"])
    assert _without_authorized_amendments((REPO / FROZEN_REDUCER).read_bytes()) == (
        _without_authorized_amendments(old))


def test_t4_codex_explicit_provider_guard_rejects_executable_expressions():
    allowed = ast.parse(
        'if leg == "codex" and provider is not None:\n'
        '    raise QualificationError("codex qualification does not accept an explicit provider override")\n'
    ).body[0]
    assert _is_codex_explicit_provider_guard(allowed) is True

    for forbidden in (
        'if leg == "codex" and provider is not None:\n    raise QualificationError(do_work())\n',
        'if leg == "codex" and provider is not None:\n    raise QualificationError("msg") from other_work()\n',
        'if leg == "codex" and provider is not None:\n    raise QualificationError(msg="msg")\n',
        'if leg == "codex" and provider is not None:\n    raise QualificationError("a", "b")\n',
        'if leg == "codex" and provider is not None:\n    raise QualificationError(123)\n',
    ):
        node = ast.parse(forbidden).body[0]
        assert _is_codex_explicit_provider_guard(node) is False, forbidden


def test_t4_pytest_symlink_guard_rejects_executable_expressions():
    allowed_const = ast.parse('PYTEST_SYMLINK_LINKED = "symlinked"\n').body[0]
    assert _is_pytest_symlink_constant(allowed_const) is True
    for forbidden_const in (
        'PYTEST_SYMLINK_LINKED = do_work()\n',
        'PYTEST_SYMLINK_LINKED = 123\n',
        'OTHER = "symlinked"\n',
    ):
        assert _is_pytest_symlink_constant(ast.parse(forbidden_const).body[0]) is False

    allowed_fn = ast.parse(
        "def qualify():\n"
        "    if not pytest_present:\n"
        "        from . import seat_jail_prerequisites\n"
        "        if seat_jail_prerequisites.pytest_symlink_linked():\n"
        "            raise QualificationError(PYTEST_SYMLINK_LINKED)\n"
        "        raise QualificationError(PYTEST_MISSING)\n"
    ).body[0]
    assert len(_pytest_symlink_guard_nodes(allowed_fn)) == 2

    for forbidden_fn in (
        "def qualify():\n"
        "    if not pytest_present:\n"
        "        from . import seat_jail_prerequisites\n"
        "        if seat_jail_prerequisites.pytest_symlink_linked(do_work()):\n"
        "            raise QualificationError(PYTEST_SYMLINK_LINKED)\n"
        "        raise QualificationError(PYTEST_MISSING)\n",
        "def qualify():\n"
        "    if not pytest_present:\n"
        "        from . import seat_jail_prerequisites\n"
        "        if seat_jail_prerequisites.pytest_symlink_linked():\n"
        "            raise QualificationError(do_work())\n"
        "        raise QualificationError(PYTEST_MISSING)\n",
        "def qualify():\n"
        "    if not pytest_present:\n"
        "        from . import other_module\n"
        "        if seat_jail_prerequisites.pytest_symlink_linked():\n"
        "            raise QualificationError(PYTEST_SYMLINK_LINKED)\n"
        "        raise QualificationError(PYTEST_MISSING)\n",
    ):
        assert _pytest_symlink_guard_nodes(ast.parse(forbidden_fn).body[0]) == []


def test_t4_authorized_amendment_rejects_same_line_smuggled_statement():
    """Appending an unrelated statement onto an exempted node's physical line must fail the fence."""
    if not (REPO / ".git").exists():
        pytest.skip("not a source checkout")
    base = _base()
    if base is None:
        pytest.skip("no base ref to diff against")
    old = subprocess.check_output(["git", "-C", str(REPO), "show", f"{base}:{FROZEN_REDUCER}"])
    current = (REPO / FROZEN_REDUCER).read_bytes()
    expected = _without_authorized_amendments(old)
    assert _without_authorized_amendments(current) == expected

    # Smuggling onto the closing line of PYTEST_SYMLINK_LINKED
    smuggled_const = current.replace(
        b'    "(reinstall with `--link-mode=copy`)"\n)\n',
        b'    "(reinstall with `--link-mode=copy`)"\n); SMUGGLED = 1\n',
        1,
    )
    assert smuggled_const != current
    assert _without_authorized_amendments(smuggled_const) != expected

    # Smuggling onto the exempted import inside qualify()
    smuggled_import = current.replace(
        b"        from . import seat_jail_prerequisites\n",
        b"        from . import seat_jail_prerequisites; SMUGGLED = 1\n",
        1,
    )
    assert smuggled_import != current
    assert _without_authorized_amendments(smuggled_import) != expected

    # Smuggling onto the exempted raise line inside qualify()
    smuggled_raise = current.replace(
        b"            raise QualificationError(PYTEST_SYMLINK_LINKED)\n",
        b"            raise QualificationError(PYTEST_SYMLINK_LINKED); SMUGGLED = 1\n",
        1,
    )
    assert smuggled_raise != current
    assert _without_authorized_amendments(smuggled_raise) != expected
