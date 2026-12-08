"""Unregistered coordinator and stock exec clients.

Inject stock-compatible protobuf bindings and an authenticated grpc.aio stub.
This module creates no channel, reads no settings and grants no capabilities.
Fresh handles require a previously fsynced lease; recovered handles are observe/
kill only. The in-memory attempt bits are not a durable journal or server fence.
"""

from __future__ import annotations

import asyncio
import base64
from dataclasses import dataclass, field
import math
import re
from uuid import UUID


from .sandbox_placement import OperationBound


PROXY_BASELINE_READ_ONLY = ("/usr", "/lib", "/etc", "/app", "/var/log", "/proc", "/dev/urandom")
PROXY_BASELINE_READ_WRITE = ("/tmp", "/dev/null")


class TransportError(RuntimeError):
    """Input-free error; uncertainty never authorizes another dispatch."""

    def __init__(self, code: str, *, uncertain: bool = False):
        super().__init__(code)
        self.code = code
        self.uncertain = uncertain


class UnsupportedCapability(TransportError):
    def __init__(self):
        super().__init__("unsupported_capability")


@dataclass(frozen=True)
class StreamResult:
    """Raw protocol exit, not a provider completion witness or accepted artifact."""

    exit_code: int
    stdout: bytes = field(repr=False)
    stderr: bytes = field(repr=False)


import hashlib
from importlib.resources import files
import json
import os
import time
from urllib.parse import urlencode, urlsplit
from uuid import uuid5, NAMESPACE_URL

from jsonschema import Draft202012Validator, FormatChecker
import rfc8785

_MAX_JSON_DEPTH = 128


def _check_json_depth(raw: str, max_depth: int = _MAX_JSON_DEPTH) -> None:
    depth = 0
    in_string = False
    escaped = False
    for ch in raw:
        if in_string:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_string = False
        elif ch == '"':
            in_string = True
        elif ch in "{[":
            depth += 1
            if depth > max_depth:
                raise ValueError("JSON nesting depth exceeds limit")
        elif ch in "}]":
            if depth > 0:
                depth -= 1


def _strict_object_pairs(pairs: list[tuple[str, object]]) -> dict[str, object]:
    out: dict[str, object] = {}
    for key, value in pairs:
        if key in out:
            raise ValueError(f"duplicate JSON key: {key!r}")
        out[key] = value
    return out


def _reject_non_finite_constant(token: str) -> object:
    raise ValueError(f"non-finite JSON constant: {token}")


def _finite_float(token: str) -> float:
    value = float(token)
    if not math.isfinite(value):
        raise ValueError("non-finite JSON float")
    return value


def _loads_strict(raw: str | bytes | bytearray):
    text = raw if isinstance(raw, str) else bytes(raw).decode("utf-8")
    _check_json_depth(text)
    return json.loads(
        text,
        object_pairs_hook=_strict_object_pairs,
        parse_constant=_reject_non_finite_constant,
        parse_float=_finite_float,
    )


_SCHEMA = _loads_strict((files('phase_loop_runtime') /
    'contracts/placement/coordinator-v1.schema.json').read_text())


def validate_wire(kind, value):
    """Shared schema plus asserted formats; response extensions remain allowed."""
    validator = Draft202012Validator({'$ref': '#/$defs/' + kind, '$defs': _SCHEMA['$defs']},
                                    format_checker=FormatChecker())
    if not validator.is_valid(value):
        raise TransportError('invalid_coordinator_message', uncertain=True)


def _uuid(value):
    try:
        if type(value) is not str or str(UUID(value)) != value or not UUID(value).int:
            raise ValueError
    except (ValueError, TypeError, AttributeError):
        raise TransportError('invalid_lease_identity', uncertain=True) from None
    return value


class CallerAllowance:
    """One fixed caller end, reused across requests, polling and pagination.

    Construct once at the operation boundary. Responses never reset this end.
    """

    def __init__(self, bound: OperationBound):
        if (type(bound.timeout_s) not in (int, float) or
                not math.isfinite(bound.timeout_s) or not 0 < bound.timeout_s < 315576000000):
            raise TransportError('invalid_bound')
        self.end = time.monotonic() + bound.timeout_s
        self.cancelled = bound.cancelled

    def remaining(self):
        left = self.end - time.monotonic()
        if self.cancelled.is_set() or left < .001:
            raise TransportError('sandbox_placement_operation_timeout', uncertain=True)
        return left

    async def run(self, operation, *, cap_s=None):
        duration = self.remaining()
        if cap_s is not None:
            duration = min(duration, cap_s)
        end = time.monotonic() + duration
        task = asyncio.ensure_future(operation())
        try:
            while True:
                left = min(self.remaining(), end - time.monotonic())
                if left <= 0:
                    raise TransportError('sandbox_placement_operation_timeout', uncertain=True)
                done, _ = await asyncio.wait((task,), timeout=min(left, .02))
                if done:
                    self.remaining()
                    if time.monotonic() >= end:
                        raise TransportError('sandbox_placement_operation_timeout', uncertain=True)
                    return task.result()
        except (TransportError, asyncio.CancelledError):
            raise
        except Exception:
            raise TransportError('sandbox_placement_operation_timeout', uncertain=True) from None
        finally:
            if not task.done():
                task.cancel()
            task.add_done_callback(lambda t: None if t.cancelled() else t.exception())


