"""Independent local proof stages and content-bound caching."""

from __future__ import annotations

import hashlib
import json
import math
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Callable, Mapping


_MAX_JSON_DEPTH = 128


def _strict_object_pairs(pairs: list[tuple[str, object]]) -> dict[str, object]:
    out: dict[str, object] = {}
    for key, value in pairs:
        if key in out:
            raise ValueError(f"duplicate JSON object key: {key!r}")
        out[key] = value
    return out


def _reject_non_finite_constant(token: str) -> object:
    raise ValueError(f"non-finite JSON constant: {token!r}")


def _finite_float(token: str) -> float:
    value = float(token)
    if not math.isfinite(value):
        raise ValueError(f"non-finite JSON float: {token!r}")
    return value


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


def _loads_strict(raw: bytes | str) -> object:
    text = raw.decode("utf-8") if isinstance(raw, (bytes, bytearray)) else raw
    _check_json_depth(text)
    return json.loads(
        text,
        object_pairs_hook=_strict_object_pairs,
        parse_constant=_reject_non_finite_constant,
        parse_float=_finite_float,
    )

from .producer_manifest import ProducerManifest


@dataclass(frozen=True)
class StageOutcome:
    ok: bool
    value: Any = None
    error: Exception | None = None


class LocalStageCache:
    def __init__(self, root: Path) -> None:
        self.root = root
        self._values: dict[str, Any] = {}

    def get_or_run(
        self,
        stage: str,
        input_digests: tuple[str, ...],
        producer: ProducerManifest,
        runner: Callable[[], Any],
    ) -> Any:
        payload = {
            "stage": stage,
            "input_digests": sorted(input_digests),
            "producer": asdict(producer),
        }
        key = hashlib.sha256(
            json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
        ).hexdigest()
        cache_path = self.root / f"{key}.json"
        if key not in self._values:
            self.root.mkdir(parents=True, exist_ok=True)
            if cache_path.is_file() and not cache_path.is_symlink():
                try:
                    cached = _loads_strict(cache_path.read_text(encoding="utf-8"))
                    if not isinstance(cached, dict):
                        raise ValueError("stage cache entry must be a JSON object")
                    self._values[key] = cached["value"]
                except (OSError, KeyError, ValueError, TypeError):
                    cache_path.unlink(missing_ok=True)
            if key not in self._values:
                value = runner()
                self._values[key] = value
                try:
                    rendered = json.dumps({"key": key, "value": value}, sort_keys=True, allow_nan=False) + "\n"
                except (TypeError, ValueError):
                    return value
                temporary = cache_path.with_suffix(".tmp")
                temporary.write_text(rendered, encoding="utf-8")
                temporary.replace(cache_path)
        return self._values[key]


def run_independent_stages(
    stages: Mapping[str, Callable[[], Any]], *, max_workers: int
) -> dict[str, StageOutcome]:
    outcomes: dict[str, StageOutcome] = {}
    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        futures = {executor.submit(stage): name for name, stage in stages.items()}
        for future in as_completed(futures):
            name = futures[future]
            try:
                outcomes[name] = StageOutcome(ok=True, value=future.result())
            except Exception as exc:
                outcomes[name] = StageOutcome(ok=False, error=exc)
    return outcomes
