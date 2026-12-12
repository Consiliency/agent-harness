"""Standalone document advice over the provisional, scripted T3 protocol.

The injected peer supplies synthetic policy and stop evidence. This module has
no live binding, broker claim, filesystem operations, or board entry point.
Project slots protect this process only. Live use requires host-wide admission
and a decision on conversation retention and deletion.
"""

from __future__ import annotations

import math
import sys
import threading
import uuid
from dataclasses import dataclass, field, replace
from hashlib import sha256
from types import SimpleNamespace
from typing import Callable, Literal, Protocol

from .advisory_contract import ADVISORY_CONTRACT, ADVISORY_CONTRACT_ID, ADVISORY_CONTRACT_SHA256

_REVIEW_MODE = "approval-required"  # Provisional at the pinned T3 revision.
_TITLE_PREFIX = "Phase Loop advisory "
_TOOLS = frozenset({
    "orchestrator_capabilities", "t3_project_read", "t3_thread_list", "t3_thread_launch",
    "t3_thread_read", "t3_thread_send", "t3_thread_wait", "t3_thread_interrupt",
})
_TERMINAL = frozenset({"completed", "failed", "cancelled", "interrupted", "rolled_back"})
_QUIESCENT = _TERMINAL | {"idle"}
_PEER_ERRORS = (OSError, ValueError, TypeError, KeyError)
_CLEANUP_SECONDS = 25
_SEAL = object()
_PROJECT_LOCK = threading.Lock()
_PROJECT_SLOTS: dict[tuple[str, str], str] = {}

Disposition = Literal["completed", "refused", "cancelled", "timed_out", "cleanup_unconfirmed"]


class Transport(Protocol):
    """Scripted peer. Calls honor their timeout and raise OSError for a lost response."""

    @property
    def mode_limit(self) -> str: ...

    def call(self, method: str, params: dict, timeout: float) -> dict: ...


@dataclass(frozen=True, slots=True)
class AdvisoryConfig:
    """Injected review configuration and the lane identities it must exclude."""

    target: str
    project_id: str
    instance_id: str
    model: str
    lane_project_id: str
    lane_instance_id: str
    authentication: str
    supervised: bool = False


@dataclass(frozen=True, slots=True)
class AdvisoryRequest:
    document: str
    contract_id: str
    contract_sha256: str
    opt_in: bool = False
    mode: str = "review"
    run_kind: str = "advisory_document"
    dry_run: bool = False
    input_kind: str = "inline"


class AdvisoryControl:
    """One attempt, with a monotonic deadline and serialized cancel and revoke."""

    def __init__(self, *, deadline: float):
        self._deadline = deadline
        self._lock = threading.RLock()
        self._cancelled = False
        self._revoked = False
        self._used = False

    def cancel(self) -> None:
        with self._lock:
            self._cancelled = True

    def revoke(self) -> None:
        with self._lock:
            self._revoked = True

    def _remaining(self, clock: Callable[[], float]) -> float:
        with self._lock:
            if self._cancelled:
                raise _Abort("cancelled")
            if self._revoked:
                raise _Abort("refused", "authorization_revoked")
            if not _positive_time(self._deadline):
                raise _Abort("refused", "invalid_authorization")
            remaining = self._deadline - clock()
            if not math.isfinite(remaining) or remaining <= 0:
                raise _Abort("timed_out")
            return remaining


@dataclass(frozen=True, slots=True)
class _Authorization:
    config: AdvisoryConfig
    contract_id: str
    contract_sha256: str
    snapshot_sha256: str
    rendered_sha256: str
    attempt_id: str
    _seal: object = field(repr=False, compare=False)
    thread_id: str | None = None
    run_id: str | None = None

    def __post_init__(self) -> None:
        if self._seal is not _SEAL:
            raise ValueError("invalid advisory authorization seal")


