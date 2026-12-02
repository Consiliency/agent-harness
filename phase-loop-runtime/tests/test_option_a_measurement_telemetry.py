"""Tests for Option A Stage 2D pre-activation measurement telemetry (Section 7.1):

1. Passive read-only Grok sign-in token-lifetime metadata logging
   (``grok_token_telemetry.py`` — zero secret bytes, deduplicated ``0600`` JSONL,
   explicit separation of single-sample remaining time vs. true refresh transitions).
2. Verifiable per-start HTTP POST accounting on unbudgeted board-route egress proxies
   (``seat_egress_proxy.py`` + ``seat_egress/proxy.mjs`` — end-of-stream marker
   attestation, explicit ``incomplete`` flagging after interruption/kill/truncation,
   and multi-start aggregation).
"""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
from types import SimpleNamespace

import pytest

from phase_loop_runtime import grok_token_telemetry as gtt
from phase_loop_runtime import seat_egress_proxy as sep
from phase_loop_runtime import seat_grok_credential as sgc

BEARER_SECRET = "grok-session-super-secret-bearer-value-999999"
AGENT_SECRET = "agent-uuid-private-identifier-888888"


def _write_grok_store(
    store_dir: Path,
    *,
    expires_at: object,
    bearer: str = BEARER_SECRET,
    agent_id: str = AGENT_SECRET,
    auth_mode: int = 0o600,
    mtime_epoch_s: int | None = None,
) -> Path:
    store_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(store_dir, 0o700)
    auth_path = store_dir / sgc.AUTH_FILE_NAME
    payload = {sgc.SIGN_IN_SCOPE: {"key": bearer, "expires_at": expires_at}}
    auth_path.write_text(json.dumps(payload), encoding="utf-8")
    os.chmod(auth_path, auth_mode)
    if mtime_epoch_s is not None:
        os.utime(auth_path, (mtime_epoch_s, mtime_epoch_s))
    agent_path = store_dir / sgc.AGENT_ID_FILE_NAME
    agent_path.write_text(agent_id, encoding="utf-8")
    os.chmod(agent_path, 0o600)
    return auth_path


