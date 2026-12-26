"""Offline coordinator wire tests; no live qualification."""
import asyncio
import threading
import time
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4
import pytest
from phase_loop_runtime import openshell_transport as ot
from phase_loop_runtime.sandbox_placement import OperationBound


GEN = 'd1e50366-0a54-4df0-b778-45b37b391df6'
OTHER_GEN = 'b971370c-a1b8-432a-a987-cef35cbc474b'
run = asyncio.run


def bound(seconds=10):
    return OperationBound(seconds, threading.Event())


from copy import deepcopy
from dataclasses import replace
import json
from pathlib import Path
from _openshell_channel_server import json_coordinator, mtls_material as mtls_material, stock_bindings

_CONTRACT = Path(__file__).parents[1] / 'src/phase_loop_runtime/contracts/placement'
_WIRE = json.loads((_CONTRACT / 'vectors/wire.json').read_text())


def wire(name, kind=None):
    return deepcopy(next(v['value'] for v in _WIRE['valid']
                         if v['name'] == name and (kind is None or v['type'] == kind)))


def coordinator(config):
    # Allow headroom for mutual TLS on loaded runners. Tests for caller
    # deadlines set shorter operation bounds explicitly.
    return ot.CoordinatorClient(replace(config, connect_timeout_s=5), local_owner_id='journal-owner')


@pytest.mark.parametrize('vector', [v for v in _WIRE['valid'] if v['type'] == 'LeaseStatus'],
                         ids=lambda v: v['name'])
def test_coordinator_status_vectors(mtls_material, vector):
    async def scenario():
        async with json_coordinator(mtls_material, [vector['value']]) as (config, calls):
            client = coordinator(config)
            result = await client.status(vector['value']['lease_id'], ot.CallerAllowance(bound()))
            assert result['flags'] == vector['value']['flags']
            assert client.local_owner_id == 'journal-owner' != config.owner_cn
            assert 1 <= int(calls[0][1]['X-Deadline-Ms']) <= 30000
    run(scenario())


def test_coordinator_lifecycle_and_complete_inventory(mtls_material):
    async def scenario():
        reserve = wire('reserve-leg-min-ttl')
        create = wire('deep-policy')
        create['service_exposures'] = []
        reserve['policy_digest'] = create['policy_digest']
        reserved = wire('reserved')
        lease = reserved['lease_id']
        ready = deepcopy(reserved)
        ready.update(state='ready', sandbox_id=GEN)
        ready['flags'].update(create_settled=True, ready=True)
        destroyed = deepcopy(ready)
        destroyed.update(state='destroyed')
        destroyed['flags'].update(fenced=True, destruction_observed=True, barrier_confirmed=True)
        first, last = wire('first-page'), wire('last-page')
        replies = [reserved, ready, ready, ready, destroyed, first, last]
        async with json_coordinator(mtls_material, replies) as (config, calls):
            client, allowance = coordinator(config), ot.CallerAllowance(bound())
            await client.reserve(lease, reserve, allowance)
            await client.create(lease, create, allowance)
            await client.status(lease, allowance)
            await client.renew(lease, 3600, allowance)
            await client.kill(lease, allowance)
            # Use a separate observer: the historical vector is a prior snapshot.
            inventory = await coordinator(config).list_owned(allowance)
            assert len(inventory) == 1
            assert [c[0].split()[0] for c in calls] == ['POST', 'POST', 'GET', 'POST', 'POST', 'GET', 'GET']
            assert calls[0][2] == reserve and calls[1][2] == create
            assert calls[3][2] == {'extend_s': 3600}
            assert all('owner' not in (c[2] or {}) and 'client' not in (c[2] or {}) for c in calls)
            deadlines = [int(c[1]['X-Deadline-Ms']) for c in calls]
            assert deadlines == sorted(deadlines, reverse=True)
            assert calls[-1][0].startswith('GET /v1/leases?page_size=200&page_token=')
    run(scenario())


@pytest.mark.parametrize('fault', ['missing', 'wrong-lease', 'unknown-code', 'prose-5xx', 'changed-uuid', 'regressed'])
def test_coordinator_faults_keep_cleanup_and_poison_dispatch(mtls_material, fault):
    async def scenario():
        good = wire('reserved')
        good.update(state='ready', sandbox_id=GEN)
        good['flags'].update(create_settled=True, ready=True)
        bad = deepcopy(good)
        if fault == 'missing': del bad['flags']['reserved']
        if fault == 'wrong-lease': bad['lease_id'] = str(uuid4())
        if fault == 'unknown-code': bad = (503, {'code': 'SECRET-NEW', 'reason': None, 'lease_id': good['lease_id']})
        if fault == 'prose-5xx': bad = (503, b'SECRET nothing held')
        if fault == 'changed-uuid': bad['sandbox_id'] = OTHER_GEN
        if fault == 'regressed': bad['flags']['create_settled'] = False
        async with json_coordinator(mtls_material, [good, bad, wire('destroyed')]) as (config, _):
            client = coordinator(config)
            allowance = ot.CallerAllowance(bound())
            await client.status(good['lease_id'], allowance)
            with pytest.raises(ot.TransportError) as error:
                await client.status(good['lease_id'], allowance)
            assert error.value.uncertain
            assert 'SECRET' not in str(error.value)
            assert good['lease_id'] in client.cleanup_obligations
            assert good['lease_id'] in client.poisoned_leases
    run(scenario())