@dataclass(frozen=True, slots=True)
class AdvisoryPayload:
    reply: str = field(repr=False)
    judgment: str
    contract_id: str
    contract_sha256: str
    snapshot_sha256: str
    rendered_sha256: str
    target: str
    project_id: str
    instance_id: str
    model: str
    attempt_id: str
    thread_id: str
    run_id: str
    _seal: object = field(repr=False, compare=False)
    effort: Literal["instance_configured_unverified"] = field(default="instance_configured_unverified", init=False)
    mode: Literal["advisory"] = field(default="advisory", init=False)
    gating: Literal[False] = field(default=False, init=False)

    def __post_init__(self) -> None:
        if self._seal is not _SEAL:
            raise ValueError("invalid advisory payload seal")


@dataclass(frozen=True, slots=True)
class AdvisoryOutcome:
    disposition: Disposition
    code: str | None
    payload: AdvisoryPayload | None
    _seal: object = field(repr=False, compare=False)
    held_attempt_id: str | None = None

    def __post_init__(self) -> None:
        if self._seal is not _SEAL or (self.disposition == "completed") != (self.payload is not None):
            raise ValueError("invalid advisory outcome")


class _Abort(Exception):
    def __init__(self, disposition: Disposition, code: str | None = None):
        super().__init__(code or disposition)
        self.disposition = disposition
        self.code = code

    def outcome(self) -> AdvisoryOutcome:
        return AdvisoryOutcome(self.disposition, self.code, None, _SEAL)


def _refuse(code: str) -> _Abort:
    return _Abort("refused", code)


def _positive_time(value: object) -> bool:
    return ((type(value) is int and 0 < value <= sys.float_info.max)
            or (type(value) is float and math.isfinite(value) and value > 0))


def _nonempty(value: object) -> bool:
    return type(value) is str and bool(value.strip())


def _linux() -> bool:
    return sys.platform.startswith("linux")


def _sensitive(text: str) -> bool:
    from .. import credential_redaction

    # Identity matches also refuse. Formatting normalization alone does not.
    return credential_redaction.redact_text(text) != credential_redaction.normalize(text)


def _render(request: AdvisoryRequest) -> tuple[str, str]:
    from .. import panel_invoker

    # The request is a frozen inline string. Use one immutable UTF-8 snapshot
    # throughout, including the document frame's digest.
    snapshot = request.document
    try:
        panel_invoker.preflight_broker_review_input(snapshot, ADVISORY_CONTRACT, inline_artifact=True)
        if panel_invoker._broker_contains_untrusted_frame_replica(snapshot):
            raise _refuse("invalid_input")
        if _sensitive(snapshot):
            raise _refuse("input_sensitive")
        message = panel_invoker._render_broker_inline_prompt(
            snapshot, ADVISORY_CONTRACT, mode="review", staged_tree=None,
        )
    except ValueError:
        raise _refuse("invalid_input") from None
    return message, sha256(snapshot.encode("utf-8")).hexdigest()


def _read_mode_limit(transport: Transport) -> str:
    try:
        return transport.mode_limit
    except Exception:
        raise _refuse("invalid_peer_response") from None


def _authorize(request, config, control, clock, transport) -> tuple[_Authorization, str]:
    if (type(request) is not AdvisoryRequest or not _linux()
            or request.opt_in is not True or request.dry_run is not False or request.mode != "review"
            or request.run_kind != "advisory_document" or request.input_kind != "inline"
            or request.contract_id != ADVISORY_CONTRACT_ID or request.contract_sha256 != ADVISORY_CONTRACT_SHA256
            or not _nonempty(request.document)):
        raise _refuse("ineligible_request")
    from ..governed_review import active_run_mode

    if active_run_mode() != "autonomous":
        raise _refuse("ineligible_request")
    if (type(config) is not AdvisoryConfig or config.supervised is not True
            or config.authentication != "codex_subscription" or config.model == "auto"
            or config.project_id == config.lane_project_id or config.instance_id == config.lane_instance_id
            or not all(map(_nonempty, (config.target, config.project_id, config.instance_id, config.model,
                                      config.lane_project_id, config.lane_instance_id)))):
        raise _refuse("ineligible_config")
    if _read_mode_limit(transport) != _REVIEW_MODE:
        raise _refuse("transport_mode")
    if type(control) is not AdvisoryControl:
        raise _refuse("invalid_authorization")
    with control._lock:
        control._remaining(clock)
        if control._used:
            raise _refuse("authorization_used")
        control._used = True
    message, snapshot_sha256 = _render(request)
    control._remaining(clock)
    return _Authorization(
        config, request.contract_id, request.contract_sha256, snapshot_sha256,
        sha256(message.encode("utf-8")).hexdigest(), uuid.uuid4().hex, _SEAL,
    ), message


