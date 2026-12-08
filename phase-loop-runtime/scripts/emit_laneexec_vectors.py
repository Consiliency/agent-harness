#!/usr/bin/env python3
"""Regenerate coordinator LaneExec entries without changing legacy vectors."""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
from uuid import UUID, uuid5

import rfc8785

from emit_placement_contract import LANEEXEC_EXEC_ID, LANEEXEC_REVISION, OUTPUT

WIRE = OUTPUT / 'vectors/wire.json'
PREFIX = 'laneexec-'
LEASE = '11111111-1111-4111-8111-111111111111'
BINDING = {
    'lease_id': LEASE,
    'generation': '0123456789abcdef' * 2,
    'sandbox_id': '22222222-2222-4222-8222-222222222222',
}
ATTEMPT = {'reservation_id': 'reservation-1', 'request_id': 'request-1'}
TREE_PATH = '/work/run-1/fs/src/repo'
WORKSPACE = {'workspace': 'default', 'workdir': TREE_PATH}
MIB = 1024 * 1024


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def record(root, path, kind, mode, payload=b''):
    return {
        'header': {'root': root, 'path': path, 'kind': kind, 'mode': mode,
                   'byte_length': len(payload), 'sha256': None if kind == 'dir' else digest(payload)},
        'payload_b64': base64.b64encode(payload).decode('ascii'),
    }


def framed(records):
    output = bytearray()
    for entry in records:
        header = rfc8785.dumps(entry['header'])
        output.extend(len(header).to_bytes(4, 'big'))
        output.extend(header)
        output.extend(base64.b64decode(entry['payload_b64'], validate=True))
    return bytes(output)


def staging_vectors():
    def tree_target(target):
        return [record('tree', 'target-link', 'symlink', None, target)]

    image_target = b'/opt/agent-toolkit/pi-agent/npm'
    scratch_link = [
        *(record('scratch', path, 'dir', 0o700)
          for path in ('opt', 'opt/agent-toolkit', 'opt/agent-toolkit/pi-agent')),
        record('scratch', image_target.decode()[1:], 'symlink', None, image_target),
    ]
    paired = tree_target(b'target') + scratch_link
    cases = [
        ('empty-target', tree_target(b''), False),
        ('nul-target', tree_target(b'bad\x00target'), False),
        ('4095-byte-tree-target', tree_target(b'a' * 4095), True),
        ('4096-byte-tree-target', tree_target(b'a' * 4096), False),
        ('tree-and-image-links', paired, True),
        ('extra-scratch-symlink', paired + [record('scratch', 'extra', 'symlink', None, b'target')], False),
    ]
    return [
        {'name': name, 'valid': valid, 'records': records, 'framed_sha256': digest(framed(records))}
        for name, records, valid in cases
    ]