@pytest.mark.parametrize('vector', [v for v in _WIRE['valid'] if v['type'] == 'ErrorBody'], ids=lambda v: v['name'])
def test_coordinator_closed_errors(mtls_material, vector):
    async def scenario():
        lease = wire('reserved')['lease_id']
        async with json_coordinator(mtls_material, [(503, vector['value'])]) as (config, calls):
            with pytest.raises(ot.CoordinatorError) as error:
                await coordinator(config).reserve(lease, wire('reserve-leg-min-ttl'), ot.CallerAllowance(bound()))
            assert error.value.code == vector['value']['code']
            assert error.value.reason == vector['value']['reason']
            assert len(calls) == 1
    run(scenario())


@pytest.mark.parametrize('mode', ['changed', 'expired', 'stale-token', 'age'])
def test_coordinator_snapshot_restarts_without_partial_result(mtls_material, mode):
    async def scenario():
        first, last = wire('first-page'), wire('last-page')
        clock = [0.0]
        async def second():
            if mode == 'age': clock[0] = 61
            if mode == 'expired':
                return (409, {'code': 'snapshot_expired', 'reason': None, 'lease_id': None})
            value = deepcopy(last)
            if mode == 'changed': value['snapshot'] = 'different'
            if mode == 'stale-token': value['next_page_token'] = first['next_page_token']
            return value
        async with json_coordinator(mtls_material, [first, second, last]) as (config, calls):
            # The snapshot age runs on the test's clock; the three TLS exchanges get an
            # operation and connect budget a loaded runner cannot exhaust, so only the restart
            # rule decides the outcome (agent-harness#2072).
            config = replace(config, connect_timeout_s=5)
            client = ot.CoordinatorClient(config, local_owner_id='journal-owner', clock=lambda: clock[0])
            assert await client.list_owned(ot.CallerAllowance(bound(30))) == ()
            assert len(calls) == 3 and 'page_token' not in calls[-1][0]
    run(scenario())


def transport_clock(now):
    """Runs the transport's budgets on ``now[0]``, which only the fake coordinator moves, so a slow
    runner cannot use them up (agent-harness#2788)."""
    return patch.object(ot, 'time', SimpleNamespace(monotonic=lambda: now[0]))


async def ends_in_operation_timeout(call, calls):
    # The real 30 s only bound a hang.
    with pytest.raises(ot.TransportError, match='operation_timeout'):
        try:
            async with asyncio.timeout(30):
                await call
        except TimeoutError:
            pytest.fail(f'the call did not end; X-Deadline-Ms so far: {deadlines(calls)}')


def deadlines(calls):
    return [int(call[1]['X-Deadline-Ms']) for call in calls]


def test_coordinator_shared_budget_silence_and_cancellation(mtls_material):
    now = [1000.0]
    lease = wire('reserved')['lease_id']

    async def scenario():
        in_flight = asyncio.Event()

        async def answer_after_15_s():
            await asyncio.sleep(.07)
            now[0] += 15
            return wire('reserved')

        async def silence_until_the_budget_ends():
            now[0] += 10
            await asyncio.Event().wait()

        async def silence():
            in_flight.set()
            await asyncio.Event().wait()

        async with json_coordinator(mtls_material, [answer_after_15_s, silence_until_the_budget_ends]) as (config, calls):
            allowance = ot.CallerAllowance(bound(25))
            client = coordinator(config)
            await client.status(lease, allowance)
            await ends_in_operation_timeout(client.status(lease, allowance), calls)
            assert deadlines(calls) == [25000, 10000]
            assert ot.CallerAllowance(bound(.04)).remaining() == pytest.approx(.04)  # 40 ms are enough to start
        async with json_coordinator(mtls_material, [silence]) as (config, calls):
            allowance = ot.CallerAllowance(bound())
            task = asyncio.create_task(coordinator(config).status(lease, allowance))
            await in_flight.wait()
            allowance.cancelled.set()
            await ends_in_operation_timeout(task, calls)
            assert len(calls) == 1

    with transport_clock(now):
        run(asyncio.wait_for(scenario(), 90))