def _claim_project(key: tuple[str, str], attempt_id: str) -> None:
    with _PROJECT_LOCK:
        if key in _PROJECT_SLOTS:
            raise _refuse("project_busy")
        _PROJECT_SLOTS[key] = attempt_id


def _release_project(key: tuple[str, str], attempt_id: str) -> bool:
    with _PROJECT_LOCK:
        if _PROJECT_SLOTS.get(key) != attempt_id:
            return False
        del _PROJECT_SLOTS[key]
        return True


def _pending_problem(record: dict) -> str | None:
    """Optional indicators can contradict quiet evidence but never replace it."""
    requests = record.get("pendingRequests", [])
    count = record.get("pendingRequestCount", 0)
    questions = record.get("pendingQuestionRequestIds")
    waiting = record.get("waitingForInput", False)
    if not isinstance(requests, list) or type(count) is not int or count < 0 or type(waiting) is not bool:
        return "invalid_peer_response"
    if questions is not None:
        if not isinstance(questions, list) or not all(map(_nonempty, questions)):
            return "invalid_peer_response"
        if len(set(questions)) != len(questions):
            return "invalid_peer_response"
    if requests or count or questions or waiting:
        return "pending_request"
    return None


def _thread_id(record: dict) -> str:
    identity = record.get("threadId", record.get("id"))
    if not _nonempty(identity) or record.get("id", identity) != identity:
        raise _refuse("thread_identity")
    return identity


def _quiet(detail: dict) -> bool:
    return ("activeRunId" in detail and detail["activeRunId"] is None
            and detail.get("queuedRuns") == [] and detail.get("pendingBackgroundTasks") == []
            and detail.get("pendingRequests") == [] and _pending_problem(detail) is None)


def _require_policy(detail: dict) -> None:
    # These synthetic fields are provisional. The launch mode alone does not
    # establish a read-only sandbox or any of these restrictions.
    qualified = detail.get("reviewQualification")
    sandbox = qualified.get("sandboxPolicy") if isinstance(qualified, dict) else None
    if (detail.get("runtimeMode") != _REVIEW_MODE
            or sandbox != {"type": "readOnly", "networkAccess": False} or sandbox["networkAccess"] is not False
            or any(qualified.get(key) is not False for key in ("credentialAccess", "externalTools", "escalation"))):
        raise _refuse("thread_policy")


