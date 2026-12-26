"""Durable coordinator lifecycle proofs; fakes confer no live qualification."""
import asyncio
from copy import deepcopy
from dataclasses import replace
import json
import threading
from uuid import UUID

import pytest

from _openshell_channel_server import mtls_material as mtls_material
from phase_loop_runtime import placement_lease as journal
from phase_loop_runtime import openshell_journal as oj
from phase_loop_runtime.openshell_transport import CoordinatorError, TransportError, CallerAllowance
from phase_loop_runtime.sandbox_placement import OperationBound


REF = '11111111-1111-4111-8111-111111111111'


def bound(seconds=30):
    # No test here waits for this budget to end, so a slow host must not reach it
    # (agent-harness#2815).
    return OperationBound(seconds, threading.Event())


def allowance():
    return CallerAllowance(bound())


def entry(lease):
    return json.loads(lease.path.read_text())


class Coordinator:
    """Deterministic server state, with loss injected after the modeled effect."""
    def __init__(self, owner):
        self.local_owner_id = owner
        self.calls = []
        self.fail = {}
        self.values = {}
        self.barrier = True
        self.present = False
        self.clock = 1000
        self.before = lambda op: None

    def validate_create(self, create, reserve):
        if create.get('invalid'):
            raise TransportError('invalid_create')

    def value(self, lease, state='ready'):
        return dict(lease_id=lease, sandbox_id=REF if state != 'reserved' else None,
                    state=state, expires_at='2030-01-01T00:00:00Z',
                    flags=dict(reserved=state != 'tombstone', create_settled=state != 'reserved',
                               exec_claimed=False, destruction_observed=state == 'destroyed',
                               cleanup_pending=state == 'killing', ready=state == 'ready', fenced=state in ('destroyed', 'killing', 'tombstone'),
                               expired=False, barrier_confirmed=state in ('destroyed', 'tombstone')),
                    binding=dict(label_matches=1 if state == 'ready' else 0, duplicates=[]), reclaims=[])

    async def call(self, op, lease, a):
        a.remaining()
        self.before(op)
        self.calls.append(op)
        if op == 'reserve':
            self.values[lease] = self.value(lease, 'reserved')
        elif op == 'create':
            self.values[lease] = self.value(lease)
        elif op == 'kill':
            self.values[lease] = self.value(lease, 'destroyed' if self.barrier else 'killing')
        if op in self.fail:
            raise self.fail.pop(op)
        return deepcopy(self.values.get(lease, self.value(lease, 'tombstone')))

    async def reserve(self, lease, body, a, *, create_body):
        return await self.call('reserve', lease, a)

    async def create(self, lease, body, a):
        return await self.call('create', lease, a)

    async def status(self, lease, a):
        return await self.call('status', lease, a)

    async def kill(self, lease, a):
        return await self.call('kill', lease, a)

    async def renew(self, lease, extend_s, a):
        assert 1 <= extend_s <= 3600
        return await self.call('renew', lease, a)

    async def list_owned(self, a):
        a.remaining()
        self.calls.append('list')
        if 'list' in self.fail:
            raise self.fail.pop('list')
        if getattr(self, 'residue', False):
            return tuple(self.value(identity, 'killing') for identity in self.values)
        return tuple(self.values.values()) if self.present else ()


@pytest.fixture(autouse=True)
def state(tmp_path, monkeypatch):
    monkeypatch.setenv('XDG_STATE_HOME', str(tmp_path / 'state'))


@pytest.fixture
def session():
    lease = journal.open_lease('openshell-model', 'openshell://fake.invalid/work')
    client = Coordinator(lease.owner_id)
    session = oj.JournalSession(lease, client)
    yield session, client, lease
    lease.abandon()


@pytest.mark.parametrize('phase', ['reserve', 'create', 'execute'])
def test_attempt_marker_is_durable_before_effect(session, phase):
    s, c, lease = session
    async def run():
        def before(op):
            if op in ('reserve', 'create'):
                assert entry(lease)[op + '_sent_at'] is not None
                assert entry(lease)['coordinator_lease_id'] == str(UUID(lease.lease_id))
        c.before = before
        if phase == 'reserve':
            await s.reserve({'ttl_s': 60}, {}, allowance())
        else:
            await s.admit({'ttl_s': 60}, {}, allowance())
            if phase == 'execute':
                lease.mark_dispatch(s, 'execute')
        assert entry(lease)[phase + '_sent_at'] is not None
        assert lease.path.exists()
    asyncio.run(run())


