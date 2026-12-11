"""Classified launch references remain explicit across source changes."""

from pathlib import Path
import json
import os
import subprocess

import pytest


@pytest.mark.parametrize('source,primitive', [
    ('from subprocess import Popen as start\ndef f(runner=start): pass', 'subprocess.Popen'),
    ('import subprocess as child\ndef f(): return child.run(["git"])', 'subprocess.run'),
    ('import subprocess,functools\ndef f(): return functools.partial(subprocess.run)', 'subprocess.run'),
    ('import os\ndef f(): return os.posix_spawn', 'os.posix_spawn'),
    ('import ctypes\ndef f(): return ctypes.CDLL(None)', 'ctypes.CDLL'),
])
def test_reference_inventory_covers_aliases_defaults_and_partials(source, primitive):
    from launch_audit_hook import static_references

    references = static_references(source)
    assert references[('f', primitive)] >= 1


def test_runtime_launch_references_match_the_classified_inventory():
    from collections import Counter
    import json
    from launch_audit_hook import static_references
    from phase_loop_runtime import panel_invoker

    root = Path(panel_invoker.__file__).parent
    actual = Counter()
    for source in root.rglob('*.py'):
        module = source.relative_to(root).with_suffix('').as_posix()
        for (function, primitive), count in static_references(source.read_text()).items():
            actual[(module, function, primitive)] += count
    records = json.loads((Path(__file__).parent / 'data/seat_launch_references.json').read_text())
    expected = Counter()
    for row in records:
        assert row['role'] in {'owned', 'host-helper', 'operator-out-of-scope',
                               'qualification', 'supervisor', 'contained-falsifier',
                               'helper:keyring-exec', 'host-io', 'python-worker'}
        key = (row['module'], row['function'], row['primitive'])
        assert key not in expected
        expected[key] = row['count']
    assert actual == expected


def test_laneexec_direct_and_indirect_launch_sites_and_thin_cli_inventory():
    """SL-5 (binding §7 E3-1 & SL-5.1): assert the classified LANEEXEC direct launch
    rows remain explicit, verify the indirect local chain-root ``effects.capped_popen``
    call site with its ``laneexec:<client>:<reservation_id>`` key (outside raw scanner
    counts), and confirm thin ``launch_cli.py`` introduces no process-launch primitive
    or dynamic import."""
    import ast
    from launch_audit_hook import static_references
    from phase_loop_runtime import panel_invoker

    records = json.loads((Path(__file__).parent / "data/seat_launch_references.json").read_text())
    by_key = {(r["module"], r["function"], r["primitive"]): r for r in records}
    assert by_key[("launch_exec", "isolated_admission", "subprocess.Popen")]["role"] == "host-helper"
    assert by_key[("launch_supervisor", "detached", "subprocess.Popen")]["role"] == "supervisor"
    assert by_key[("launch_openshell", "spawn_bwrap_namespace", "subprocess.Popen")]["role"] == "supervisor"

    # Thin launch_cli introduces zero process-launch primitives or dynamic imports.
    cli_source = (Path(panel_invoker.__file__).parent / "launch_cli.py").read_text(encoding="utf-8")
    cli_refs = static_references(cli_source)
    assert cli_refs == {}, f"unexpected launch/io references in launch_cli.py: {cli_refs}"

    # Verify the indirect chain-root spawn in launch_supervisor._local_chain calls
    # effects.capped_popen with seat_key=f"laneexec:{handoff.client}:{handoff.reservation_id}"
    # and never passes before_spawn (binding §6 E2-1).
    sup_tree = ast.parse(
        (Path(panel_invoker.__file__).parent / "launch_supervisor.py").read_text(encoding="utf-8")
    )
    local_chain = next(
        n for n in ast.walk(sup_tree) if isinstance(n, ast.FunctionDef) and n.name == "_local_chain"
    )
    capped_calls = [
        n for n in ast.walk(local_chain)
        if isinstance(n, ast.Call)
        and isinstance(n.func, ast.Attribute)
        and n.func.attr == "capped_popen"
    ]
    assert len(capped_calls) == 1
    kw_by_name = {kw.arg: kw.value for kw in capped_calls[0].keywords if kw.arg is not None}
    assert "seat_key" in kw_by_name and "before_spawn" not in kw_by_name
    handoff_param = local_chain.args.args[0].arg
    expected_seat_key = ast.parse(
        f'f"laneexec:{{{handoff_param}.client}}:{{{handoff_param}.reservation_id}}"',
        mode="eval",
    ).body
    assert ast.dump(kw_by_name["seat_key"]) == ast.dump(expected_seat_key)


