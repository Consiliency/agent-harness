"""``agent-harness-launch --client agent-harness|agent-toolkit prepare|launch|status|cancel|version``.

The launch process boundary (v13 LANEEXEC, IF-0-LANEEXEC-1). One JSON request on stdin
(``version``: empty stdin), one compact JSON response line on stdout, and the exit class of
``x-cli.exit_codes``:

* ``0``  settled: version, prepared, finished, status record returned, cancelled / already_terminal;
* ``10`` nothing started by this call: refused prepare/launch, unknown_attempt status/cancel;
* ``20`` an effect may remain: uncertain launch, timeout prepare, cancel_pending cancel;
* ``70`` internal or protocol failure: stdout is absent and stderr carries one closed code.

``--client`` is required and alone selects the operator configuration, certificate OU and
inventory; no environment variable selects or overrides any of them. stderr is empty for
every schema-valid outcome and for ``--help`` and never carries an input value, a credential,
a policy document or an exception chain.
"""

from __future__ import annotations

from contextlib import contextmanager
import io
import logging
import os
import select
import signal
import sys
import threading
from typing import Iterator, Sequence
import warnings

from . import launch_process_contract as contract
from . import placement_process_contract as placement_contract

__all__ = ["main", "version_response"]

PROGRAM = "agent-harness-launch"
_STDIN_LIMIT = placement_contract.MAX_INPUT_BYTES + 1
_HELP = """usage: agent-harness-launch --client agent-harness|agent-toolkit prepare|launch|status|cancel|version

prepare, launch, status and cancel read one launch request (JSON) on stdin; version reads empty stdin.
One JSON response line is written to stdout. Exit: 0 settled, 10 nothing started by this call,
20 an effect may remain, 70 internal or protocol failure (stdout absent).
--client alone selects the operator configuration, certificate and inventory.
"""

_PROTOCOL_CODES = frozenset({
    "schema_unavailable",
    "input_duplicate_key",
    "input_non_finite_number",
    "input_unsafe_number",
    "input_not_bytes",
    "input_too_large",
    "input_not_utf8",
    "input_invalid_json",
    "input_trailing_data",
    "input_not_object",
    "version_input_not_empty",
    "verb_unknown",
    "schema_invalid",
    "response_invalid",
})

_LIFECYCLE_CODES = frozenset({
    "placement_config_invalid",
    "placement_inventory_unsafe",
    "placement_journal_corrupt",
    "placement_internal",
    "placement_lock_order",
    "placement_lock_required",
    "placement_operation_timeout",
    "placement_control_socket_invariant",
    "sandbox_placement_operation_timeout",
})


def _common_seed_limits(settings) -> contract.SeedLimits | None:
    """Target-independent common seed cap for ``LaunchVersionResponse``.

    ``seed_limits`` is null exactly when ``seed_root`` is null. Otherwise ``pi-runner`` is
    the only seed-capable workload (``x-seed.rule``) and has two target kinds (``local`` and
    ``openshell``); the componentwise minimum across both effective limit dicts is the
    largest bound valid for both targets while ``launch`` enforces exact per-target limits.
    """
    if settings.seed_root is None:
        return None
    local = settings.effective_seed_limits("pi-runner", "local")
    openshell = settings.effective_seed_limits("pi-runner", "openshell")
    return contract.SeedLimits(
        max_entries=min(local["max_entries"], openshell["max_entries"]),
        entry_max_bytes=min(local["entry_max_bytes"], openshell["entry_max_bytes"]),
        max_bytes=min(local["max_bytes"], openshell["max_bytes"]),
        manifest_max_bytes=min(local["manifest_max_bytes"], openshell["manifest_max_bytes"]),
    )


def version_response(client_config) -> contract.LaunchVersionResponse:
    """``launch_cli.version_response(client_config) -> LaunchVersionResponse``."""
    from . import launch_routes, launch_settings, sandbox_policy

    if not isinstance(client_config, sandbox_policy.PlacementClientConfig):
        raise sandbox_policy.PlacementConfigError()
    settings = launch_settings.decode_launch_settings(client_config)
    registry = launch_routes.register_templates(settings)
    templates = tuple(launch_routes.template_summaries(registry))
    return contract.LaunchVersionResponse(
        client=client_config.client,
        protocol_schema_sha256=contract.protocol_schema_sha256(),
        placement_protocol_schema_sha256=placement_contract.protocol_schema_sha256(),
        config_sha256=client_config.config_sha256,
        seat_caps_sha256=client_config.seat_caps_sha256,
        local_pi_runner_launcher=settings.local_pi_runner_launcher,
        local_link_root=settings.local_link_root,
        seed_root=settings.seed_root,
        seed_limits=_common_seed_limits(settings),
        templates=templates,
    )