def test_passive_token_telemetry_logs_zero_secrets_deduplicates_and_measures_refresh_only(
    tmp_path: Path,
) -> None:
    store = tmp_path / ".grok"
    log_path = tmp_path / "state" / "grok_token_observations.jsonl"

    # 1. Missing store logs status="missing" cleanly.
    t0 = datetime(2026, 12, 1, 10, 0, 0, tzinfo=timezone.utc)
    obs_missing = gtt.observe_grok_token_metadata(store_dir=store, log_path=log_path, now=t0)
    assert obs_missing.status == "missing"
    assert obs_missing.expires_at is None

    # 2. Valid store writes non-secret metadata only; repeated reads deduplicate.
    t1 = datetime(2026, 12, 1, 11, 0, 0, tzinfo=timezone.utc)
    t1_epoch = int(t1.timestamp())
    exp1 = t1_epoch + 7200  # 2h remaining (NOT a measured lifetime yet)
    _write_grok_store(store, expires_at=exp1, mtime_epoch_s=t1_epoch - 3600)

    obs1 = gtt.observe_grok_token_metadata(store_dir=store, log_path=log_path, now=t1)
    assert obs1.status == "valid"
    assert obs1.expires_at == exp1
    assert obs1.remaining_s == 7200
    assert obs1.principal_id_sha256 == hashlib.sha256(AGENT_SECRET.encode("utf-8")).hexdigest()

    # Duplicate read at a later time with unchanged auth.json does NOT append another line.
    t1_dup = datetime(2026, 12, 1, 11, 5, 0, tzinfo=timezone.utc)
    gtt.observe_grok_token_metadata(store_dir=store, log_path=log_path, now=t1_dup)
    records = gtt.load_token_observations(log_path)
    assert len(records) == 2  # missing + valid (deduped)

    # Zero secret bytes anywhere in log file!
    raw_log = log_path.read_text(encoding="utf-8")
    assert BEARER_SECRET not in raw_log
    assert AGENT_SECRET not in raw_log
    assert (os.lstat(log_path).st_mode & 0o077) == 0

    # Single valid expiry MUST report measured=False (single_sample_remaining_time_only).
    single_summary = gtt.summarize_token_lifetime_observations(records)
    assert single_summary.measured is False
    assert single_summary.reason == "single_sample_remaining_time_only"
    assert single_summary.refresh_transitions == 0
    assert single_summary.latest_expires_at == exp1

    # 3. Simulated owner sign-in/refresh event advancing expires_at & auth.json mtime -> measured!
    t2 = datetime(2026, 12, 1, 12, 30, 0, tzinfo=timezone.utc)
    t2_epoch = int(t2.timestamp())
    refresh_mtime = t2_epoch - 60  # refreshed 60s before observation
    exp2 = refresh_mtime + 86400  # true 24h lifetime from refresh mtime
    _write_grok_store(store, expires_at=exp2, mtime_epoch_s=refresh_mtime)

    obs2 = gtt.observe_grok_token_metadata(store_dir=store, log_path=log_path, now=t2)
    assert obs2.status == "valid" and obs2.expires_at == exp2
    records_after = gtt.load_token_observations(log_path)
    assert len(records_after) == 3

    measured_summary = gtt.summarize_token_lifetime_observations(records_after)
    assert measured_summary.measured is True
    assert measured_summary.reason == "refresh_transition_measured"
    assert measured_summary.refresh_transitions == 1
    assert measured_summary.min_lifetime_s == 86400
    assert measured_summary.max_lifetime_s == 86400
    assert measured_summary.unbounded_refresh_transitions == 0

    # 3b. Advancing expiry WITHOUT a bounded auth_mtime_ns (e.g. missing mtime or mtime outside
    # [prev_obs, obs], like a 24h token first seen 23h after refresh) MUST NOT claim measured=True.
    unbounded_records = [
        {
            "schema": gtt.GROK_TOKEN_OBSERVATION_SCHEMA,
            "observed_at": "2026-12-01T10:00:00Z",
            "expires_at": int(datetime(2026, 12, 1, 11, 0, 0, tzinfo=timezone.utc).timestamp()),
            "auth_mtime_ns": int(datetime(2026, 12, 1, 9, 0, 0, tzinfo=timezone.utc).timestamp()) * 1_000_000_000,
            "auth_inode": 1,
            "principal_id_sha256": None,
            "status": "valid",
        },
        {
            "schema": gtt.GROK_TOKEN_OBSERVATION_SCHEMA,
            "observed_at": "2026-12-02T09:00:00Z",  # 23h after an unbounded refresh
            "expires_at": int(datetime(2026, 12, 2, 10, 0, 0, tzinfo=timezone.utc).timestamp()),  # 1h remaining
            "auth_mtime_ns": None,
            "auth_inode": 2,
            "principal_id_sha256": None,
            "status": "valid",
        },
    ]
    unbounded_summary = gtt.summarize_token_lifetime_observations(unbounded_records)
    assert unbounded_summary.measured is False
    assert unbounded_summary.reason == "unbounded_refresh_transition_only"
    assert unbounded_summary.refresh_transitions == 0
    assert unbounded_summary.measured_lifetimes_s == ()
    assert unbounded_summary.unbounded_refresh_transitions == 1
    assert unbounded_summary.unbounded_remaining_times_s == (3600,)

    # Out-of-interval auth_mtime_ns (before prev_obs) also stays unbounded.
    out_of_window_records = [
        unbounded_records[0],
        {
            **unbounded_records[1],
            "auth_mtime_ns": int(datetime(2026, 12, 1, 9, 30, 0, tzinfo=timezone.utc).timestamp()) * 1_000_000_000,
        },
    ]
    out_of_window_summary = gtt.summarize_token_lifetime_observations(out_of_window_records)
    assert out_of_window_summary.measured is False
    assert out_of_window_summary.reason == "unbounded_refresh_transition_only"
    assert out_of_window_summary.unbounded_refresh_transitions == 1

    # 4. Unsafe permissions (0644) and symlinks fail closed as status="unsafe" / OSError.
    os.chmod(store / sgc.AUTH_FILE_NAME, 0o644)
    obs_unsafe = gtt.observe_grok_token_metadata(store_dir=store, log_path=log_path, now=t2)
    assert obs_unsafe.status == "unsafe"

    symlink_log = tmp_path / "symlink.jsonl"
    symlink_log.symlink_to(log_path)
    os.chmod(store / sgc.AUTH_FILE_NAME, 0o600)
    with pytest.raises(OSError, match="regular non-symlink"):
        gtt.observe_grok_token_metadata(store_dir=store, log_path=symlink_log, now=t2)