@pytest.mark.parametrize('vector', [v for v in _WIRE['invalid'] if v['type'] in ('LeaseStatus', 'ErrorBody', 'InventoryPage')], ids=lambda v: v['name'])
def test_coordinator_invalid_response_vectors(mtls_material, vector):
    async def scenario():
        lease = wire('reserved')['lease_id']
        status = 503 if vector['type'] == 'ErrorBody' else 200
        async with json_coordinator(mtls_material, [(status, vector['value'])]) as (config, _):
            client = coordinator(config)
            allowance = ot.CallerAllowance(bound())
            with pytest.raises(ot.TransportError, match='^invalid_coordinator_message$') as error:
                if vector['type'] == 'InventoryPage': await client.list_owned(allowance)
                else: await client.status(lease, allowance)
            assert error.value.uncertain
    run(scenario())


def test_coordinator_create_is_once_and_validates_binding(mtls_material):
    async def scenario():
        lease = wire('reserved')['lease_id']
        reserve, create = wire('reserve-leg-min-ttl'), wire('deep-policy')
        create['service_exposures'] = []
        reserve['policy_digest'] = create['policy_digest']
        async with json_coordinator(mtls_material, [wire('reserved'), (503, b'SECRET dropped create')]) as (config, calls):
            client, allowance = coordinator(config), ot.CallerAllowance(bound())
            await client.reserve(lease, reserve, allowance)
            wrong = deepcopy(create)
            wrong['policy']['injected'] = True
            with pytest.raises(ot.TransportError, match='digest_mismatch'):
                await client.create(lease, wrong, allowance)
            with pytest.raises(ot.TransportError): await client.create(lease, create, allowance)
            with pytest.raises(ot.TransportError, match='not_repeatable'):
                await client.create(lease, create, allowance)
            assert len(calls) == 2
    run(scenario())


def test_coordinator_polling_consumes_original_allowance(mtls_material):
    now = [1000.0]
    arrived = []

    async def answer_after_8_s():
        arrived.append(time.monotonic())
        now[0] += 8
        return wire('reserved')

    async def scenario():
        async with json_coordinator(mtls_material, [answer_after_8_s] * 50) as (config, calls):
            allowance = ot.CallerAllowance(bound(29))
            await ends_in_operation_timeout(
                coordinator(config).poll_ready(wire('reserved')['lease_id'], allowance), calls)
            # The fourth answer comes after the end, so there is no fifth call.
            assert deadlines(calls) == [29000, 21000, 13000, 5000]
            # Real time: a slow runner only makes these pauses longer.
            assert all(later - earlier >= .04 for earlier, later in zip(arrived, arrived[1:]))

    with transport_clock(now):
        run(asyncio.wait_for(scenario(), 90))


def test_coordinator_post_reserve_unavailable_is_uncertain(mtls_material):
    async def scenario():
        reply = wire('error-unavailable-recovering')
        async with json_coordinator(mtls_material, [(503, reply)]) as (config, _):
            with patch.object(ot, 'validate_wire', wraps=ot.validate_wire) as validate_wire:
                with pytest.raises(ot.TransportError, match='operation_timeout') as error:
                    await coordinator(config).status(wire('reserved')['lease_id'], ot.CallerAllowance(bound()))
            # A network timeout has the same code, but cannot reach reply validation.
            validate_wire.assert_called_once_with('ErrorBody', reply)
            assert error.value.uncertain
    run(scenario())


@pytest.mark.parametrize('flag', ['reserved', 'create_settled', 'ready', 'exec_claimed', 'fenced',
                                  'destruction_observed', 'cleanup_pending', 'barrier_confirmed', 'expired'])
def test_coordinator_every_historical_flag_cannot_regress(mtls_material, flag):
    async def scenario():
        previous = wire('destroyed')
        previous.update(state='expired', sandbox_id=GEN)
        previous['flags'] = {key: True for key in previous['flags']}
        later = deepcopy(previous)
        later['flags'][flag] = False
        if flag == 'expired': later['state'] = 'destroyed'
        async with json_coordinator(mtls_material, [previous, later]) as (config, _):
            client, allowance = coordinator(config), ot.CallerAllowance(bound())
            await client.status(previous['lease_id'], allowance)
            with pytest.raises(ot.TransportError, match='observation_regressed'):
                await client.status(previous['lease_id'], allowance)
            assert previous['lease_id'] in client.cleanup_obligations
    run(scenario())


def test_coordinator_typed_error_uses_code_even_with_advisory_http_status(mtls_material):
    async def scenario():
        async with json_coordinator(mtls_material, [wire('at_capacity', 'ErrorBody')]) as (config, _):
            with pytest.raises(ot.CoordinatorError, match='at_capacity') as error:
                await coordinator(config).reserve(wire('reserved')['lease_id'], wire('reserve-leg-min-ttl'),
                                                   ot.CallerAllowance(bound()))
            assert not error.value.uncertain and error.value.reason == 'pressure'
    run(scenario())