@pytest.mark.parametrize('phase', ['reserve', 'create'])
def test_lost_reply_reconciles_status_then_release_without_replay(session, phase):
    s, c, lease = session
    c.fail[phase] = TransportError('sandbox_placement_operation_timeout', uncertain=True)
    async def run():
        with pytest.raises(TransportError):
            await s.admit({'ttl_s': 60}, {}, allowance())
        assert c.calls[-3:] == ['status', 'kill', 'list']
        assert c.calls.count(phase) == 1
        assert lease.fenced and lease.path.exists()
        assert entry(lease)['confirmed_killed_at'] is not None
    asyncio.run(run())


@pytest.mark.parametrize('barrier,present,listing_failure', [(False, False, False), (True, True, False),
                                                            (True, False, True)])
def test_release_requires_barrier_and_complete_inventory(session, barrier, present, listing_failure):
    s, c, lease = session
    c.barrier, c.present = barrier, present
    c.residue = present
    if listing_failure:
        c.fail['list'] = TransportError('sandbox_placement_operation_timeout', uncertain=True)
    async def run():
        await s.admit({'ttl_s': 60}, {}, allowance())
        with pytest.raises(TransportError):
            await s.release(allowance())
        assert lease.path.exists()
    asyncio.run(run())


def test_fork_entry_refuses_start_without_erasure_or_dispatch(session):
    s, c, lease = session
    old = journal.open_lease('openshell-model', 'openshell://fake.invalid/work')
    old._entry.pop('journal_format', None)
    old._update(create_sent_at=1)
    old.abandon()
    before = old.path.read_bytes()
    with pytest.raises(oj.ForkJournalRefusal):
        oj.refuse_fork_entries()
    assert old.path.read_bytes() == before and not c.calls


def test_recovered_journal_grants_cleanup_only(session):
    s, c, lease = session
    lease.abandon()
    recovered = journal.recover_lease(lease.lease_id)
    try:
        cleanup = oj.JournalSession(recovered, c)
        async def run():
            with pytest.raises((ValueError, TransportError)):
                await cleanup.admit({'ttl_s': 60}, {}, allowance())
            await cleanup.release(allowance())
            assert c.calls == ['kill', 'list']
        asyncio.run(run())
        assert recovered.path.exists()
    finally:
        recovered.abandon()


@pytest.mark.parametrize('state', ['reserved', 'killing', 'tombstone', 'destroyed', 'expired'])
def test_inventory_keeps_reservations_and_killing_filters_terminal(session, state):
    s, c, lease = session
    c.values[s.client_uuid] = c.value(s.client_uuid, state)
    if state == 'expired':
        c.values[s.client_uuid]['flags'].update(expired=True, fenced=True, barrier_confirmed=True)
    c.present = True
    pairs = asyncio.run(s.list_owned(allowance()))
    assert pairs == (() if state in ('tombstone', 'destroyed', 'expired') else ((s.reference, lease.lease_id),))
    assert s.inventory[0]['state'] == state


def test_generation_binding_is_immutable(session):
    s, c, lease = session
    async def run():
        await s.admit({'ttl_s': 60}, {}, allowance())
        c.values[s.client_uuid]['sandbox_id'] = '22222222-2222-4222-8222-222222222222'
        with pytest.raises(TransportError):
            await s.status(allowance())
    asyncio.run(run())
    assert lease.fenced and entry(lease)['sandbox_ref'] == s.reference


def test_reserve_collision_journals_fresh_uuid_retries_once_records_bug(session):
    s, c, lease = session
    original = s.client_uuid
    c.fail['reserve'] = CoordinatorError('invalid_request', None, uncertain=False)
    seen = []
    def before(op):
        if op == 'reserve':
            seen.append(entry(lease)['coordinator_lease_id'])
    c.before = before
    asyncio.run(s.admit({'ttl_s': 60}, {}, allowance()))
    assert len(seen) == 2 and seen[0] == original and seen[1] != original
    assert entry(lease)['reserve_collision'] is True
    assert entry(lease)['coordinator_lease_id'] == seen[1]
    assert c.calls.count('create') == 1


