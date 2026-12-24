"""Codex jail profile enabled by the recorded OD-4 acceptance."""

from pathlib import Path
import subprocess
import time
from types import MappingProxyType

from .seat_codex_cli_shape import JAILED_CODEX_DISABLED_FEATURES
from .seat_route_contract import (
    ArgvInputs, ConfigSurface, ContainmentEvidence, CredentialDelivery, JailProfile,
    Precondition, WindowRows,
)

CODEX_TREE_ROWS = (
    *((path, "provider_overrides") for path in (
        "AGENTS.md", "AGENTS.override.md", ".codex/rules/default.rules",
        ".codex/skills/s/SKILL.md", ".agents/skills/s/SKILL.md")),
    (".codex/config.toml", "project_settings"),
    (".codex/hooks.json", "hooks"), (".mcp.json", "mcp_servers"),
)
CODEX_PLANTED_PATHS = tuple(path for path, _role in CODEX_TREE_ROWS)
CODEX_WINDOW_ROWS = WindowRows(
    "canonical_codex", "codex_route", "jailed",
    (("tree", "/seat/tree", "reviewed-tree"),
     ("workdir", "/seat/home/workspace", "seat-home/workspace"),
     ("home", "/seat/home", "seat-home"),
     ("provider_config", "/seat/home/.codex", "seat-home/.codex")), CODEX_TREE_ROWS,
)


def jailed_codex_command(inputs: ArgvInputs) -> tuple[str, ...]:
    from .seat_codex_runtime import CODEX_RUNTIME_ROOT
    from .advisor_board.harness_mapping import render_seat_invocation
    return (
        f"{CODEX_RUNTIME_ROOT}/bin/codex",
        *(arg for feature in JAILED_CODEX_DISABLED_FEATURES for arg in ("--disable", feature)),
        "exec", "--ignore-user-config", "--ignore-rules", "--ephemeral", "--json",
        "--cd", "/seat/home/workspace", "--skip-git-repo-check",
        "--sandbox", "danger-full-access", "-c", 'approval_policy="never"',
        "-c", 'cli_auth_credentials_store="file"',
        *(("--model", inputs.model) if inputs.model else ()),
        *render_seat_invocation("codex", inputs.model or "", inputs.effort or "high").effort_args,
        "--output-last-message", inputs.output_path or "/seat/out/panel-codex.txt", "-",
    )


def _runtime_sources(provider):
    from .seat_codex_runtime import CODEX_RUNTIME_FILES
    root = "<runtime>" if provider == "<provider>" else str(Path(provider).parent.parent)
    return tuple(provider if path == "bin/codex" else f"{root}/{path}"
                 for path in CODEX_RUNTIME_FILES)


def _binds(paths):
    from .seat_codex_runtime import CODEX_RUNTIME_ROOT, CODEX_RUNTIME_FILES, CodexRuntime, runtime_binds
    if paths.egress_ca is None:
        from .seat_jail import SeatSandboxRefused, refused
        raise SeatSandboxRefused(refused("jail_build"))
    # Explicit traversable parents for the runtime's file mounts.
    directories = ("/run", "/run/phase-loop-seat", CODEX_RUNTIME_ROOT,
                   f"{CODEX_RUNTIME_ROOT}/bin", f"{CODEX_RUNTIME_ROOT}/codex-path")
    runtime = CodexRuntime(Path(paths.provider).parent.parent,
                           tuple(zip(CODEX_RUNTIME_FILES, _runtime_sources(paths.provider))))
    return (
        *(arg for directory in directories for arg in ("--perms", "0755", "--dir", directory)),
        "--ro-bind", paths.egress_ca, "/seat/egress-ca.pem",
        *(runtime_binds(runtime) if paths.provider_bind else ()),
    )


def _placeholders(paths):
    values = dict(zip(_runtime_sources(paths.provider), _runtime_sources("<provider>")))
    # The provider itself is also one runtime source; both use the canonical runtime name.
    if paths.egress_ca:
        values[paths.egress_ca] = "<egress-ca>"
    return MappingProxyType(values)


def _env(inputs):
    from . import seat_jail
    from .seat_codex_runtime import CODEX_RUNTIME_ROOT
    from .seat_egress_proxy import SEAT_PROXY_URL

    if inputs.egress_proxy is not None:
        if inputs.egress_proxy not in (SEAT_PROXY_URL, "<egress-proxy>"):
            raise seat_jail.SeatSandboxRefused(seat_jail.refused("codex_proxy_url_invalid"))
        proxy_url = SEAT_PROXY_URL
    else:
        proxy_url = ""
    return MappingProxyType({
        "CODEX_HOME": "/seat/home/.codex", "HTTPS_PROXY": proxy_url,
        "SSL_CERT_FILE": "/seat/egress-ca.pem", "CODEX_CA_CERTIFICATE": "/seat/egress-ca.pem",
        "PATH": f"{CODEX_RUNTIME_ROOT}/codex-path:/seat/bin:/usr/bin:/bin",
    })