class CoordinatorError(TransportError):
    def __init__(self, code, reason, *, uncertain=True):
        super().__init__(code, uncertain=uncertain)
        self.reason = reason


_LANEEXEC_SELECTION = (
    b'{"capabilities":["bounded_worker_result.v1"],'
    b'"protocol":"openshell_laneexec.v1","wire_revision":14}'
)
_LANEEXEC_ERROR_STATUS = {
    'unsupported_capability': 409, 'owner_mismatch': 403, 'unknown_lease': 404, 'expired': 409,
    'fenced': 409, 'deadline_exceeded': 504, 'invalid_request': 422, 'digest_mismatch': 409,
    'duplicate_binding': 409, 'laneexec_result_unavailable': 503,
}
_LANEEXEC_CHUNK = 512 * 1024


def laneexec_workdir(tree_path: str, run_id: str, cwd: str = '.') -> str:
    """Project an admitted cwd into the prepared guest tree without normalizing it."""
    workdir = tree_path if cwd == '.' else tree_path + '/' + cwd
    parts = workdir.split('/')
    if (not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._:-]{0,255}', run_id)
            or parts[:3] != ['', 'work', run_id]
            or any(part in ('', '.', '..') for part in parts[1:])
            or '\0' in workdir):
        raise ValueError('invalid_laneexec_workdir')
    return workdir