@pytest.mark.parametrize('phase', ['reserve', 'create'])
def test_invalid_request_reserve_holds_nothing_create_releases_first(session, phase):
    s, c, lease = session
    if phase == 'reserve':
        c.validate_create = lambda *_: (_ for _ in ()).throw(TransportError('invalid_create'))
    else:
        c.fail[phase] = CoordinatorError('invalid_request', None, uncertain=True)
    async def run():
        with pytest.raises(TransportError):
            await s.admit({'ttl_s': 60}, {}, allowance())
    asyncio.run(run())
    assert c.calls == ([] if phase == 'reserve' else ['reserve', 'create', 'status', 'kill', 'list'])
    assert lease.path.exists()


@pytest.mark.parametrize('phase', ['reserve', 'create', 'execute'])
def test_crash_at_durable_marker_recovers_cleanup_only(session, phase):
    s, c, lease = session
    async def run():
        if phase != 'reserve':
            await s.admit({'ttl_s': 60}, {}, allowance())
        else:
            lease.mark_dispatch(s, 'reserve')
        if phase == 'execute':
            lease.mark_dispatch(s, 'execute')
    asyncio.run(run())
    lease.abandon()
    recovered = journal.recover_lease(lease.lease_id)
    try:
        after = oj.JournalSession(recovered, Coordinator(lease.owner_id))
        with pytest.raises(ValueError):
            asyncio.run(after.reserve({'ttl_s': 60}, {}, allowance()))
        assert recovered.path.exists()
    finally:
        recovered.abandon()


@pytest.mark.parametrize('flag', ['fenced', 'expired'])
def test_fenced_or_expired_before_launch_releases_without_exec(session, flag):
    s, c, lease = session
    async def run():
        await s.admit({'ttl_s': 60}, {}, allowance())
        c.values[s.client_uuid]['flags'][flag] = True
        with pytest.raises(TransportError):
            await s.dispatch(object(), allowance(), stream_allowance=allowance(),
                             output_cap_bytes=1, message_cap=1)
    asyncio.run(run())
    assert c.calls[-4:] == ['status', 'status', 'kill', 'list']
    assert entry(lease)['execute_sent_at'] is None
    assert lease.fenced and lease.path.exists()


def test_snapshot_clock_over_60s_expires_then_restarts(mtls_material):
    from _openshell_channel_server import json_coordinator
    from test_openshell_transport import wire
    from phase_loop_runtime.openshell_transport import CoordinatorClient
    async def run():
        clock = [100.0]
        page = wire('first-page')
        # No lease changes: the only failure is snapshot age at the next page.
        expired = dict(code='snapshot_expired', reason=None, lease_id=None)
        async def after_sixty_seconds():
            clock[0] += 61
            return 409, expired
        complete = deepcopy(page)
        complete['next_page_token'] = None
        complete['snapshot'] = 'fresh-snapshot'
        async with json_coordinator(mtls_material, [page, after_sixty_seconds, complete]) as (config, calls):
            # A slow host must not end the connection first: the 60 s snapshot rule decides.
            config = replace(config, connect_timeout_s=5)
            client = CoordinatorClient(config, local_owner_id='journal-owner', clock=lambda: clock[0])
            values = await client.list_owned(allowance())
            assert values == tuple(complete['items'])
            assert len(calls) == 3
            assert 'page_token=' in calls[1][0] and 'page_token=' not in calls[2][0]
    asyncio.run(run())


@pytest.mark.parametrize('phase', ['reserve', 'create', 'execute'])
def test_fsync_failure_at_attempt_marker_prevents_effect(session, monkeypatch, phase):
    s, c, lease = session
    async def run():
        if phase == 'create':
            await s.reserve({'ttl_s': 60}, {}, allowance())
        elif phase == 'execute':
            await s.admit({'ttl_s': 60}, {}, allowance())
        before = list(c.calls)
        def fail(fd):
            raise OSError('synthetic sync failure')
        monkeypatch.setattr(journal, '_fsync', fail)
        with pytest.raises(OSError):
            if phase == 'reserve':
                await s.reserve({'ttl_s': 60}, {}, allowance())
            elif phase == 'create':
                await s.create({}, allowance())
            else:
                lease.mark_dispatch(s, 'execute')
        assert c.calls == before and lease.fenced
    asyncio.run(run())