class _Attempt:
    def __init__(self, auth: _Authorization, transport: Transport, control: AdvisoryControl, clock):
        self.auth = auth
        self.transport = transport
        self.control = control
        self.clock = clock
        self.title = _TITLE_PREFIX + auth.attempt_id
        self.root = None
        self.launch_attempted = False
        self.send_attempted = False
        self.reply_read = False
        self.pending_request = False

    def budget(self, ceiling: float) -> float:
        return min(ceiling, self.control._remaining(self.clock))

    def _rpc(self, method: str, params: dict, timeout: float) -> dict:
        if method not in _TOOLS:
            raise _refuse("unsupported_peer_call")
        result = self.transport.call(method, params, timeout)
        if not isinstance(result, dict):
            raise _refuse("invalid_peer_response")
        return result

    def _require_limit(self) -> None:
        if _read_mode_limit(self.transport) != _REVIEW_MODE:
            raise _refuse("transport_mode")

    def _reject_pending(self, result: dict) -> None:
        thread = result.get("thread", {})
        if not isinstance(thread, dict):
            raise _refuse("invalid_peer_response")
        for record in (result, thread):
            problem = _pending_problem(record)
            if problem:
                self.pending_request = True
                raise _refuse(problem)

    def _check_response(self, method: str, result: dict) -> None:
        self._reject_pending(result)
        if method == "t3_thread_wait" and (result.get("pendingRequests") != []
                                          or type(result.get("timedOut")) is not bool):
            raise _refuse("invalid_peer_response")

    def call(self, method: str, params: dict, timeout: float) -> dict:
        """Apply lifecycle checks to both direct calls and the shared reply reader."""
        self._require_limit()
        result = self._rpc(method, params, self.budget(timeout))
        self._check_response(method, result)
        self.budget(1)
        if method == "t3_thread_read" and "maxCharsPerItem" in params:
            detail = result["thread"]
            self._identity(detail)
            _require_policy(detail)
            if detail.get("status") != "completed" or not _quiet(detail):
                raise _refuse("invalid_reply")
            if any(item["runId"] == self.auth.run_id and item["type"] == "assistant_message"
                   and (not _nonempty(item["itemId"]) or type(item["text"]) is not str or not item["text"]
                        or type(item.get("textTruncated")) is not bool
                        or (item.get("nextTextOffset") is not None and type(item["nextTextOffset"]) is not int))
                   for item in result["items"]):
                raise _refuse("invalid_reply")
        return result

    def _project(self, call) -> None:
        config = self.auth.config
        project = call("t3_project_read", {"projectId": config.project_id}, 5)
        root = project.get("workspaceRoot")
        if (project.get("id") != config.project_id or project.get("targetId") != config.target
                or project.get("scripts") != [] or project.get("trackedFolders") != []
                or project.get("empty") is not True or type(root) is not str or not root.startswith("/")
                or (self.root is not None and root != self.root)):
            raise _refuse("project_unqualified")
        self.root = root

    def _provider(self, call) -> None:
        config = self.auth.config
        result = call("orchestrator_capabilities", {"search": config.model}, 5)
        if result.get("runtimeMode") != _REVIEW_MODE or result.get("targetId") != config.target:
            raise _refuse("provider_unavailable")
        matches = [p for p in result["providers"] if p["providerInstanceId"] == config.instance_id]
        if len(matches) != 1:
            raise _refuse("provider_unavailable")
        provider = matches[0]
        if (provider.get("driverKind") != "codex" or provider.get("authentication") != config.authentication
                or provider.get("canRunChildTask") is not True
                or provider.get("runtimeModes", [_REVIEW_MODE]) != [_REVIEW_MODE]
                or not any(model["id"] == config.model for model in provider["models"])):
            raise _refuse("provider_unavailable")

    def _room(self, call) -> None:
        params = {"projectId": self.auth.config.project_id, "limit": 100}
        seen = set()
        while True:
            page = call("t3_thread_list", params, 5)
            for thread in page["threads"]:
                if not isinstance(thread["title"], str):
                    raise _refuse("invalid_peer_response")
                if thread.get("projectId", params["projectId"]) != params["projectId"]:
                    raise _refuse("thread_identity")
                if thread["title"] == self.title and "id" not in thread and "threadId" not in thread:
                    raise _refuse("duplicate_launch")
                own = _thread_id(thread) == self.auth.thread_id
                problem = _pending_problem(thread)
                if problem:
                    self.pending_request = True
                    raise _refuse("project_busy" if problem == "pending_request" else problem)
                if own:
                    if thread["title"] != self.title:
                        raise _refuse("thread_identity")
                    continue
                if thread["title"] == self.title:
                    raise _refuse("duplicate_launch")
                has_pending_work = thread.get("queuedRuns") or thread.get("pendingBackgroundTasks")
                if thread["status"] not in _QUIESCENT or thread.get("activeRunId") is not None or has_pending_work:
                    raise _refuse("project_busy")
            cursor = page["nextCursor"]
            if cursor is None:
                return
            if type(cursor) is not int or cursor < 0 or cursor in seen:
                raise _refuse("room_pagination")
            seen.add(cursor)
            params = {**params, "cursor": cursor}

    def _identity(self, detail: dict) -> None:
        config = self.auth.config
        expected = {
            "targetId": config.target, "projectId": config.project_id,
            "title": self.title, "providerInstanceId": config.instance_id, "model": config.model,
            "workspaceRoot": self.root, "worktreePath": None, "branch": None,
        }
        if (_thread_id(detail) != self.auth.thread_id
                or any(key not in detail or detail[key] != value for key, value in expected.items())):
            raise _refuse("thread_identity")

    def _detail(self, call) -> dict:
        detail = call("t3_thread_read", {"threadId": self.auth.thread_id, "limit": 1}, 5)["thread"]
        self._identity(detail)
        return detail

    def _idle(self) -> None:
        detail = self._detail(self.call)
        _require_policy(detail)
        if (detail.get("status") != "idle" or "latestRunId" not in detail
                or detail["latestRunId"] is not None or not _quiet(detail)):
            raise _refuse("thread_not_idle")

    def _launch(self) -> None:
        params = {
            "clientRequestId": self.auth.attempt_id, "title": self.title, "projectId": self.auth.config.project_id,
            "runtimeMode": _REVIEW_MODE, "interactionMode": "default",
            "modelSelection": {"instanceId": self.auth.config.instance_id, "model": self.auth.config.model},
        }
        for attempt in range(2):
            with self.control._lock:
                timeout = self.budget(8)
                self._require_limit()
                self.launch_attempted = True
                try:
                    launch = {**params, "modelSelection": params["modelSelection"].copy()}
                    result = self._rpc("t3_thread_launch", launch, timeout)
                except OSError:
                    # Only an idle launch can be reconciled, once, with the exact request ID.
                    if attempt == 0:
                        continue
                    raise _refuse("launch_unconfirmed") from None
                if not _nonempty(result.get("threadId")):
                    raise _refuse("launch_unconfirmed")
                self.auth = replace(self.auth, thread_id=result["threadId"])
                self._reject_pending(result)
                return

    def _send(self, message: str) -> None:
        if sha256(message.encode("utf-8")).hexdigest() != self.auth.rendered_sha256:
            raise _refuse("invalid_authorization")
        with self.control._lock:
            timeout = self.budget(8)
            self._require_limit()
            self.send_attempted = True
            try:
                response = self._rpc("t3_thread_send", {
                    "threadId": self.auth.thread_id, "mode": "queue", "message": message,
                    "clientRequestId": self.auth.attempt_id + "-prompt",
                }, timeout)
            except _PEER_ERRORS:
                self.budget(1)
                raise _refuse("dispatch_unconfirmed") from None
            if not _nonempty(response.get("runId")):
                raise _refuse("dispatch_unconfirmed")
            self.auth = replace(self.auth, run_id=response["runId"])
            self._reject_pending(response)
        self.budget(1)

    def review(self, message: str) -> AdvisoryPayload:
        from ..panel_invoker import terminal_verdict
        from ..t3_thread_runner import _reply, _wait

        self._project(self.call)
        self._provider(self.call)
        self._room(self.call)
        self._launch()
        self._idle()
        self._project(self.call)
        self._provider(self.call)
        self._room(self.call)
        self._idle()
        self._send(message)
        if _wait(self, self.auth.thread_id, self.auth.run_id, self.budget, lambda: False) != "completed":
            raise _refuse("turn_incomplete")
        try:
            reply = _reply(self, self.auth.thread_id, self.auth.run_id, self.budget, lambda: False)
        except _PEER_ERRORS:
            self.budget(1)
            raise _refuse("invalid_reply") from None
        self.reply_read = True
        if _sensitive(reply):
            raise _refuse("reply_sensitive")
        judgment = terminal_verdict(reply)
        if judgment is None:
            raise _refuse("malformed_verdict")
        auth = self.auth
        return AdvisoryPayload(
            reply, judgment, auth.contract_id, auth.contract_sha256, auth.snapshot_sha256, auth.rendered_sha256,
            auth.config.target, auth.config.project_id, auth.config.instance_id, auth.config.model, auth.attempt_id,
            auth.thread_id, auth.run_id, _SEAL,
        )

    def cleanup(self) -> str | None:
        from ..t3_thread_runner import _wait

        if not self.launch_attempted:
            return None
        if self.auth.thread_id is None:
            return "launch_unconfirmed"
        deadline = self.clock() + _CLEANUP_SECONDS

        def budget(ceiling):
            remaining = deadline - self.clock()
            if remaining <= 0:
                raise TimeoutError
            return min(ceiling, remaining)

        def call(method, params, timeout):
            result = self._rpc(method, params, budget(timeout))
            self._check_response(method, result)
            budget(1)
            return result

        try:
            # On the first stop read, verify ownership before interrupting.
            # Pending or malformed input here must trigger a stop, not skip it.
            initial = self._rpc("t3_thread_read", {"threadId": self.auth.thread_id, "limit": 1}, budget(5))
            detail = initial["thread"]
            self._identity(detail)
            if self.auth.run_id is not None and detail.get("latestRunId") != self.auth.run_id:
                raise _refuse("thread_identity")
            quiet = _pending_problem(initial) is None and _quiet(detail)
            unexpected_work = self.reply_read and not quiet
            if self.pending_request or not quiet or (self.send_attempted and not self.reply_read):
                call("t3_thread_interrupt", {"threadId": self.auth.thread_id, "stop": True}, 5)
                _wait(SimpleNamespace(call=call), self.auth.thread_id, None, budget, lambda: False)
            self._project(call)
            self._provider(call)
            self._room(call)
            detail = self._detail(call)
            _require_policy(detail)
            self._require_limit()
            if (unexpected_work or not _quiet(detail) or detail.get("status") not in _QUIESCENT
                    or "latestRunId" not in detail
                    # An idle snapshot cannot rule out a delayed send. Require
                    # an observed run before releasing a dispatched project.
                    or (self.send_attempted and not _nonempty(detail["latestRunId"]))
                    or (not self.send_attempted and detail["latestRunId"] is not None)
                    or (self.auth.run_id is not None and detail["latestRunId"] != self.auth.run_id)
                    or (self.reply_read and detail["status"] != "completed")):
                raise _refuse("stop_unconfirmed")
        except (Exception, KeyboardInterrupt):  # Any cleanup fault leaves ownership uncertain.
            return "stop_unconfirmed"
        return None


