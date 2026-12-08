"""Cross-language contract drift, official-generator parity and wire vectors."""
import base64
from datetime import datetime
import hashlib
import importlib.metadata
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from uuid import NAMESPACE_URL, uuid5

import jsonschema
import pytest
import rfc8785

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location('emit_placement_contract', ROOT / 'scripts/emit_placement_contract.py')
emitter = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(emitter)
OUT = emitter.OUTPUT
VECTORS = json.loads((OUT / 'vectors/wire.json').read_text())


def assert_no_drift(directory):
    for name, expected in emitter.emit(emitter.SOURCE.read_bytes()).items():
        assert (directory / name).read_bytes() == expected, name


def test_drift():
    assert emitter.VERSION == importlib.metadata.version("baml-bridge")
    assert_no_drift(OUT)


def test_laneexec_preserves_legacy_definition_bytes():
    schema = (OUT / 'coordinator-v1.schema.json').read_bytes()
    definitions = schema.split(b'  "$defs": {\n', 1)[1].split(b'\n  },\n  "x-laneexec":', 1)[0]
    blocks = re.split(rb',\n(?=    "[^"]+": \{)', definitions)
    revised = (b'    "LaneExecSelection": ', b'    "LaneExecOpenRequest": ')
    protected = b',\n'.join(block for block in blocks if not block.startswith(revised))
    # The exact rev-14 definition bytes at 85f2c81d, excluding the two rev-15 definitions.
    assert hashlib.sha256(protected).hexdigest() == 'd20137cf9c366e06c39cd938dc2712d67826d2f8a5b89f717e24da1348eca393'


def test_negative_control(tmp_path):
    for name in emitter.emit(emitter.SOURCE.read_bytes()):
        shutil.copy(OUT / name, tmp_path / name)
    target = tmp_path / 'placement_contract.gen.ts'
    target.write_text(target.read_text().replace('"at_capacity"', '"CORRUPTED"', 1))
    with pytest.raises(AssertionError, match='placement_contract.gen.ts'):
        assert_no_drift(tmp_path)


@pytest.mark.parametrize('vector', VECTORS['valid'], ids=lambda v: v['type']+'-'+v['name'])
def test_valid(vector):
    assert not list(validator(vector['type']).iter_errors(vector['value']))


@pytest.mark.parametrize('vector', VECTORS['invalid'], ids=lambda v: v['type']+'-'+v['name'])
def test_invalid(vector):
    errors = list(validator(vector['type']).iter_errors(vector['value']))
    # Some constraints sit alongside a $ref: collect nested anyOf errors too.
    def keywords(error):
        return {error.validator}.union(*(keywords(e) for e in error.context))
    assert errors
    assert vector['keyword'] in set().union(*(keywords(e) for e in errors))


def validator(name):
    schema = json.loads((OUT / 'coordinator-v1.schema.json').read_text())
    jsonschema.Draft202012Validator.check_schema(schema)
    checker = jsonschema.FormatChecker()
    @checker.checks('date-time', raises=ValueError)
    def utc_timestamp(value):
        if not isinstance(value, str):
            return True
        datetime.fromisoformat(value.upper().replace('Z', '+00:00'))
        return value.upper().endswith(('Z', '+00:00')) and 'T' in value.upper()
    return jsonschema.Draft202012Validator({**schema, '$ref': '#/$defs/'+name}, format_checker=checker)


def test_digest_vectors():
    for vector in json.loads((OUT / 'vectors/policy-digests.json').read_text()):
        encoded = rfc8785.dumps(vector['policy'])
        assert encoded == vector['jcs_utf8'].encode()
        assert hashlib.sha256(encoded).hexdigest() == vector['sha256']


def test_laneexec_generated_vectors():
    subprocess.run([sys.executable, str(ROOT / 'scripts/emit_laneexec_vectors.py'), '--check'],
                   check=True, capture_output=True, text=True)


def laneexec_body(name):
    return next(v['value'] for v in VECTORS['valid'] if v['name'] == name)