def test_duplicate_binding_retains_debt_until_every_match_destroyed(session):
    s, c, lease = session
    c.fail['create'] = CoordinatorError('duplicate_binding', None)
    c.residue = True
    async def run():
        with pytest.raises(TransportError, match='release_unconfirmed'):
            await s.admit({'ttl_s': 60}, {}, allowance())
        assert lease.path.exists() and lease.fenced
        c.residue = False
        await s.release(allowance())
        assert lease.path.exists()  # adapter proof alone never erases the journal
    asyncio.run(run())


def test_coordinator_restart_unknown_lease_killed_to_unseen_tombstone(session):
    s, c, lease = session
    asyncio.run(s.admit({'ttl_s': 60}, {}, allowance()))
    lease.abandon()
    # Fresh server/client loses all state; the recovered process must never adopt.
    restarted = Coordinator(lease.owner_id)
    restarted.fail['status'] = CoordinatorError('unknown_lease', None)
    loop = asyncio.new_event_loop()
    ready = threading.Event()
    def serve():
        loop.call_soon(ready.set)
        loop.run_forever()
    thread = threading.Thread(target=serve)
    thread.start()
    assert ready.wait(2)
    try:
        adapter = oj.ReaperAdapter(restarted, loop=loop, owner_id=lease.owner_id)
        result = journal.reap(lambda _: adapter, bound())
        assert result == {'cleared': (lease.lease_id,), 'kept': ()}
        assert restarted.calls == ['status', 'kill', 'list']
    finally:
        loop.call_soon_threadsafe(loop.stop)
        thread.join(2)
        loop.close()


def test_unseen_kill_tombstone_is_terminal_but_kill_still_required(session):
    s, c, lease = session
    c.values[s.client_uuid] = c.value(s.client_uuid, 'tombstone')
    c.present = True
    async def run():
        assert await s.list_owned(allowance()) == ()
        assert entry(lease)['confirmed_killed_at'] is None
        await s.release(allowance())
        assert 'kill' in c.calls and lease.path.exists()
    asyncio.run(run())


def test_duplicate_and_reclaim_evidence_is_durable_and_secret_free(session):
    s, c, lease = session
    async def run():
        await s.admit({'ttl_s': 60}, {}, allowance())
        value = c.values[s.client_uuid]
        value['binding'] = dict(label_matches=2, duplicates=[REF], diagnostic='SECRET')
        value['reclaims'] = [dict(sandbox_id=REF, reason='duplicate_binding',
                                 outcome='destroy_pending', at='2026-11-02T00:00:00Z', diagnostic='SECRET')]
        value['diagnostic'] = 'SECRET'
        await s.status(allowance())
        evidence = entry(lease)['coordinator_evidence']
        assert evidence['binding']['duplicates'] == [REF]
        assert evidence['reclaims'][0]['outcome'] == 'destroy_pending'
        assert 'SECRET' not in lease.path.read_text()
    asyncio.run(run())


def _crash_journal(phase):
    """A real process exits with its lock held: no abandon or Python cleanup."""
    import os
    import sys
    import subprocess
    script = '''
import os, sys
from phase_loop_runtime import placement_lease as journal
from phase_loop_runtime.openshell_journal import JournalSession
from types import SimpleNamespace
lease = journal.open_lease('openshell-model', 'openshell://fake.invalid/work')
print(lease.lease_id, flush=True)
phase = sys.argv[1]
if phase != 'open':
    adapter = JournalSession(lease, SimpleNamespace(local_owner_id=lease.owner_id))
    if phase in ('reserve', 'create', 'execute'):
        lease.mark_dispatch(adapter, 'reserve')
    if phase in ('create', 'execute'):
        lease.mark_dispatch(adapter, 'create')
    if phase == 'execute':
        lease.record_transport_ref(adapter, adapter.reference)
        lease.mark_dispatch(adapter, 'execute')
os._exit(73)
'''
    child = subprocess.run([sys.executable, '-c', script, phase], env=os.environ.copy(),
                           text=True, capture_output=True, timeout=10)
    assert child.returncode == 73, child.stderr
    return child.stdout.strip()