def _token_margin_problem(credential, raw: bytes, *, deadline_s: float | None = None) -> str | None:
    now = time.time()
    if deadline_s is None:
        return credential.token_margin_problem(raw, now=now)
    return credential.token_margin_problem(
        raw, now=now, margin_s=credential.required_margin_s(deadline_s),
    )


def _check(name, env=None, *, deadline_s: float | None = None):
    from . import seat_codex_credential as credential
    from .seat_jail import SeatSandboxRefused
    try:
        raw = credential.read_auth(env)
        return (_token_margin_problem(credential, raw, deadline_s=deadline_s)
                if name == "token_margin" else getattr(credential, name)(raw))
    except SeatSandboxRefused as exc:
        return exc.code


def _subscription(env=None):
    return _check("subscription_login_problem", env)


def _margin(env=None, *, deadline_s: float | None = None):
    return _check("token_margin", env, deadline_s=deadline_s)


def _scope(env=None):
    return _check("scope_problem", env)


def _auth_probe():
    from .panel_invoker import _parent_auth_state
    return _parent_auth_state("codex")


def _runtime_directories():
    from .seat_codex_runtime import CODEX_RUNTIME_ROOT
    return frozenset({"/run", "/run/phase-loop-seat", CODEX_RUNTIME_ROOT,
                      f"{CODEX_RUNTIME_ROOT}/bin", f"{CODEX_RUNTIME_ROOT}/codex-path"})


def _mount_points(_paths):
    from .seat_codex_runtime import CODEX_RUNTIME_DESTINATIONS
    return ("/seat/egress-ca.pem", *CODEX_RUNTIME_DESTINATIONS)


def _credential_present(env=None):
    from . import seat_codex_credential as credential
    return credential.present(env)


def validate_codex_projection(dependency):
    from .seat_codex_runtime import CODEX_RUNTIME_DESTINATIONS
    if dependency is None:
        return
    from .executable_dependency import ExecutableDependencyError
    directories = {entry.destination for entry in dependency.entries if entry.kind == "directory"}
    leaves = {entry.destination for entry in dependency.entries if entry.kind != "directory"}
    if (leaves != set(CODEX_RUNTIME_DESTINATIONS)
            or not directories <= _runtime_directories()
            or any(entry.kind not in {"directory", "file"} for entry in dependency.entries)
            or dependency.subject_destination != CODEX_RUNTIME_DESTINATIONS[0]
    ):
        raise ExecutableDependencyError("authority_invalid", "Codex runtime destinations")