def _diagnostic(code: str) -> int:
    """One bounded, closed diagnostic line on stderr; exit class 70."""
    try:
        os.write(2, f"{PROGRAM}: {code}\n".encode("ascii", "replace")[:256])
    except OSError:
        pass
    return contract.PROTOCOL_EXIT


def _write_stdout(data: bytes) -> None:
    """Write all bytes to fd 1, handling short writes cleanly."""
    view = memoryview(data)
    while view:
        written = os.write(1, view)
        if written <= 0:
            raise OSError("short_write_zero")
        view = view[written:]


class _InputInterrupted(Exception):
    """SIGINT/SIGTERM arrived while reading stdin before request completion."""


def _read_stdin(signalled: list[bool], wake_r: int | None = None) -> bytes:
    """Read up to ``_STDIN_LIMIT`` bytes from stdin, waking promptly on ``signalled``."""
    if signalled[0]:
        raise _InputInterrupted()
    chunks: list[bytes] = []
    size = 0
    stream = sys.stdin.buffer if sys.stdin is not None else None
    if stream is None:
        return b""
    try:
        fd = stream.fileno()
    except (AttributeError, OSError, io.UnsupportedOperation, ValueError):
        fd = None
    if fd is not None and fd >= 0:
        watch = [fd] if wake_r is None else [fd, wake_r]
        while size < _STDIN_LIMIT:
            if signalled[0]:
                raise _InputInterrupted()
            try:
                ready, _, _ = select.select(watch, [], [], 0.05)
            except InterruptedError:
                continue
            if signalled[0]:
                raise _InputInterrupted()
            if fd not in ready:
                continue
            try:
                chunk = os.read(fd, _STDIN_LIMIT - size)
            except (BlockingIOError, InterruptedError):
                continue
            if not chunk:
                break
            chunks.append(chunk)
            size += len(chunk)
        return b"".join(chunks)
    while size < _STDIN_LIMIT:
        if signalled[0]:
            raise _InputInterrupted()
        chunk = stream.read(_STDIN_LIMIT - size)
        if not chunk:
            break
        chunks.append(chunk)
        size += len(chunk)
    return b"".join(chunks)


def _parse(argv: Sequence[str]) -> tuple[str | None, str | None, bool] | None:
    """``(client, verb, wants_help)``; ``None`` for anything invalid. Values never echo."""
    client = verb = None
    wants_help = False
    items = list(argv)
    index = 0
    while index < len(items):
        item = items[index]
        if item in ("-h", "--help"):
            wants_help = True
        elif item == "--client":
            if client is not None or index + 1 >= len(items):
                return None
            index += 1
            client = items[index]
        elif item.startswith("--client="):
            if client is not None:
                return None
            client = item.split("=", 1)[1]
        elif item in contract.VERBS and verb is None:
            verb = item
        else:
            return None
        index += 1
    if client is not None and client not in contract.CLIENTS:
        return None
    return client, verb, wants_help


@contextmanager
def _quiet_runtime() -> Iterator[None]:
    """Suppress all logging (including named child loggers and custom levels) and warnings."""
    root = logging.getLogger()
    prev_handlers = list(root.handlers)
    prev_disable = logging.root.manager.disable
    root.handlers = [logging.NullHandler()]
    logging.disable(sys.maxsize)
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            yield
    finally:
        root.handlers = prev_handlers
        logging.disable(prev_disable)


def _build_lifecycle(client: str):
    from .sandbox_placement import PlacementLifecycle

    return PlacementLifecycle(client)


def _caps_line(client: str | None) -> str:
    try:
        readable, _digest = _build_lifecycle(client or "agent-harness").caps_state()
    except Exception:
        readable = False
    if readable:
        return "seat resource caps: available"
    return "seat resource caps: unavailable (seat_resource_caps_unavailable)"


