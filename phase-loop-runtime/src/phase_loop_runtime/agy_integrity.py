"""Admission of qualified provider entry images (Option A Stage 4A G2).

Admits ``agy`` binaries via a verified ``seat_qualification_receipt.v1`` result, a static
release-qualified digest, or local qualification under the applicable context:

- ``context="seat"`` (or ``check(path, env)`` with ``env`` and no explicit context):
  the seat admission boundary (``agy_qualification.admit_seat``), admitting release
  members, ``locally_qualified`` records, verified ``seat_qualification_receipt.v1``
  results, and seat hold policy.
- ``context="executor"`` / ``context="canary"``: admits verified
  ``seat_qualification_receipt.v1`` results, release-qualified digests, or the exact
  locally qualified subject. These routes can qualify on first use without seat hold.
- ``context="release_only"`` (default when ``env is None`` and no verified receipt is
  provided): release-qualified digests only, consulting no local store.
"""

from contextlib import ExitStack, contextmanager
import http.client
import os
from pathlib import Path
import shutil
import stat
import time

from . import agy_provenance, gemini_heartbeat

_PROVIDER_SEARCH_PATH = os.environ.get("PATH", os.defpath)
ADMISSION_CONTEXTS = frozenset({"seat", "executor", "canary", "release_only"})


class AgyImageUnqualified(RuntimeError):
    def __init__(self, *args: object, reason: str | None = None):
        super().__init__(*args)
        self.reason = reason


def _validate_receipt_for_image(receipt: object, image_sha256: str) -> tuple[bool, str]:
    """Fail-closed validation that a verified receipt authorizes this exact ``agy`` image."""
    from .seat_qualification_receipt import ReceiptVerificationResult

    if not isinstance(receipt, ReceiptVerificationResult):
        return False, "receipt_invalid_type"
    if receipt.valid is not True:
        return False, receipt.reason or "receipt_invalid"
    if receipt.vendor != "agy":
        return False, "receipt_vendor_mismatch"
    if receipt.binary_sha256 != image_sha256:
        return False, "receipt_binary_sha256_mismatch"
    if (
        not isinstance(receipt.qualifier_id, str)
        or not receipt.qualifier_id.strip()
        or not isinstance(receipt.release_version, str)
        or not receipt.release_version.strip()
    ):
        return False, "receipt_metadata_invalid"
    if type(receipt.revocation_sequence) is not int or receipt.revocation_sequence < 1:
        return False, "receipt_revocation_unverified"
    if (
        not isinstance(receipt.surface_digest, str)
        or len(receipt.surface_digest) != 64
        or any(ch not in "0123456789abcdef" for ch in receipt.surface_digest)
    ):
        return False, "receipt_surface_digest_invalid"
    return True, "ok"


def _admitted_for_seat(path, env, evidence=None, *, first_use=False, cancel_event=None,
                       deadline=None, expected_sha256=None):
    """Admit a seat image and map failures to the seat refusal vocabulary.

    What runs is the admitted image's sealed memfd, never the path. A refusal is the typed
    ``agy_image_unqualified``; the help measurement's own typed outcomes keep their type, so
    each reaches its handler: a seat refusal its code (agent-harness#1333 PR1), a quiescence
    failure the leg's quiescence path, a jail refusal its notice (agent-harness#1350
    president). They precede the broad mapping below, so the ``AgyCanaryEvidenceError`` BASE
    (a real memfd seal failure) is still the typed refusal."""
    from . import agy_qualification
    from .panel_invoker import ProviderProcessGroupQuiescenceError
    from .sandbox_egress import EgressUnavailable
    from .seat_jail import SeatSandboxRefused
    try:
        if first_use:
            admission = gemini_heartbeat.admit_owned_subject(
                dict(env), path, cancel_event=cancel_event, deadline=deadline,
            )
        else:
            admission = agy_qualification.admit_seat(dict(env), path, first_use=False)
        if expected_sha256 is not None and admission.image.sha256 != expected_sha256:
            admission.close()
            raise AgyImageUnqualified("agy_image_unqualified", reason="image_changed")
    except agy_qualification.QualificationDeadline as exc:
        raise AgyImageUnqualified("agy_image_unqualified", reason=exc.reason) from exc
    except (AgyImageUnqualified, EgressUnavailable, gemini_heartbeat.GeminiQuiescenceError,
            ProviderProcessGroupQuiescenceError, SeatSandboxRefused):
        raise
    except (OSError, ValueError, RuntimeError) as exc:
        # Opt-out, a failed record, an unsafe store, an unreadable image or a seal failure,
        # with no held image: the subject's refusal.
        reason = getattr(exc, "_verdict_reason", None)
        if reason not in agy_qualification.VERDICT_REFUSAL_REASONS:
            reason = {
                agy_qualification.CANCELLED: "qualification_cancelled",
                agy_qualification.SELF_QUALIFICATION_FAILED: "qualification_failed",
                agy_qualification.SELF_QUALIFICATION_UNAVAILABLE: "first_use_unavailable",
                agy_qualification.STORE_UNSAFE: "store_unsafe",
                agy_provenance.UNVERIFIED: "provenance_unverified",
                agy_provenance.UNAVAILABLE: "provenance_unavailable",
            }.get(str(exc), "admission_error")
        raise AgyImageUnqualified("agy_image_unqualified", reason=reason) from exc
    if evidence is not None:
        evidence.update(admission.evidence())
    return admission.image