def path_check_vectors(open_request, arm_request, *, open_granted, arm_granted, verifying, errors, example, refusal):
    invalid_request = errors['invalid_request']
    tree_parent = '/work/run-1/fs/src'
    open_cases = [
        ('canonical', TREE_PATH, 'both'),
        ('wrong-run', '/work/run-2/fs/src/repo', 'operation'),
        ('dot-segment', '/work/run-1/fs/./repo', 'operation'),
        ('parent-segment', '/work/run-1/fs/../repo', 'operation'),
        ('empty-segment', '/work/run-1/fs/src//repo', 'schema'),
        ('trailing-slash', TREE_PATH + '/', 'schema'),
        ('missing-field', None, 'schema'),
        ('outside-work', '/tmp/run-1/fs/src/repo', 'schema'),
        ('outside-fs', '/work/run-1/scratch/repo', 'schema'),
        ('no-root-segment', '/work/run-1/fs', 'schema'),
        ('relative', TREE_PATH[1:], 'schema'),
        ('trailing-newline', TREE_PATH + '\n', 'schema'),
        ('ascii-segment-too-long', tree_parent + '/' + 'a' * 256, 'operation'),
        ('utf8-segment-too-long', tree_parent + '/' + '€' * 86, 'operation'),
    ]
    opens = []
    for name, path, layer in open_cases:
        request = dict(open_request, tree_path=path)
        if path is None:
            del request['tree_path']
        if layer == 'schema':
            refusal('open-tree-' + name, 'LaneExecOpenRequest', request, 'required' if path is None else 'pattern')
        opens.append({
            'name': name, 'layer': layer, 'request': request,
            'reply': {'status': 200, 'vector': open_granted} if layer == 'both' else invalid_request,
        })

    child = TREE_PATH + '/pkg'
    arm_cases = [
        ('tree-root', TREE_PATH, 'both'),
        ('tree-child', child, 'both'),
        ('sibling', TREE_PATH + '2', 'operation'),
        ('ancestor', tree_parent, 'operation'),
        ('scratch', '/work/run-1/scratch', 'operation'),
        ('dot-segment', TREE_PATH + '/./pkg', 'operation'),
        ('parent-segment', TREE_PATH + '/../repo', 'operation'),
        ('empty-segment', TREE_PATH + '//pkg', 'schema'),
        ('trailing-slash', TREE_PATH + '/', 'schema'),
        ('tab-segment', TREE_PATH + '/p\tkg', 'operation'),
        ('ascii-segment-too-long', TREE_PATH + '/' + 'a' * 256, 'operation'),
        ('symlink-component', child, 'verify'),
        ('missing-directory', child, 'verify'),
    ]
    default_tree = [record('tree', 'pkg', 'dir', 0o700)]
    varied_trees = {
        'symlink-component': [record('tree', 'packages', 'dir', 0o700),
                              record('tree', 'pkg', 'symlink', None, b'packages')],
        'missing-directory': [],
    }
    arms = []
    for name, path, layer in arm_cases:
        request = dict(arm_request, workdir=path)
        reply = invalid_request
        if layer == 'schema':
            refusal('arm-workdir-' + name, 'LaneExecArmRequest', request, 'pattern')
        elif layer == 'both':
            reply = {'status': 200, 'vector': arm_granted}
        elif layer == 'verify':
            reply = errors['digest_mismatch']
        scenario = {
            'name': name, 'layer': layer, 'request': request, 'reply': reply,
            'staged_tree': varied_trees.get(name, default_tree),
            'arm_slot_consumed': layer in ('both', 'verify'), 'arm_spent': False,
        }
        if layer == 'verify':
            scenario['exact_replay'] = reply
        if name == 'symlink-component':
            scenario['accept'] = {'status': 202, 'vector': verifying}
        arms.append(scenario)
    example('arm-workdir-tree-child', 'LaneExecArmRequest', dict(arm_request, workdir=child))

    segment = 'a' * 256
    commits = []
    for entry in (record('tree', segment, 'dir', 0o700),
                  record('inputs', segment, 'file', 0o600, b'input')):
        commits.append({
            'name': entry['header']['root'] + '-segment-too-long',
            'record': entry, 'framed_sha256': digest(framed([entry])),
            'reply': invalid_request, 'commit_slot_consumed': False, 'stage_in_intent': False,
            'harness': 'retain_claim',
        })
    return {'open': opens, 'arm': arms, 'commit': commits}