def _run(client: str, verb: str, raw: bytes, cancelled: threading.Event) -> tuple[bytes, int]:
    # Validate stdin strictly BEFORE constructing PlacementLifecycle, loading config,
    # or building LaunchService.
    if verb == "version":
        placement_contract.require_empty_version_input(raw)
        config = _build_lifecycle(client).config()
        response: contract.LaunchProcessResponse = version_response(config)
    else:
        request = contract.decode_launch_request(verb, raw)
        from .launch_service import build_launch_service

        lifecycle = _build_lifecycle(client)
        config = lifecycle.config()
        service = build_launch_service(client, config=config, lifecycle=lifecycle)
        if verb == "prepare":
            response = service.prepare(request)
        elif verb == "status":
            response = service.status(request)
        elif verb == "launch":
            response = service.launch(request, cancelled=cancelled)
        elif verb == "cancel":
            response = service.cancel(request, cancelled=cancelled)
        else:
            raise placement_contract.ProtocolError("verb_unknown")
    data = contract.encode_launch_response(response)
    code = contract.launch_exit_class(response)
    return data, code


def main(argv: Sequence[str] | None = None) -> int:
    """``launch_cli.main(argv: Sequence[str] | None = None) -> int``."""
    from .sandbox_placement import LifecycleError
    from .sandbox_policy import PlacementConfigError

    arguments = list(sys.argv[1:] if argv is None else argv)
    parsed = _parse(arguments)
    if parsed is None:
        return _diagnostic("invocation_invalid")
    client, verb, wants_help = parsed
    if wants_help:
        with _quiet_runtime():
            line = _caps_line(client)
        try:
            _write_stdout((_HELP + line + "\n").encode("utf-8"))
        except OSError:
            return _diagnostic("output_write_failed")
        return 0
    if client is None or verb is None:
        return _diagnostic("invocation_invalid")
    cancelled = threading.Event()
    signalled = [False]
    stop_bridge = [False]
    wake_r: int | None = None
    wake_w: int | None = None
    try:
        wake_r, wake_w = os.pipe()
        os.set_blocking(wake_r, False)
        os.set_blocking(wake_w, False)
    except OSError:
        for fd in (wake_r, wake_w):
            if fd is not None:
                try:
                    os.close(fd)
                except OSError:
                    pass
        wake_r = wake_w = None

    def _on_signal(_n: int, _f: object) -> None:
        # Never call threading.Event.set() from a signal handler: it acquires the
        # Event condition lock and can deadlock if the main thread is inside wait().
        signalled[0] = True
        if wake_w is not None:
            try:
                os.write(wake_w, b"\x01")
            except OSError:
                pass

    def _bridge_worker(read_fd: int) -> None:
        while not stop_bridge[0]:
            if signalled[0]:
                cancelled.set()
                return
            try:
                ready, _, _ = select.select([read_fd], [], [], 0.05)
            except (InterruptedError, OSError, ValueError):
                if signalled[0]:
                    cancelled.set()
                return
            if signalled[0]:
                cancelled.set()
                return
            if read_fd in ready:
                try:
                    os.read(read_fd, 64)
                except (BlockingIOError, InterruptedError, OSError):
                    pass

    bridge: threading.Thread | None = None
    previous: dict[int, object] = {}
    for number in (signal.SIGINT, signal.SIGTERM):
        try:
            previous[number] = signal.signal(number, _on_signal)
        except ValueError:  # not the main thread (in-process caller)
            pass
    try:
        with _quiet_runtime():
            raw = _read_stdin(signalled, wake_r)
            if signalled[0]:
                cancelled.set()
            elif wake_r is not None:
                bridge = threading.Thread(target=_bridge_worker, args=(wake_r,), daemon=True)
                bridge.start()
            data, code = _run(client, verb, raw, cancelled)
    except _InputInterrupted:
        return _diagnostic("input_interrupted")
    except placement_contract.ProtocolError as exc:
        if exc.code in _PROTOCOL_CODES:
            return _diagnostic(f"protocol_failure {exc.code}")
        return _diagnostic("protocol_failure")
    except PlacementConfigError:
        return _diagnostic("placement_config_invalid")
    except LifecycleError as exc:
        if exc.code in _LIFECYCLE_CODES:
            return _diagnostic(exc.code)
        return _diagnostic("launch_internal")
    except Exception:
        return _diagnostic("launch_internal")
    finally:
        for number, handler in previous.items():
            signal.signal(number, handler)  # type: ignore[arg-type]
        stop_bridge[0] = True
        if wake_w is not None:
            try:
                os.write(wake_w, b"\x00")
            except OSError:
                pass
        if bridge is not None:
            bridge.join(timeout=1.0)
        for fd in (wake_r, wake_w):
            if fd is not None:
                try:
                    os.close(fd)
                except OSError:
                    pass
    try:
        _write_stdout(data)
    except OSError:
        return _diagnostic("output_write_failed")
    return code


if __name__ == "__main__":
    raise SystemExit(main())
