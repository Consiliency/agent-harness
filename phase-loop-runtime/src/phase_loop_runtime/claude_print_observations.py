"""Bounded, content-free observations of native Claude stream-json frames (SEATS CLAUDE).

This reducer is diagnostic only: it cannot admit a result or supply review text, and the
jailed transports never read admission from it. It feeds the print-route record's §4a
item 7 diagnostics (model match, a completed Read of the staged tree) into broker
evidence. Wire shapes follow the Agent SDK's message parser; no SDK dependency or
transport is used. Carried from agent-harness#1740 where it fits main.
"""
from __future__ import annotations

from hashlib import sha256
import json
import math
import posixpath
import re
from typing import Callable


RESULT_SUBTYPES = frozenset({
    "success", "error_during_execution", "error_max_turns", "error_max_budget_usd",
    "error_max_structured_output_retries",
})
ERROR_CATEGORIES = frozenset({
    "auth", "usage_limit", "env_failure", "tool_denied", "timeout", "signal",
    "authentication_failed", "billing_error", "rate_limit", "invalid_request",
    "server_error", "unknown",
})
_MODEL = re.compile(r"claude-(?:fable|opus|sonnet|haiku)-[0-9]{1,2}(?:-[0-9]{1,2})?(?:-[0-9]{8})?", re.ASCII)
_TOOL_ID = re.compile(r"[A-Za-z0-9_-]{1,128}", re.ASCII)
# One review is bounded by its deadline (30 minutes by default). In local 2.1.358 sessions the
# busiest 30 minutes held 200 tool calls and 643 of these frames; the largest frame content was
# 682 KB with an image and 188 KB without. What is kept grows only with the first two limits
# (two digests a frame, one small entry a tool); content is encoded one string at a time and
# dropped, and the transport caps the whole stream.
MAX_EVENTS = 1024
MAX_TOOLS = 256
MAX_MODELS = 4
MAX_ERRORS = 32
MAX_BLOCKS = 128
MAX_FINGERPRINT_BYTES = 1 << 20
MAX_FINGERPRINT_INT_BITS = 65536
MAX_FINGERPRINT_DEPTH = 64
_SERVER_TOOLS = frozenset({
    "advisor", "web_search", "web_fetch", "code_execution", "bash_code_execution",
    "text_editor_code_execution", "tool_search_tool_regex", "tool_search_tool_bm25",
})
#: How the model itself calls a tool. A call made by other code has another ``caller``.
_DIRECT_CALLER = {"type": "direct"}
_IMAGE_TYPES = frozenset({"image/png", "image/jpeg", "image/gif", "image/webp"})


# These labels describe reducer decisions only; no native value becomes a label.
INVALID_REASONS = frozenset({
    "decode", "json", "duplicate_key", "frame_shape", "session", "nested_frame",
    "uuid_shape", "uuid_replay", "ordering", "result_flag", "error_shape",
    "retry_replay", "assistant_replay", "user_replay", "message_shape",
    "block_kind", "block_shape", "tool_caller", "result_part", "tool_correlation",
    "bounds", "event_limit", "tool_limit", "content_limit",
})
MAX_OBSERVATION_MS = 86_400_000


def bounded_milliseconds(seconds: object) -> tuple[int | None, bool]:
    """Closed relative duration; unavailable/backward/nonfinite clocks stay unknown."""
    if type(seconds) not in (int, float):
        return None, False
    if seconds < 0 or (type(seconds) is float and not math.isfinite(seconds)):
        return None, False
    if seconds > MAX_OBSERVATION_MS / 1000:
        return MAX_OBSERVATION_MS, True
    return int(seconds * 1000), False


def _result_part(part: object) -> bool:
    """One part of a tool result's content list, in the forms Claude Code 2.1.358 writes:
    text, a base64 image, or the name of a tool that a tool search found."""
    if not isinstance(part, dict):
        return False
    kind = part.get("type")
    if kind == "text":
        return part.keys() == {"type", "text"} and isinstance(part["text"], str)
    if kind == "tool_reference":
        return part.keys() == {"type", "tool_name"} and isinstance(part["tool_name"], str)
    if kind == "image":
        source = part.get("source")
        return (part.keys() == {"type", "source"} and isinstance(source, dict)
                and source.keys() == {"type", "media_type", "data"} and source["type"] == "base64"
                and isinstance(source["media_type"], str) and source["media_type"] in _IMAGE_TYPES
                and isinstance(source["data"], str))
    return False