@pytest.mark.parametrize('fault,code', [
    ('workload', 'invalid_workload'), ('exposures', 'invalid_create'),
    ('policy', 'digest_mismatch'), ('image', 'digest_mismatch'),
    ('schema', 'invalid_create'),
])
def test_coordinator_upfront_refusal_never_reserves(mtls_material, fault, code):
    async def scenario():
        reserve, create = wire('reserve-leg-min-ttl'), wire('deep-policy')
        create['service_exposures'] = []
        reserve['policy_digest'] = create['policy_digest']
        if fault == 'workload': reserve['workload'] = 'pi-runner'
        if fault == 'exposures': create['service_exposures'] = wire('deep-policy')['service_exposures']
        if fault == 'policy': create['policy']['injected'] = True
        if fault == 'image': reserve['image_digest'] = 'sha256:' + 'f' * 64
        if fault == 'schema': del create['policy']
        async with json_coordinator(mtls_material, []) as (config, calls):
            client = coordinator(config)
            with pytest.raises(ot.TransportError, match=code) as error:
                await client.reserve(wire('reserved')['lease_id'], reserve,
                                     ot.CallerAllowance(bound()), create_body=create)
            assert not error.value.uncertain
            assert not calls and not client.cleanup_obligations
            assert not client._reserve_attempted and not client._bindings
    run(scenario())


@pytest.mark.parametrize('fault,code', [('exposures', 'invalid_create'), ('policy', 'digest_mismatch'),
                                       ('schema', 'invalid_create')])
def test_coordinator_post_reserve_local_refusal_is_uncertain(mtls_material, fault, code):
    async def scenario():
        reserve, create = wire('reserve-leg-min-ttl'), wire('deep-policy')
        create['service_exposures'] = []
        reserve['policy_digest'] = create['policy_digest']
        lease = wire('reserved')['lease_id']
        async with json_coordinator(mtls_material, [wire('reserved')]) as (config, calls):
            client, allowance = coordinator(config), ot.CallerAllowance(bound())
            await client.reserve(lease, reserve, allowance, create_body=create)
            if fault == 'exposures': create['service_exposures'] = wire('deep-policy')['service_exposures']
            if fault == 'policy': create['policy']['injected'] = True
            if fault == 'schema': del create['policy']
            with pytest.raises(ot.TransportError, match=code) as error:
                await client.create(lease, create, allowance)
            assert error.value.uncertain
            assert client.cleanup_obligations == {lease}
            assert len(calls) == 1
    run(scenario())


def test_coordinator_refused_port_reserve_holds_nothing(mtls_material):
    async def scenario():
        async with json_coordinator(mtls_material, []) as (config, calls):
            pass  # The local listener is closed: TCP connect is provably refused.
        client = coordinator(config)
        lease = wire('reserved')['lease_id']
        with pytest.raises(ot.TransportError, match='sandbox_placement_unreachable') as error:
            await client.reserve(lease, wire('reserve-leg-min-ttl'), ot.CallerAllowance(bound()))
        assert not error.value.uncertain
        assert not calls and not client.cleanup_obligations
        assert not client._reserve_attempted and not client._bindings and not client.poisoned_leases
    run(scenario())


def test_coordinator_lost_reserve_reply_keeps_obligation(mtls_material):
    async def scenario():
        async def lose_reply():
            raise ConnectionResetError
        async with json_coordinator(mtls_material, [lose_reply]) as (config, calls):
            client = coordinator(config)
            lease = wire('reserved')['lease_id']
            with pytest.raises(ot.TransportError, match='operation_timeout') as error:
                await client.reserve(lease, wire('reserve-leg-min-ttl'), ot.CallerAllowance(bound()))
            assert error.value.uncertain and len(calls) == 1
            assert client.cleanup_obligations == client._reserve_attempted == {lease}
    run(scenario())


@pytest.mark.parametrize('operation', ['create', 'renew', 'kill', 'status'])
def test_coordinator_held_lease_connect_failure_never_overflows(mtls_material, operation):
    async def scenario():
        reserve, create = wire('reserve-leg-min-ttl'), wire('deep-policy')
        create['service_exposures'] = []
        reserve['policy_digest'] = create['policy_digest']
        lease = wire('reserved')['lease_id']
        async with json_coordinator(mtls_material, [wire('reserved')]) as (config, calls):
            client = coordinator(config)
            await client.reserve(lease, reserve, ot.CallerAllowance(bound()), create_body=create)
        allowance = ot.CallerAllowance(bound())
        with pytest.raises(ot.TransportError, match='operation_timeout') as error:
            if operation == 'create': await client.create(lease, create, allowance)
            elif operation == 'renew': await client.renew(lease, 60, allowance)
            else: await getattr(client, operation)(lease, allowance)
        assert error.value.uncertain and len(calls) == 1
        assert client.cleanup_obligations == {lease}
        assert lease in client.poisoned_leases
    run(scenario())


@pytest.mark.parametrize('fault,code', [('lease', 'invalid_lease_identity'),
                                       ('body', 'invalid_coordinator_message')])