@pytest.mark.parametrize('phase', ['uuid', 'reserve', 'create', 'execute'])
@pytest.mark.parametrize('cleanup', ['release', 'kill', 'reap'])
def test_process_crash_recovery_never_dispatches(phase, cleanup):
    lease_id = _crash_journal(phase)
    path = journal._lease_dir() / (lease_id + '.json')
    assert json.loads(path.read_text())['abandoned'] is False
    c = Coordinator(journal.owner_id())
    class Exec:
        def bind_lease(self, *args, **kwargs):
            return self

        async def execute(self, *args, **kwargs):
            c.calls.append('ExecSandbox')
            pytest.fail('recovery reached stock exec: ' + repr(c.calls))
    from _openshell_channel_server import stock_bindings
    request = stock_bindings().ExecSandboxRequest(
        command=['/bin/false'], workspace_scope={'workspace': 'model'},
        workdir='/work', no_login_shell=True)
    recovered = journal.recover_lease(lease_id)
    try:
        s = oj.JournalSession(recovered, c, Exec())
        async def reject_dispatch():
            # Use real public methods, including reserve/create/stock dispatch.
            for operation in (
                lambda: s.reserve({'ttl_s': 60}, {}, allowance()),
                lambda: s.create({}, allowance()),
                lambda: s.dispatch(request, allowance(), stream_allowance=allowance(),
                                   output_cap_bytes=1, message_cap=1),
            ):
                try:
                    result = await operation()
                    if isinstance(result, oj.JournalStream):
                        await result.wait(1)
                except (ValueError, TransportError):
                    pass
        asyncio.run(reject_dispatch())
        assert c.calls == []
        with pytest.raises(ValueError):
            recovered.validate_live_binding(s)
        if cleanup == 'release':
            asyncio.run(s.release(allowance()))
        elif cleanup == 'kill':
            asyncio.run(s.kill(allowance()))
            asyncio.run(s.list_owned(allowance()))
    finally:
        recovered._unlock()  # Preserve abrupt-crash evidence, no abandon rewrite.
    if cleanup == 'reap':
        loop = asyncio.new_event_loop()
        ready = threading.Event()
        def serve():
            loop.call_soon(ready.set)
            loop.run_forever()
        thread = threading.Thread(target=serve)
        thread.start()
        assert ready.wait(2)
        try:
            adapter = oj.ReaperAdapter(c, loop=loop, owner_id=journal.owner_id())
            assert journal.reap(lambda _: adapter, bound()) == {'cleared': (lease_id,), 'kept': ()}
        finally:
            loop.call_soon_threadsafe(loop.stop)
            thread.join(2)
            loop.close()
    assert c.calls and set(c.calls) <= {'status', 'kill', 'list'}
    assert 'kill' in c.calls and 'list' in c.calls


def test_crash_before_uuid_record_does_not_block_startup_or_contact_coordinator():
    lease_id = _crash_journal('open')
    c = Coordinator(journal.owner_id())
    loop = asyncio.new_event_loop()
    try:
        oj.ReaperAdapter(c, loop=loop, owner_id=c.local_owner_id)
        notes = []
        result = journal.reap(lambda _: pytest.fail('incomplete lease contacted backend'),
                              bound(), on_refusal=notes.append)
        assert result == {'cleared': (), 'kept': (lease_id,)}
        assert notes == ['incomplete_journal_entry'] and c.calls == []
        recovered = journal.recover_lease(lease_id)
        try:
            with pytest.raises(TransportError, match='incomplete_journal_entry'):
                oj.JournalSession(recovered, c)
        finally:
            recovered._unlock()
    finally:
        loop.close()


