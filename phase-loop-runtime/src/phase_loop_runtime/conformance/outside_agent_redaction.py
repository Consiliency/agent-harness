"""Metadata-only guardrails for outside-agent conformance data."""
from __future__ import annotations

import re
from dataclasses import replace
from typing import Any, Iterable, Mapping

from .outside_agent_core import (
    OutsideAgentBlocker,
    OutsideAgentConformanceVerdict,
    OutsideAgentVerdictStatus,
)

_RAW_FIELD_NAMES = frozenset(
    {
        "raw_payload",
        "provider_response",
        "provider_response_body",
        "raw_log",
        "raw_logs",
        "copied_vector_body",
        "vector_body",
    }
)
_SECRET_FIELD_FRAGMENTS = ("api_key", "auth_token", "access_token", "secret")
_SECRET_VALUE_MARKERS = ("BEGIN PRIVATE KEY", "sk-", "xoxb-", "ghp_")
_LOCAL_ENV_FIELD_NAMES = frozenset({"env", "environment", "local_env", "local_env_value"})

# Complete tokens and private keys: the issuer's prefix AND a body of the length and alphabet the
# issuer uses. A prefix alone is not enough: "sk-" ends the word "task-list", and a submission may
# write about keys. Every repetition is bounded, and none is followed by another one that could take
# the same characters, so a search stays linear in the length of a value.
_NOT_IN_A_WORD = r"(?<![A-Za-z0-9])"
_DIGIT = r"(?=[A-Za-z0-9_-]{0,31}[0-9])"
_CAPITAL = r"(?=[A-Za-z0-9_-]{0,19}[A-Z])"
_CREDENTIAL_SHAPES: tuple[re.Pattern[str], ...] = (
    re.compile(_NOT_IN_A_WORD + r"gh[pousr]_" + _CAPITAL + r"[A-Za-z0-9]{36}"),
    re.compile(_NOT_IN_A_WORD + r"github_pat_" + _CAPITAL + r"[A-Za-z0-9_]{60}"),
    re.compile(_NOT_IN_A_WORD + r"glpat-" + _CAPITAL + r"[A-Za-z0-9_-]{20}"),
    re.compile(
        _NOT_IN_A_WORD
        + r"xox[abceoprs]-(?:[0-9]{8,20}-[A-Za-z0-9-]{16}|[0-9]-[A-Za-z0-9]{40})"
    ),
    re.compile(_NOT_IN_A_WORD + r"sk-" + _DIGIT + r"[A-Za-z0-9]{32}"),
    # "sess-" before nothing but lower-case hexadecimal digits is an ordinary session id
    re.compile(
        _NOT_IN_A_WORD
        + r"sess-(?![0-9a-f]{32,64}(?![A-Za-z0-9]))"
        + _DIGIT
        + r"[A-Za-z0-9]{32}"
    ),
    re.compile(
        _NOT_IN_A_WORD
        + r"sk-(?:ant|proj|svcacct|admin)-"
        # a digit near the start, or the fixed part in the middle of an OpenAI key
        + r"(?=[A-Za-z0-9_-]{0,31}[0-9]|[A-Za-z0-9_-]{0,90}T3BlbkFJ)"
        + _CAPITAL
        + r"[A-Za-z0-9_-]{40}"
    ),
    re.compile(_NOT_IN_A_WORD + r"sk-or-v1-[0-9a-f]{64}"),
    re.compile(_NOT_IN_A_WORD + r"[sr]k_live_" + _CAPITAL + r"[A-Za-z0-9]{24}"),
    re.compile(_NOT_IN_A_WORD + r"xai-" + _CAPITAL + r"[A-Za-z0-9]{40}"),
    re.compile(_NOT_IN_A_WORD + r"hf_" + _CAPITAL + r"[A-Za-z0-9]{34}"),
    re.compile(_NOT_IN_A_WORD + r"(?:AKIA|ASIA)[A-Z0-9]{16}(?![A-Za-z0-9])"),
    re.compile(_NOT_IN_A_WORD + r"AIza" + _CAPITAL + r"[A-Za-z0-9_-]{35}"),
    # a service account's token has a second part: "ya29.c."
    re.compile(_NOT_IN_A_WORD + r"ya29\.(?:[a-z]{1,2}\.)?" + _CAPITAL + r"[A-Za-z0-9_-]{40}"),
    re.compile(r"(?<![\w/.:])1//0[A-Za-z0-9_-]{40}"),
    # a signed web token: two JSON objects in base64url and a signature
    re.compile(
        _NOT_IN_A_WORD
        + r"eyJ[A-Za-z0-9_-]{10,1024}\.eyJ[A-Za-z0-9_-]{10,16384}\.[A-Za-z0-9_-]{20}"
    ),
)
# The parts of a PEM or PGP private key, see `_holds_a_private_key`.
_KEY_HEADER = re.compile(r"-----BEGIN [A-Z0-9 ]{0,40}PRIVATE KEY(?: BLOCK)?-----")
_KEY_GAP = re.compile(r"(?:\s|\\[nr])+")
_KEY_ATTRIBUTE = re.compile(r"[A-Za-z][A-Za-z-]{1,30}: [^\r\n\\]{0,200}")
_KEY_MATERIAL = re.compile(r"[A-Za-z0-9+/]{40}")
_KEY_MATERIAL_IN_A_LINE = re.compile(r"\s[A-Za-z0-9+/]{40}")


def assert_outside_agent_metadata_only(value: Any) -> tuple[OutsideAgentBlocker, ...]:
    blockers: list[OutsideAgentBlocker] = []
    _walk_metadata(value, "$", blockers)
    return tuple(blockers)