class CoordinatorClient:
    """Unregistered HTTPS JSON client; no implicit recovery or mutation retries.

    Cleanup obligations are conservative client evidence. Even a terminal status
    or kill reply does not clear them: SL-2 must prove the barrier AND inventory.
    The local journal owner is explicitly bound and never rewritten as a cert CN.
    """

    def __init__(self, config, *, local_owner_id, clock=time.monotonic):
        _, self._tls = config.validate(local_owner_id)
        self.config = config
        self.local_owner_id = local_owner_id
        self._url = urlsplit(config.endpoint)
        self._clock = clock
        self.cleanup_obligations = set()
        self.poisoned_leases = set()
        self._observations = {}
        self._reserve_attempted, self._create_attempted = set(), set()
        self._bindings = {}
        self._laneexec_selected = False
        self._laneexec_cert = None

    async def _http(self, method, path, body, allowance, *, raw_response=False, laneexec=False):
        writer = None
        sent = False
        async def exchange():
            nonlocal writer, sent
            try:
                async with asyncio.timeout(min(allowance.remaining(), self.config.connect_timeout_s)):
                    reader, writer = await asyncio.open_connection(self._url.hostname, self._url.port or 443,
                        ssl=self._tls, server_hostname=self._url.hostname,
                        ssl_handshake_timeout=min(allowance.remaining(), self.config.connect_timeout_s),
                        limit=min(self.config.receive_limit_bytes, 65536))
            except (OSError, TimeoutError):
                raise TransportError('sandbox_placement_unreachable', uncertain=False) from None
            negotiating = laneexec and path == '/laneexec/negotiate'
            selected = ''
            if laneexec:
                tls = writer.get_extra_info('ssl_object')
                cert = tls.getpeercert(binary_form=True) if tls is not None else None
                if not cert or self._laneexec_cert not in (None, cert):
                    raise TransportError('laneexec_peer_mismatch', uncertain=True)
                if not negotiating:
                    selected = 'X-LaneExec-Selection: ' + _LANEEXEC_SELECTION.decode('ascii') + '\r\n'
            wire = (b'' if body is None else rfc8785.dumps(body) if laneexec
                    else json.dumps(body, allow_nan=False, separators=(',', ':')).encode())
            if laneexec and len(wire) > 1 << 20:
                raise TransportError('request_limit')
            ms = min(30000, int(allowance.remaining() * 1000))
            host = self._url.netloc
            head = (f'{method} /v1{path} HTTP/1.1\r\nHost: {host}\r\n'
                    f'X-Deadline-Ms: {ms}\r\nAccept: application/json\r\n'
                    f'{selected}Content-Type: application/json\r\nContent-Length: {len(wire)}\r\n'
                    'Connection: close\r\n\r\n')
            # Once write is attempted, a partial send cannot be ruled out.
            sent = True
            writer.write(head.encode('ascii') + wire)
            await writer.drain()
            raw = await reader.readuntil(b'\r\n\r\n')
            if len(raw) > 65536:
                raise TransportError('invalid_http_response', uncertain=True)
            lines = raw.decode('ascii').split('\r\n')
            version, status, _ = lines[0].split(' ', 2)
            if version != 'HTTP/1.1' or not status.isdigit():
                raise TransportError('invalid_http_response', uncertain=True)
            headers = {}
            for line in lines[1:-2]:
                key, value = line.split(':', 1)
                key = key.lower()
                if key in headers:
                    raise TransportError('invalid_http_response', uncertain=True)
                headers[key] = value.strip()
            if headers.get('content-type', '').split(';')[0].lower() != 'application/json':
                raise TransportError('invalid_http_response', uncertain=True)
            cap = self.config.receive_limit_bytes
            if raw_response or laneexec:
                cap = min(cap, 1 << 20)
            if 'transfer-encoding' in headers:
                if headers['transfer-encoding'].lower() != 'chunked' or 'content-length' in headers:
                    raise TransportError('invalid_http_response', uncertain=True)
                data = bytearray()
                while True:
                    size = int((await reader.readuntil(b'\r\n')).strip(), 16)
                    if size < 0 or len(data) + size > cap:
                        raise TransportError('response_limit', uncertain=True)
                    if size == 0:
                        if await reader.readexactly(2) != b'\r\n':
                            raise TransportError('invalid_http_response', uncertain=True)
                        break
                    data.extend(await reader.readexactly(size))
                    if await reader.readexactly(2) != b'\r\n':
                        raise TransportError('invalid_http_response', uncertain=True)
            else:
                size = int(headers['content-length'])
                if not 0 <= size <= cap:
                    raise TransportError('response_limit', uncertain=True)
                data = await reader.readexactly(size)
            if negotiating and status == '200' and data == _LANEEXEC_SELECTION:
                self._laneexec_cert = cert
            return int(status), bytes(data) if raw_response else _loads_strict(data)
        try:
            return await allowance.run(exchange, cap_s=30)
        except TransportError as error:
            if not sent and error.code == 'sandbox_placement_operation_timeout':
                raise TransportError('sandbox_placement_unreachable', uncertain=False) from None
            raise
        finally:
            if writer is not None:
                # Abort rather than waiting for a TLS peer's shutdown response.
                writer.transport.abort()

    async def negotiate_laneexec(self, allowance):
        """Require the exact bounded-result selection before any LaneExec effect."""
        self._laneexec_selected = False
        try:
            status, raw = await self._http(
                "POST", "/laneexec/negotiate", _loads_strict(_LANEEXEC_SELECTION),
                allowance, raw_response=True, laneexec=True,
            )
            allowance.remaining()
        except TransportError:
            raise UnsupportedCapability() from None
        if status != 200 or raw != _LANEEXEC_SELECTION:
            raise UnsupportedCapability()
        self._laneexec_selected = True

    async def _request(self, method, path, body, allowance, kind, lease=None, operation=None):
        if lease is not None:
            _uuid(lease)
        try:
            # Snapshot caller-owned JSON before the first await. A caller cannot
            # change a validated policy while TLS connection setup yields.
            if body is not None:
                body = _loads_strict(json.dumps(body, allow_nan=False))
            status, value = await self._http(method, path, body, allowance)
            is_error = not 200 <= status < 300
            if not is_error:
                try:
                    validate_wire(kind, value)
                except TransportError:
                    is_error = True
            if is_error:
                # Status is advisory: a typed error is an error even under 2xx.
                validate_wire('ErrorBody', value)
                if value['lease_id'] not in (None, lease):
                    raise TransportError('lease_mismatch', uncertain=True)
                code = value['code']
                if code == 'unavailable' and operation != 'reserve':
                    raise TransportError('sandbox_placement_operation_timeout', uncertain=True)
                safe = operation == 'reserve' and code in ('unavailable', 'at_capacity', 'not_enrolled',
                    'owner_mismatch', 'invalid_request', 'workload_unsupported')
                raise CoordinatorError(code, value['reason'], uncertain=not safe)
            validate_wire(kind, value)
            if kind == 'LeaseStatus':
                value = self._observe(value, lease)
            allowance.remaining()
            return value
        except (TransportError, asyncio.CancelledError) as error:
            if lease:
                if operation == 'reserve' and isinstance(error, TransportError) and not error.uncertain:
                    self.cleanup_obligations.discard(lease)
                    self._reserve_attempted.discard(lease)
                    self._bindings.pop(lease, None)
                else:
                    self.poisoned_leases.add(lease)
                    self.cleanup_obligations.add(lease)
                    if isinstance(error, TransportError):
                        error.uncertain = True
                        if error.code == 'sandbox_placement_unreachable':
                            raise TransportError('sandbox_placement_operation_timeout', uncertain=True) from None
            # Only admission and advisory capacity may interpret a pre-send
            # failure as unreachable. Confirmation without a lease (inventory)
            # is still incomplete evidence and cannot authorize release.
            if (isinstance(error, TransportError)
                    and error.code == 'sandbox_placement_unreachable'
                    and operation not in ('reserve', 'capacity')):
                raise TransportError('sandbox_placement_operation_timeout', uncertain=True) from None
            raise

    def _observe(self, value, lease=None, *, commit=True):
        validate_wire('LeaseStatus', value)
        identity, sandbox, flags, state = value['lease_id'], value['sandbox_id'], value['flags'], value['state']
        _uuid(identity)
        if lease is not None and identity != lease:
            raise TransportError('lease_mismatch', uncertain=True)
        if sandbox is not None:
            _uuid(sandbox)
        previous = self._observations.get(identity)
        if previous:
            if previous['sandbox_id'] is not None and sandbox != previous['sandbox_id']:
                raise TransportError('generation_mismatch', uncertain=True)
            # All historical flags are monotonic, including cleanup evidence.
            if any(previous['flags'][key] and not flags[key] for key in previous['flags']
                   if key in _SCHEMA['$defs']['LeaseFlags']['properties']):
                raise TransportError('observation_regressed', uncertain=True)
        binding = value['binding']
        invalid = (
            state not in ('tombstone', 'killing') and not flags['reserved']
            or state == 'tombstone' and (flags['reserved'] or not flags['fenced'] or not flags['barrier_confirmed'])
            or state in ('reserved', 'creating') and (flags['fenced'] or flags['ready'])
            or state == 'ready' and (not flags['ready'] or not flags['create_settled'] or sandbox is None or flags['fenced'])
            or state == 'killing' and (not flags['fenced'] or flags['barrier_confirmed'])
            or state == 'destroyed' and (not flags['fenced'] or not flags['barrier_confirmed'])
            or flags['ready'] and (not flags['create_settled'] or sandbox is None)
            or state == 'expired' and not flags['expired']
            or flags['barrier_confirmed'] and (not flags['fenced'] or not flags['create_settled']
                or sandbox is not None and not flags['destruction_observed'] or binding['label_matches'] or binding['duplicates'])
        )
        if invalid:
            raise TransportError('invalid_observation', uncertain=True)
        if commit:
            # Keep a private copy: returned dictionaries cannot erase history.
            self._observations[identity] = _loads_strict(json.dumps(value, allow_nan=False))
            if flags['reserved'] or state == 'killing':
                self.cleanup_obligations.add(identity)
        return value

    def validate_create(self, body, binding):
        """Validate full create inputs before reserving; no remote effects."""
        try:
            validate_wire('CreateBody', body)
        except TransportError:
            raise TransportError('invalid_create') from None
        if body['service_exposures']:
            raise TransportError('invalid_create')
        try:
            digest = 'sha256:' + hashlib.sha256(rfc8785.dumps(body['policy'])).hexdigest()
        except (ValueError, TypeError):
            raise TransportError('invalid_create') from None
        if (binding is None or body['policy_digest'] != digest or digest != binding['policy_digest']
                or body['image'].rsplit('@', 1)[1] != binding['image_digest']):
            raise TransportError('digest_mismatch')

    async def reserve(self, lease, body, allowance, *, create_body=None):
        """Reserve once; supply create_body to refuse invalid creates before admission.

        Split lifecycle callers can preflight with validate_create instead. Create
        always validates again because a reservation must retain cleanup on refusal.
        """
        try:
            _uuid(lease)
            validate_wire('ReserveBody', body)
        except TransportError as error:
            # Local validation precedes the attempt marker and remote effects.
            # Shared validators remain conservative for response parsing.
            error.uncertain = type(lease) is str and lease in self.cleanup_obligations
            raise
        if body['workload'] == 'pi-runner':
            raise TransportError('invalid_workload', uncertain=lease in self.cleanup_obligations)
        if create_body is not None:
            try:
                self.validate_create(create_body, body)
            except TransportError as error:
                error.uncertain = lease in self.cleanup_obligations
                raise
        if lease in self._reserve_attempted or lease in self.cleanup_obligations:
            raise TransportError('reserve_not_repeatable', uncertain=lease in self.cleanup_obligations)
        self._reserve_attempted.add(lease)
        self.cleanup_obligations.add(lease)
        self._bindings[lease] = dict(body)
        return await self._request('POST', '/leases/' + lease, body, allowance, 'LeaseStatus', lease, 'reserve')

    async def create(self, lease, body, allowance):
        _uuid(lease)
        try:
            self.validate_create(body, self._bindings.get(lease))
            previous = self._observations.get(lease)
            if (lease in self._create_attempted or lease in self.poisoned_leases
                    or previous and (previous['flags']['fenced'] or previous['flags']['expired'])):
                raise TransportError('create_not_repeatable')
        except TransportError as error:
            error.uncertain = lease in self.cleanup_obligations
            raise
        self._create_attempted.add(lease)
        return await self._request('POST', '/leases/' + lease + '/sandbox', body, allowance, 'LeaseStatus', lease, 'create')

    async def status(self, lease, allowance):
        return await self._request('GET', '/leases/' + _uuid(lease), None, allowance, 'LeaseStatus', lease, 'status')

    async def renew(self, lease, extend_s, allowance):
        body = {'extend_s': extend_s}
        try:
            validate_wire('RenewBody', body)
        except TransportError as error:
            error.uncertain = lease in self.cleanup_obligations
            raise
        return await self._request('POST', '/leases/' + _uuid(lease) + '/renew', body, allowance, 'LeaseStatus', lease, 'renew')

    async def kill(self, lease, allowance):
        self.cleanup_obligations.add(_uuid(lease))
        return await self._request('POST', '/leases/' + lease + '/kill', {}, allowance, 'LeaseStatus', lease, 'kill')

    async def capacity(self, allowance):
        return await self._request('GET', '/capacity', None, allowance, 'CapacityReading', operation='capacity')

    async def poll_ready(self, lease, allowance, *, interval_s=.05):
        if type(interval_s) not in (int, float) or not math.isfinite(interval_s) or interval_s <= 0:
            raise TransportError('invalid_bound', uncertain=lease in self.cleanup_obligations)
        while True:
            value = await self.status(lease, allowance)
            if value['flags']['fenced'] or value['flags']['expired']:
                raise TransportError('lease_not_ready', uncertain=True)
            if value['flags']['ready']:
                return value
            await allowance.run(lambda: asyncio.sleep(interval_s))

    async def list_owned(self, allowance):
        """Complete validated evidence, including terminal entries, never partial."""
        while True:
            allowance.remaining()
            started = self._clock()
            snapshot, token, seen_tokens, entries = None, None, set(), {}
            try:
                while True:
                    query = {'page_size': 200}
                    if token is not None:
                        query['page_token'] = token
                    page = await self._request('GET', '/leases?' + urlencode(query), None, allowance, 'InventoryPage')
                    if (self._clock() - started >= 60 or not page['snapshot'] or
                            snapshot is not None and page['snapshot'] != snapshot):
                        raise CoordinatorError('snapshot_expired', None)
                    snapshot = page['snapshot']
                    for entry in page['items']:
                        identity = entry['lease_id']
                        if identity in entries:
                            raise TransportError('invalid_inventory', uncertain=True)
                        self._observe(entry, commit=False)
                        if entry['sandbox_id'] is not None and any(
                                prior['sandbox_id'] == entry['sandbox_id'] for prior in entries.values()):
                            raise TransportError('invalid_inventory', uncertain=True)
                        entries[identity] = entry
                    token = page['next_page_token']
                    if token is None:
                        allowance.remaining()
                        if self._clock() - started >= 60:
                            raise CoordinatorError('snapshot_expired', None)
                        # Validate all pages before publishing any new history.
                        for entry in entries.values():
                            self._observe(entry)
                        return tuple(entries.values())
                    if not token or token in seen_tokens:
                        raise CoordinatorError('snapshot_expired', None)
                    seen_tokens.add(token)
            except CoordinatorError as error:
                if error.code != 'snapshot_expired':
                    raise
                # Yield without refreshing the original allowance.
                await allowance.run(lambda: asyncio.sleep(0))