def test_coordinator_local_reserve_validation_holds_nothing(mtls_material, fault, code):
    async def scenario():
        lease, body = wire('reserved')['lease_id'], wire('reserve-leg-min-ttl')
        if fault == 'lease': lease = 'not-a-uuid'
        else: del body['workload']
        async with json_coordinator(mtls_material, []) as (config, calls):
            client = coordinator(config)
            with pytest.raises(ot.TransportError, match=code) as error:
                await client.reserve(lease, body, ot.CallerAllowance(bound()))
            assert not error.value.uncertain
            assert not calls and not client.cleanup_obligations
            assert not client._reserve_attempted and not client._create_attempted
            assert not client._bindings and not client._observations and not client.poisoned_leases
    run(scenario())


@pytest.mark.parametrize('held', [False, True])
def test_coordinator_refused_inventory_is_incomplete(mtls_material, held):
    async def scenario():
        lease = wire('reserved')['lease_id']
        async with json_coordinator(mtls_material, [wire('reserved')]) as (config, calls):
            client = coordinator(config)
            if held:
                await client.reserve(lease, wire('reserve-leg-min-ttl'), ot.CallerAllowance(bound()))
        before = (client.cleanup_obligations.copy(), client._reserve_attempted.copy(),
                  deepcopy(client._bindings), deepcopy(client._observations), client.poisoned_leases.copy())
        with pytest.raises(ot.TransportError, match='operation_timeout') as error:
            await client.list_owned(ot.CallerAllowance(bound()))
        assert error.value.uncertain
        assert len(calls) == int(held)
        assert before == (client.cleanup_obligations, client._reserve_attempted,
                          client._bindings, client._observations, client.poisoned_leases)
    run(scenario())


def test_coordinator_write_failure_is_after_send_boundary(mtls_material, monkeypatch):
    async def scenario():
        lease = wire('reserved')['lease_id']
        writes, drains, aborts = [], [], []
        class Writer:
            @property
            def transport(self): return self
            def write(self, data):
                writes.append(data)
                raise ConnectionResetError
            async def drain(self): drains.append(True)
            def abort(self): aborts.append(True)
        async def connect(*args, **kwargs): return None, Writer()
        async with json_coordinator(mtls_material, []) as (config, calls):
            client = coordinator(config)
            monkeypatch.setattr(ot.asyncio, 'open_connection', connect)
            with pytest.raises(ot.TransportError, match='operation_timeout') as error:
                await client.reserve(lease, wire('reserve-leg-min-ttl'), ot.CallerAllowance(bound()))
            assert error.value.uncertain
            assert len(writes) == 1 and not drains and aborts == [True] and not calls
            assert client._reserve_attempted == client.cleanup_obligations == {lease}
            assert client._bindings[lease] == wire('reserve-leg-min-ttl')
            assert client.poisoned_leases == {lease}
    run(scenario())


@pytest.mark.parametrize("reply, accepted", [
    ((200, b'{"capabilities":["bounded_worker_result.v1"],"protocol":"openshell_laneexec.v1","wire_revision":14}'), True),
    ((404, {"code": "unknown_lease", "reason": None, "lease_id": None}), False),
    ((405, {}), False),
    ((200, b'{"capabilities":[],"protocol":"openshell_laneexec.v1","wire_revision":14}'), False),
    ((200, b'{"capabilities":["bounded_worker_result.v1"],"protocol":"openshell_laneexec.v1","wire_revision":13}'), False),
    ((200, b'{"capabilities":["bounded_worker_result.v1"], "protocol":"openshell_laneexec.v1","wire_revision":14}'), False),
], ids=["exact", "old-route", "old-method", "missing-capability", "old-revision", "noncanonical"])
def test_laneexec_requires_the_exact_bounded_result_selection(mtls_material, reply, accepted):
    async def scenario():
        async with json_coordinator(mtls_material, [reply]) as (config, calls):
            client = coordinator(config)
            allowance = ot.CallerAllowance(bound())
            if accepted:
                await client.negotiate_laneexec(allowance)
            else:
                with pytest.raises(ot.UnsupportedCapability):
                    await client.negotiate_laneexec(allowance)
            assert len(calls) == 1
            line, headers, body = calls[0]
            assert line == "POST /v1/laneexec/negotiate HTTP/1.1"
            assert body == {
                "capabilities": ["bounded_worker_result.v1"],
                "protocol": "openshell_laneexec.v1", "wire_revision": 14,
            }
            assert 1 <= int(headers["X-Deadline-Ms"]) <= 30000
            assert not client.cleanup_obligations
    run(scenario())


