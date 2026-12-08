#!/usr/bin/env python3
"""Emit the deliberately restricted, type-only cross-client placement contract."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re
from uuid import NAMESPACE_URL

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / 'src/phase_loop_runtime/baml_src/placement_contract.baml'
OUTPUT = ROOT / 'src/phase_loop_runtime/contracts/placement'
VERSION = '0.23.0'  # Must match baml-bridge and the verified CI CLI pin.
JSON_OBJECT = 'map<string, baml.json.json>'
IDENT = r'[A-Za-z_][A-Za-z_0-9]*'
ALIAS = r'(?:\s+@alias\("([^"\\]*)"\))?'
LANEEXEC_REVISION = 15
LANEEXEC_EXEC_ID = {
    'version': 5,
    'namespace': str(NAMESPACE_URL),
    'name_prefix': 'agent-harness/openshell/exec/',
    'name_template': '{lease_id}/{attempt}',
    'attempt': 1,
}


def parse(source: str) -> dict:
    """Reject unconsumed syntax, duplicates and unresolved references; never eval."""
    text = re.sub(r'//[^\n]*', '', source)
    types = {}
    while text.strip():
        match = re.match(r'\s*(enum|class)\s+('+IDENT+r')\s*\{([^{}]*)\}', text)
        if not match:
            raise ValueError('unsupported BAML syntax: ' + text.strip()[:80])
        kind, name, body = match.groups()
        if name in types:
            raise ValueError('duplicate type: ' + name)
        entries = []
        # A field's map contains a comma, so consume whole lines, not comma splits.
        for line in body.splitlines():
            line = line.strip().removesuffix(',').strip()
            if not line:
                continue
            pattern = '('+IDENT+')'+ALIAS if kind == 'enum' else '('+IDENT+r')\s*:?\s+('+IDENT+r'(?:\[\])?\??|map<string, baml\.json\.json>)'+ALIAS
            item = re.fullmatch(pattern, line)
            if not item:
                raise ValueError(f'unsupported {name} member: {line}')
            parts = item.groups()
            if any(e[0] == parts[0] for e in entries):
                raise ValueError(f'duplicate member: {name}.{parts[0]}')
            entries.append(parts)
        types[name] = (kind, entries)
        text = text[match.end():]
    for name, (kind, entries) in types.items():
        if kind == 'enum':
            values = [alias or member for member, alias in entries]
            if not entries or len(set(values)) != len(values):
                raise ValueError('empty or duplicate enum values: ' + name)
            continue
        for field, typ, alias in entries:
            if typ == JSON_OBJECT:
                if (name, field) != ('CreateBody', 'policy'):
                    raise ValueError('opaque JSON is allowed only at CreateBody.policy')
            elif typ.removesuffix('?').removesuffix('[]') not in {'string', 'int', 'bool', *types}:
                raise ValueError(f'unsupported field type: {name}.{field}: {typ}')
    return types


def field_schema(typ):
    # Mirrors baml_modular._schema_for_baml_field: primitive types, nullable
    # optionals and list items. References use $defs instead of inlining.
    if typ.endswith('?'):
        base = field_schema(typ[:-1])
        if 'type' in base:
            return {**base, 'type': [base['type'], 'null']}
        return {'anyOf': [base, {'type': 'null'}]}
    if typ == JSON_OBJECT:
        return {'type': 'object'}
    if typ.endswith('[]'):
        return {'type': 'array', 'items': field_schema(typ[:-2])}
    if typ in {'string', 'int', 'float', 'bool'}:
        return {'type': {'string': 'string', 'int': 'integer', 'float': 'number', 'bool': 'boolean'}[typ]}
    return {'$ref': '#/$defs/' + typ}

def emit(source: bytes) -> dict[str, bytes]:
    types = parse(source.decode('utf-8'))
    header = (f'// Source: phase_loop_runtime/baml_src/placement_contract.baml\n'
              f'// baml-cli: {VERSION}; sha256: {hashlib.sha256(source).hexdigest()}\n'
              '// Generated; do not edit.\n\n')
    ts = header + 'export type JsonValue = null | boolean | number | string | JsonValue[] | { [key: string]: JsonValue };\n\n'
    defs = {}
    REQUESTS = {'CreateBody', 'ServiceExposure', 'InventoryQuery', 'DeadlineHeaders', 'ReserveBody', 'RenewBody'}
    # Response fields that may be absent but are never null (revision 9).
    OMITTABLE_RESPONSE_FIELDS = {('LeaseStatus', 'reclaims')}

    for name, (kind, entries) in types.items():
        if kind == 'enum':
            values = [alias or member for member, alias in entries]
            ts += f'export const {name}Values = {json.dumps(values)} as const;\n'
            ts += f'export type {name} = ' + ' | '.join(json.dumps(v) for v in values) + ';\n\n'
            defs[name] = {'type': 'string', 'enum': values}
            continue
        ts += f'export interface {name} {{\n'
        properties = {}
        required = []
        is_request = name in REQUESTS
        for member, typ, alias in entries:
            wire = alias or member
            optional = typ.endswith('?')
            base = typ.removesuffix('?')
            ts_type = {'string': 'string', 'int': 'number', 'bool': 'boolean', JSON_OBJECT: '{ [key: string]: JsonValue }'}.get(base, base)
            # Wire response nullables are required keys (revision 6 examples).
            nullable_required = name in {'ErrorBody', 'LeaseStatus', 'InventoryPage'}
            if optional and (is_request or (name, member) in OMITTABLE_RESPONSE_FIELDS):
                # Request optionals may be omitted but never sent as null.
                ts += f'  {json.dumps(wire)}?: ' + ts_type + ';\n'
                properties[wire] = field_schema(base)
                continue
            ts += f'  {json.dumps(wire)}' + ('?' if optional and not nullable_required else '') + ': ' + ts_type + (' | null' if optional else '') + ';\n'
            properties[wire] = field_schema(typ)
            if not optional or nullable_required:
                required.append(wire)
        ts += '}\n\n'
        # Mirrors _schema_for_baml_class, except only requests reject extensions.
        defs[name] = {'type': 'object', 'additionalProperties': not is_request, 'required': required, 'properties': properties}

    # Python's re (used by jsonschema) lets `$` match before a final newline;
    # ECMAScript's doesn't. `(?![\s\S])` after `$` means "no character follows"
    # in both, so a trailing "\n" is refused by every validator.
    STRICT_END = r'(?![\s\S])'

    def constrain(cls, field, **constraints):
        pattern = constraints.get('pattern')
        if pattern is not None and pattern.endswith('$'):
            constraints['pattern'] = pattern + STRICT_END
        defs[cls]['properties'][field].update(constraints)

    constrain('CreateBody', 'image', pattern=r'^.+@sha256:[0-9a-f]{64}$')
    constrain('CreateBody', 'policy_digest', pattern=r'^sha256:[0-9a-f]{64}$')
    constrain('CreateBody', 'service_exposures', maxItems=4)
    constrain('CreateBody', 'providers', maxItems=0)
    constrain('CreateBody', 'restart_policy', const='never')
    constrain('ServiceExposure', 'name', pattern=r'^[a-z][a-z0-9-]{0,62}$')
    constrain('ServiceExposure', 'target_port', minimum=1, maximum=65535)
    constrain('ServiceExposure', 'protocol', const='http')
    constrain('InventoryQuery', 'page_size', minimum=1, maximum=200, default=100)
    constrain('DeadlineHeaders', 'X-Deadline-Ms', minimum=1, maximum=30000)
    constrain('Binding', 'label_matches', minimum=0)
    constrain('LeaseStatus', 'expires_at', format='date-time', pattern=r'^\d{4}-(?:0[1-9]|1[0-2])-(?:0[1-9]|[12]\d|3[01])T(?:[01]\d|2[0-3]):[0-5]\d:[0-5]\d(?:\.\d+)?(?:[Zz]|\+00:00)$')
    constrain('LeaseStatus', 'sandbox_id', format='uuid')
    constrain('ReserveBody', 'ttl_s', minimum=1, maximum=3600)
    constrain('ReserveBody', 'image_digest', pattern=r'^sha256:[0-9a-f]{64}$')
    constrain('ReserveBody', 'policy_digest', pattern=r'^sha256:[0-9a-f]{64}$')
    constrain('RenewBody', 'extend_s', minimum=1, maximum=3600)
    constrain('ReclaimRecord', 'sandbox_id', format='uuid')
    constrain('ReclaimRecord', 'at', format='date-time', pattern=r'^\d{4}-(?:0[1-9]|1[0-2])-(?:0[1-9]|[12]\d|3[01])T(?:[01]\d|2[0-3]):[0-5]\d:[0-5]\d(?:\.\d+)?(?:[Zz]|\+00:00)$')
    defs['Binding']['properties']['duplicates']['items']['format'] = 'uuid'
    for cls, fields in {'CapacityReading': ['free', 'ceiling'], 'Limits': ['max_ttl_s', 'max_extend_s', 'max_lifetime_s']}.items():
        for field in fields:
            constrain(cls, field, minimum=0)
    schema = {'$schema': 'https://json-schema.org/draft/2020-12/schema', '$comment': header.replace('// ', '').strip(), '$defs': defs}
    laneexec = laneexec_definitions()
    overlap = defs.keys() & laneexec.keys()
    if overlap:
        raise ValueError(f'LaneExec definitions overlap the placement contract: {sorted(overlap)}')
    defs.update(laneexec)
    constrain_laneexec(laneexec, constrain)
    schema['x-laneexec'] = {'wire_revision': LANEEXEC_REVISION, 'exec_request_id': LANEEXEC_EXEC_ID}
    return {'placement_contract.gen.ts': (ts.rstrip() + '\n').encode(), 'coordinator-v1.schema.json': (json.dumps(schema, indent=2, ensure_ascii=False) + '\n').encode()}


def laneexec_definitions():
    """Closed LaneExec types for the coordinator JSON Schema."""
    enums = {
        'LaneExecErrorCode': [
            'unsupported_capability', 'owner_mismatch', 'unknown_lease', 'expired', 'fenced',
            'deadline_exceeded', 'invalid_request', 'digest_mismatch', 'duplicate_binding',
            'laneexec_result_unavailable',
        ],
        'LaneExecReason': ['ack_missing', 'artifact_unavailable', 'retention_expired'],
        'LaneExecCommitCause': ['validation_failed', 'kill', 'expiry', 'boot_change'],
        'LaneExecArmOutcome': ['armed', 'dispatched', 'settled'],
        'LaneExecState': [
            'opened', 'receiving', 'committed', 'staged', 'armed', 'dispatched',
            'settled', 'collected', 'closed', 'killed', 'expired', 'fenced',
        ],
        'LaneExecTeardownBasis': ['destroyed', 'unobservable'],
        'LaneExecArtifactKind': ['journal_index', 'journal_run', 'journal_segment', 'evidence_envelope', 'proposal'],
        'RenewCode': ['renewal_seq_mismatch', 'renewal_deadline_exceeded', 'renewal_capped', 'lifetime_exceeded'],
        'KillCode': ['namespace_still_alive'],
        'WorkerResultState': ['finished', 'refused'],
        'WorkerRefusal': [
            'audit_error', 'before_spawn_failed', 'cancelled_before_start', 'capture_settings_invalid',
            'device_changed', 'executable_changed', 'inode_changed', 'launch_input_unbound',
            'launcher_record_unavailable', 'route_not_qualified', 'scratch_unavailable',
            'workspace_changed', 'wrapper_changed',
        ],
        'TerminationReason': ['completed', 'cancelled', 'timed_out', 'failed_to_start'],
        'TerminationSignal': ['SIGKILL'],
        'TerminationBy': ['worker', 'harness', 'operator'],
        'ProposalReturnStatus': [
            'absent', 'returned', 'withheld_incomplete', 'withheld_oversized', 'withheld_audit_error',
            'withheld_unexplained_change', 'withheld_malformed', 'withheld_evidence_error',
        ],
    }
    binding = {'lease_id': 'string', 'generation': 'string', 'sandbox_id': 'string'}
    renewal = {**binding, 'renewal_op_id': 'string', 'expected_renewal_seq': 'int'}
    witnesses = {'writers_ended': 'bool', 'init_pidfd_exited': 'bool', 'coord_now': 'float'}
    kill = {'ok': 'bool', **witnesses, 'code': 'KillCode?'}
    workdir = {'workspace': 'string', 'workdir': 'string'}
    objects = {
        'LaneExecSelection': {'capabilities': 'string[]', 'protocol': 'string', 'wire_revision': 'int'},
        'LaneExecError': {'code': 'LaneExecErrorCode', 'reason': 'LaneExecReason?', 'lease_id': 'string?'},
        'LaneExecOpenRequest': {
            'sandbox_id': 'string', 'reservation_id': 'string', 'request_id': 'string',
            'run_id': 'string', 'tree_path': 'string', 'attempt_id': 'string', 'ttl_s': 'float', 'skew_s': 'float',
            'max_lifetime_s': 'float',
        },
        'LaneExecOpenReply': {**binding, 'coord_now': 'float', 'coord_not_after': 'float', 'rem_s': 'float'},
        'LaneExecStageRequest': {
            'byte_length': 'int', 'sha256': 'string', 'record_count': 'int', 'snapshot_sha256': 'string',
            'seed_sha256': 'string?',
        },
        'LaneExecStageReceiving': {'outcome': 'string', 'next_offset': 'int'},
        'LaneExecStageChunk': {'bytes_b64': 'string'},
        'LaneExecStageChunkReply': {'next_offset': 'int'},
        'LaneExecCommitRequest': {'sha256': 'string'},
        'LaneExecCommitPending': {'outcome': 'string'},
        'LaneExecUploaded': {'outcome': 'string', 'sha256': 'string'},
        'LaneExecConfirmedEmpty': {
            'outcome': 'string', 'code': 'string', 'rollback_cause': 'string', 'cause': 'LaneExecCommitCause',
        },
        'LaneExecArmRequest': {
            'exec_id': 'string', **workdir, 'stage_sha256': 'string', 'raw_envelope_sha256': 'string',
            'helper_path': 'string', 'helper_sha256': 'string', 'manifest_sha256': 'string', 'argv_sha256': 'string',
            'start_budget_ms': 'int', 'proposal_cap_bytes': 'int', 'return_budget_ms': 'int',
        },
        'LaneExecArmPending': {'outcome': 'string'},
        'LaneExecArmReply': {'outcome': 'LaneExecArmOutcome', 'exec_id': 'string'},
        'LaneExecConsumeRequest': {
            'owner': 'string', 'client': 'Client', 'sandbox': 'string', **workdir, 'exec_id': 'string',
            'argv_sha256': 'string', 'execution_timeout_ms': 'int',
        },
        'LaneExecConsumeReply': {'outcome': 'string', **binding, 'exec_id': 'string', 'rem_s': 'float'},
        'RenewRequest': {**renewal, 'op_deadline_coord': 'float', 'max_grant_coord_expires_at': 'float'},
        'RenewReply': {
            'ok': 'bool', 'code': 'RenewCode?', **renewal, 'granted_coord_expires_at': 'float',
            'rem_s': 'float', 'coord_now': 'float', 'lifetime_exceeded': 'bool',
        },
        'KillResult': kill,
        'LaneExecKillRequest': {},
        'LaneExecKillReply': {**binding, **kill},
        'LaneExecStatus': {
            **binding, 'state': 'LaneExecState', **witnesses, 'coord_observed_expiry': 'float',
            'cleanup_debt': 'bool', 'teardown_basis': 'LaneExecTeardownBasis',
        },
        'WorkerAttemptIdentity': {
            'assignment_digest': 'string', 'envelope_digest': 'string', 'launch_digest': 'string',
            'raw_digest': 'string', 'run_id': 'string', 'attempt_id': 'string', 'target_unit_ids': 'string[]',
            'readonly_neighbor_unit_ids': 'string[]', 'snapshot_ref': 'string', 'caller_context_sha256': 'string',
        },
        'Termination': {'reason': 'TerminationReason', 'signal': 'TerminationSignal?', 'by': 'TerminationBy'},
        'BaselineIdentity': {'path': 'string', 'git_blob_sha1': 'string?', 'sha256': 'string?'},
        'ProposalReturn': {
            'status': 'ProposalReturnStatus', 'proposal_bytes_digest': 'string?', 'byte_length': 'int',
            'baselines': 'BaselineIdentity[]', 'locator': 'string?',
        },
        'JournalAnchor': {'terminal_seq': 'int', 'chain_head_sha256': 'string'},
        'WorkerResult': {
            'identity': 'WorkerAttemptIdentity?', 'state': 'WorkerResultState', 'termination': 'Termination?',
            'refusal': 'WorkerRefusal?', 'worker_invocations': 'int', 'proposal': 'ProposalReturn?',
            'evidence_envelope_digest': 'string?', 'journal_anchor': 'JournalAnchor?', 'journal_complete': 'bool',
        },
        'LaneExecResultPending': {'outcome': 'string', 'exec_id': 'string'},
        'LaneExecArtifact': {'kind': 'LaneExecArtifactKind', 'index': 'int', 'byte_length': 'int', 'sha256': 'string'},
        'LaneExecResult': {
            'schema': 'string', 'client': 'Client', **binding, 'reservation_id': 'string', 'request_id': 'string',
            'exec_id': 'string', 'coord_now': 'float', 'return_not_after': 'float',
            'result': 'WorkerResult', 'artifacts': 'LaneExecArtifact[]',
        },
        'LaneExecArtifactChunk': {'offset': 'int', 'bytes_b64': 'string'},
    }
    omittable = {'LaneExecConfirmedEmpty': 'cause', 'LaneExecStatus': 'teardown_basis'}
    defs = {name: {'type': 'string', 'enum': values} for name, values in enums.items()}
    for name, fields in objects.items():
        defs[name] = {
            'type': 'object', 'additionalProperties': False,
            'required': [field for field in fields if field != omittable.get(name)],
            'properties': {field: field_schema(typ) for field, typ in fields.items()},
        }
    return defs


def constrain_laneexec(defs, constrain):
    """Add cross-client wire bounds and the semantics expressible in JSON Schema."""
    mib = 1024 * 1024
    safe_int = 2**53 - 1
    uuid = r'[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}'
    nil = '00000000-0000-0000-0000-000000000000'
    opaque_id = r'^[A-Za-z0-9][A-Za-z0-9._:-]{0,255}$'

    for cls, definition in defs.items():
        for field, prop in definition.get('properties', {}).items():
            if field in {'lease_id', 'sandbox_id'}:
                constrain(cls, field, pattern=rf'^(?!{nil}$){uuid}$')
            elif field in {'generation', 'renewal_op_id'}:
                constrain(cls, field, pattern=r'^[0-9a-f]{32}$')
            elif field == 'exec_id':
                constrain(cls, field, pattern=r'^[0-9a-f]{8}-[0-9a-f]{4}-5[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$')
            elif field in {'reservation_id', 'request_id', 'run_id', 'attempt_id'}:
                constrain(cls, field, pattern=opaque_id)
            elif field.endswith(('sha256', '_digest')):
                constrain(cls, field, pattern=r'^[0-9a-f]{64}$')
            elif prop.get('type') == 'integer':
                constrain(cls, field, minimum=0, maximum=safe_int)
            elif prop.get('type') == 'number':
                constrain(cls, field, minimum=0)

    constrain('LaneExecSelection', 'capabilities', const=['bounded_worker_result.v1'])
    constrain('LaneExecSelection', 'protocol', const='openshell_laneexec.v1')
    constrain('LaneExecSelection', 'wire_revision', const=LANEEXEC_REVISION)
    constrain('LaneExecOpenRequest', 'tree_path',
              pattern=rf'^/work/{opaque_id[1:-1]}/fs(?:/[^/\u0000\r\n]+)+$', maxLength=4096)
    constrain('LaneExecOpenRequest', 'ttl_s', exclusiveMinimum=0)
    constrain('LaneExecOpenRequest', 'max_lifetime_s', exclusiveMinimum=0)
    constrain('LaneExecStageRequest', 'byte_length', maximum=2 * 1024 * mib)
    constrain('LaneExecStageRequest', 'record_count', maximum=500_000)
    for cls, field in [('LaneExecStageReceiving', 'next_offset'), ('LaneExecStageChunkReply', 'next_offset')]:
        constrain(cls, field, maximum=2 * 1024 * mib)
    # Check pad bits as well as spelling and length. At the largest base64 length
    # an unpadded chunk would decode to one byte more than the 512 KiB cap.
    b64 = r'[A-Za-z0-9+/]'
    for cls in ('LaneExecStageChunk', 'LaneExecArtifactChunk'):
        constrain(cls, 'bytes_b64',
                  pattern=rf'^(?:{b64}{{4}})*(?:{b64}[AQgw]==|{b64}{{2}}[AEIMQUYcgkosw048]=)?$',
                  maxLength=699_052, **{'not': {'pattern': rf'^{b64}{{699052}}$(?![\s\S])'}})

    constrain('LaneExecConfirmedEmpty', 'code', const='sandbox_launch_upload_refused')
    constrain('LaneExecConfirmedEmpty', 'rollback_cause', const='upload_refused_empty')
    for cls, value in {
        'LaneExecStageReceiving': 'receiving', 'LaneExecCommitPending': 'staging',
        'LaneExecUploaded': 'uploaded', 'LaneExecConfirmedEmpty': 'confirmed_empty',
        'LaneExecArmPending': 'verifying', 'LaneExecConsumeReply': 'dispatch',
        'LaneExecResultPending': 'pending',
    }.items():
        constrain(cls, 'outcome', const=value)

    constrain('LaneExecArmRequest', 'start_budget_ms', minimum=1)
    constrain('LaneExecArmRequest', 'proposal_cap_bytes', maximum=64 * mib)
    constrain('LaneExecArmRequest', 'return_budget_ms', maximum=120_000)
    constrain('LaneExecConsumeRequest', 'sandbox', pattern=rf'^sbx-(?!{nil}$){uuid}$')
    constrain('LaneExecConsumeRequest', 'execution_timeout_ms', minimum=1)
    constrain('LaneExecConsumeReply', 'rem_s', exclusiveMinimum=0)
    for cls in ('LaneExecArmRequest', 'LaneExecConsumeRequest'):
        constrain(cls, 'workspace', minLength=1)
        constrain(cls, 'workdir', pattern=r'^/work/[A-Za-z0-9][A-Za-z0-9._:-]{0,255}(?:/[^/\u0000]+)*$')
    constrain('LaneExecArmRequest', 'helper_path', pattern=r'^/[^\u0000]+$')

    constrain('BaselineIdentity', 'git_blob_sha1', pattern=r'^[0-9a-f]{40}$')
    constrain('ProposalReturn', 'byte_length', maximum=64 * mib)
    constrain('LaneExecResult', 'schema', const='bounded_worker_result.v1')

    def iff(cls, field, value, then, otherwise=None):
        rule = {'if': {'properties': {field: {'const': value}}, 'required': [field]},
                'then': {'properties': then}}
        if otherwise is not None:
            rule['else'] = {'properties': otherwise}
        defs[cls].setdefault('allOf', []).append(rule)

    null = {'type': 'null'}
    string = {'type': 'string'}
    true = {'const': True}
    iff('LaneExecError', 'code', 'laneexec_result_unavailable', {'reason': string},
        {'reason': null})
    iff('RenewReply', 'ok', True, {'code': null, 'lifetime_exceeded': {'const': False}},
        {'code': string, 'rem_s': {'const': 0}, 'granted_coord_expires_at': {'const': 0}})
    iff('RenewReply', 'code', 'lifetime_exceeded', {'lifetime_exceeded': true})
    for cls in ('KillResult', 'LaneExecKillReply'):
        iff(cls, 'ok', True, {'code': null, 'writers_ended': true, 'init_pidfd_exited': true},
            {'code': string})
        defs[cls]['allOf'].append({
            'if': {'properties': {'writers_ended': true, 'init_pidfd_exited': true}},
            'then': {'properties': {'ok': true}},
        })
    iff('WorkerResult', 'state', 'refused',
        {'refusal': string, 'worker_invocations': {'const': 0}, 'termination': null, 'proposal': null},
        {'refusal': null, 'termination': {'type': 'object'}})
    defs['LaneExecResult']['properties']['result'] = {
        '$ref': '#/$defs/WorkerResult',
        'properties': {'identity': {'type': 'object'}, 'journal_anchor': {'type': 'object'},
                       'journal_complete': true},
    }
    iff('LaneExecStatus', 'teardown_basis', 'destroyed',
        {'writers_ended': true, 'init_pidfd_exited': true})
    iff('LaneExecStatus', 'teardown_basis', 'unobservable',
        {'writers_ended': {'const': False}, 'init_pidfd_exited': {'const': False}, 'cleanup_debt': true})
    for kind, maximum in {'journal_index': 64, 'journal_run': 768, 'journal_segment': 4,
                          'evidence_envelope': 1, 'proposal': 64}.items():
        bounds = {'byte_length': {'maximum': maximum * mib}}
        if kind != 'journal_segment':
            bounds['index'] = {'const': 0}
        iff('LaneExecArtifact', 'kind', kind, bounds)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output-dir', type=Path, default=OUTPUT)
    args = parser.parse_args()
    try:
        outputs = emit(SOURCE.read_bytes())
    except ValueError as exc:
        parser.error(str(exc))
    args.output_dir.mkdir(parents=True, exist_ok=True)
    for name, content in outputs.items():
        (args.output_dir / name).write_bytes(content)


if __name__ == '__main__':
    main()
