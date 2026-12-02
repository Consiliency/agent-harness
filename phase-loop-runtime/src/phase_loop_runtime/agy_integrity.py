"""Admission of qualified provider entry images (Option A Stage 4A G2).

Admits ``agy`` binaries by verified ``seat_qualification_receipt.v1`` result, static
release-qualified digest, or (with explicit admission context and caller ``env``)
locally self-qualified record without requiring wheel membership:

- ``context="seat"`` (or ``check(path, env)`` with ``env`` and no explicit context):
  the seat admission boundary (``agy_qualification.admit_seat``), admitting release
  members, ``locally_qualified`` records, verified ``seat_qualification_receipt.v1``
  results, and seat hold policy.
- ``context="executor"`` / ``context="canary"``: admits verified
  ``seat_qualification_receipt.v1`` results, release-qualified digests, or exact-subject
  ``locally_qualified`` records (with ``env``) WITHOUT wheel membership and WITHOUT
  ``agy_hold`` / LKG substitution (enforcing the newest-version rule).
- ``context="release_only"`` (default when ``env is None`` and no verified receipt is
  provided): release-qualified digests only, consulting no local store.
"""

from contextlib import contextmanager
import os
from pathlib import Path
import shutil
import stat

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


def _admitted_for_seat(path, env, evidence=None):
    """``agy_qualification.admit_seat(first_use=False)`` for a seat, else refuse.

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
        admission = agy_qualification.admit_seat(dict(env), path, first_use=False)
    except (EgressUnavailable, gemini_heartbeat.GeminiQuiescenceError,
            ProviderProcessGroupQuiescenceError, SeatSandboxRefused):
        raise
    except (OSError, ValueError, RuntimeError) as exc:
        # Opt-out, a failed record, an unsafe store, an unreadable image or a seal failure,
        # with no held image: the subject's refusal.
        reason = getattr(exc, "_verdict_reason", None)
        if reason not in agy_qualification.VERDICT_REFUSAL_REASONS:
            reason = "admission_error"
        raise AgyImageUnqualified("agy_image_unqualified", reason=reason) from exc
    if evidence is not None:
        evidence.update(admission.evidence())
    return admission.image


def _lookup_subject_without_hold(image, source: Path, env, *, evidence=None, context: str):
    """Admit an exact-subject ``locally_qualified`` image without hold or LKG fallback.

    Ownership of ``image`` transfers to ``agy_qualification.lookup`` (and is always closed on
    any refusal or subject mismatch). Never substitutes an older held or LKG binary.
    """
    from . import agy_qualification
    from .panel_invoker import ProviderProcessGroupQuiescenceError
    from .sandbox_egress import EgressUnavailable
    from .seat_jail import SeatSandboxRefused

    expected_sha256 = image.sha256
    try:
        admission = agy_qualification.lookup(dict(env), image, str(source), allow_lkg=False)
    except (EgressUnavailable, gemini_heartbeat.GeminiQuiescenceError,
            ProviderProcessGroupQuiescenceError, SeatSandboxRefused):
        raise
    except gemini_heartbeat.AdmissionMiss as exc:
        if exc.image is not None:
            exc.image.close()
        reason = getattr(exc, "_verdict_reason", None)
        if reason not in agy_qualification.VERDICT_REFUSAL_REASONS:
            reason = "no_qualification_record"
        raise AgyImageUnqualified("agy_image_unqualified", reason=reason) from exc
    except (OSError, ValueError, RuntimeError) as exc:
        reason = getattr(exc, "_verdict_reason", None)
        if reason not in agy_qualification.VERDICT_REFUSAL_REASONS:
            reason = "admission_error"
        raise AgyImageUnqualified("agy_image_unqualified", reason=reason) from exc

    if admission.source != "subject" or admission.image.sha256 != expected_sha256:
        admission.image.close()
        raise AgyImageUnqualified("agy_image_unqualified", reason="no_qualification_record")
    if evidence is not None:
        evidence.update(admission.evidence())
        evidence["provider_admission_context"] = context
    return admission.image


def check(path, env=None, *, evidence=None, context=None, qualification_receipt=None):
    """Admit a qualified ``agy`` image from one read into a sealed memfd.

    - ``qualification_receipt`` (verified ``ReceiptVerificationResult``): when supplied,
      authorizes the exact matching ``agy`` binary without wheel membership (failing closed
      on any invalid, revoked, wrong-vendor, or digest-mismatched receipt).
    - ``context="seat"`` (default when ``env is not None`` and ``context is None``): routes
      through ``_admitted_for_seat`` (release member, ``locally_qualified``, or seat hold).
    - ``context in {"executor", "canary"}``: admits verified receipt, release member, or
      (with ``env``) exact-subject ``locally_qualified`` record without hold/LKG fallback.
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

        if resolved_context in {"executor", "canary"} and env is not None:
            handed, image = image, None
            return _lookup_subject_without_hold(
                handed, source, env, evidence=evidence, context=resolved_context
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


def admit_for_seat(path, env, *, evidence=None, qualification_receipt=None):
    """Admission for owned review-seat sites (``context="seat"``)."""
    return check(
        path,
        env,
        evidence=evidence,
        context="seat",
        qualification_receipt=qualification_receipt,
    )


def admit_for_canary(path, env=None, *, evidence=None, qualification_receipt=None):
    """Admission for canary runtime checks (``context="canary"``, never holds)."""
    return check(
        path,
        env,
        evidence=evidence,
        context="canary",
        qualification_receipt=qualification_receipt,
    )


def trusted_command(argv, env, *, qualification_receipt=None):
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
    )
    try:
        return [str(image.path), *argv[1:]]
    finally:
        image.close()


@contextmanager
def admitted_command(argv, env=None, *, qualification_receipt=None):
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
    )
    try:
        yield [f"/proc/self/fd/{image.fd}", *argv[1:]], (image.fd,)
    finally:
        image.close()