class LaneExecGeneration:
    """Rev-14 control operations scoped to one lease and generation.

    Consume belongs to the method proxy. A result read here still needs the
    retained JOURNAL and teardown checks before the harness can publish it.
    """

    def __init__(self, client, lease_id, generation, open_body):
        self._client = client
        validate_wire('LaneExecOpenRequest', open_body)
        if type(generation) is not str or not re.fullmatch(r'[a-f0-9]{32}', generation):
            raise TransportError('invalid_generation')
        self._open = dict(open_body)
        self._binding = {
            'lease_id': _uuid(lease_id), 'generation': generation,
            'sandbox_id': open_body['sandbox_id'],
        }
        self._path = f'/leases/{lease_id}/laneexec/{generation}'
        self._exec_id = exec_request_id(lease_id, 1)
        self._result_path = '/exec/' + self._exec_id + '/result'

    async def _request(self, method, suffix, body, request_type, replies, allowance, *, cleanup=False):
        if not cleanup and not self._client._laneexec_selected:
            raise UnsupportedCapability()
        if request_type is not None:
            validate_wire(request_type, body)
        status, raw = await self._client._http(
            method, self._path + suffix, body, allowance, raw_response=True, laneexec=True,
        )
        try:
            value = _loads_strict(raw)
        except (ValueError, RecursionError):
            raise TransportError('invalid_coordinator_message', uncertain=True) from None
        kinds = replies.get(status)
        if kinds is None:
            validate_wire('LaneExecError', value)
            if (status != _LANEEXEC_ERROR_STATUS[value['code']]
                    or value['lease_id'] not in (None, self._binding['lease_id'])):
                raise TransportError('invalid_coordinator_message', uncertain=True)
            raise CoordinatorError(value['code'], value['reason'])
        for kind in kinds:
            try:
                validate_wire(kind, value)
            except TransportError:
                continue
            break
        else:
            raise TransportError('invalid_coordinator_message', uncertain=True)
        for key, expected in self._binding.items():
            if key in value and value[key] != expected:
                raise TransportError('generation_mismatch', uncertain=True)
        if 'exec_id' in value and value['exec_id'] != self._exec_id:
            raise TransportError('exec_binding_mismatch', uncertain=True)
        if kind == 'LaneExecResult' and rfc8785.dumps(value) != raw:
            raise TransportError('invalid_coordinator_message', uncertain=True)
        return status, value

    async def _continue(self, method, suffix, body, request_type, replies, allowance):
        while True:
            status, value = await self._request(method, suffix, body, request_type, replies, allowance)
            if status == 200:
                return value
            await allowance.run(lambda: asyncio.sleep(.05))

    async def open(self, allowance):
        _, value = await self._request(
            'POST', '', self._open, 'LaneExecOpenRequest', {200: ('LaneExecOpenReply',)}, allowance,
        )
        return value

    async def stage(self, body, allowance):
        body = dict(body)
        _, value = await self._request(
            'POST', '/stage', body, 'LaneExecStageRequest',
            {200: ('LaneExecStageReceiving', 'LaneExecUploaded')}, allowance,
        )
        if (value['outcome'] == 'receiving' and value['next_offset'] > body['byte_length']
                or value['outcome'] == 'uploaded' and value['sha256'] != body['sha256']):
            raise TransportError('stage_binding_mismatch', uncertain=True)
        return value

    async def stage_chunk(self, offset, payload, allowance):
        if (type(offset) is not int or not 0 <= offset <= 2**31
                or type(payload) is not bytes or not 0 < len(payload) <= _LANEEXEC_CHUNK
                or offset + len(payload) > 2**31):
            raise TransportError('invalid_stage_chunk')
        _, value = await self._request(
            'PUT', f'/stage/{offset}', {'bytes_b64': base64.b64encode(payload).decode('ascii')},
            'LaneExecStageChunk', {200: ('LaneExecStageChunkReply',)}, allowance,
        )
        if value['next_offset'] != offset + len(payload):
            raise TransportError('stage_binding_mismatch', uncertain=True)
        return value['next_offset']

    async def commit(self, digest, allowance):
        value = await self._continue(
            'POST', '/stage/commit', {'sha256': digest}, 'LaneExecCommitRequest',
            {202: ('LaneExecCommitPending',), 200: ('LaneExecUploaded', 'LaneExecConfirmedEmpty')},
            allowance,
        )
        if value['outcome'] == 'uploaded' and value['sha256'] != digest:
            raise TransportError('stage_binding_mismatch', uncertain=True)
        return value

    async def arm(self, body, allowance):
        body = dict(body)
        workdir = body.get('workdir')
        if isinstance(workdir, str):
            try:
                laneexec_workdir(workdir, self._open['run_id'])
            except ValueError:
                raise TransportError('invalid_laneexec_workdir') from None
        validate_wire('LaneExecArmRequest', body)
        if body['exec_id'] != self._exec_id:
            raise TransportError('exec_binding_mismatch')
        return await self._continue(
            'POST', '/exec', body, 'LaneExecArmRequest',
            {202: ('LaneExecArmPending',), 200: ('LaneExecArmReply',)}, allowance,
        )

    async def arm_and_execute(self, channel, arm, argv, execution_timeout_ms, allowance, *,
                              output_cap_bytes, message_cap):
        """Bind the stock request to the arm. The qualified proxy spends it."""
        arm = dict(arm)
        argv = tuple(argv)
        if (not argv or any(type(word) is not str for word in argv)
                or arm.get('argv_sha256') != hashlib.sha256(rfc8785.dumps(list(argv))).hexdigest()):
            raise TransportError('exec_binding_mismatch')
        if type(execution_timeout_ms) is not int or not 0 < execution_timeout_ms <= 315576000000000:
            raise TransportError('invalid_exec_timeout')
        receipt = await self.arm(arm, allowance)
        if receipt['outcome'] != 'armed':
            raise TransportError('exec_not_repeatable', uncertain=True)
        session = channel.bind_lease(
            self._binding['lease_id'], self._binding['sandbox_id'],
            local_owner_id=self._client.local_owner_id, laneexec=True,
        )
        request = channel._proto.ExecSandboxRequest(
            workspace_scope={'workspace': arm['workspace']}, command=argv,
            workdir=arm['workdir'], no_login_shell=True,
        )
        return await session.execute(
            request, allowance, attempt=1, output_cap_bytes=output_cap_bytes, message_cap=message_cap,
            execution_timeout_ms=execution_timeout_ms,
        )

    async def renew(self, body, allowance):
        body = dict(body)
        if any(body.get(key) != item for key, item in self._binding.items()):
            raise TransportError('generation_mismatch')
        _, value = await self._request(
            'POST', '/renew', body, 'RenewRequest', {200: ('RenewReply',)}, allowance,
        )
        if any(value[key] != body[key] for key in ('renewal_op_id', 'expected_renewal_seq')):
            raise TransportError('renewal_binding_mismatch', uncertain=True)
        return value

    async def kill(self, allowance):
        _, value = await self._request(
            'POST', '/kill', {}, 'LaneExecKillRequest', {200: ('LaneExecKillReply',)}, allowance, cleanup=True,
        )
        return value

    async def status(self, allowance):
        _, value = await self._request(
            'GET', '', None, None, {200: ('LaneExecStatus',)}, allowance, cleanup=True,
        )
        return value

    async def result(self, allowance):
        value = await self._continue(
            'GET', self._result_path, None, None,
            {202: ('LaneExecResultPending',), 200: ('LaneExecResult',)}, allowance,
        )
        identity = value['result']['identity']
        if (value['client'] != self._client.config.client_ou
                or any(value[field] != self._open[field] for field in ('reservation_id', 'request_id'))
                or any(identity[field] != self._open[field] for field in ('run_id', 'attempt_id'))
                or not 0 < value['return_not_after'] - value['coord_now'] <= 120):
            raise TransportError('result_binding_mismatch', uncertain=True)
        return value

    async def result_chunk(self, artifact, offset, allowance):
        validate_wire('LaneExecArtifact', artifact)
        if type(offset) is not int or not 0 <= offset < artifact['byte_length']:
            raise TransportError('invalid_result_offset')
        suffix = f"{self._result_path}/{artifact['kind']}/{artifact['index']}/{offset}"
        _, value = await self._request(
            'GET', suffix, None, None, {200: ('LaneExecArtifactChunk',)}, allowance,
        )
        payload = base64.b64decode(value['bytes_b64'], validate=True)
        if (value['offset'] != offset
                or len(payload) != min(_LANEEXEC_CHUNK, artifact['byte_length'] - offset)):
            raise TransportError('result_binding_mismatch', uncertain=True)
        return payload