class _QualificationCancellation:
    def __init__(self, events, deadline):
        self.events = events
        self.deadline = deadline

    def reason(self):
        if any(event is not None and event.is_set() for event in self.events):
            return "qualification_cancelled"
        if self.deadline is not None and time.monotonic() >= self.deadline:
            return "qualification_deadline_exceeded"
        return None

    def is_set(self):
        return self.reason() is not None

    def connection(self, host, port, *, timeout, **kwargs):
        # Preserve the provenance and attestation trust policy. Limit each socket
        # operation to the remaining launch budget and check cancellation on reconnect.
        if (reason := self.reason()) is not None:
            raise AgyImageUnqualified("agy_image_unqualified", reason=reason)
        if self.deadline is not None:
            timeout = min(timeout, max(0.001, self.deadline - time.monotonic()))
        return http.client.HTTPSConnection(host, port, timeout=timeout, **kwargs)


def _reserve_qualification_starts(stack, item, units):
    from . import seat_window_supply

    ledger = seat_window_supply.active_ledger()
    if ledger is not None:
        ledger.reserve(item, units)
        stack.enter_context(seat_window_supply.item_scope(item, prepaid=units))


def _admit_exact_subject(image, source: Path, *, evidence, context, cancel_event,
                         deadline, lookup_only):
    from . import agy_qualification, seat_window_supply
    from .executable_dependency import ExecutableDependencyError
    from .executable_dependency_startup import refuse_unwired_dependency_route
    from .panel_invoker import (
        ProviderProcessGroupQuiescenceError, _BOARD_CANCEL, _broker_subscription_env,
    )
    from .sandbox_egress import EgressUnavailable
    from .seat_jail import SeatSandboxRefused

    expected_sha256 = image.sha256
    cancel = _QualificationCancellation((cancel_event, _BOARD_CANCEL.get()), deadline)
    with ExitStack() as stack:
        def require_probe_allowed():
            if (reason := cancel.reason()) is not None:
                raise AgyImageUnqualified("agy_image_unqualified", reason=reason)
            refuse_unwired_dependency_route("Gemini executor/canary image admission")

        def require_start_allowed():
            require_probe_allowed()
            if lookup_only:
                raise AgyImageUnqualified("agy_image_unqualified", reason="qualification_requires_preflight")

        def before_help():
            require_probe_allowed()
            _reserve_qualification_starts(stack, "agy_cold_help", 1)

        def before_qualify():
            require_start_allowed()
            _reserve_qualification_starts(stack, "agy_first_use", 3)

        def help_measure(subject, env, profile):
            return agy_qualification.measure_help(
                subject, env, profile, cancel_event=cancel, before_start=before_help,
            )

        try:
            if (reason := cancel.reason()) is not None:
                raise AgyImageUnqualified("agy_image_unqualified", reason=reason)
            env = _broker_subscription_env()
            if context == "canary":
                from .agy_canary_evidence import _account_home
                env["HOME"] = str(_account_home())
            env["PATH"] = os.pathsep.join((str(source.parent), env.get("PATH", os.defpath)))
        except BaseException:
            image.close()
            raise
        try:
            admission = agy_qualification.admit_exact_subject(
                env, image, source, require_start_allowed=require_start_allowed,
                before_start=before_qualify, help_measure=help_measure,
                cancel_event=cancel, transport=agy_provenance._Transport(connection=cancel.connection),
            )
        except (AgyImageUnqualified, ExecutableDependencyError, EgressUnavailable,
                gemini_heartbeat.GeminiQuiescenceError,
                ProviderProcessGroupQuiescenceError, SeatSandboxRefused,
                seat_window_supply.WindowRefused):
            raise
        except (OSError, ValueError, RuntimeError) as exc:
            reason = getattr(exc, "_verdict_reason", None)
            if cancel.is_set():
                reason = cancel.reason()
            elif getattr(exc, "reason", None) in agy_qualification.RETRYABLE_PROVENANCE_REASONS:
                reason = exc.reason
            elif reason not in agy_qualification.VERDICT_REFUSAL_REASONS:
                reason = {
                    agy_qualification.CANCELLED: "qualification_cancelled",
                    agy_qualification.SELF_QUALIFICATION_FAILED: "qualification_failed",
                    agy_qualification.SELF_QUALIFICATION_UNAVAILABLE: "first_use_unavailable",
                    agy_qualification.STORE_UNSAFE: "store_unsafe",
                    agy_provenance.UNVERIFIED: "provenance_unverified",
                    agy_provenance.UNAVAILABLE: "provenance_unavailable",
                }.get(str(exc), "admission_error")
            raise AgyImageUnqualified("agy_image_unqualified", reason=reason) from exc

    if (reason := cancel.reason()) is not None:
        admission.close()
        raise AgyImageUnqualified("agy_image_unqualified", reason=reason)
    if admission.source != "subject" or admission.image.sha256 != expected_sha256:
        admission.image.close()
        raise AgyImageUnqualified("agy_image_unqualified", reason="no_qualification_record")
    if evidence is not None:
        evidence.update(admission.evidence())
        evidence["provider_admission_context"] = context
    return admission.image