def test_laneexec_exec_request_id_matches_stock_client():
    from phase_loop_runtime.openshell_transport import exec_request_id

    metadata = json.loads((OUT / 'coordinator-v1.schema.json').read_text())['x-laneexec']
    vector = VECTORS['laneexec']['exec_request_id']
    derivation = metadata['exec_request_id']
    assert derivation['version'] == 5
    assert derivation['namespace'] == str(NAMESPACE_URL)
    assert derivation['name_prefix'] == 'agent-harness/openshell/exec/'
    assert derivation['attempt'] == vector['attempt'] == 1
    name = derivation['name_prefix'] + derivation['name_template'].format(**vector)
    assert name == vector['name']
    assert str(uuid5(NAMESPACE_URL, name)) == vector['exec_id']
    assert exec_request_id(vector['lease_id'], vector['attempt']) == vector['exec_id']
    assert vector['exec_id'] == '02b55f27-b2ed-5108-819e-07f7a5552afc'


def test_laneexec_negotiation_and_argv_digests():
    laneexec = VECTORS['laneexec']
    negotiation = laneexec['negotiate']
    selection = laneexec_body(negotiation['vector'])
    assert selection['wire_revision'] == laneexec['wire_revision'] == 15
    encoded = rfc8785.dumps(selection)
    assert encoded == b'{"capabilities":["bounded_worker_result.v1"],"protocol":"openshell_laneexec.v1","wire_revision":15}'
    assert encoded == negotiation['jcs_utf8'].encode('utf-8')
    assert hashlib.sha256(encoded).hexdigest() == negotiation['sha256']
    argv = laneexec['argv']
    assert hashlib.sha256(rfc8785.dumps(argv['value'])).hexdigest() == argv['sha256']
    assert laneexec_body('laneexec-arm')['argv_sha256'] == argv['sha256']
    assert laneexec_body('laneexec-consume')['argv_sha256'] == argv['sha256']
    assert argv['guest_delivery'] == 'pending_live'


def laneexec_canonical_segments(parts):
    return all(part not in ('', '.', '..') and len(part.encode('utf-8')) <= 255 for part in parts)


def test_laneexec_open_path_scenarios():
    laneexec = VECTORS['laneexec']
    assert 'path_checks' in laneexec
    cases = laneexec['path_checks']['open']
    assert {case['name'] for case in cases} == {
        'canonical', 'wrong-run', 'dot-segment', 'parent-segment', 'empty-segment', 'trailing-slash',
        'missing-field', 'outside-work', 'outside-fs', 'no-root-segment', 'relative', 'trailing-newline',
        'ascii-segment-too-long', 'utf8-segment-too-long',
    }
    schema = validator('LaneExecOpenRequest')
    definition = schema.schema['$defs']['LaneExecOpenRequest']
    assert definition['properties']['tree_path']['maxLength'] == 4096
    assert schema.schema['x-laneexec']['wire_revision'] == 15
    for case in cases:
        request = case['request']
        schema_valid = schema.is_valid(request)
        assert schema_valid == (case['layer'] != 'schema'), case['name']
        if schema_valid:
            path = request['tree_path']
            parts = path.split('/')[1:]
            binding_matches = parts[1] == request['run_id']
            within_bounds = len(path.encode('utf-8')) <= 4095 and laneexec_canonical_segments(parts)
            assert (binding_matches and within_bounds) == (case['layer'] == 'both'), case['name']
        if case['layer'] == 'both':
            assert request == laneexec_body('laneexec-open')
            assert case['reply'] == {'status': 200, 'vector': 'laneexec-open-granted'}
        else:
            assert case['reply'] == laneexec['errors']['invalid_request']


def test_laneexec_arm_path_scenarios():
    laneexec = VECTORS['laneexec']
    assert 'path_checks' in laneexec
    cases = laneexec['path_checks']['arm']
    assert {case['name'] for case in cases} == {
        'tree-root', 'tree-child', 'sibling', 'ancestor', 'scratch', 'dot-segment', 'parent-segment',
        'empty-segment', 'trailing-slash', 'tab-segment', 'ascii-segment-too-long',
        'symlink-component', 'missing-directory',
    }
    tree = laneexec_body('laneexec-open')['tree_path'].split('/')[1:]
    schema = validator('LaneExecArmRequest')
    for case in cases:
        layer = case['layer']
        request = case['request']
        schema_valid = schema.is_valid(request)
        assert schema_valid == (layer != 'schema'), case['name']
        parts = request['workdir'].split('/')[1:]
        suffix = parts[len(tree):]
        valid_before_verify = (schema_valid and parts[:len(tree)] == tree and laneexec_canonical_segments(suffix)
                               and not any(c in part for part in suffix for c in '\r\n\t'))
        assert valid_before_verify == (layer in ('both', 'verify')), case['name']
        assert case['arm_slot_consumed'] is valid_before_verify
        assert case['arm_spent'] is False
        if not valid_before_verify:
            assert case['reply'] == laneexec['errors']['invalid_request']
            continue
        directories = {record['header']['path'] for record in case['staged_tree']
                       if record['header']['root'] == 'tree' and record['header']['kind'] == 'dir'}
        workdir_present = all('/'.join(suffix[:count]) in directories for count in range(1, len(suffix) + 1))
        assert workdir_present == (layer == 'both'), case['name']
        if workdir_present:
            assert case['reply'] == {'status': 200, 'vector': 'laneexec-arm-armed'}
        else:
            assert case['reply'] == case['exact_replay'] == laneexec['errors']['digest_mismatch']
            if case['name'] == 'symlink-component':
                assert case['accept'] == {'status': 202, 'vector': 'laneexec-verifying'}
            else:
                assert 'accept' not in case