def exec_request_id(lease, attempt):
    _uuid(lease)
    if type(attempt) is not int or attempt < 1:
        raise TransportError('invalid_exec_attempt')
    return str(uuid5(NAMESPACE_URL, f'agent-harness/openshell/exec/{lease}/{attempt}'))


class StockExecChannel:
    """Stock single-dispatch channel, no control-plane or source RPC surface."""

    def __init__(self, channel, proto, local_owner_id):
        self._proto, self._local_owner = proto, local_owner_id
        self._call = channel.unary_stream('/openshell.v1.OpenShell/ExecSandbox',
            request_serializer=proto.ExecSandboxRequest.SerializeToString,
            response_deserializer=proto.ExecSandboxEvent.FromString)
        self._attempted, self._bindings, self._active = set(), {}, {}
        self._invalidated = set()
        self._closed = False
        self._loop, self._pid = asyncio.get_running_loop(), os.getpid()

    def _check(self):
        try:
            valid_loop = self._loop is asyncio.get_running_loop()
        except RuntimeError:
            valid_loop = False
        if self._closed or self._pid != os.getpid() or not valid_loop:
            raise TransportError('invalid_channel_context')

    def bind_lease(self, lease, sandbox_id, *, local_owner_id, laneexec=False):
        self._check()
        _uuid(lease)
        _uuid(sandbox_id)
        if local_owner_id != self._local_owner:
            raise TransportError('invalid_local_owner_binding')
        binding = (sandbox_id, laneexec)
        if lease in self._bindings and self._bindings[lease] != binding:
            raise TransportError('generation_mismatch', uncertain=True)
        self._bindings[lease] = binding
        return StockExecSession(self, lease, f'sbx-{lease}' if laneexec else sandbox_id)

    def invalidate_lease(self, lease):
        self._check()
        self._invalidated.add(_uuid(lease))
        for call, identity in tuple(self._active.items()):
            if identity == lease:
                call.cancel()

    def close(self):
        self._closed = True
        for call in tuple(self._active):
            call.cancel()


