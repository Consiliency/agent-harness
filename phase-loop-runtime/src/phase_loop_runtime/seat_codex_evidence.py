"""Parent-held Codex JSON stream evidence (IF-0-CODEX-4)."""

from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass
import json
import math
import re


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


def _loads_strict(raw: bytes | bytearray) -> object:
    return json.loads(
        bytes(raw).decode("utf-8"),
        object_pairs_hook=_strict_object_pairs,
        parse_constant=_reject_non_finite_constant,
        parse_float=_finite_float,
    )


CODEX_TOOL_EVENTS = frozenset({
    "thread.started", "turn.started", "item.started", "item.updated", "item.completed",
    "error", "turn.completed", "turn.failed",
})


@dataclass(frozen=True)
class CodexToolRecord:
    stream_valid: bool
    turn_completed: bool
    commands_completed: int
    commands_failed: int
    unknown_event: bool


def read_tool_record(stream: bytes) -> CodexToolRecord:
    valid = bool(stream) and stream.endswith(b"\n")
    completed = unknown = False
    successful = failed = 0
    started = False
    command_ids = set()
    for line in stream.splitlines():
        try:
            event = _loads_strict(line)
        except (ValueError, UnicodeError, RecursionError):
            valid = False
            continue
        if not isinstance(event, dict) or not isinstance(event.get("type"), str):
            valid = False
            continue
        name = event["type"]
        if name not in CODEX_TOOL_EVENTS:
            unknown = True
        if completed:
            valid = False
        if name == "turn.started":
            if started:
                valid = False
            started = True
        if name == "turn.completed":
            completed = started
            if not started:
                valid = False
        if name == "turn.failed":
            valid = False
        if name != "item.completed":
            continue
        item = event.get("item")
        if not isinstance(item, dict):
            valid = False
            continue
        if item.get("type") != "command_execution":
            continue
        ident = item.get("id")
        if not started or not isinstance(ident, str) or ident in command_ids:
            valid = False
            continue
        command_ids.add(ident)
        if (item.get("status") == "completed" and type(item.get("exit_code")) is int
                and item["exit_code"] == 0 and isinstance(item.get("aggregated_output"), str)
                and item["aggregated_output"].strip()):
            successful += 1
        else:
            failed += 1
    return CodexToolRecord(valid, completed, successful, failed, unknown)


def tools_ran_code(record: CodexToolRecord) -> str | None:
    if record.unknown_event:
        return "codex_seat_unknown_event"
    if not record.stream_valid or not record.turn_completed or record.commands_completed < 1:
        return "codex_seat_tools_unavailable"
    return None


# Error labels are generated from structured fields of known tool items.
_TOOL_FAILURE_CODES = {
    "command_execution": "command_failed",
    "mcp_tool_call": "mcp_tool_failed",
    "web_search": "web_search_failed",
}