def test_laneexec_generation_requires_selection_before_open(mtls_material):
    fixture = _WIRE['laneexec']
    opened = wire('laneexec-open-granted')
    open_body = wire('laneexec-open')
    cases = [(200, fixture['negotiate']['jcs_utf8'].encode()), (200, opened)]

    async def scenario():
        async with json_coordinator(mtls_material, cases) as (config, calls):
            client = coordinator(config)
            allowance = ot.CallerAllowance(bound())
            remote = ot.LaneExecGeneration(client, opened['lease_id'], opened['generation'], open_body)
            with pytest.raises(ot.UnsupportedCapability):
                await remote.open(allowance)
            assert not calls
            await client.negotiate_laneexec(allowance)
            assert await remote.open(allowance) == opened
            assert len(calls) == 2
            line, headers, body = calls[1]
            assert line == f'POST /v1/leases/{opened["lease_id"]}/laneexec/{opened["generation"]} HTTP/1.1'
            assert headers['X-LaneExec-Selection'] == fixture['negotiate']['jcs_utf8']
            assert body == open_body

    run(scenario())


@pytest.mark.parametrize('case', _WIRE['laneexec']['continuations'], ids=lambda case: case['name'])
def test_laneexec_generation_replays_exact_commit_and_arm(mtls_material, case):
    selection = _WIRE['laneexec']['negotiate']['jcs_utf8']
    opened = wire('laneexec-open-granted')
    request = wire(case['request'])
    replies = [(row['status'], wire(row['vector'])) for row in case['replies']]

    async def scenario():
        async with json_coordinator(mtls_material, [(200, selection.encode()), *replies]) as (config, calls):
            client = coordinator(config)
            allowance = ot.CallerAllowance(bound())
            await client.negotiate_laneexec(allowance)
            remote = ot.LaneExecGeneration(client, opened['lease_id'], opened['generation'], wire('laneexec-open'))
            generation_path = f'/v1/leases/{opened["lease_id"]}/laneexec/{opened["generation"]}'
            if case['request'] == 'laneexec-stage-commit':
                operation, argument, suffix = remote.commit, request['sha256'], '/stage/commit'
            else:
                assert case['request'] == 'laneexec-arm'
                operation, argument, suffix = remote.arm, request, '/exec'
            for call_count, (status, response) in enumerate(replies, start=2):
                if status == 202:
                    continue  # The caller sees the next terminal reply from the same operation.
                if status == 200:
                    assert await operation(argument, allowance) == response
                else:
                    assert status == 409
                    with pytest.raises(ot.CoordinatorError) as error:
                        await operation(argument, allowance)
                    assert (error.value.code, error.value.reason, error.value.uncertain) == (
                        response['code'], response['reason'], True,
                    )
                assert len(calls) == call_count
            assert len(calls) == len(replies) + 1
            for line, headers, body in calls[1:]:
                assert line == f'POST {generation_path}{suffix} HTTP/1.1'
                assert headers['X-LaneExec-Selection'] == selection
                assert body == request
    run(scenario())


@pytest.mark.parametrize("cause", ["validation_failed", "kill", "expiry", "boot_change"])
def test_laneexec_commit_returns_only_the_authenticated_empty_receipt(mtls_material, cause):
    fixture = _WIRE['laneexec']
    recorded = next(row for row in fixture['commit_refusals_before_intent'] if row['cause'] == cause)
    terminal = wire(recorded['terminal']['vector'])
    digest = wire(recorded['commit_request'])['sha256']
    opened = wire('laneexec-open-granted')

    async def scenario():
        replies = [(200, fixture['negotiate']['jcs_utf8'].encode()), (202, wire(recorded['accept']['vector'])), terminal]
        async with json_coordinator(mtls_material, replies) as (config, calls):
            client = coordinator(config)
            allowance = ot.CallerAllowance(bound())
            await client.negotiate_laneexec(allowance)
            remote = ot.LaneExecGeneration(client, opened['lease_id'], opened['generation'], wire('laneexec-open'))
            assert await remote.commit(digest, allowance) == terminal
            assert calls[-1][2] == calls[-2][2] == {'sha256': digest}
    run(scenario())


@pytest.mark.parametrize("code", ["invalid_request", "fenced", "expired"])
def test_laneexec_commit_error_has_no_empty_receipt(mtls_material, code):
    fixture = _WIRE['laneexec']
    reply = fixture['errors'][code]
    opened = wire('laneexec-open-granted')

    async def scenario():
        replies = [(200, fixture['negotiate']['jcs_utf8'].encode()), (reply['status'], wire(reply['vector']))]
        async with json_coordinator(mtls_material, replies) as (config, calls):
            client = coordinator(config)
            allowance = ot.CallerAllowance(bound())
            await client.negotiate_laneexec(allowance)
            remote = ot.LaneExecGeneration(client, opened['lease_id'], opened['generation'], wire('laneexec-open'))
            with pytest.raises(ot.CoordinatorError, match=code) as error:
                await remote.commit(wire('laneexec-stage-commit')['sha256'], allowance)
            assert error.value.uncertain and len(calls) == 2
    run(scenario())