def test_laneexec_commit_path_scenarios():
    laneexec = VECTORS['laneexec']
    assert 'path_checks' in laneexec
    cases = laneexec['path_checks']['commit']
    assert {case['record']['header']['root'] for case in cases} == {'tree', 'inputs'}
    for case in cases:
        entry = case['record']
        header = entry['header']
        path = header['path']
        assert path == 'a' * 256 and not laneexec_canonical_segments(path.split('/')), case['name']
        payload = base64.b64decode(entry['payload_b64'], validate=True)
        assert header['byte_length'] == len(payload)
        assert header['sha256'] == (None if header['kind'] == 'dir' else hashlib.sha256(payload).hexdigest())
        encoded = rfc8785.dumps(header)
        frame = len(encoded).to_bytes(4, 'big') + encoded + payload
        assert case['framed_sha256'] == hashlib.sha256(frame).hexdigest()
        assert case['reply'] == laneexec['errors']['invalid_request']
        assert case['commit_slot_consumed'] is case['stage_in_intent'] is False
        assert case['harness'] == 'retain_claim'


def test_laneexec_commit_replay_dispositions():
    laneexec = VECTORS['laneexec']
    cases = laneexec['commit_refusals_before_intent']
    assert sorted(case['cause'] for case in cases) == ['boot_change', 'expiry', 'kill', 'validation_failed']
    for case in cases:
        assert case['stage_in_intent'] is False
        assert case['accept']['status'] == 202
        assert laneexec_body(case['accept']['vector']) == {'outcome': 'staging'}
        assert case['terminal'] == case['exact_replay']
        assert case['terminal']['status'] == 200
        assert laneexec_body(case['terminal']['vector']) == {
            'outcome': 'confirmed_empty', 'code': 'sandbox_launch_upload_refused',
            'rollback_cause': 'upload_refused_empty', 'cause': case['cause'],
        }
        assert case['harness'] == 'attempt_rollback'
    sync = laneexec['commit_sync_refusal']
    assert sync['reply']['status'] == 422
    assert laneexec_body(sync['reply']['vector'])['code'] == 'invalid_request'
    assert sync['commit_slot_consumed'] is False
    assert sync['harness'] == 'retain_claim'
    stage = laneexec['stage_replay']
    uploaded = laneexec_body(stage['after_upload']['vector'])
    definition = laneexec_body(stage['request'])
    assert sync['received_byte_length'] < definition['byte_length']
    assert uploaded == {'outcome': 'uploaded', 'sha256': definition['sha256']}
    assert laneexec_body(sync['request']) == {'sha256': uploaded['sha256']}
    assert laneexec_body(stage['while_staging']['vector']) == {'outcome': 'receiving',
                                                               'next_offset': definition['byte_length']}
    assert stage['while_staging'] == stage['after_confirmed_empty']


def test_laneexec_consume_timeout_and_renew_replay():
    laneexec = VECTORS['laneexec']
    for case in laneexec['consume']:
        body = laneexec_body(case['request'])
        reply = laneexec_body(case['reply']['vector'])
        assert body['sandbox'] == 'sbx-' + laneexec['exec_request_id']['lease_id']
        assert body['workspace'] == laneexec_body('laneexec-arm')['workspace']
        assert body['exec_id'] == laneexec['exec_request_id']['exec_id']
        remaining = min(case['lifetime_remaining_s'], case['admitted_remaining_s'])
        if case['grant_remaining_s'] <= 0:
            assert not case['arm_spent']
            assert (case['reply']['status'], reply['code']) == (409, 'expired')
        elif body['execution_timeout_ms'] > remaining * 1000:
            assert not case['arm_spent']
            assert (case['reply']['status'], reply['code']) == (422, 'invalid_request')
        else:
            assert body['execution_timeout_ms'] > case['grant_remaining_s'] * 1000
            assert case['arm_spent']
            assert (case['reply']['status'], reply['outcome'], reply['rem_s']) == (200, 'dispatch', remaining)
    renew = laneexec['renew']
    grant = laneexec_body(renew['grant']['vector'])
    replay = laneexec_body(renew['exact_replay']['vector'])
    assert replay['coord_now'] > grant['coord_now']
    assert replay['granted_coord_expires_at'] == grant['granted_coord_expires_at']
    assert replay['rem_s'] == replay['granted_coord_expires_at'] - replay['coord_now']