def outside_agent_credential_blockers(
    value: Any, pointer: str = ""
) -> tuple[OutsideAgentBlocker, ...]:
    """One blocker for every text of a submission that holds a token or a private key.

    The blocker names the field, never the value.
    """
    if isinstance(value, Mapping):
        items: Iterable[tuple[Any, Any]] = value.items()
    elif isinstance(value, (list, tuple)):
        items = enumerate(value)
    elif isinstance(value, str) and holds_a_credential(value):
        return (
            OutsideAgentBlocker(
                "secret_like_value_present",
                "outside-agent submission contains a token or a private key",
                ref=pointer,
            ),
        )
    else:
        return ()
    return tuple(
        blocker
        for key, child in items
        for blocker in outside_agent_credential_blockers(child, f"{pointer}/{key}")
    )


def holds_a_credential(text: str) -> bool:
    return any(shape.search(text) for shape in _CREDENTIAL_SHAPES) or _holds_a_private_key(text)


def _holds_a_private_key(text: str) -> bool:
    """The header line of a private key, at most five attribute lines, then key material.

    Lines may be indented, and a line break may be written as an escape or have become a blank.
    The parts are matched one after another: a single pattern would try every way to divide a
    text such as "ab: ab: ab: " between them.
    """
    for header in _KEY_HEADER.finditer(text):
        place = header.end()
        for _ in range(6):
            gap = _KEY_GAP.match(text, place)
            if gap is None:
                break
            if _KEY_MATERIAL.match(text, gap.end()):
                return True
            attribute = _KEY_ATTRIBUTE.match(text, gap.end())
            if attribute is None:
                break
            place = attribute.end()
            if _KEY_MATERIAL_IN_A_LINE.search(text, attribute.start(), place):
                return True
    return False


def sanitize_outside_agent_verdict(
    verdict: OutsideAgentConformanceVerdict,
) -> OutsideAgentConformanceVerdict:
    blockers = verdict.blockers + assert_outside_agent_metadata_only(
        {
            "input_digest": verdict.input_digest,
            "provenance_refs": verdict.provenance_refs,
            "evidence_refs": [
                {"ref": ref.ref, "digest": ref.digest, "kind": ref.kind}
                for ref in verdict.evidence_refs
            ],
            "metadata": dict(verdict.metadata),
        }
    )
    status = (
        OutsideAgentVerdictStatus.BLOCKED
        if blockers
        else verdict.status
    )
    return replace(verdict, blockers=blockers, status=status)


def redact_outside_agent_serialized_payload(value: Any) -> Any:
    """Apply the final metadata-only scalar gate to a constructed payload.

    Builders choose the closed output shape; this independent final pass rejects
    raw-field names and replaces secret-shaped scalar values before bytes reach
    either CLI sink.
    """
    if isinstance(value, Mapping):
        rendered: dict[str, Any] = {}
        for key, child in value.items():
            key_text = str(key)
            if key_text.lower() in _RAW_FIELD_NAMES or any(
                fragment in key_text.lower() for fragment in _SECRET_FIELD_FRAGMENTS
            ):
                raise ValueError("outside-agent serialized payload contains a raw field")
            rendered[key_text] = redact_outside_agent_serialized_payload(child)
        return rendered
    if isinstance(value, list):
        return [redact_outside_agent_serialized_payload(item) for item in value]
    if isinstance(value, tuple):
        return [redact_outside_agent_serialized_payload(item) for item in value]
    if isinstance(value, str) and (
        any(marker in value for marker in _SECRET_VALUE_MARKERS) or holds_a_credential(value)
    ):
        return "[redacted]"
    return value


def _walk_metadata(value: Any, path: str, blockers: list[OutsideAgentBlocker]) -> None:
    if isinstance(value, Mapping):
        for key, child in value.items():
            key_text = str(key)
            child_path = f"{path}.{key_text}"
            _check_key(key_text, child_path, blockers)
            if key_text in _LOCAL_ENV_FIELD_NAMES and isinstance(child, Mapping):
                blockers.append(
                    OutsideAgentBlocker(
                        "local_env_value_present",
                        "outside-agent metadata must not contain local environment values",
                        ref=child_path,
                    )
                )
            _walk_metadata(child, child_path, blockers)
        return

    if isinstance(value, str):
        upper_value = value.upper()
        if any(marker in value for marker in _SECRET_VALUE_MARKERS):
            blockers.append(
                OutsideAgentBlocker(
                    "secret_like_value_present",
                    "outside-agent metadata contains a secret-shaped value",
                    ref=path,
                )
            )
        if "TRACEBACK" in upper_value or "\nDEBUG " in upper_value:
            blockers.append(
                OutsideAgentBlocker(
                    "raw_log_present",
                    "outside-agent metadata contains raw log content",
                    ref=path,
                )
            )
        return

    if isinstance(value, Iterable) and not isinstance(value, (bytes, bytearray)):
        for index, child in enumerate(value):
            _walk_metadata(child, f"{path}.{index}", blockers)


def _check_key(key: str, path: str, blockers: list[OutsideAgentBlocker]) -> None:
    normalized = key.lower()
    if normalized in _RAW_FIELD_NAMES:
        code = "raw_log_present" if "log" in normalized else "raw_payload_present"
        blockers.append(
            OutsideAgentBlocker(
                code,
                "outside-agent metadata contains raw payload content",
                ref=path,
            )
        )
    if any(fragment in normalized for fragment in _SECRET_FIELD_FRAGMENTS):
        blockers.append(
            OutsideAgentBlocker(
                "secret_like_value_present",
                "outside-agent metadata contains a secret-shaped field",
                ref=path,
            )
        )


__all__ = [
    "assert_outside_agent_metadata_only",
    "holds_a_credential",
    "outside_agent_credential_blockers",
    "redact_outside_agent_serialized_payload",
    "sanitize_outside_agent_verdict",
]