_DIAGNOSTIC_MAX_BYTES = 64 * 1024
_CODEX_ERROR_KEYS = frozenset({
    "error", "error_code", "error_message", "message", "reason",
    "code", "status_code", "status", "detail", "details", "type",
})
_HTTP_STATUS_PREFIX = (
    rb'(?:\bHTTP(?:/[0-9]+(?:\.[0-9]+)?)?(?:[ \t]+(?:status(?:[ _]code)?|error))?[ \t:=]+'
    rb'|\b(?:status(?:[ _]code)?|code)"?[ \t]*[:=][ \t]*"?)'
)
# Closed ProviderErrorClass wire labels; raw text is never retained.
_CODEX_ERROR_PATTERNS: tuple[tuple[str, re.Pattern[bytes]], ...] = tuple(
    (label, re.compile(pattern, re.IGNORECASE))
    for label, pattern in (
        ("auth_expired",
         rb"\b(?:invalid_grant|token_expired|refresh_token_reused|session expired|"
         rb"(?:access |oauth )?token (?:has )?expired)\b"),
        ("auth_missing",
         _HTTP_STATUS_PREFIX + rb"401\b|\b(?:unauthenticated|unauthorized|not logged in|"
         rb"no credentials found|missing authorization)\b"),
        ("quota_exhausted",
         _HTTP_STATUS_PREFIX + rb"429\b|\b(?:resource_exhausted|insufficient_quota|"
         rb"too many requests|(?:rate|usage) limit(?:s)?(?: exceeded| reached)?|"
         rb"quota (?:has been )?(?:exceeded|exhausted))\b"),
        # Proxy tunnel denials (e.g. HTTP 403 from egress proxy) classify as network before generic 403.
        ("network",
         rb"\b(?:proxy connect (?:failed|failure|error|refused|aborted)|"
         rb"connect tunnel failed|407 proxy authentication)\b"),
        ("permission_denied",
         _HTTP_STATUS_PREFIX + rb"403\b|\b(?:permission_denied|forbidden|access denied)\b"),
        ("timeout",
         rb"\b(?:etimedout|deadline_exceeded|timeout waiting for response|"
         rb"(?:connection|request) timed out|timed out)\b"),
        ("network",
         rb"\b(?:econnrefused|econnreset|enotfound|eai_again|err_tls_cert_altname_invalid|"
         rb"cert_has_expired|unable_to_verify_leaf_signature|self-signed certificate|"
         rb"certificate verif(?:y|ication) failed|tls handshake (?:failed|failure|error)|"
         rb"error sending request|failed to connect|network error|connection refused|"
         rb"connection reset|dns error|stream disconnected|broken pipe|unexpected eof|"
         rb"502 bad gateway|503 service unavailable|504 gateway timeout)\b"),
        ("model_error",
         rb"\b(?:model_not_found|unsupported_model|model_unavailable|unknown model|"
         rb"invalid model|model (?:is )?(?:not found|not supported|unavailable))\b"),
    )
)


def _extract_error_fragments(value: object, *, depth: int = 0) -> list[str]:
    """Extract bounded string/int fragments from a Codex error payload without stringifying objects."""
    fragments: list[str] = []
    if depth > 2:
        return fragments
    if isinstance(value, str):
        if value:
            fragments.append(value)
        return fragments
    if not isinstance(value, Mapping):
        return fragments
    for key, item in value.items():
        if key not in _CODEX_ERROR_KEYS:
            continue
        if isinstance(item, str) and item:
            label = "code" if key == "error_code" and item.isdigit() else key
            fragments.append(f"{label}: {item}")
        elif type(item) is int:
            label = "code" if key == "error_code" else key
            fragments.append(f"{label}: {item}")
        elif isinstance(item, Mapping):
            fragments.extend(_extract_error_fragments(item, depth=depth + 1))
        elif isinstance(item, list) and depth < 2:
            for elem in item[:8]:
                if isinstance(elem, str) and elem:
                    fragments.append(f"{key}: {elem}")
                elif isinstance(elem, Mapping):
                    fragments.extend(_extract_error_fragments(elem, depth=depth + 1))
    return fragments


def _bounded_bytes_from_fragments(fragments: list[str]) -> bytes | None:
    if not fragments:
        return None
    parts: list[bytes] = []
    used = 0
    for fragment in fragments:
        encoded = fragment.encode("utf-8", errors="replace")
        sep = 1 if parts else 0
        if used + sep + len(encoded) > _DIAGNOSTIC_MAX_BYTES:
            continue
        if sep:
            parts.append(b"\n")
        parts.append(encoded)
        used += sep + len(encoded)
    return b"".join(parts) if parts else None


def _classify_error_bytes(blob: bytes | None) -> str | None:
    if not blob:
        return None
    for label, pattern in _CODEX_ERROR_PATTERNS:
        if pattern.search(blob):
            return label
    return None


def _classify_error_text(text: str) -> str | None:
    if not text:
        return None
    tail = text[-_DIAGNOSTIC_MAX_BYTES:].encode("utf-8", errors="replace")[-_DIAGNOSTIC_MAX_BYTES:]
    return _classify_error_bytes(tail)


def empty_run_diagnostics() -> dict[str, object]:
    """Initial diagnostics for a routed leg before any launch is attempted."""
    return {
        "native_exit_code": None,
        "native_signal": None,
        "native_duration_ms": None,
        "native_stdout_bytes": 0,
        "native_stderr_bytes": 0,
        "provider_stage_reached": "not_launched",
        "provider_event_type_counts": {},
        "provider_tool_calls_attempted": 0,
        "provider_tool_calls_completed": 0,
        "provider_tool_calls_failed": 0,
        "provider_tool_error_codes": {},
    }