def _fake_proxy(
    *,
    request_budget: int | None = None,
    request_accounting: bool = False,
    rules: tuple[dict[str, object], ...] = (
        {"method": "POST", "host": "api.x.ai", "port": 443, "path": "/v1/chat/completions"},
        {"method": "GET", "host": "api.x.ai", "port": 443, "path": "/v1/models"},
    ),
) -> sep.SeatEgressProxy:
    return sep.SeatEgressProxy(
        socket="/tmp/fake.sock",
        proxy_url="http://127.0.0.1:18080",
        ca_cert=Path("/tmp/fake-ca.pem"),
        ca_sha256="a" * 64,
        inner_sni_check=True,
        process=SimpleNamespace(poll=lambda: 0, returncode=0),  # type: ignore[arg-type]
        allowlist_id="grok-review",
        allowlist_digest="b" * 64,
        allowlist_sha256="c" * 64,
        _rules=rules,
        request_budget=request_budget,
        request_accounting=request_accounting,
    )


def test_board_route_http_post_accounting_verifies_complete_and_flags_incomplete() -> None:
    # 1. Legacy unbudgeted proxy (request_accounting=False) remains reason="unbudgeted" and incomplete.
    legacy = _fake_proxy(request_budget=None, request_accounting=False)
    legacy._eof = True
    legacy._exited = True
    legacy._returncode = 0
    assert sep.completion(legacy).reason == "unbudgeted"
    legacy_acc = sep.board_post_accounting(legacy)
    assert legacy_acc.complete is False and legacy_acc.incomplete is True and legacy_acc.reason == "unbudgeted"

    # 2. Board-route accounted proxy (request_budget=None, request_accounting=True):
    #    clean shutdown with matching end marker proves exact allowed POST count.
    acct = _fake_proxy(request_budget=None, request_accounting=True)
    for line in (
        '{"event":"request","method":"GET","host":"api.x.ai","path":"/v1/models","decision":"allow"}\n',
        '{"event":"request","method":"POST","host":"api.x.ai","path":"/v1/chat/completions","decision":"allow"}\n',
        '{"event":"request","method":"POST","host":"api.x.ai","path":"/v1/chat/completions","decision":"deny"}\n',
        '{"event":"request","method":"POST","host":"api.x.ai","path":"/v1/chat/completions","decision":"allow"}\n',
        '{"event":"end","requests":4,"counted":2,"budget":null}\n',
    ):
        sep._accept(acct, line)
    acct._eof = True
    acct._exited = True
    acct._returncode = 0
    comp = sep.completion(acct)
    assert comp.complete is True and comp.reason == "complete"
    assert comp.requests == 4 and comp.counted == 2 and comp.budget is None
    acc_ok = sep.board_post_accounting(acct)
    assert acc_ok.complete is True and acc_ok.incomplete is False
    assert acc_ok.requests == 4 and acc_ok.allowed_posts == 2

    # 3. Interrupted / killed / missing end marker / truncated frame / count mismatch -> incomplete!
    for case, mutate in (
        ("killed", lambda p: setattr(p, "_killed", True)),
        ("exit_status", lambda p: setattr(p, "_returncode", 137)),
        ("no_end_marker", lambda p: setattr(p, "_end", None)),
        ("count_mismatch", lambda p: p._end.update({"counted": 0})),
        ("not_final", lambda p: setattr(p, "_exited", False)),
    ):
        broken = _fake_proxy(request_budget=None, request_accounting=True)
        sep._accept(
            broken,
            '{"event":"request","method":"POST","host":"api.x.ai","path":"/v1/chat/completions","decision":"allow"}\n',
        )
        sep._accept(broken, '{"event":"end","requests":1,"counted":1,"budget":null}\n')
        broken._eof = True
        broken._exited = True
        broken._returncode = 0
        mutate(broken)
        broken_acc = sep.board_post_accounting(broken)
        assert broken_acc.complete is False and broken_acc.incomplete is True, case
        assert broken_acc.reason == case, (case, broken_acc.reason)

    # Unterminated final frame without trailing newline sets protocol_error -> incomplete!
    trunc = _fake_proxy(request_budget=None, request_accounting=True)
    sep._accept(trunc, '{"event":"end","requests":0,"counted":0,"budget":null}')
    trunc._eof = True
    trunc._exited = True
    trunc._returncode = 0
    trunc_acc = sep.board_post_accounting(trunc)
    assert trunc_acc.complete is False and trunc_acc.incomplete is True
    assert trunc_acc.reason == "protocol_error"

    # 4. Multi-start board aggregation: all complete -> status="complete"; any interrupted -> "incomplete".
    agg_ok = sep.summarize_board_post_observations([acc_ok, acc_ok])
    assert agg_ok["status"] == "complete"
    assert agg_ok["complete"] is True and agg_ok["incomplete"] is False
    assert agg_ok["observed_requests"] == 8 and agg_ok["observed_allowed_posts"] == 4

    agg_partial = sep.summarize_board_post_observations([acc_ok, trunc_acc])
    assert agg_partial["status"] == "incomplete"
    assert agg_partial["complete"] is False and agg_partial["incomplete"] is True
    assert agg_partial["complete_starts"] == 1 and agg_partial["incomplete_starts"] == 1
    assert agg_partial["incomplete_reasons"] == ["protocol_error"]