def test_laneexec_symlink_vector_digests_and_bounds():
    image_path = 'opt/agent-toolkit/pi-agent/npm'
    vectors = VECTORS['laneexec']['symlink_targets']
    payload_sizes = {}
    for vector in vectors:
        stream = bytearray()
        refusals = False
        for record in vector['records']:
            header = record['header']
            value = base64.b64decode(record['payload_b64'], validate=True)
            canonical_header = rfc8785.dumps(header)
            stream += len(canonical_header).to_bytes(4, 'big') + canonical_header + value
            assert len(value) == header['byte_length']
            if header['kind'] == 'dir':
                assert header['sha256'] is None and not value
                continue
            assert header['sha256'] == hashlib.sha256(value).hexdigest()
            assert header['kind'] == 'symlink'
            payload_sizes[vector['name']] = len(value)
            if not value or b'\0' in value or len(value) > 4095:
                refusals = True
            if header['root'] == 'scratch' and (header['path'], value) != (image_path, ('/' + image_path).encode()):
                refusals = True
        assert hashlib.sha256(stream).hexdigest() == vector['framed_sha256']
        assert vector['valid'] is not refusals
    assert payload_sizes['4095-byte-tree-target'] == 4095
    assert payload_sizes['4096-byte-tree-target'] == 4096


def test_laneexec_post_join_size_vectors_are_indicative():
    vectors = VECTORS['laneexec']['post_join_sizes']
    assert vectors['status'] == 'indicative_pending_live'
    assert vectors['max_arg_strlen'] == 131_072
    assert [case['including_nul'] for case in vectors['cases']] == [131_071, 131_072, 131_073]
    for case in vectors['cases']:
        assert case['including_nul'] == case['argument_bytes'] + 1
        assert case['fits'] == (case['including_nul'] <= vectors['max_arg_strlen'])


def test_type_only_ts():
    text = (OUT / 'placement_contract.gen.ts').read_text()
    assert not re.search(r'\b(enum|class|import)\b', text)
    assert not re.search(r'^export (?!type |interface |const \w+Values = )', text, re.M)
    node = shutil.which('node')
    if not node:
        pytest.skip('node absent')
    subprocess.run([node, '--experimental-strip-types', str(OUT / 'placement_contract.gen.ts')], check=True, capture_output=True, text=True)


@pytest.mark.parametrize('source', [
    'function X() -> string {}', 'class X {\n a float\n}',
    'class X {\n a string | int\n}', 'class X {\n a map<string, string>\n}',
    'class X {\n policy map<string, baml.json.json>\n}',
    'class CreateBody {\n other map<string, baml.json.json>\n}',
    'enum E {\n a @skip\n}', 'class X {\n a Missing\n}',
    'class X {\n a string\n a int\n}', 'class X {} class X {}',
    'class X {\n a string; evil\n}', 'enum E {\n a\n a\n}',
])
def test_restricted_parser(source):
    with pytest.raises(ValueError):
        emitter.parse(source)


def test_mapping():
    from phase_loop_runtime import placement_contract as p
    from phase_loop_runtime.sandbox_placement import PLACEMENT_CODES
    assert set(p.ADMISSION_OUTCOMES) == set(p.OUTCOME_CODES)
    assert set(p.ERROR_CODES) == set(p.COORDINATOR_CODES)
    assert set(p.OUTCOME_CODES.values()) - {None} <= PLACEMENT_CODES
    assert set(p.COORDINATOR_CODES.values()) - {None} <= PLACEMENT_CODES
    assert p.outcome_code('timeout') == 'sandbox_placement_operation_timeout'
    assert p.coordinator_code('deadline_exceeded') == p.outcome_code('timeout')
    assert p.coordinator_code('unknown_lease') is None
    assert p.coordinator_code('owner_mismatch') == 'sandbox_placement_identity_mismatch'