def test_review_launch_stays_owned_at_each_site(tmp_path,monkeypatch,request):
    from phase_loop_runtime import panel_invoker as pi
    from launch_audit_hook import install

    provider=tmp_path/'codex'
    provider.write_text('#!/usr/bin/python3\nimport json,os\nprint(json.dumps({"namespace":os.stat("/proc/self/ns/pid").st_ino}))\n')
    provider.chmod(0o700)
    monkeypatch.setenv('SEAT_TEST_ADDED_SITE','1')
    close_audit = install(tmp_path/'audit.jsonl',fail=True)
    request.addfinalizer(close_audit)
    process=pi.launch_owned([str(provider)],role=pi.SeatLaunchRole.PROVIDER_ADMIN,
         profile=pi.SeatProfile(env={'PATH':'/usr/bin:/bin'},readonly_paths=(provider,)),
         cwd=tmp_path,stdout=subprocess.PIPE,stderr=subprocess.PIPE,start_new_session=True)
    try:out,err=process.communicate(timeout=15)
    finally:pi._terminate_process_group(process)
    assert process.returncode==0,err
    assert json.loads(out)['namespace']!=os.stat('/proc/self/ns/pid').st_ino


def test_agy_admission_callers_remain_on_the_classified_boundaries():
    import ast
    from collections import Counter

    from phase_loop_runtime import agy_integrity

    root = Path(agy_integrity.__file__).parent
    actual = Counter()

    class AdmissionCalls(ast.NodeVisitor):
        def __init__(self, module):
            self.module = module
            self.owner = []

        def visit_FunctionDef(self, node):
            self.owner.append(node.name)
            self.generic_visit(node)
            self.owner.pop()

        visit_AsyncFunctionDef = visit_FunctionDef

        def visit_Call(self, node):
            name = ast.unparse(node.func).split(".")[-1]
            keywords = {kw.arg: kw.value for kw in node.keywords}
            receiver = ast.unparse(node.func).removesuffix("." + name)
            if name in {"admit_seat", "_lookup_subject_without_hold", "admit_exact_subject"}:
                if getattr(keywords.get("first_use"), "value", None) is not True:
                    self.record(name)
            elif name == "lookup" and (self.module == "agy_qualification"
                                       or receiver == "agy_qualification"):
                self.record(name)
            elif name == "check":
                context = getattr(keywords.get("context"), "value", None)
                if context in {"executor", "canary"}:
                    self.record(f"check:{context}")
            self.generic_visit(node)

        def record(self, name):
            actual[(self.module, ".".join(self.owner), name)] += 1

    for source in root.rglob("*.py"):
        module = source.relative_to(root).with_suffix("").as_posix()
        AdmissionCalls(module).visit(ast.parse(source.read_text()))
    assert actual == {
        ("agy_integrity", "_admit_exact_subject", "admit_exact_subject"): 1,
        ("agy_integrity", "_admitted_for_seat", "admit_seat"): 1,
        ("agy_integrity", "admit_for_canary", "check:canary"): 1,
        ("agy_integrity", "admitted_command", "check:executor"): 1,
        ("agy_integrity", "trusted_command", "check:executor"): 1,
        ("agy_qualification", "_admit_subject", "lookup"): 1,
        ("agy_qualification", "admit_exact_subject", "lookup"): 1,
        ("agy_watch", "renew_login", "admit_seat"): 1,
        ("gemini_heartbeat", "admit", "admit_seat"): 1,
    }
    rows = json.loads((Path(__file__).parent / "data/seat_launch_references.json").read_text())
    assert {(row["module"], row["route"]) for row in rows if row["primitive"] == "launcher.launch"} == {
        ("maintenance", "codex-executor"),
        ("skill_eval_runner", "review-seat"),
    }
