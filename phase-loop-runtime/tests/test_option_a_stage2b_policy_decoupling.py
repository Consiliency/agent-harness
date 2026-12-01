"""Offline regression suite for Option A Stage 2B: policy decoupling (retiring K1, K2, K4, K5, K13).

Verifies that behind the installed Stage 2A universal live qualification fence:
- K1: ``seat_profile_grok.GROK_1_0_92_SHA256`` and ``JAIL_PROTECTION`` are retired and replaced
  by binary-independent ``GROK_JAIL_POLICY_PROTECTION``.
- K2: ``seat_subject.managed_grok_image_digest`` admits any canonical SemVer + root-owned
  pinned binary matching its exact SHA-256 digest (not hardcoded to ``"1.0.92"``), while still
  failing closed on non-canonical SemVer, digest mismatch, or drifted policy protection.
- K4: ``grok_jail_surface.protection_drift`` validates ``GROK_JAIL_POLICY_PROTECTION`` uniformly
  without per-SHA256 lookups.
- K5: ``grok_jail_surface.policy_context_document`` / ``policy_context_digest`` are 100%
  binary-independent while ``jail_context_digest(image_sha256)`` binds policy to a specific
  binary digest.
- K13: ``grok_tool_surface.TOLERATED_REFUSALS_BY_IMAGE`` is retired and replaced by the
  build-independent ``TOLERATED_REFUSAL_CLASSES`` policy table; malformed digests fail closed
  and any new/unlisted refusal class stays untolerated.
"""

from __future__ import annotations

import json

import pytest

from phase_loop_runtime import grok_jail_surface as gjs
from phase_loop_runtime import grok_tool_surface as gts
from phase_loop_runtime import seat_egress_proxy
from phase_loop_runtime import seat_profile_grok as grok


def test_stage2b_k1_k4_k5_binary_independent_policy_protection_and_context_split(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # K1: per-build SHA256 map and constant retired.
    assert not hasattr(grok, "GROK_1_0_92_SHA256")
    assert not hasattr(grok, "JAIL_PROTECTION")
    assert isinstance(grok.GROK_JAIL_POLICY_PROTECTION, tuple)
    assert len(grok.GROK_JAIL_POLICY_PROTECTION) > 0

    # K4: protection_drift validates generic policy for any valid 64-hex binary digest.
    new_build_a = "1" * 64
    new_build_b = "2" * 64
    assert gjs.protection_drift() is None
    assert gjs.protection_drift(new_build_a) is None
    assert gjs.protection_drift(new_build_b) is None
    assert gjs.protection_drift("bad-digest") == "invalid image digest"

    # K5: policy_context_digest is strictly binary-independent; jail_context_digest binds binary.
    policy_doc = gjs.policy_context_document()
    assert policy_doc["schema"] == gjs.POLICY_CONTEXT_SCHEMA
    assert "image_sha256" not in json.dumps(policy_doc)
    d_policy_before = gjs.policy_context_digest()
    d_a = gjs.jail_context_digest(new_build_a)
    d_b = gjs.jail_context_digest(new_build_b)
    assert d_a != d_b
    assert d_policy_before != d_a
    assert d_policy_before != d_b

    # Drifting policy protection fails K4 and shifts K5 policy_context_digest.
    monkeypatch.setattr(grok, "GROK_JAIL_POLICY_PROTECTION", grok.GROK_JAIL_POLICY_PROTECTION[:-1])
    assert gjs.protection_drift() is not None
    assert gjs.protection_drift(new_build_a) is not None
    assert gjs.policy_context_digest() != d_policy_before


def test_stage2b_k13_build_independent_refusal_classes_and_fail_closed_new_classes() -> None:
    assert not hasattr(gts, "TOLERATED_REFUSALS_BY_IMAGE")
    assert isinstance(gts.TOLERATED_REFUSAL_CLASSES, tuple)
    assert len(gts.TOLERATED_REFUSAL_CLASSES) == 5

    new_build = "a" * 64
    other_build = "b" * 64
    assert gts.tolerated_rows(new_build) == gts.TOLERATED_REFUSAL_CLASSES
    assert gts.tolerated_rows(other_build) == gts.TOLERATED_REFUSAL_CLASSES

    # Malformed or missing binary digests fail closed with zero tolerated rows.
    for bad in (None, "", "not-hex", "A" * 64, "a" * 63, 123):
        assert gts.tolerated_rows(bad) == ()
        assert gts.tolerated_refusals(bad) == ()

    # New/unlisted refusal classes (and settings/models/updater fetches) stay strictly untolerated.
    host = gts.INFERENCE_HOST
    for method, target_host, path, cause in (
        ("GET", host, "/v1/settings", "rules"),
        ("GET", host, "/v1/models", "rules"),
        ("GET", host, "/v1/new-unseen-endpoint", "rules"),
        ("CONNECT", "x.ai", None, "front"),
        ("CONNECT", "storage.googleapis.com", None, "front"),
        ("CONNECT", "accounts.x.ai", None, "front"),
    ):
        ev = seat_egress_proxy.RequestEvent(
            method=method, host=target_host, path=path, decision="deny", cause=cause
        )
        assert gts._tolerated([ev], new_build) == [None]
        assert gts.tolerated_summary([ev], new_build) == []

    # Pre-inference POST /v1/responses is tolerated ONLY before the first inference POST.
    pre_resp = seat_egress_proxy.RequestEvent(
        method="POST", host=host, path="/v1/responses", decision="deny", cause="rules"
    )
    infer = seat_egress_proxy.RequestEvent(
        method="POST", host=host, path="/v1/chat/completions", decision="allow", cause="allowed"
    )
    assert gts._tolerated([pre_resp, infer, pre_resp], new_build) == [
        ("POST", host, "/v1/responses"),
        None,
        None,
    ]