def _block_problem(block: object, role: str) -> str | None:
    """Why ``block`` is outside the closed diagnostic subset, as one of the labels above."""
    # Extra block fields and unsupported variants are unproven, never silently discarded.
    # Tool inputs remain opaque dictionaries; only Read.file_path is observed.
    if not isinstance(block, dict):
        return "block_shape"
    kind = block.get("type")
    if kind == "text":
        known = block.keys() == {"type", "text"} and isinstance(block["text"], str)
    elif kind == "thinking" and role == "assistant":
        known = (block.keys() == {"type", "thinking", "signature"}
                 and isinstance(block["thinking"], str) and isinstance(block["signature"], str))
    elif kind in ("tool_use", "server_tool_use") and role == "assistant":
        # Session files of Claude Code 2.1.358 carry ``caller`` on every tool_use block; older ones
        # have none. No print stream with it has been recorded.
        if kind == "tool_use" and "caller" in block and block["caller"] != _DIRECT_CALLER:
            return "tool_caller"
        known = (block.keys() - ({"caller"} if kind == "tool_use" else set())
                 == {"type", "id", "name", "input"}
                 and _tool_key(block["id"]) is not None
                 and isinstance(block["name"], str)
                 and (kind == "tool_use" or block["name"] in _SERVER_TOOLS)
                 and isinstance(block["input"], dict))
    elif kind == "tool_result" and role == "user":
        content = block.get("content")
        if isinstance(content, list) and not all(map(_result_part, content[:MAX_BLOCKS])):
            return "result_part"
        known = ({"type", "tool_use_id"} <= block.keys()
                 and not block.keys() - {"type", "tool_use_id", "content", "is_error"}
                 and _tool_key(block["tool_use_id"]) is not None
                 and type(block.get("is_error", False)) is bool
                 and (content is None or isinstance(content, str)
                      or isinstance(content, list) and len(content) <= MAX_BLOCKS))
    else:
        return "block_kind"
    return None if known else "block_shape"


def _fingerprint_budget(value: object, budget: list[int], depth: int = 0) -> bool:
    # Bound encoder work/temporary allocations too: iterencode alone can allocate
    # one arbitrarily large escaped string or sorted dictionary-key list.
    if depth > MAX_FINGERPRINT_DEPTH:
        return False
    budget[0] -= 1 + (len(value) if isinstance(value, (str, list, dict)) else 0)
    if budget[0] < 0:
        return False
    if isinstance(value, dict):
        return all(isinstance(key, str) and _fingerprint_budget(key, budget, depth + 1)
                   and _fingerprint_budget(item, budget, depth + 1)
                   for key, item in value.items())
    if isinstance(value, list):
        return all(_fingerprint_budget(item, budget, depth + 1) for item in value)
    if type(value) is int:
        return value.bit_length() <= MAX_FINGERPRINT_INT_BITS
    return value is None or isinstance(value, (str, int, float, bool))


def _frame_fingerprint(kind: str, model: object, content: object) -> bytes | None:
    # Semantic replay identity excludes UUIDs, message IDs and other envelope
    # metadata. Native split assistant blocks may share an ID: distinct content
    # is accepted; repeated same-role/model content is conservatively ambiguous.
    # No frame, content, or fingerprint is exported or kept by reference.
    if not _fingerprint_budget([kind, model, content], [MAX_FINGERPRINT_BYTES]):
        return None
    digest = sha256()
    remaining = MAX_FINGERPRINT_BYTES
    try:
        for chunk in json.JSONEncoder(sort_keys=True, ensure_ascii=True, allow_nan=False).iterencode(
                (kind, model, content)):
            if len(chunk) > remaining:
                return None
            remaining -= len(chunk)
            digest.update(chunk.encode("ascii"))
    except (ValueError, TypeError, RecursionError):
        return None
    return digest.digest()


def _model(value: object) -> str | None:
    return value if isinstance(value, str) and len(value) <= 80 and _MODEL.fullmatch(value) else None


def _tool_key(value: object) -> str | None:
    if isinstance(value, str) and _TOOL_ID.fullmatch(value):
        return sha256(value.encode()).hexdigest()
    return None


def _path_digest(value: object) -> str | None:
    # Hash only canonical absolute paths inside the staged tree. Do not resolve a
    # host path, retain a filename, or mistake a substring in tool output for a read.
    if (isinstance(value, str) and len(value) <= 4096
            and value.startswith("/seat/tree/") and posixpath.normpath(value) == value
            and all(32 <= ord(char) < 127 for char in value)):
        return sha256(value.encode()).hexdigest()
    return None