def run_advisory(
    request: AdvisoryRequest, *, config: AdvisoryConfig, transport: Transport,
    control: AdvisoryControl, clock: Callable[[], float],
) -> AdvisoryOutcome:
    """Review one inline document and return advice only after confirmed cleanup."""
    try:
        auth, message = _authorize(request, config, control, clock, transport)
        key = (config.target, config.project_id)
        attempt = _Attempt(auth, transport, control, clock)
        _claim_project(key, auth.attempt_id)
    except _Abort as error:
        return error.outcome()
    except KeyboardInterrupt:
        return _Abort("cancelled").outcome()

    try:
        payload = attempt.review(message)
        outcome = AdvisoryOutcome("completed", None, payload, _SEAL)
    except _Abort as error:
        outcome = error.outcome()
    except KeyboardInterrupt:
        outcome = _Abort("cancelled").outcome()
    except Exception:  # Never expose exception text from the injected peer.
        outcome = _refuse("invalid_peer_response").outcome()
    finally:
        cleanup = attempt.cleanup()
        if cleanup is None and not _release_project(key, auth.attempt_id):
            cleanup = "release_unconfirmed"

    if cleanup is not None:
        return AdvisoryOutcome("cleanup_unconfirmed", cleanup, None, _SEAL, auth.attempt_id)
    with control._lock:
        try:
            control._remaining(clock)
        except _Abort as error:
            return error.outcome()
        return outcome