class CodexStreamDiagnostics:
    """Summarize raw stdout before redaction, independently of the evidence gate."""

    def __init__(self) -> None:
        self._pending = bytearray()
        self._events: Counter[str] = Counter()
        self._errors: Counter[str] = Counter()
        self._attempts: set[str] = set()
        self._completions: set[str] = set()
        self._turn_failed_class: str | None = None
        self._last_error_class: str | None = None

    def feed(self, chunk: bytes) -> None:
        lines = chunk.split(b"\n")
        self._pending.extend(lines[0])
        if len(lines) == 1:
            return
        self._observe_line(self._pending)
        for line in lines[1:-1]:
            self._observe_line(line)
        self._pending = bytearray(lines[-1])

    def _observe_line(self, line: bytes | bytearray) -> None:
        try:
            event = _loads_strict(line)
        except (ValueError, UnicodeError, RecursionError):
            self._events["malformed"] += 1
            return
        if not isinstance(event, dict) or not isinstance(name := event.get("type"), str):
            self._events["malformed"] += 1
            return
        self._events[name if name in CODEX_TOOL_EVENTS else "unknown"] += 1
        if name == "turn.failed":
            fragments = _extract_error_fragments(event.get("error"))
            if isinstance(event.get("message"), str) and event["message"]:
                fragments.append(f"message: {event['message']}")
            matched = _classify_error_bytes(_bounded_bytes_from_fragments(fragments))
            if matched is not None:
                self._turn_failed_class = matched
            return
        if name == "error":
            fragments = _extract_error_fragments(event)
            matched = _classify_error_bytes(_bounded_bytes_from_fragments(fragments))
            if matched is not None:
                self._last_error_class = matched
            return
        if name not in {"item.started", "item.updated", "item.completed"}:
            return
        item = event.get("item")
        if not isinstance(item, dict):
            return
        kind, ident = item.get("type"), item.get("id")
        if not isinstance(kind, str) or kind not in _TOOL_FAILURE_CODES or not isinstance(ident, str):
            return
        self._attempts.add(ident)
        if name != "item.completed" or ident in self._completions:
            return
        self._completions.add(ident)
        exit_code = item.get("exit_code")
        if kind == "command_execution" and type(exit_code) is int and exit_code != 0:
            self._errors["command_nonzero_exit"] += 1
        elif item.get("status") == "failed":
            self._errors[_TOOL_FAILURE_CODES[kind]] += 1

    def finish(
        self,
        evidence: dict[str, object],
        *,
        native_stderr: str = "",
        timed_out: bool = False,
        cancelled: bool = False,
        auth_expired: bool = False,
    ) -> None:
        if self._pending:
            self._observe_line(self._pending)
            self._pending.clear()
        if self._events["turn.completed"] or self._events["turn.failed"]:
            evidence["provider_stage_reached"] = "terminal_event"
        elif any(name != "malformed" for name in self._events):
            evidence["provider_stage_reached"] = "first_incoming_event"
        evidence.update(
            provider_event_type_counts=dict(self._events),
            provider_tool_calls_attempted=len(self._attempts),
            provider_tool_calls_completed=len(self._completions),
            provider_tool_calls_failed=sum(self._errors.values()),
            provider_tool_error_codes=dict(self._errors),
        )
        native_exit_code = evidence.get("native_exit_code")
        native_signal = evidence.get("native_signal")
        has_exit_code = type(native_exit_code) is int and native_signal is None
        if cancelled:
            evidence.pop("provider_error_class", None)
        elif timed_out:
            evidence["provider_error_class"] = "timeout"
        elif auth_expired:
            evidence["provider_error_class"] = "auth_expired"
        elif has_exit_code and native_exit_code == 124:
            evidence["provider_error_class"] = "timeout"
        elif self._events["turn.failed"] > 0 or (has_exit_code and native_exit_code != 0):
            evidence["provider_error_class"] = (
                self._turn_failed_class
                or self._last_error_class
                or _classify_error_text(native_stderr)
                or "unknown"
            )
        else:
            evidence.pop("provider_error_class", None)