class ClaudePrintObservations:
    """Keep only closed labels, validated model names, counters and digests.

    Unknown, foreign, malformed, duplicate or excess relevant frames invalidate
    positive observation claims, without changing the print admission reducer.
    Native subagent frames cannot prove a top-level requested-model/file read.
    """

    def __init__(self, session: str | None, requested_model: str | None,
                 classify_error: Callable[[str], str]) -> None:
        self._session = session
        self._classify_error = classify_error
        self.requested_model = _model(requested_model)
        self.events = 0
        self.invalid = False
        self.first_invalid_reason: str | None = None
        self.truncated = False
        self.rejected_session_count = 0
        self.result_subtype: str | None = None
        self.result_is_error: bool | None = None
        self.error_count = 0
        self.error_categories: set[str] = set()
        self.models: dict[str, set[str]] = {"init": set(), "assistant": set()}
        self.model_unknown = False
        self.tools: dict[str, dict[str, object]] = {}
        self._uuids: set[str] = set()
        self._fingerprints: set[bytes] = set()
        self._init_seen = False
        self._result_seen = False

    def malformed(self, reason: str = "frame_shape") -> None:
        self.invalid = True
        if self.first_invalid_reason is None:
            self.first_invalid_reason = reason if isinstance(reason, str) and reason in INVALID_REASONS else "frame_shape"

    def _error(self, value: object, *, closed: bool = False) -> str:
        if self.error_count >= MAX_ERRORS:
            self.truncated = True
            self.malformed("bounds")
            return "unknown"
        self.error_count += 1
        category = ((value if closed else self._classify_error(value))
                    if isinstance(value, str) and len(value) <= 4096 else "unknown")
        category = category if category in ERROR_CATEGORIES else "unknown"
        self.error_categories.add(category)
        return category

    def _observe_model(self, source: str, value: object) -> None:
        model = _model(value)
        if model is None:
            self.model_unknown = True
        elif len(self.models[source]) < MAX_MODELS or model in self.models[source]:
            self.models[source].add(model)
        else:
            self.truncated = True
            self.malformed("bounds")

    def event(self, event: dict[str, object]) -> None:
        kind, subtype = event.get("type"), event.get("subtype")
        if kind not in ("assistant", "user", "result", "system"):
            return
        if kind == "system" and subtype not in ("init", "api_retry"):
            return
        if self.events >= MAX_EVENTS:
            self.truncated = True
            self.malformed("event_limit")
            return
        self.events += 1
        if self._session is None or event.get("session_id") != self._session:
            self.rejected_session_count += 1
            self.malformed("session")
            return
        if event.get("parent_tool_use_id") is not None:
            self.malformed("nested_frame")
            return
        # UUID is optional on older frames. Content replay checks below apply
        # even without it, or when it changes on an otherwise repeated frame.
        if "uuid" in event:
            key = _tool_key(event["uuid"])
            if key is None or key in self._uuids:
                self.malformed("uuid_shape" if key is None else "uuid_replay")
                return
            self._uuids.add(key)
        if kind == "system" and subtype == "init":
            if self._init_seen or self._result_seen:
                self.malformed("ordering")
                return
            self._init_seen = True
            self._observe_model("init", event.get("model"))
            return
        if not self._init_seen or self._result_seen:
            self.malformed("ordering")
            return
        if kind == "result":
            self._result_seen = True
            self.result_subtype = subtype if isinstance(subtype, str) and subtype in RESULT_SUBTYPES else "unknown"
            flag = event.get("is_error")
            self.result_is_error = flag if type(flag) is bool else None
            if self.result_is_error is None:
                self.malformed("result_flag")
            errors = event.get("errors", [])
            if not isinstance(errors, list):
                self.malformed("error_shape")
                self._error(None)
            else:
                for error in errors[:MAX_ERRORS]:
                    if not isinstance(error, str):
                        self.malformed("error_shape")
                    self._error(error)
                if len(errors) > MAX_ERRORS:
                    self.truncated = True
                    self.malformed("bounds")
            if event.get("is_error") is True and not errors:
                self._error(None)
            return
        if kind == "system":
            error = event.get("error")
            if not isinstance(error, str):
                self.malformed("error_shape")
            category = self._error(error, closed=True)
            # A long review can meet several retries of one category. Each has its own uuid,
            # which the check above found new; a frame without one is compared by content.
            if "uuid" in event:
                return
            # Use only the closed category; distinct unknown native errors are
            # conservatively ambiguous without retaining or hashing their text.
            fingerprint = _frame_fingerprint("system", "api_retry", category)
            if fingerprint is None:
                self.truncated = True
                self.malformed("bounds")
            elif fingerprint in self._fingerprints:
                self.malformed("retry_replay")
            else:
                self._fingerprints.add(fingerprint)
            return
        message = event.get("message")
        if not isinstance(message, dict):
            self.malformed("message_shape")
            return
        if message.get("role") != kind:
            self.malformed("message_shape")
            return
        if kind == "assistant":
            self._observe_model("assistant", message.get("model"))
            if event.get("error") is not None:
                if not isinstance(event["error"], str):
                    self.malformed("error_shape")
                self._error(event["error"], closed=True)
        content = message.get("content")
        fingerprint = _frame_fingerprint(kind, message.get("model") if kind == "assistant" else None, content)
        if fingerprint is None:
            self.truncated = True
            self.malformed("content_limit")
            return
        if fingerprint in self._fingerprints:
            self.malformed("assistant_replay" if kind == "assistant" else "user_replay")
            return
        self._fingerprints.add(fingerprint)
        if kind == "user" and isinstance(content, str):
            return  # Ordinary input is not tool evidence.
        if not isinstance(content, list):
            self.malformed("message_shape")
            return
        if len(content) > MAX_BLOCKS:
            self.truncated = True
            self.malformed("bounds")
            return
        for block in content:
            problem = _block_problem(block, kind)
            if problem is not None:
                self.malformed(problem)
                continue
            block_kind = block.get("type")
            if block_kind == "tool_use" and kind == "assistant":
                key = _tool_key(block.get("id"))
                if key is None or key in self.tools:
                    self.malformed("tool_correlation")
                    continue
                if len(self.tools) >= MAX_TOOLS:
                    self.truncated = True
                    self.malformed("tool_limit")
                    continue
                name = "Read" if block.get("name") == "Read" else "other"
                inputs = block.get("input")
                if not isinstance(inputs, dict) or not isinstance(block.get("name"), str):
                    self.malformed("block_shape")
                path = _path_digest(inputs.get("file_path")) if isinstance(inputs, dict) and name == "Read" else None
                self.tools[key] = {"name": name, "path_sha256": path, "result": "pending"}
            elif block_kind == "tool_result" and kind == "user":
                key = _tool_key(block.get("tool_use_id"))
                tool = self.tools.get(key) if key is not None else None
                if tool is None or tool["result"] != "pending":
                    self.malformed("tool_correlation")
                    continue
                parts = block.get("content")
                if tool["name"] == "Read" and isinstance(parts, list) and any(
                        part["type"] == "tool_reference" for part in parts):
                    self.malformed("result_part")  # a file's content never has this form
                    continue
                error = block.get("is_error", False)
                tool["result"] = "success" if error is False else "error" if error is True else "unknown"
                if error is not False and error is not True:
                    self.malformed("block_shape")
            elif block_kind in ("tool_use", "tool_result"):
                self.malformed("block_shape")

    def completed_tool_steps(self) -> int | None:
        """How many tool calls came back without an error; ``None`` when the stream leaves it
        unproven."""
        if self.invalid:  # also set wherever the bounds cut something off
            return None
        return sum(tool["result"] == "success" for tool in self.tools.values())

    def snapshot(self) -> dict[str, object]:
        init, assistant = self.models["init"], self.models["assistant"]
        if self.invalid:
            status = "unproven"
        elif self.model_unknown or self.requested_model is None:
            status = "unknown"
        elif len(init | assistant) > 1:
            status = "contradictory"
        elif (init | assistant) - {self.requested_model}:
            status = "mismatch"
        elif not init or not assistant:
            status = "missing"
        else:
            status = "match"
        return {
            "schema": "claude-print-observations.v1",
            "valid": not self.invalid, "truncated": self.truncated,
            "first_invalid_reason": self.first_invalid_reason,
            "event_count": self.events, "rejected_session_count": self.rejected_session_count,
            "result_subtype": self.result_subtype,
            "result_is_error": self.result_is_error,
            "error_count": self.error_count, "error_categories": sorted(self.error_categories),
            "requested_model": self.requested_model or "unknown",
            "init_models": sorted(init), "assistant_models": sorted(assistant),
            "model_status": status,
            "tools": [{"tool_use_id_sha256": key, **tool,
                       "read_completed": (status == "match" and tool["name"] == "Read"
                                          and tool["path_sha256"] is not None and tool["result"] == "success")}
                      for key, tool in self.tools.items()],
        }