def render_wire(existing):
    valid = [v for v in existing['valid'] if not v['name'].startswith(PREFIX)]
    invalid = [v for v in existing['invalid'] if not v['name'].startswith(PREFIX)]

    def example(name, model, value):
        name = PREFIX + name
        valid.append({'name': name, 'type': model, 'value': value})
        return name

    def refusal(name, model, value, keyword):
        invalid.append({'name': PREFIX + name, 'type': model, 'value': value, 'keyword': keyword})

    derivation = LANEEXEC_EXEC_ID
    attempt = derivation['attempt']
    exec_name = derivation['name_prefix'] + derivation['name_template'].format(lease_id=LEASE, attempt=attempt)
    exec_id = str(uuid5(UUID(derivation['namespace']), exec_name))
    exec_binding = {'exec_id': exec_id}
    selection = {'capabilities': ['bounded_worker_result.v1'], 'protocol': 'openshell_laneexec.v1',
                 'wire_revision': LANEEXEC_REVISION}
    selection_name = example('negotiate', 'LaneExecSelection', selection)
    selection_bytes = rfc8785.dumps(selection)
    refusal('negotiate-old-revision', 'LaneExecSelection', {**selection, 'wire_revision': LANEEXEC_REVISION - 1}, 'const')
    refusal('negotiate-extra-capability', 'LaneExecSelection',
            {**selection, 'capabilities': [*selection['capabilities'], 'other.v1']}, 'const')

    open_request = {**ATTEMPT, 'sandbox_id': BINDING['sandbox_id'], 'run_id': 'run-1',
                    'tree_path': TREE_PATH, 'attempt_id': 'attempt-1', 'ttl_s': 45, 'skew_s': 5, 'max_lifetime_s': 90}
    example('open', 'LaneExecOpenRequest', open_request)
    open_granted = example('open-granted', 'LaneExecOpenReply',
                           {**BINDING, 'coord_now': 1000, 'coord_not_after': 1040, 'rem_s': 40})
    refusal('open-dot-run-id', 'LaneExecOpenRequest', {**open_request, 'run_id': '.stage'}, 'pattern')

    staging = staging_vectors()
    stage_sha = staging[4]['framed_sha256']
    stream = framed(staging[4]['records'])
    stage_request = {'byte_length': len(stream), 'sha256': stage_sha,
                     'record_count': len(staging[4]['records']), 'snapshot_sha256': digest(b'snapshot'),
                     'seed_sha256': None}
    stage_name = example('stage', 'LaneExecStageRequest', stage_request)
    stage_receive = example('stage-receiving', 'LaneExecStageReceiving', {'outcome': 'receiving', 'next_offset': 0})
    stage_complete = example('stage-receiving-complete', 'LaneExecStageReceiving',
                             {'outcome': 'receiving', 'next_offset': len(stream)})
    example('stage-chunk', 'LaneExecStageChunk', {'bytes_b64': base64.b64encode(stream).decode('ascii')})
    example('stage-chunk-offset', 'LaneExecStageChunkReply', {'next_offset': len(stream)})
    refusal('chunk-nonzero-pad-bits', 'LaneExecStageChunk', {'bytes_b64': 'Zh=='}, 'pattern')
    refusal('stage-too-many-records', 'LaneExecStageRequest',
            {**stage_request, 'record_count': 500_001}, 'maximum')
    commit = example('stage-commit', 'LaneExecCommitRequest', {'sha256': stage_sha})
    staging_reply = example('staging', 'LaneExecCommitPending', {'outcome': 'staging'})
    uploaded = example('uploaded', 'LaneExecUploaded', {'outcome': 'uploaded', 'sha256': stage_sha})
    confirmed = {'outcome': 'confirmed_empty', 'code': 'sandbox_launch_upload_refused',
                 'rollback_cause': 'upload_refused_empty'}
    example('confirmed-empty-no-cause', 'LaneExecConfirmedEmpty', confirmed)
    refusal('confirmed-empty-unknown-cause', 'LaneExecConfirmedEmpty', {**confirmed, 'cause': 'other'}, 'enum')
    refusal('confirmed-empty-null-cause', 'LaneExecConfirmedEmpty', {**confirmed, 'cause': None}, 'type')
    refusal('staging-closed-body', 'LaneExecCommitPending', {'outcome': 'staging', 'sha256': stage_sha},
            'additionalProperties')

    commit_outcomes = []
    for cause in ('validation_failed', 'kill', 'expiry', 'boot_change'):
        terminal = example(f'confirmed-empty-{cause}', 'LaneExecConfirmedEmpty', {**confirmed, 'cause': cause})
        commit_outcomes.append({
            'cause': cause, 'stage_in_intent': False, 'commit_request': commit,
            'accept': {'status': 202, 'vector': staging_reply},
            'terminal': {'status': 200, 'vector': terminal},
            'exact_replay': {'status': 200, 'vector': terminal},
            'harness': 'attempt_rollback',
        })

    errors = {}
    for code, status in {
        'unsupported_capability': 409, 'owner_mismatch': 403, 'unknown_lease': 404,
        'expired': 409, 'fenced': 409, 'deadline_exceeded': 504,
        'invalid_request': 422, 'digest_mismatch': 409, 'duplicate_binding': 409,
    }.items():
        lease_id = None if code in {'owner_mismatch', 'unknown_lease', 'unsupported_capability'} else LEASE
        name = example(f'error-{code}', 'LaneExecError', {'code': code, 'reason': None, 'lease_id': lease_id})
        errors[code] = {'status': status, 'vector': name}
    for reason in ('ack_missing', 'artifact_unavailable', 'retention_expired'):
        name = example(f'error-{reason}', 'LaneExecError',
                       {'code': 'laneexec_result_unavailable', 'reason': reason, 'lease_id': LEASE})
        errors[reason] = {'status': 503, 'vector': name}
    refusal('error-legacy-code', 'LaneExecError',
            {'code': 'lifetime_exceeded', 'reason': None, 'lease_id': LEASE}, 'enum')
    refusal('error-unknown-reason', 'LaneExecError',
            {'code': 'laneexec_result_unavailable', 'reason': 'internal', 'lease_id': LEASE}, 'enum')
    refusal('error-reason-required', 'LaneExecError',
            {'code': 'laneexec_result_unavailable', 'reason': None, 'lease_id': LEASE}, 'type')

    helper = '/opt/laneexec-helper'
    argv = [helper, '--policy', '/work/run-1/inputs/landlock-policy.bin', '--', 'worker', 'shell; $ value']
    argv_sha = digest(rfc8785.dumps(argv))
    arm_request = {**exec_binding, **WORKSPACE, 'stage_sha256': stage_sha, 'raw_envelope_sha256': digest(b'envelope'),
                   'helper_path': helper, 'helper_sha256': digest(b'helper'), 'manifest_sha256': digest(b'manifest'),
                   'argv_sha256': argv_sha, 'start_budget_ms': 70_000, 'proposal_cap_bytes': 64 * MIB,
                   'return_budget_ms': 120_000}
    arm = example('arm', 'LaneExecArmRequest', arm_request)
    verifying = example('verifying', 'LaneExecArmPending', {'outcome': 'verifying'})
    arm_replies = {outcome: example(f'arm-{outcome}', 'LaneExecArmReply', {**exec_binding, 'outcome': outcome})
                   for outcome in ('armed', 'dispatched', 'settled')}
    refusal('arm-result-budget', 'LaneExecArmRequest', {**arm_request, 'return_budget_ms': 120_001}, 'maximum')
    refusal('arm-unknown-outcome', 'LaneExecArmReply', {**exec_binding, 'outcome': 'closed'}, 'enum')

    consume_request = {**exec_binding, **WORKSPACE, 'owner': 'owner-1', 'client': 'agent-toolkit',
                       'sandbox': 'sbx-' + LEASE, 'argv_sha256': argv_sha, 'execution_timeout_ms': 60_000}
    consume = example('consume', 'LaneExecConsumeRequest', consume_request)
    dispatch = example('dispatch', 'LaneExecConsumeReply',
                       {**BINDING, **exec_binding, 'outcome': 'dispatch', 'rem_s': 65})
    long_consume = example('consume-over-deadline-shape', 'LaneExecConsumeRequest',
                           {**consume_request, 'execution_timeout_ms': 65_001})
    invalid_consume = {**consume_request, 'execution_timeout_ms': 0}
    refusal('consume-zero-timeout', 'LaneExecConsumeRequest', invalid_consume, 'minimum')
    refusal('consume-unsafe-timeout', 'LaneExecConsumeRequest',
            {**consume_request, 'execution_timeout_ms': 2**53}, 'maximum')
    refusal('consume-legacy-sandbox-id', 'LaneExecConsumeRequest',
            {k: v for k, v in consume_request.items() if k != 'sandbox'} | {'sandbox_id': BINDING['sandbox_id']},
            'additionalProperties')

    renewal = {**BINDING, 'renewal_op_id': 'fedcba9876543210' * 2, 'expected_renewal_seq': 0}
    renew = example('renew', 'RenewRequest',
                    {**renewal, 'op_deadline_coord': 1005, 'max_grant_coord_expires_at': 1050})
    granted = {**renewal, 'ok': True, 'code': None, 'coord_now': 1002, 'granted_coord_expires_at': 1042,
               'rem_s': 40, 'lifetime_exceeded': False}
    grant = example('renew-granted', 'RenewReply', granted)
    grant_replay = example('renew-grant-replay', 'RenewReply',
                           {**granted, 'coord_now': 1003, 'rem_s': 39})
    rejected = {**granted, 'ok': False, 'granted_coord_expires_at': 0, 'rem_s': 0}
    renew_refusals = {}
    for code in ('renewal_seq_mismatch', 'renewal_deadline_exceeded', 'renewal_capped', 'lifetime_exceeded'):
        renew_refusals[code] = example(
            f'renew-{code}', 'RenewReply',
            {**rejected, 'code': code, 'lifetime_exceeded': code == 'lifetime_exceeded',
             'coord_now': 1090 if code == 'lifetime_exceeded' else 1002},
        )
    example('renew-capped-at-lifetime', 'RenewReply',
            {**rejected, 'code': 'renewal_capped', 'lifetime_exceeded': True})
    refusal('renew-unknown-code', 'RenewReply', {**rejected, 'code': 'expired'}, 'enum')
    refusal('renew-refusal-carries-grant', 'RenewReply',
            {**rejected, 'code': 'renewal_capped', 'rem_s': 1}, 'const')
    refusal('renew-grant-lifetime-flag', 'RenewReply', {**granted, 'lifetime_exceeded': True}, 'const')

    kill = example('kill', 'LaneExecKillRequest', {})
    ended = {'ok': True, 'writers_ended': True, 'init_pidfd_exited': True, 'coord_now': 1000, 'code': None}
    waiting = {**ended, 'ok': False, 'writers_ended': False, 'init_pidfd_exited': False,
               'code': 'namespace_still_alive'}
    example('kill-result', 'KillResult', ended)
    destroyed = example('kill-destroyed', 'LaneExecKillReply', {**BINDING, **ended})
    killing = example('kill-pending', 'LaneExecKillReply', {**BINDING, **waiting})
    refusal('kill-local-fallback', 'LaneExecKillReply', {**BINDING, **waiting, 'code': 'kill_failed'}, 'enum')
    refusal('kill-nested-result', 'LaneExecKillReply', {**BINDING, 'result': ended}, 'additionalProperties')

    status = {**BINDING, 'state': 'collected', 'writers_ended': False, 'init_pidfd_exited': False,
              'coord_now': 1010, 'coord_observed_expiry': 1040, 'cleanup_debt': True}
    example('status-pending', 'LaneExecStatus', status)
    example('status-unobservable', 'LaneExecStatus', {**status, 'teardown_basis': 'unobservable'})
    example('status-destroyed', 'LaneExecStatus',
            {**status, 'state': 'closed', 'writers_ended': True, 'init_pidfd_exited': True,
             'teardown_basis': 'destroyed', 'cleanup_debt': False})
    refusal('status-unknown-state', 'LaneExecStatus', {**status, 'state': 'unknown'}, 'enum')
    refusal('status-destroyed-without-witnesses', 'LaneExecStatus', {**status, 'teardown_basis': 'destroyed'}, 'const')
    refusal('status-unknown-teardown', 'LaneExecStatus', {**status, 'teardown_basis': 'pidfd'}, 'enum')

    identity = {
        **{field: digest(field.encode()) for field in ('assignment_digest', 'launch_digest', 'caller_context_sha256')},
        'envelope_digest': digest(b'canonical envelope'), 'raw_digest': arm_request['raw_envelope_sha256'],
        'run_id': open_request['run_id'], 'attempt_id': open_request['attempt_id'], 'target_unit_ids': ['SL-1'],
        'readonly_neighbor_unit_ids': [], 'snapshot_ref': 'snapshot-1',
    }
    anchor = {'terminal_seq': 4, 'chain_head_sha256': digest(b'journal terminal')}
    termination = {'reason': 'completed', 'signal': None, 'by': 'worker'}
    baseline = {'path': 'tracked.txt', 'git_blob_sha1': None, 'sha256': digest(b'baseline')}
    patch = b'canonical patch bytes'
    proposal = {'status': 'returned', 'proposal_bytes_digest': digest(patch), 'byte_length': len(patch),
                'baselines': [baseline], 'locator': None}
    finished = {'identity': identity, 'state': 'finished', 'termination': termination, 'refusal': None,
                'worker_invocations': 1, 'proposal': proposal, 'evidence_envelope_digest': digest(b'evidence'),
                'journal_anchor': anchor, 'journal_complete': True}
    refused = {**finished, 'state': 'refused', 'termination': None, 'refusal': 'launch_input_unbound',
               'worker_invocations': 0, 'proposal': None, 'evidence_envelope_digest': None}
    example('journal-anchor', 'JournalAnchor', anchor)
    example('worker-finished', 'WorkerResult', finished)
    example('worker-refused', 'WorkerResult', refused)
    refusal('anchor-negative-seq', 'JournalAnchor', {**anchor, 'terminal_seq': -1}, 'minimum')
    refusal('worker-unknown-state', 'WorkerResult', {**finished, 'state': 'unknown'}, 'enum')
    refusal('worker-unacknowledged-refusal', 'WorkerResult', {**refused, 'refusal': 'journal_unavailable'}, 'enum')
    refusal('worker-refusal-invoked', 'WorkerResult', {**refused, 'worker_invocations': 1}, 'const')
    for key in ('reason', 'signal', 'by'):
        refusal(f'termination-unknown-{key}', 'Termination', {**termination, key: 'unknown'}, 'enum')
    refusal('proposal-unknown-status', 'ProposalReturn', {**proposal, 'status': 'unknown'}, 'enum')

    journal_payload = b'journal segment bytes'
    artifact = {'kind': 'journal_segment', 'index': 1, 'byte_length': len(journal_payload),
                'sha256': digest(journal_payload)}
    readback = {**BINDING, **ATTEMPT, **exec_binding, 'schema': 'bounded_worker_result.v1', 'client': 'agent-toolkit',
                'coord_now': 1010, 'return_not_after': 1120, 'result': finished, 'artifacts': [artifact]}
    example('result-pending', 'LaneExecResultPending', {**exec_binding, 'outcome': 'pending'})
    example('result-pi', 'LaneExecResult', readback)
    example('result-implementation', 'LaneExecResult',
            {**readback, 'client': 'agent-harness',
             'artifacts': [artifact, {'kind': 'proposal', 'index': 0, 'byte_length': len(patch), 'sha256': digest(patch)}]})
    example('result-artifact-chunk', 'LaneExecArtifactChunk',
            {'offset': 0, 'bytes_b64': base64.b64encode(journal_payload).decode('ascii')})
    refusal('result-anchor-missing', 'LaneExecResult', {**readback, 'result': {**finished, 'journal_anchor': None}}, 'type')
    refusal('result-identity-missing', 'LaneExecResult', {**readback, 'result': {**finished, 'identity': None}}, 'type')
    refusal('result-terminal-unacknowledged', 'LaneExecResult',
            {**readback, 'result': {**finished, 'journal_complete': False}}, 'const')
    refusal('artifact-nonsingleton-index', 'LaneExecArtifact', {**artifact, 'kind': 'proposal'}, 'const')
    refusal('artifact-oversized-segment', 'LaneExecArtifact', {**artifact, 'byte_length': 4 * MIB + 1}, 'maximum')

    # Semantic vectors include the relevant durable state or clock inputs.
    # References use the names of schema-validated bodies above.
    def ok(name):
        return {'status': 200, 'vector': name}

    def pending(name):
        return {'status': 202, 'vector': name}

    limits = {'lease_ttl_s': 45, 'grant_remaining_s': 40, 'lifetime_remaining_s': 90, 'admitted_remaining_s': 65}
    laneexec = {
        'wire_revision': LANEEXEC_REVISION,
        'negotiate': {'vector': selection_name, 'jcs_utf8': selection_bytes.decode(), 'sha256': digest(selection_bytes),
                      'mismatch': errors['unsupported_capability']},
        'exec_request_id': {'lease_id': LEASE, 'attempt': attempt, 'name': exec_name, 'exec_id': exec_id},
        'argv': {'value': argv, 'sha256': argv_sha, 'guest_delivery': 'pending_live'},
        'commit_refusals_before_intent': commit_outcomes,
        'commit_sync_refusal': {'request': commit, 'reply': errors['invalid_request'],
                                'received_byte_length': len(stream) - 1, 'commit_slot_consumed': False,
                                'harness': 'retain_claim'},
        'stage_replay': {'request': stage_name, 'receive': ok(stage_receive), 'while_staging': ok(stage_complete),
                         'after_confirmed_empty': ok(stage_complete), 'after_upload': ok(uploaded)},
        'continuations': [
            {'name': 'stage-in-completes', 'request': commit,
             'replies': [pending(staging_reply), pending(staging_reply), ok(uploaded), ok(uploaded)]},
            {'name': 'stage-in-expires-late-receipt', 'request': commit, 'stage_in_intent': True,
             'replies': [pending(staging_reply), errors['expired'], errors['expired']]},
            {'name': 'stage-in-same-boot-restart', 'request': commit, 'stage_in_intent': True,
             'replies': [pending(staging_reply), errors['fenced']]},
            {'name': 'verify-completes-and-arm-replays', 'request': arm,
             'states': ['staged', 'armed', 'dispatched', 'settled', 'collected', 'closed'],
             'replies': [pending(verifying), ok(arm_replies['armed']), ok(arm_replies['dispatched']),
                         ok(arm_replies['settled']), ok(arm_replies['settled']), ok(arm_replies['settled'])]},
            {'name': 'verify-expires-late-result', 'request': arm,
             'replies': [pending(verifying), errors['expired'], errors['expired']]},
            {'name': 'verify-boot-change', 'request': arm,
             'replies': [pending(verifying), errors['expired']]},
            {'name': 'verify-digest-mismatch', 'request': arm,
             'replies': [pending(verifying), errors['digest_mismatch'], errors['digest_mismatch']]},
        ],
        'consume': [
            {**limits, 'request': consume, 'reply': ok(dispatch), 'arm_spent': True},
            {**limits, 'request': long_consume, 'reply': errors['invalid_request'], 'arm_spent': False},
            {**limits, 'grant_remaining_s': 0, 'request': consume, 'reply': errors['expired'], 'arm_spent': False},
        ],
        'renew': {'request': renew, 'grant': ok(grant), 'exact_replay': ok(grant_replay),
                  'precedence': [
                      {'simultaneous': ['fence', 'lifetime_ceiling'], 'reply': errors['fenced']},
                      {'simultaneous': ['lifetime_ceiling', 'ordinary_expiry'],
                       'reply': ok(renew_refusals['lifetime_exceeded'])},
                      {'simultaneous': ['ordinary_expiry', 'replay'], 'reply': errors['expired']},
                      {'simultaneous': ['replay', 'sequence'], 'reply': ok(grant)},
                      {'simultaneous': ['sequence', 'operation_deadline'],
                       'reply': ok(renew_refusals['renewal_seq_mismatch'])},
                      {'simultaneous': ['operation_deadline', 'grant_cap'],
                       'reply': ok(renew_refusals['renewal_deadline_exceeded'])},
                      {'simultaneous': ['grant_cap'], 'reply': ok(renew_refusals['renewal_capped'])},
                  ], 'divergent_replay': errors['duplicate_binding']},
        'kill': {'request': kill, 'initial': ok(killing), 'destroyed': ok(destroyed), 'closed_replay': ok(destroyed)},
        'errors': errors,
        'path_checks': path_check_vectors(open_request, arm_request, open_granted=open_granted,
                                          arm_granted=arm_replies['armed'], verifying=verifying,
                                          errors=errors, example=example, refusal=refusal),
        'symlink_targets': staging,
        'post_join_sizes': {
            'status': 'indicative_pending_live',
            'max_arg_strlen': 131_072,
            'cases': [{'argument_bytes': size, 'including_nul': size + 1, 'fits': size < 131_072}
                      for size in (131_070, 131_071, 131_072)],
        },
    }
    return json.dumps({**existing, 'valid': valid, 'invalid': invalid, 'laneexec': laneexec},
                      indent=2, ensure_ascii=False) + '\n'


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check', action='store_true')
    args = parser.parse_args()
    source = WIRE.read_text()
    rendered = render_wire(json.loads(source))
    if args.check:
        if source != rendered:
            parser.error(f'{WIRE} differs from generated vectors')
    else:
        WIRE.write_text(rendered)


if __name__ == '__main__':
    main()