def test_parity(tmp_path):
    # CI (the baml-sources job) sets PLACEMENT_PARITY_REQUIRED=1 so this can never
    # pass by skipping there. Locally, another baml-cli on PATH (for example the
    # legacy npm one) is skipped, not run.
    required = os.environ.get('PLACEMENT_PARITY_REQUIRED') == '1'
    def unavailable(why):
        if required:
            pytest.fail(why)
        pytest.skip(why)
    cli = shutil.which('baml-cli')
    if not cli:
        unavailable('pinned baml-cli absent')
    env = {**os.environ, 'BAML_AGENT_SKILL_CHECK': 'off', 'BAML_TELEMETRY': 'off', 'BOUNDARY_API_KEY': 'local', 'NO_COLOR': '1'}
    probe = subprocess.run([cli, '--version'], env=env, capture_output=True, text=True)
    if probe.returncode != 0 or probe.stdout.strip() != 'baml-cli ' + emitter.VERSION:
        unavailable(f'baml-cli on PATH is not the pinned {emitter.VERSION}: {(probe.stdout or probe.stderr).strip()[:80]!r}')
    def run(*args):
        return subprocess.run([cli, '--agent-skill-check', 'off', '--color', 'never', *args], env=env, check=True, capture_output=True, text=True).stdout
    (tmp_path / 'baml_src').mkdir()
    shutil.copy(emitter.SOURCE, tmp_path / 'baml_src/placement_contract.baml')
    (tmp_path / 'baml.toml').write_text('[package]\nname = "placement_parity"\n[generator.ts]\noutput_type = "typescript/node"\noutput_dir = "generated"\nnaming_convention = "preserve-case"\n')
    run('generate', '--project', str(tmp_path))
    official = (tmp_path / 'generated/baml_sdk/index.ts').read_text()
    ts = (OUT / 'placement_contract.gen.ts').read_text()
    for name, (kind, entries) in emitter.parse(emitter.SOURCE.read_text()).items():
        if kind == 'enum':
            body = re.search(r'export enum '+name+r' \{([^}]+)\}', official).group(1)
            declared = re.findall(r'(\w+) = "([^"]+)"', body)
            assert declared == [(member, member) for member, _ in entries]
            values = json.loads(re.search(r'export const '+name+r'Values = (\[.*?\]) as const', ts).group(1))
            assert values == [alias or member for member, alias in entries]
        else:
            body = re.search(r'export class '+name+r' \{(.*?)  constructor', official, re.S).group(1)
            assert re.findall(r'^  (\w+)[!?]:', body, re.M) == [member for member, _, _ in entries]
            wire_body = re.search(r'export interface '+name+r' \{(.*?)^\}', ts, re.S | re.M).group(1)
            assert re.findall(r'^  "([^"]+)"\??:', wire_body, re.M) == [alias or member for member, _, alias in entries]
        # Official TS uses declared names; describe independently confirms aliases.
        if kind == "enum" and any(e[-1] for e in entries):
            description = run('describe', 'root.'+name, '--project', str(tmp_path))
            for entry in entries:
                if entry[-1]:
                    assert f'@alias("{entry[-1]}")' in description


def _status_values(vector):
    if vector['type'] == 'LeaseStatus':
        yield vector['value']
    elif vector['type'] == 'InventoryPage':
        yield from vector['value']['items']


def _state_violations(status):
    """Necessary state/flag consistency (README "State and flags"). Flags are the
    source of truth; `state` is a derived summary and must not contradict them."""
    f, state, bound = status['flags'], status['state'], status.get('sandbox_id') is not None
    rules = {
        'reserved': not f['fenced'] and not f['ready'],
        'creating': not f['fenced'] and not f['ready'],
        'ready': f['create_settled'] and f['ready'] and bound and not f['fenced'],
        'killing': f['fenced'] and not f['barrier_confirmed'],
        'destroyed': f['fenced'] and f['barrier_confirmed'],
        'expired': f['expired'],
        # A sandbox found later (out-of-band create, or an unknown-lease label) may be
        # bound and destroyed under a tombstone, so sandbox_id is not constrained.
        'tombstone': f['fenced'] and f['barrier_confirmed'] and not f['reserved'],
    }
    out = []
    # Never-reserved leases: a tombstone, or a tombstone row still killing a sandbox
    # found later (fenced, cleanup_pending, barrier not yet confirmed).
    if state not in ('tombstone', 'killing') and not f['reserved']:
        out.append('only a tombstone (or its in-progress kill) was never reserved')
    if not rules[state]:
        out.append(f'flags contradict state {state!r}')
    return out