@pytest.mark.parametrize("fault", ["final-pending", "lost-response", "wrong-status"])
def test_laneexec_commit_does_not_infer_an_empty_receipt(mtls_material, monkeypatch, fault):
    import rfc8785

    selected = _WIRE['laneexec']['negotiate']['jcs_utf8'].encode()
    opened = wire('laneexec-open-granted')
    digest = wire('laneexec-stage-commit')['sha256']
    operation = bound()

    async def scenario():
        async with json_coordinator(mtls_material, [(200, selected)]) as (config, _calls):
            client = coordinator(config)
            allowance = ot.CallerAllowance(operation)
            await client.negotiate_laneexec(allowance)
            remote = ot.LaneExecGeneration(client, opened['lease_id'], opened['generation'], wire('laneexec-open'))

            async def reply(*args, **kwargs):
                if fault == "lost-response":
                    raise ot.TransportError('sandbox_placement_operation_timeout', uncertain=True)
                if fault == "final-pending":
                    operation.cancelled.set()
                    return 202, rfc8785.dumps(wire('laneexec-staging'))
                return 422, rfc8785.dumps(wire('laneexec-confirmed-empty-no-cause'))

            monkeypatch.setattr(client, "_http", reply)
            with pytest.raises(ot.TransportError) as error:
                await remote.commit(digest, allowance)
            assert error.value.uncertain
    run(scenario())


def test_laneexec_stage_renew_and_bound_readback(mtls_material):
    import base64
    import rfc8785

    fixture = _WIRE['laneexec']
    opened = wire('laneexec-open-granted')
    chunk = wire('laneexec-stage-chunk')
    offset = wire('laneexec-stage-chunk-offset')['next_offset']
    result = wire('laneexec-result-implementation')
    payload = base64.b64decode(wire('laneexec-result-artifact-chunk')['bytes_b64'], validate=True)
    replies = [
        wire('laneexec-status-pending'), wire('laneexec-kill-pending'),
        (200, fixture['negotiate']['jcs_utf8'].encode()), wire('laneexec-stage-receiving'),
        wire('laneexec-stage-chunk-offset'), wire('laneexec-renew-granted'),
        (202, wire('laneexec-result-pending')), (200, rfc8785.dumps(result)), wire('laneexec-result-artifact-chunk'),
    ]

    async def scenario():
        async with json_coordinator(mtls_material, replies) as (config, calls):
            client = coordinator(config)
            allowance = ot.CallerAllowance(bound())
            remote = ot.LaneExecGeneration(client, opened['lease_id'], opened['generation'], wire('laneexec-open'))
            assert await remote.status(allowance) == wire('laneexec-status-pending')
            assert await remote.kill(allowance) == wire('laneexec-kill-pending')
            await client.negotiate_laneexec(allowance)
            assert await remote.stage(wire('laneexec-stage'), allowance) == wire('laneexec-stage-receiving')
            assert await remote.stage_chunk(0, base64.b64decode(chunk['bytes_b64']), allowance) == offset
            assert calls[4][2] == chunk
            assert await remote.renew(wire('laneexec-renew'), allowance) == wire('laneexec-renew-granted')
            assert await remote.result(allowance) == result
            assert await remote.result_chunk(result['artifacts'][0], 0, allowance) == payload
            assert calls[-1][0].endswith('/journal_segment/1/0 HTTP/1.1')
            assert len(calls) == 9
    run(scenario())


@pytest.mark.parametrize("fault,code", [
    ("terminal", "invalid_coordinator_message"),
    ("generation", "generation_mismatch"),
    ("identity", "result_binding_mismatch"),
    ("canonical", "invalid_coordinator_message"),
])
def test_laneexec_readback_refuses_unbound_worker_metadata(mtls_material, fault, code):
    import rfc8785

    opened = wire('laneexec-open-granted')
    value = wire('laneexec-result-implementation')
    if fault == "terminal":
        value['result']['journal_complete'] = False
    elif fault == "generation":
        value['generation'] = 'a' * 32
    elif fault == "identity":
        value['result']['identity']['attempt_id'] = 'substitute'
    body = rfc8785.dumps(value)
    if fault == "canonical":
        body += b' '

    async def scenario():
        replies = [(200, _WIRE['laneexec']['negotiate']['jcs_utf8'].encode()), (200, body)]
        async with json_coordinator(mtls_material, replies) as (config, calls):
            client = coordinator(config)
            allowance = ot.CallerAllowance(bound())
            await client.negotiate_laneexec(allowance)
            remote = ot.LaneExecGeneration(client, opened['lease_id'], opened['generation'], wire('laneexec-open'))
            with pytest.raises(ot.TransportError, match=code) as error:
                await remote.result(allowance)
            assert error.value.uncertain and len(calls) == 2
    run(scenario())