@pytest.mark.skipif(shutil.which("node") is None, reason="node binary unavailable")
def test_proxy_mjs_request_accounting_attests_and_emits_end_marker(tmp_path: Path) -> None:
    """Real proxy.mjs over a stand-in srt module attests request_accounting=true and emits
    the exact unbudgeted end-of-stream marker on orderly stdin close."""
    fake_srt = tmp_path / "fake-srt.mjs"
    fake_srt.write_text(
        "let filterFn = null;\n"
        "export const SandboxManager = {\n"
        "  async initialize(opts) {\n"
        "    filterFn = opts.network.filterRequest;\n"
        "    // Drive 1 allowed GET, 2 allowed POSTs, and 1 denied POST before ready.\n"
        "    await filterFn(new Request('https://api.x.ai/v1/models', { method: 'GET' }));\n"
        "    await filterFn(new Request('https://api.x.ai/v1/chat/completions', { method: 'POST' }));\n"
        "    await filterFn(new Request('https://api.x.ai/v1/chat/completions', { method: 'POST' }));\n"
        "    await filterFn(new Request('https://api.x.ai/v1/forbidden', { method: 'POST' }));\n"
        "  },\n"
        "  getMitmCA() { return { secureContexts: new Map() }; },\n"
        "  getLinuxHttpSocketPath() { return '/tmp/fake-srt.sock'; },\n"
        "  getProxyAuthToken() { return 'fake-token-12345678'; },\n"
        "  async reset() {},\n"
        "};\n",
        encoding="utf-8",
    )
    cfg = tmp_path / "proxy.json"
    cfg.write_text(
        json.dumps(
            {
                "allow": [
                    {"method": "POST", "host": "api.x.ai", "port": 443, "path": "/v1/chat/completions"},
                    {"method": "GET", "host": "api.x.ai", "port": 443, "path": "/v1/models"},
                ],
                "ca_cert": str(tmp_path / "ca.pem"),
                "ca_key": str(tmp_path / "ca.key"),
                "inner_sni_check": True,
                "request_accounting": True,
            }
        ),
        encoding="utf-8",
    )
    proxy_script = sep._data_path("proxy.mjs")
    proc = subprocess.run(
        [shutil.which("node"), str(proxy_script), str(fake_srt), str(cfg)],
        input="",
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    lines = [json.loads(line) for line in proc.stdout.splitlines() if line.strip()]
    ready = next(item for item in lines if "socket" in item)
    assert ready["request_accounting"] is True
    assert "request_budget" not in ready
    end_marker = lines[-1]
    assert end_marker == {"event": "end", "requests": 4, "counted": 2, "budget": None}


def test_grok_token_telemetry_hardening_fcntl_symlink_parent_uid_secrets_and_exp_bounds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 1. Missing fcntl fails closed BEFORE creating directories or lock files.
    uncreated_dir = tmp_path / "never-created"
    log_file = uncreated_dir / "obs.jsonl"
    monkeypatch.setattr(gtt, "fcntl", None)
    with pytest.raises(OSError, match="fcntl.flock"):
        gtt._append_observation_dedup(log_file, {"schema": gtt.GROK_TOKEN_OBSERVATION_SCHEMA, "status": "missing"})
    assert not uncreated_dir.exists()
    monkeypatch.undo()

    # 2. Symlink parent directory fails closed before mkdir/chmod.
    real_dir = tmp_path / "real-parent"
    real_dir.mkdir(mode=0o700)
    sym_parent = tmp_path / "sym-parent"
    sym_parent.symlink_to(real_dir)
    with pytest.raises(OSError, match="parent must not be a symlink"):
        gtt._append_observation_dedup(
            sym_parent / "obs.jsonl",
            {"schema": gtt.GROK_TOKEN_OBSERVATION_SCHEMA, "status": "missing"},
        )

    # 3. load_token_observations rejects foreign UID, forbidden secret keys, and boolean integer fields.
    obs_path = tmp_path / "valid.jsonl"
    base_rec = {
        "schema": gtt.GROK_TOKEN_OBSERVATION_SCHEMA,
        "observed_at": "2026-12-01T12:00:00Z",
        "expires_at": 1_800_000_000,
        "auth_mtime_ns": 1_799_999_000_000_000_000,
        "auth_inode": 42,
        "principal_id_sha256": None,
        "status": "valid",
    }
    obs_path.write_text(json.dumps(base_rec) + "\n", encoding="utf-8")
    obs_path.chmod(0o600)
    monkeypatch.setattr(os, "getuid", lambda: os.lstat(obs_path).st_uid + 1)
    with pytest.raises(ValueError, match="owned by current user"):
        gtt.load_token_observations(obs_path)
    monkeypatch.undo()

    obs_path.write_text(json.dumps({**base_rec, "access_token": "xai-leak"}) + "\n", encoding="utf-8")
    with pytest.raises(ValueError, match="secret fields"):
        gtt.load_token_observations(obs_path)

    obs_path.write_text(json.dumps({**base_rec, "expires_at": True}) + "\n", encoding="utf-8")
    with pytest.raises(ValueError, match="invalid observation expires_at"):
        gtt.load_token_observations(obs_path)

    # 4. summarize_token_lifetime_observations rejects non-mapping items and ignores non-positive expires_at.
    with pytest.raises(ValueError, match="must be a mapping"):
        gtt.summarize_token_lifetime_observations(["not-a-mapping"])  # type: ignore[list-item]

    summary = gtt.summarize_token_lifetime_observations(
        [
            {**base_rec, "observed_at": "2026-12-01T12:00:00Z", "expires_at": -10},
            {**base_rec, "observed_at": "2026-12-01T13:00:00Z", "expires_at": 0},
        ]
    )
    assert summary.measured is False
    assert summary.reason == "no_valid_expiry_observed"
    assert summary.latest_expires_at is None


def test_grok_token_telemetry_strict_json_bounded_read_and_non_regular_refusal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    obs_path = tmp_path / "strict.jsonl"
    obs_path.write_text(
        '{"schema":"grok_token_observation.v1","status":"valid","expires_at":NaN}\n',
        encoding="utf-8",
    )
    obs_path.chmod(0o600)
    with pytest.raises(ValueError, match="corrupt observation record"):
        gtt.load_token_observations(obs_path)

    obs_path.write_text(
        '{"schema":"grok_token_observation.v1","status":"valid","status":"expired"}\n',
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="corrupt observation record"):
        gtt.load_token_observations(obs_path)

    obs_path.write_bytes(b"\xff\xfe\xfd\n")
    with pytest.raises(ValueError, match="not valid UTF-8"):
        gtt.load_token_observations(obs_path)

    obs_path.write_text('{"schema":"grok_token_observation.v1","status":"missing"}\n' * 10, encoding="utf-8")
    monkeypatch.setattr(gtt, "_MAX_OBSERVATIONS_LOG_BYTES", 64)
    with pytest.raises(ValueError, match="exceeds 64 bytes"):
        gtt.load_token_observations(obs_path)
    monkeypatch.undo()

    if hasattr(os, "mkfifo"):
        fifo_path = tmp_path / "fifo.jsonl"
        os.mkfifo(fifo_path, 0o600)
        with pytest.raises(ValueError, match="regular non-symlink"):
            gtt.load_token_observations(fifo_path)

    with pytest.raises(ValueError):
        gtt._append_observation_dedup(
            tmp_path / "nan_write.jsonl",
            {"schema": gtt.GROK_TOKEN_OBSERVATION_SCHEMA, "status": "valid", "remaining_s": float("nan")},
        )