def check(path, env=None, *, evidence=None, context=None, qualification_receipt=None,
          cancel_event=None, deadline=None, lookup_only=False):
    """Admit a qualified ``agy`` image from one read into a sealed memfd.

    - ``qualification_receipt`` (verified ``ReceiptVerificationResult``): when supplied,
      authorizes the exact matching ``agy`` binary without wheel membership (failing closed
      on any invalid, revoked, wrong-vendor, or digest-mismatched receipt).
    - ``context="seat"`` (default when ``env is not None`` and ``context is None``): routes
      through ``_admitted_for_seat`` (release member, ``locally_qualified``, or seat hold).
    - ``context in {"executor", "canary"}``: admits verified receipt, release member, or
      exact-subject first-use admission without hold/LKG fallback.
    - ``context="release_only"`` (default when ``env is None`` and no receipt): static
      release-qualified digests only, consulting no local store.
    """
    if context is not None and context not in ADMISSION_CONTEXTS:
        raise ValueError(f"unknown agy admission context: {context!r}")
    resolved_context = (
        context
        if context is not None
        else ("seat" if env is not None else "release_only")
    )
    if resolved_context == "seat" and qualification_receipt is None:
        if env is None:
            raise AgyImageUnqualified("agy_image_unqualified", reason="admission_error")
        return _admitted_for_seat(path, env, evidence)

    descriptor = image = None
    try:
        source = Path(path).resolve(strict=True)
        descriptor = os.open(source, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode) or info.st_size > agy_provenance.MAX_MEMBER_BYTES:
            raise AgyImageUnqualified("agy_image_unqualified", reason="image_unreadable")
        try:
            image = gemini_heartbeat.VerifiedImage.from_fd(descriptor, path=source)
        except gemini_heartbeat.ImageOverBound as exc:
            raise AgyImageUnqualified("agy_image_unqualified", reason="image_unreadable") from exc
        except gemini_heartbeat.AgyCanaryEvidenceError as exc:
            # A memfd seal failure is the typed refusal, as when lookup sealed the bytes.
            raise AgyImageUnqualified("agy_image_unqualified", reason="admission_error") from exc
        except ValueError as exc:
            raise AgyImageUnqualified("agy_image_unqualified", reason="admission_error") from exc
        os.close(descriptor)
        descriptor = None

        if qualification_receipt is not None:
            ok, reason = _validate_receipt_for_image(qualification_receipt, image.sha256)
            if not ok:
                raise AgyImageUnqualified("agy_image_unqualified", reason=reason)
            if evidence is not None:
                evidence.update(
                    provider_admission_class="receipt_qualified",
                    provider_image_sha256=image.sha256,
                    provider_admission_source="subject",
                    provider_admission_context=resolved_context,
                    provider_qualifier_id=qualification_receipt.qualifier_id,
                    provider_release_version=qualification_receipt.release_version,
                )
            admitted, image = image, None
            return admitted

        if image.sha256 in gemini_heartbeat.QUALIFIED_IMAGES:
            if evidence is not None:
                evidence.update(
                    provider_admission_class="release_qualified",
                    provider_image_sha256=image.sha256,
                )
                if context is not None:
                    evidence["provider_admission_context"] = resolved_context
            admitted, image = image, None
            return admitted

        if resolved_context in {"executor", "canary"}:
            handed, image = image, None
            return _admit_exact_subject(
                handed, source, evidence=evidence, context=resolved_context,
                cancel_event=cancel_event, deadline=deadline, lookup_only=lookup_only,
            )

        raise AgyImageUnqualified("agy_image_unqualified", reason="no_qualification_record")
    except AgyImageUnqualified:
        raise
    except (OSError, ValueError) as exc:
        raise AgyImageUnqualified("agy_image_unqualified", reason="image_unreadable") from exc
    finally:
        if image is not None:
            image.close()
        if descriptor is not None:
            os.close(descriptor)