@pytest.mark.parametrize('timeout_ms', [0, -1, True, 1.5, 315576000000001])
def test_laneexec_refuses_invalid_execution_timeout_before_arm(mtls_material, timeout_ms):
    fixture = _WIRE['laneexec']
    opened = wire('laneexec-open-granted')
    replies = [(200, fixture['negotiate']['jcs_utf8'].encode()), wire('laneexec-arm-armed')]

    async def scenario():
        async with json_coordinator(mtls_material, replies) as (config, calls):
            client = coordinator(config)
            allowance = ot.CallerAllowance(bound())
            await client.negotiate_laneexec(allowance)
            remote = ot.LaneExecGeneration(client, opened['lease_id'], opened['generation'], wire('laneexec-open'))
            with pytest.raises(ot.TransportError, match='^invalid_exec_timeout$') as error:
                await remote.arm_and_execute(None, wire('laneexec-arm'), fixture['argv']['value'],
                                             timeout_ms, allowance, output_cap_bytes=0, message_cap=1)
            assert not error.value.uncertain
            assert len(calls) == 1 and calls[0][0] == 'POST /v1/laneexec/negotiate HTTP/1.1'
    run(scenario())


@pytest.mark.parametrize('workdir', ['/work/run-1/fs/./x', '/work/run-1/fs//x', '/work/other/fs/x'])
def test_laneexec_refuses_invalid_workdir_before_arm(mtls_material, workdir):
    fixture = _WIRE['laneexec']
    opened = wire('laneexec-open-granted')
    arm = dict(wire('laneexec-arm'), workdir=workdir)
    replies = [(200, fixture['negotiate']['jcs_utf8'].encode()), wire('laneexec-arm-armed')]

    async def scenario():
        async with json_coordinator(mtls_material, replies) as (config, calls):
            client = coordinator(config)
            allowance = ot.CallerAllowance(bound())
            await client.negotiate_laneexec(allowance)
            remote = ot.LaneExecGeneration(client, opened['lease_id'], opened['generation'], wire('laneexec-open'))
            with pytest.raises(ot.TransportError, match='^invalid_laneexec_workdir$') as error:
                await remote.arm(arm, allowance)
            assert not error.value.uncertain
            assert len(calls) == 1 and calls[0][0] == 'POST /v1/laneexec/negotiate HTTP/1.1'
    run(scenario())


@pytest.mark.parametrize("cwd", [".", "nested/src"])
def test_laneexec_proxy_consumes_the_exact_armed_workdir(mtls_material, cwd):
    import hashlib
    from types import SimpleNamespace
    import rfc8785

    fixture = _WIRE['laneexec']
    opened = wire('laneexec-open-granted')
    stock = stock_bindings()
    arm = wire('laneexec-arm')
    arm['workdir'] = ot.laneexec_workdir('/work/run-1/fs/src/repo', 'run-1', cwd)
    argv = fixture['argv']['value']
    replies = [(200, fixture['negotiate']['jcs_utf8'].encode()), wire('laneexec-arm-armed')]

    class StockStream:
        async def __aiter__(self):
            yield stock.ExecSandboxEvent(exit={'exit_code': 0})

        def cancel(self):
            pass

    async def scenario():
        async with json_coordinator(mtls_material, replies) as (config, calls):
            client = coordinator(config)
            allowance = ot.CallerAllowance(bound())
            await client.negotiate_laneexec(allowance)
            consumed = []

            def consume(request, *, timeout, wait_for_ready):
                assert timeout > 0 and not wait_for_ready
                assert request.no_login_shell and not request.stdin and not request.environment
                body = {
                    'owner': config.owner_cn, 'client': config.client_ou,
                    'sandbox': request.sandbox, 'workspace': request.workspace_scope.workspace,
                    'workdir': request.workdir, 'exec_id': request.request_id,
                    'argv_sha256': hashlib.sha256(rfc8785.dumps(list(request.command))).hexdigest(),
                    'execution_timeout_ms': (request.execution_timeout.ToNanoseconds() + 999_999) // 1_000_000,
                }
                ot.validate_wire('LaneExecConsumeRequest', body)
                for key in ('workspace', 'workdir', 'exec_id', 'argv_sha256'):
                    assert body[key] == calls[-1][2][key] == arm[key]
                assert body['sandbox'] == 'sbx-' + opened['lease_id']
                assert body['execution_timeout_ms'] == 60_000
                consumed.append(body)
                return StockStream()

            channel = ot.StockExecChannel(SimpleNamespace(unary_stream=lambda *args, **kwargs: consume),
                                          stock, client.local_owner_id)
            remote = ot.LaneExecGeneration(client, opened['lease_id'], opened['generation'], wire('laneexec-open'))
            outcome = await remote.arm_and_execute(channel, arm, argv, 60_000, allowance,
                                                   output_cap_bytes=0, message_cap=1)
            assert outcome.exit_code == 0 and len(consumed) == 1
    run(scenario())