@pytest.mark.parametrize('vector', [v for v in VECTORS['valid'] if v['type'] in ('LeaseStatus', 'InventoryPage')], ids=lambda v: v['name'])
def test_valid_status_vectors_have_consistent_state_and_flags(vector):
    for status in _status_values(vector):
        assert _state_violations(status) == [], (vector['name'], status['state'], status['flags'])


def test_state_flag_check_catches_a_contradiction():
    status = next(s for v in VECTORS['valid'] for s in _status_values(v) if s['state'] == 'reserved')
    bad = {**status, 'flags': {**status['flags'], 'reserved': False}}
    assert _state_violations(bad)


# --- Stock SandboxPolicy vectors (agent-harness#1795 revisions 12-13), pending live qualification ---

POLICIES = json.loads((OUT / 'vectors/policies.json').read_text())
_STOCK_TOP = {'version', 'filesystem', 'landlock', 'process', 'network_policies', 'network_middlewares'}
_BASELINE_RO = {'/dev/urandom', '/etc', '/lib', '/proc', '/usr', '/var/log'}
_BASELINE_RW = {'/dev/null', '/tmp'}


def _keys(value):
    if isinstance(value, dict):
        for key, item in value.items():
            yield key
            yield from _keys(item)
    elif isinstance(value, list):
        for item in value:
            yield from _keys(item)


def test_policy_vectors_are_marked_pending_qualification():
    assert POLICIES['status'] == 'pending_qualification'


@pytest.mark.parametrize('vector', POLICIES['valid'], ids=lambda v: v['name'])
def test_valid_policy_vectors_are_stock_shaped_and_digests_recompute(vector):
    policy = vector['policy']
    assert vector['policy_digest'] == 'sha256:' + hashlib.sha256(rfc8785.dumps(policy)).hexdigest()
    assert set(policy) <= _STOCK_TOP
    assert all(key == key.lower() for key in _keys(policy)), 'snake_case field names only (revision 12)'
    fs = policy['filesystem']
    assert set(fs) == {'include_workdir', 'read_only', 'read_write'}
    assert _BASELINE_RO <= set(fs['read_only']) and _BASELINE_RW <= set(fs['read_write'])
    assert fs['read_only'] == sorted(fs['read_only']) and fs['read_write'] == sorted(fs['read_write'])
    assert policy['landlock'] == {'compatibility': 'hard_requirement'}
    assert policy['process'] == {'run_as_user': 'sandbox', 'run_as_group': 'sandbox'}
    assert policy['network_policies'] == {}


def test_the_without_app_vector_matches_agent_toolkits_pinned_digest():
    vector = next(v for v in POLICIES['valid'] if v['name'] == 'minimal-without-app')
    assert vector['policy_digest'] == 'sha256:974189cb8fa035f9273eda1db2d5002a712a6953f8d92c519b4a8f381e80b43d'


@pytest.mark.parametrize('vector', POLICIES['refused'], ids=lambda v: v['name'])
def test_refused_policy_vectors_are_not_stock_shaped(vector):
    assert not set(vector['policy']) <= _STOCK_TOP


@pytest.mark.parametrize('vector', POLICIES['valid'], ids=lambda v: v['name'])
def test_policy_vectors_list_only_stable_parents_never_per_run_leaves(vector):
    """Revision 13: a listed path absent at start is skipped and granted nothing, so the
    outer policy lists only stable image-baked parents (for example /work), never per-run
    leaves below them. Minimal policies are exactly the baseline (+ /app for the
    qualification image); only full-remote policies add the /work load root."""
    fs = vector['policy']['filesystem']
    listed = set(fs['read_only']) | set(fs['read_write'])
    assert not any(path.startswith('/work/') for path in listed), 'no per-run leaves'
    extra_ro = set(fs['read_only']) - _BASELINE_RO
    extra_rw = set(fs['read_write']) - _BASELINE_RW
    if vector['name'].startswith('minimal-'):
        assert extra_ro <= {'/app'} and not extra_rw
    else:
        assert vector['name'].startswith('full-remote-')
        assert extra_rw == {'/work'} and extra_ro <= {'/app'}