def admit_for_seat(path, env, *, evidence=None, qualification_receipt=None, first_use=False,
                   cancel_event=None, deadline=None, expected_sha256=None):
    """Admission for owned review-seat sites (``context="seat"``)."""
    if qualification_receipt is None:
        if env is None:
            raise AgyImageUnqualified("agy_image_unqualified", reason="admission_error")
        return _admitted_for_seat(
            path, env, evidence, first_use=first_use, cancel_event=cancel_event,
            deadline=deadline, expected_sha256=expected_sha256,
        )
    return check(path, env, evidence=evidence, context="seat",
                 qualification_receipt=qualification_receipt)


def admit_for_canary(path, env=None, *, evidence=None, qualification_receipt=None,
                     cancel_event=None, deadline=None, lookup_only=False):
    """Admission for canary runtime checks (``context="canary"``, never holds)."""
    return check(
        path,
        env,
        evidence=evidence,
        context="canary",
        qualification_receipt=qualification_receipt,
        cancel_event=cancel_event, deadline=deadline, lookup_only=lookup_only,
    )


def trusted_command(argv, env=None, *, qualification_receipt=None, cancel_event=None,
                    deadline=None, lookup_only=False):
    if not argv or Path(argv[0]).name not in {"agy", "gemini"}:
        return argv
    source = shutil.which(argv[0], path=_PROVIDER_SEARCH_PATH)
    if source is None:
        raise AgyImageUnqualified("agy_image_unqualified")
    image = check(
        source,
        env,
        context="executor",
        qualification_receipt=qualification_receipt,
        cancel_event=cancel_event, deadline=deadline, lookup_only=lookup_only,
    )
    try:
        return [str(Path(source).absolute()), *argv[1:]]
    finally:
        image.close()


@contextmanager
def admitted_command(argv, env=None, *, qualification_receipt=None, cancel_event=None,
                     deadline=None, lookup_only=False):
    if not argv or Path(argv[0]).name not in {"agy", "gemini"}:
        yield argv, ()
        return
    source = shutil.which(argv[0], path=_PROVIDER_SEARCH_PATH)
    if source is None:
        raise AgyImageUnqualified("agy_image_unqualified")
    image = check(
        source,
        env,
        context="executor",
        qualification_receipt=qualification_receipt,
        cancel_event=cancel_event, deadline=deadline, lookup_only=lookup_only,
    )
    try:
        yield [f"/proc/self/fd/{image.fd}", *argv[1:]], (image.fd,)
    finally:
        image.close()