def codex_admission_gate(
    leg, env, execute, *, executable=None, dependency=None, runtime=None,
    deadline_s: float | None = None,
):
    from . import seat_codex_credential as credential, seat_codex_runtime
    from . import panel_invoker as pi, sandbox_egress, seat_admission, seat_jail
    from .executable_dependency import ExecutableDependencyError
    from .seat_subject import SeatSubject
    from . import seat_provider_compatibility as compatibility

    def _refuse(code: str):
        return seat_admission._refuses(leg, code)

    def _refuse_sandbox(exc: seat_jail.SeatSandboxRefused):
        code = exc.code if exc.code in seat_jail.NOTICE_CODES else seat_jail.refused("identity")
        return _refuse(code)

    try:
        raw = credential.read_auth(env)
        for check in (credential.subscription_login_problem,
                      lambda data: _token_margin_problem(credential, data, deadline_s=deadline_s),
                      credential.scope_problem):
            code = check(raw)
            if code:
                return _refuse(code)
    except seat_jail.SeatSandboxRefused as exc:
        return _refuse_sandbox(exc)
    except ExecutableDependencyError:
        return _refuse(seat_jail.refused("identity"))
    except (OSError, subprocess.SubprocessError):
        return _refuse(seat_jail.refused("jail_build"))
    if not execute:
        return seat_admission.Verdict(leg, "unknown", reason="launch_measurement")
    owns_dependency = executable is None
    owns_runtime = False
    subject = None
    if executable is None:
        try:
            subject, dependency = pi._resolved_jail_subject(leg, pi._broker_subscription_env(env))
        except FileNotFoundError:
            return _refuse("seat_provider_unavailable")
        except ExecutableDependencyError:
            return _refuse(seat_jail.refused("identity"))
        except seat_jail.SeatSandboxRefused as exc:
            return _refuse_sandbox(exc)
        except (OSError, subprocess.SubprocessError):
            return _refuse(seat_jail.refused("jail_build"))
        executable = dependency.subject_source if dependency is not None else subject.subject_path
    discovery = None
    try:
        validate_codex_projection(dependency)
        if dependency is not None and runtime is not None:
            return _refuse(seat_jail.refused("identity"))
        if dependency is None and runtime is None and isinstance(subject, SeatSubject):
            resolved = seat_codex_runtime.subject_runtime(subject)
            if isinstance(resolved, seat_codex_runtime.AdmittedStandaloneRuntime):
                runtime = resolved
                owns_runtime = True
            elif isinstance(resolved, seat_codex_runtime.CodexRuntime):
                runtime = seat_codex_runtime.admit_runtime(
                    resolved, lookup_chain=getattr(subject, "lookup_chain", ()),
                )
                owns_runtime = True
            else:
                return _refuse(seat_jail.refused("identity"))
            executable = Path(runtime.subject_source)
        if dependency is None and runtime is None:
            return _refuse(seat_jail.refused("identity"))
        if runtime is not None:
            if not isinstance(runtime, seat_codex_runtime.AdmittedStandaloneRuntime):
                return _refuse(seat_jail.refused("identity"))
            if executable is None or str(executable) != runtime.subject_source:
                return _refuse(seat_jail.refused("identity"))
            runtime.revalidate()
        elif dependency is not None:
            if hasattr(dependency, "subject_source") and (
                executable is None or str(executable) != str(dependency.subject_source)
            ):
                return _refuse(seat_jail.refused("identity"))
            if callable(getattr(dependency, "revalidate", None)):
                dependency.revalidate()
        if executable is None:
            return _refuse("seat_provider_unavailable")
        deadline = time.monotonic() + deadline_s if deadline_s is not None else None
        discovery = compatibility.Discovery(
            deadline_at=deadline, cancel=pi._BOARD_CANCEL.get(), timeout_s=60,
        )
        observations = pi._observe_provider_cli(
            executable, env, compatibility.CODEX_COMMANDS, discovery=discovery,
            dependency=dependency, standalone_runtime=runtime,
            revalidate=getattr(runtime or dependency, "revalidate", lambda: None),
        )
        compatibility.require_codex(*observations)
        discovery.remaining()
    except compatibility.CompatibilityUnavailable as exc:
        if exc.reason == "cancelled":
            raise pi._ReviewOperationCancelled("review_operation_cancelled") from None
        if exc.reason == "timed_out":
            raise  # Reported with its own reason and action, as for every other CLI.
        return _refuse("codex_seat_cli_shape")
    except sandbox_egress.SeatIdentityUnverified as exc:
        if (isinstance(exc.__cause__, subprocess.TimeoutExpired)
                or (discovery is not None and time.monotonic() >= discovery.deadline_at)):
            raise compatibility.CompatibilityTimedOut(discovery.timeout_s if discovery else 0) from exc
        raise
    except FileNotFoundError:
        return _refuse("seat_provider_unavailable")
    except ExecutableDependencyError:
        return _refuse(seat_jail.refused("identity"))
    except seat_jail.SeatSandboxRefused as exc:
        return _refuse_sandbox(exc)
    except (OSError, subprocess.SubprocessError):
        return _refuse(seat_jail.refused("jail_build"))
    finally:
        if owns_runtime and runtime is not None:
            runtime.close()
        if owns_dependency and dependency is not None and getattr(dependency, "_jailcore_owned", False):
            dependency.close()
    return None


CODEX_PROFILE = JailProfile(
    leg="codex", vendor="codex", owner_binds=_binds, env=_env,
    home_dirs=(".codex", "workspace"), digest_placeholders=_placeholders,
    mount_points=_mount_points,
    new_session=True, token_fd=False, argv=jailed_codex_command, projection="optional",
    credential=CredentialDelivery("home_file", "codex-credential-scope"),
    credential_present=_credential_present, credential_missing_code="codex_seat_credential_missing",
    preconditions=(Precondition("subscription_login", _subscription), Precondition("token_margin", _margin),
                   Precondition("scope_ceiling", _scope)),
    recorded_stop=None, variant=None, config_surface=ConfigSurface(True, CODEX_PLANTED_PATHS),
    auth_probe=_auth_probe, output_secret_code="codex_seat_token_in_output",
    containment=ContainmentEvidence("codex-credential-scope", "codex-refresh-detection",
                                    "codex-unlisted-endpoint", None),
    allowlist_id="codex", notice_codes=frozenset({
        "codex_seat_credential_missing", "codex_seat_api_key_refused", "codex_seat_token_expiring",
        "codex_seat_token_scope_excess", "codex_seat_token_in_output",
        "codex_seat_token_refreshed_in_jail", "codex_seat_cli_shape",
        "codex_seat_tools_unavailable", "codex_seat_unknown_event",
    }), window=CODEX_WINDOW_ROWS, require_projected_runtime=True,
)


def register_codex():
    from . import seat_admission, seat_profiles
    from .seat_subject import register_provider_executable
    seat_profiles.register(CODEX_PROFILE)
    register_provider_executable("codex", "codex")
    seat_admission.register("codex", codex_admission_gate)
