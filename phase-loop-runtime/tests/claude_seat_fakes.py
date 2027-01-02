"""What a jailed Claude seat needs in a test since it runs behind its address list
(SEATS CLAUDENET, agent-harness#1820): a proxy and a certificate for its jail, and a seat home
that holds no login after the run."""
from __future__ import annotations

import contextlib
from pathlib import Path
from types import SimpleNamespace

from phase_loop_runtime import seat_claude_containment, seat_egress_proxy, seat_jail, seat_uid

_LOGIN_FILES = {f".claude/{name}" for name in seat_claude_containment.CLAUDE_CREDENTIAL_FILES}


def without_login(read):
    """``read`` as a fake of ``seat_uid.read_in_h`` whose seat home holds no login."""
    def fake(holder_pid, root, relpath, cap, **kwargs):
        if relpath in _LOGIN_FILES:
            raise seat_uid.SeatObjectMissing(relpath)
        return read(holder_pid, root, relpath, cap, **kwargs)

    return fake


def jail_egress(directory: Path) -> dict[str, object]:
    """The certificate and proxy address that every Claude jail is built with."""
    certificate = Path(directory) / "fixture-egress-ca.pem"
    certificate.write_text("fixture certificate\n", encoding="ascii")
    return {"egress_ca": certificate, "egress_proxy": seat_jail.SEAT_EGRESS_PROXY_URL}


def seat_proxy(directory: Path, **changes) -> SimpleNamespace:
    """A running ``claude`` proxy, as ``_prepare_jailed_claude`` takes it."""
    certificate = Path(directory) / "fixture-proxy-ca.pem"
    certificate.write_text("fixture certificate\n", encoding="ascii")
    return SimpleNamespace(**{
        "proxy_url": seat_jail.SEAT_EGRESS_PROXY_URL, "ca_cert": certificate,
        "allowlist_id": "claude", "allowlist_digest": "a" * 64,
        "private_proxy_token": b"synthetic-proxy-token", **changes})


def stand_in_egress_layer(monkeypatch) -> None:
    """An installed egress layer whose proxy is fake, so a provider-free seat runs the same on
    a host without the layer."""
    monkeypatch.setattr(seat_egress_proxy, "unavailable_code", lambda: None)
    monkeypatch.setattr(seat_egress_proxy, "egress_evidence", lambda _proxy: {})
    monkeypatch.setattr(
        seat_egress_proxy, "start_private_proxy",
        lambda *, allowlist_id, **_kwargs: contextlib.nullcontext(SimpleNamespace(
            socket="fixture", proxy_url=seat_jail.SEAT_EGRESS_PROXY_URL,
            private_proxy_token=b"fixture", allowlist_id=allowlist_id,
            allowlist_digest=seat_egress_proxy.allowlist_ref(allowlist_id).content_digest)))