class StockExecSession:
    """Caller must durably record the attempt before invoking execute.

    The registry prevents repeats across handles on this channel; SL-2's journal
    prevents repeats across process/channel lifetimes. Neither is a remote fence.
    A kill race invalidates all results; only destruction provides a server fence.
    """

    def __init__(self, channel, lease, sandbox):
        self._channel, self._lease, self._sandbox = channel, lease, sandbox
        self._invalidated = False
        self._stream = None

    def invalidate(self):
        self._invalidated = True
        self._channel.invalidate_lease(self._lease)
        if self._stream is not None:
            self._stream.cancel()

    async def execute(self, execute, allowance, *, attempt, output_cap_bytes, message_cap,
                      execution_timeout_ms=None):
        channel = self._channel
        channel._check()
        if self._lease in channel._attempted or self._invalidated or self._lease in channel._invalidated:
            raise TransportError('exec_not_repeatable', uncertain=True)
        if type(output_cap_bytes) is not int or output_cap_bytes < 0:
            raise TransportError('invalid_output_cap')
        if type(message_cap) is not int or message_cap <= 0:
            raise TransportError('invalid_message_cap')
        request = channel._proto.ExecSandboxRequest()
        request.CopyFrom(execute)
        # Stock requires an explicit named workspace selector for routing. It
        # grants no coordinator/journal authority; mTLS remains the identity.
        if (request.tty or request.workspace_scope.WhichOneof('selection') != 'workspace'
                or not request.workspace_scope.workspace):
            raise TransportError('invalid_exec')
        request.sandbox = self._sandbox
        request.request_id = exec_request_id(self._lease, attempt)
        if self._sandbox == f'sbx-{self._lease}':
            if (attempt != 1 or type(execution_timeout_ms) is not int
                    or not 0 < execution_timeout_ms <= 315576000000000
                    or request.stdin or request.environment or request.cols or request.rows
                    or not request.no_login_shell):
                raise TransportError('invalid_exec')
            request.execution_timeout.FromMilliseconds(execution_timeout_ms)
        else:
            if execution_timeout_ms is not None:
                raise TransportError('invalid_exec')
            left = allowance.remaining()
            request.execution_timeout.FromNanoseconds(max(1, int(left * 1_000_000_000)))
        if request.ByteSize() > 4 * 1024 * 1024:
            raise TransportError('exec_input_limit')
        channel._attempted.add(self._lease)  # Before the only call constructor.
        try:
            stream = channel._call(request, timeout=allowance.remaining(), wait_for_ready=False)
        except TransportError:
            raise
        except Exception:
            raise TransportError('sandbox_placement_operation_timeout', uncertain=True) from None
        self._stream = stream
        channel._active[stream] = self._lease
        async def collect():
            out, err, count, exit_code = bytearray(), bytearray(), 0, None
            async for event in stream:
                allowance.remaining()
                channel._check()
                if self._invalidated or self._lease in channel._invalidated:
                    raise TransportError('exec_invalidated', uncertain=True)
                count += 1
                if count > message_cap:
                    raise TransportError('message_limit', uncertain=True)
                kind = event.WhichOneof('payload')
                if exit_code is not None or kind not in ('stdout', 'stderr', 'exit'):
                    raise TransportError('invalid_exec_stream', uncertain=True)
                if kind == 'exit':
                    exit_code = event.exit.exit_code
                else:
                    data = getattr(event, kind).data
                    if len(out) + len(err) + len(data) > output_cap_bytes:
                        raise TransportError('output_limit', uncertain=True)
                    (out if kind == 'stdout' else err).extend(data)
            channel._check()
            if exit_code is None or self._invalidated or self._lease in channel._invalidated:
                raise TransportError('invalid_exec_stream', uncertain=True)
            return StreamResult(exit_code, bytes(out), bytes(err))
        try:
            return await allowance.run(collect)
        finally:
            stream.cancel()
            channel._active.pop(stream, None)