@pytest.mark.parametrize('corruption', ['unreadable', 'non-dict', 'invalid-json', 'invalid-fields', 'current-no-uuid'])
def test_corrupt_entry_does_not_block_other_cleanup(session, corruption):
    import os
    s, c, lease = session
    bad = journal.open_lease('openshell-model', 'openshell://fake.invalid/work')
    bad.abandon()
    if corruption == 'unreadable':
        bad.path.unlink()
        bad.path.symlink_to('/nonexistent/sl2-journal')
    elif corruption == 'current-no-uuid':
        value = entry(bad)
        value.pop('journal_format', None)
        value.update(reserve_sent_at=1, create_sent_at=1)
        bad.path.write_text(json.dumps(value))
    elif corruption == 'invalid-fields':
        value = entry(bad)
        value.pop('journal_format', None)
        value['created_at'] = 'malformed timestamp'
        bad.path.write_text(json.dumps(value))
    else:
        bad.path.write_text('[]' if corruption == 'non-dict' else '{bad-json')
    lease.abandon()
    loop = asyncio.new_event_loop()
    ready = threading.Event()
    def serve():
        loop.call_soon(ready.set)
        loop.run_forever()
    thread = threading.Thread(target=serve)
    thread.start()
    assert ready.wait(2)
    try:
        adapter = oj.ReaperAdapter(c, loop=loop, owner_id=c.local_owner_id)
        notes = []
        result = journal.reap(lambda _: adapter, bound(), on_refusal=notes.append)
        assert result == {'cleared': (lease.lease_id,), 'kept': (bad.lease_id,)}
        assert notes == ['corrupt_journal_entry']
        assert os.path.lexists(bad.path)
        assert set(c.calls) == {'status', 'kill', 'list'}
    finally:
        loop.call_soon_threadsafe(loop.stop)
        thread.join(2)
        loop.close()


@pytest.mark.parametrize('patch', [
    {'journal_format': None, 'create_sent_at': 1},
    {'journal_format': None, 'sandbox_ref': 'fork-remote'},
    {'journal_format': 'other', 'create_sent_at': 1},
    {'journal_format': 'other', 'sandbox_ref': 'fork-remote'},
    {'reserve_sent_at': None, 'create_sent_at': 1},
    {'reserve_sent_at': None, 'sandbox_ref': 'fork-remote'},
    {'unknown': True, 'create_sent_at': 1},
    {'unknown': True, 'sandbox_ref': 'fork-remote'},
    {'coordinator_lease_id': REF, 'sandbox_ref': 'fork-remote'},
    {'execute_sent_at': 1},
    {'confirmed_killed_at': 1},
    {'journal_format': None, 'reserve_sent_at': 1},
    {'journal_format': 'other', 'reserve_sent_at': 1},
    {'unknown': True, 'reserve_sent_at': 1},
])
def test_unaccounted_journal_evidence_is_preserved(session, patch):
    _, c, _ = session
    lease = journal.open_lease('openshell-model', 'openshell://fake.invalid/work')
    lease.abandon()
    value = entry(lease)
    value.pop('journal_format', None)
    value.update(patch)
    lease.path.write_text(json.dumps(value))
    before = lease.path.read_bytes()
    fork = any(value.get(key) is not None for key in (
        'sandbox_ref', 'create_sent_at', 'execute_sent_at', 'confirmed_killed_at'))
    code = 'sandbox_placement_fork_journal_refused' if fork else 'corrupt_journal_entry'
    assert journal.openshell_journal_kind(value, lease.lease_id) == ('fork' if fork else 'corrupt')
    if fork:
        with pytest.raises(oj.ForkJournalRefusal):
            oj.refuse_fork_entries()
    else:
        oj.refuse_fork_entries()
    lease._entry = value
    with pytest.raises(TransportError, match=code):
        oj.JournalSession(lease, c)
    # Exercise the direct cleanup bridge as well as reap's pre-backend refusal.
    adapter = object.__new__(oj.ReaperAdapter)
    adapter._owner = c.local_owner_id
    with pytest.raises(TransportError, match=code):
        adapter.kill_journaled(c.local_owner_id, lease.lease_id, value, bound())
    notes = []
    result = journal.reap(lambda _: pytest.fail('refused entry contacted backend'),
                          bound(), on_refusal=notes.append)
    assert lease.lease_id in result['kept'] and not result['cleared']
    assert code in notes
    assert lease.path.read_bytes() == before
    assert entry(lease).get('sandbox_ref') == value.get('sandbox_ref')
    assert c.calls == []
