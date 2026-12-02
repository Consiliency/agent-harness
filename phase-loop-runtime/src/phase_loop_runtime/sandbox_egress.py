"""Linux network isolation for provider launches.

``isolated_network`` supports two postures. The uplink posture uses a user
namespace, iptables and slirp4netns to allow public internet while blocking
private destinations except explicit policy allowances. The proxy-only posture
has no uplink and bridges one loopback port to a host proxy; proxy allowlists
are enforced by ``seat_egress_proxy``. Both require the relevant host helpers
and namespace capabilities. Missing enforcement refuses when ``required`` is true;
an optional call instead warns and yields an empty launch prefix.

This module supplies the network boundary, not a filesystem one. Filesystem and
credential isolation for jailed review seats are supplied separately by
``seat_jail`` and profiles; network-filtering metadata alone does not attest
filesystem confinement.
The uplink posture leaves the public internet open, so ``network_filtered: true``
does not mean the seat could not exfiltrate.
"""

from __future__ import annotations

import contextlib
import ipaddress
import json
import math
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import warnings
import time
from typing import TYPE_CHECKING

from .sandbox_policy import EgressPolicy, egress_allowlist
from .review_stage import trusted_host_executable

if TYPE_CHECKING:
    from .seat_egress_proxy import SeatEgressProxy

__all__ = [
    "EgressUnavailable",
    "SeatIdentityUnverified",
    "SLIRP_UPLINK_CIDR",
    "PRIVATE_CIDRS",
    "egress_rules",
    "egress_isolation_available",
    "egress_required",
    "enforcement_report",
    "require_egress_isolation",
    "isolated_network",
    "BRIDGE_EXIT_TIMEOUT_S",
    "wait_bridge_exit",
]

# slirp4netns puts the uplink here. It sits INSIDE 10/8, so denying 10/8 without
# re-allowing this first kills every connection including the ones we mean to permit.
SLIRP_UPLINK_CIDR = "10.0.2.0/24"

PRIVATE_CIDRS: tuple[str, ...] = (
    "10.0.0.0/8",        # RFC1918 + the docker bridges
    "172.16.0.0/12",
    "192.168.0.0/16",
    "100.64.0.0/10",     # CGNAT: the tailnet. Neither "private" nor "global" to Python.
    "169.254.0.0/16",    # link-local, and cloud metadata at .169.254
    "127.0.0.0/8",       # loopback services, including the review broker socket
)


# Capabilities a seat MAY keep in its bounding set, by explicit request only. The egress
# prefix empties the bounding set so a seat can never hold CAP_NET_ADMIN over the namespace
# that confines it (board round 3: `iptables -F OUTPUT` took qdrant from BLOCKED to 200).
# OD-4 retires Codex's nested-sandbox retention. No seat may retain a capability.
SEAT_RETAINABLE_CAPS: frozenset[str] = frozenset()
_EMPTY_BOUNDING_SET = "--bounding-set=-all"


def retain_bounding_caps(prefix, caps) -> tuple[str, ...]:
    """Return ``prefix`` with ``caps`` kept in the seat's otherwise-empty bounding set.

    ``caps`` must be a subset of :data:`SEAT_RETAINABLE_CAPS`; anything else raises, so a
    caller can never quietly hand a seat CAP_NET_ADMIN. A prefix without the egress
    ``setpriv`` (no isolation held) is returned unchanged: there is nothing to relax.
    """
    prefix = tuple(prefix)
    wanted = tuple(sorted({str(c).lower() for c in caps}))
    illegal = [c for c in wanted if c not in SEAT_RETAINABLE_CAPS]
    if illegal:
        raise ValueError(f"capabilities not retainable by a seat: {illegal}")
    if not wanted or _EMPTY_BOUNDING_SET not in prefix:
        return prefix
    kept = _EMPTY_BOUNDING_SET + "".join(f",+{c}" for c in wanted)
    return tuple(kept if part == _EMPTY_BOUNDING_SET else part for part in prefix)


class EgressUnavailable(RuntimeError):
    """Egress isolation was required and could not be enforced."""


class SeatIdentityUnverified(EgressUnavailable):
    """The seat's namespace is up but the seat is not provably the operator, locked down.

    Always a refusal, in every egress mode (``PHASE_LOOP_SANDBOX_EGRESS_OPTIONAL``
    included): a wrong identity or capability set inside a working namespace is a defect,
    not a missing host capability (agent-harness#1098).
    """


def egress_required() -> bool:
    """Isolation is REQUIRED by default; refusing is the policy, degrading is not.

    The plan states it directly: "Policy default is to REFUSE when a required property
    cannot be enforced, never to degrade silently." Four board rounds went the other way
    -- round 2 claimed filtering that was never applied, round 3 let a partial install
    claim `applied`, round 4 reported honestly and still launched unrestricted. Honest
    evidence plus open execution is still open execution.

    This costs nothing on a non-Linux coordinator, which cannot obtain review isolation at
    all (``backing.py`` refuses without Linux and ``bwrap``). It costs something on a Linux
    host without ``slirp4netns`` -- a bare CI container, for one -- so
    ``PHASE_LOOP_SANDBOX_EGRESS_OPTIONAL=1`` makes isolation best-effort there. OPTIONAL,
    deliberately, rather than DISABLE: it must not drop filtering on a host that can do it.
    """
    return os.environ.get(
        "PHASE_LOOP_SANDBOX_EGRESS_OPTIONAL", ""
    ).strip() not in ("1", "true", "yes")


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


def _loads_strict(text: str) -> object:
    return json.loads(
        text,
        object_pairs_hook=_strict_object_pairs,
        parse_constant=_reject_non_finite_constant,
        parse_float=_finite_float,
    )


def host_addresses() -> tuple[str, ...]:
    try:
        result = subprocess.run([trusted_host_executable("ip"), "-j", "address", "show"],
                                capture_output=True, text=True, check=True, timeout=10)
        interfaces = _loads_strict(result.stdout)
        if not isinstance(interfaces, list):
            raise ValueError("address inventory must be a list")
        addresses = []
        for interface in interfaces:
            for address in interface["addr_info"]:
                if address["family"] in ("inet", "inet6"):
                    value = str(ipaddress.ip_address(address["local"]))
                    if value not in addresses:
                        addresses.append(value)
        if not addresses:
            raise ValueError("empty address inventory")
        return tuple(addresses)
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError,
            RecursionError) as exc:
        raise EgressUnavailable("host_address_inventory_unavailable") from exc


def ipv6_egress_rules(addresses=()) -> list[str]:
    rules = [f"-A OUTPUT -d {address} -j REJECT" for address in addresses
             if ipaddress.ip_address(address).version == 6]
    for kind in ("135", "136"):
        for destination in ("fe80::/10", "ff02::1:ff00:0/104"):
            rules.append(f"-A OUTPUT -d {destination} -p ipv6-icmp --icmpv6-type {kind} -j ACCEPT")
    return [*rules, "-P OUTPUT DROP"]


def egress_rules(policy: EgressPolicy | None = None, *, host_addresses=()) -> list[str]:
    """The iptables rules, in the order they must be applied.

    Order IS the policy. The allowlisted endpoints come first, because they live inside
    ``100.64.0.0/10`` and a deny for that range would otherwise swallow them. The uplink
    subnet comes before the ``10/8`` deny for the same reason.
    """
    policy = policy or egress_allowlist()
    rules = [f"-A OUTPUT -d {address} -j REJECT" for address in host_addresses
             if ipaddress.ip_address(address).version == 4]
    rules += [f"-A OUTPUT -d {SLIRP_UPLINK_CIDR} -j ACCEPT"]
    rules += [
        f"-A OUTPUT -d {host} -p tcp --dport {port} -j ACCEPT"
        for host, port in policy.allow
    ]
    rules += [f"-A OUTPUT -d {cidr} -j REJECT" for cidr in PRIVATE_CIDRS]
    return rules


def proxy_only_rules(port: int) -> list[str]:
    """The rules of a namespace whose only way out is one loopback port: the bridge to an
    allowlisting proxy on the host (agent-harness#1170). There is no uplink in such a
    namespace, so these reject what has no route anyway; they are the second wall.

    The catch-all REJECT answers with an ICMP port-unreachable that is itself sent out
    ``lo`` through this chain, so without the ICMP rule it rejects its own answer and a
    connect to any other loopback port hangs to the TCP timeout instead of being refused.
    The rule admits only that error type, and only on ``lo``, which never leaves the
    namespace (agent-harness#1915 live run)."""
    return [
        f"-A OUTPUT -o lo -s 127.0.0.1 -d 127.0.0.1 -p tcp --dport {port} -j ACCEPT",
        f"-A OUTPUT -o lo -s 127.0.0.1 -d 127.0.0.1 -p tcp --sport {port} -j ACCEPT",
        "-A OUTPUT -o lo -p icmp --icmp-type port-unreachable -j ACCEPT",
        "-A OUTPUT -j REJECT",
        "-P OUTPUT DROP",
    ]


def proxy_only_ipv6_rules() -> list[str]:
    """The IPv6 half of :func:`proxy_only_rules`: nothing is admitted but the catch-all's
    own port-unreachable on ``lo``, so ``::1`` refuses rather than hangs."""
    return [
        "-A OUTPUT -o lo -p ipv6-icmp --icmpv6-type port-unreachable -j ACCEPT",
        "-A OUTPUT -j REJECT",
        "-P OUTPUT DROP",
    ]


def egress_isolation_available() -> bool:
    """Can this host enforce the policy at all?

    Checked by trying it, not by inspecting the platform: a kernel flag, a seccomp profile
    or a container runtime can each remove unprivileged user namespaces without changing
    anything observable about the OS.
    """
    try:
        unshare = trusted_host_executable("unshare")
        trusted_host_executable("slirp4netns")
        trusted_host_executable("iptables")
        return subprocess.run(
            [unshare, "--net", "--map-root-user", trusted_host_executable("true")],
            capture_output=True, timeout=10,
        ).returncode == 0
    except (OSError, subprocess.SubprocessError, ValueError):
        return False


def enforcement_report(
    available: bool | None = None, *, applied: bool = False,
) -> dict[str, object]:
    """What this sandbox ACTUALLY enforced, for the review evidence.

    Never what it intended. A sandbox that records ``network_filtered: true`` without
    having filtered anything is worse than one that admits it could not: the first is
    believed.
    """
    if available is None:
        available = egress_isolation_available()
    if available and applied:
        return {
            "network_filtered": True,
            "mechanism": "user-namespace+slirp4netns",
            "denied": list(PRIVATE_CIDRS),
            "allowed": [f"{h}:{p}" for h, p in egress_allowlist().allow],
            # Bound the claim IN the record. A reader seeing `network_filtered: true`
            # otherwise infers "this seat could not take anything", which is false: the
            # public internet is open by design and the filesystem is not confined.
            "scope": (
                "network egress only; the seat could still READ operator files and send "
                "them to the permitted public internet. Not a filesystem boundary."
            ),
            "filesystem_confined": False,
        }
    if not available and not egress_required():
        return {
            "network_filtered": False,
            "mechanism": None,
            "operator_opt_out": True,
            "reason": (
                "egress isolation unavailable on this host and "
                "PHASE_LOOP_SANDBOX_EGRESS_OPTIONAL is set; this seat was NOT "
                "network-restricted and could reach the private network"
            ),
        }
    if available and not applied:
        # The board caught this: the mechanism was built and verified, the report was
        # wired into the evidence, and NO provider was ever launched through
        # `run_in_isolated_network`. The record therefore claimed a boundary that was not
        # in force -- the exact fail-open this module exists to prevent, inside the module
        # that prevents it. Until the launch path routes through the namespace, the record
        # says so.
        return {
            "network_filtered": False,
            "mechanism": None,
            "available_but_unapplied": True,
            "reason": (
                "egress isolation is AVAILABLE on this host but the provider launch does "
                "not yet run through it; this seat was NOT network-restricted"
            ),
        }
    return {
        "network_filtered": False,
        "mechanism": None,
        "reason": (
            "unprivileged user namespaces or slirp4netns unavailable; egress was NOT "
            "restricted and this seat could reach the private network"
        ),
    }


def require_egress_isolation(available: bool | None = None) -> None:
    """Refuse rather than run a seat that believes it is isolated and is not.

    NO PRODUCTION CALLER, and that is correct rather than an oversight. The refusal is
    made by :func:`isolated_network` itself, on all three of its degraded exits, because
    a caller-side guard could only ever cover the first -- which is how a fail-open
    survived four rounds. This is kept as the public spelling of that check for an
    external caller; the launch path must not use it, or the decision moves back out of
    the module that owns the policy.

    Its sibling `run_in_isolated_network` was DELETED in board round 6: it ran a script in
    a namespace, no production path ever reached it, and a second way to do the same thing
    is how the wrong one gets called (agent-harness#890, round 2 found it unreachable and
    round 6 found it still unreachable).
    """
    if available is None:
        available = egress_isolation_available()
    if not available:
        raise EgressUnavailable(enforcement_report(False)["reason"])



# Written into every holder work dir: the stale-scratch sweep reaps only a dir that carries
# it, never a bystander that merely shares the `pl-egress-ns-` name prefix.
EGRESS_WORK_MARKER = ".phase-loop-egress-holder"

#: Contract section 14: before an end fence the parent waits this long, at most, for the
#: launch bridge's forked per-connection children to exit.
BRIDGE_EXIT_TIMEOUT_S = 10.0
#: The proxy-only namespaces' live bridges, by holder pid, for :func:`wait_bridge_exit`.
_BRIDGES: dict[str, "subprocess.Popen[bytes]"] = {}


def _process_table() -> dict[int, tuple[int, str]]:
    """``pid -> (ppid, state)`` for every visible process; a vanished entry is skipped."""
    table: dict[int, tuple[int, str]] = {}
    for entry in os.listdir("/proc"):
        if not entry.isdigit():
            continue
        try:
            text = Path("/proc", entry, "stat").read_text(encoding="ascii", errors="replace")
        except OSError:
            continue
        fields = text.rsplit(")", 1)[-1].split()
        if len(fields) >= 2 and fields[1].lstrip("-").isdigit():
            table[int(entry)] = (int(fields[1]), fields[0])
    return table


def _bridge_children(listener: int) -> set[int]:
    """Live descendants of the bridge's listening process (its per-connection forks)."""
    table = _process_table()
    found: set[int] = set()
    frontier = [listener]
    while frontier:
        parent = frontier.pop()
        for pid, (ppid, state) in table.items():
            if ppid == parent and pid not in found:
                found.add(pid)
                frontier.append(pid)
    return {pid for pid in found if table.get(pid, (0, "Z"))[1] not in ("Z", "X")}


def wait_bridge_exit(prefix, *, timeout_s: float = BRIDGE_EXIT_TIMEOUT_S) -> bool:
    """Wait until the launch bridge of the proxy-only namespace behind ``prefix`` has no
    forked connection child left (contract section 14). ``False`` on a timeout, or when
    ``prefix`` names no live bridge of this process: the stream is then incomplete. The
    bridge itself keeps running."""
    try:
        items = list(prefix)
        holder = items[items.index("-t") + 1]
    except (ValueError, IndexError, TypeError):
        return False
    bridge = _BRIDGES.get(str(holder))
    if bridge is None or bridge.poll() is not None:
        return False
    deadline = time.monotonic() + timeout_s
    while True:
        if bridge.poll() is not None:
            return False
        if not _bridge_children(bridge.pid):
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.05)


def _write_namespace_resolver(work: Path) -> Path:
    path = work / "resolv.conf"
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write("nameserver 10.0.2.3\noptions timeout:2 attempts:2\n")
        os.fchmod(fd, 0o644)
    return path


def _owns_socket(process_dir: Path, inode: str) -> bool:
    target = f"socket:[{inode}]"
    for fd in (process_dir / "fd").iterdir():
        try:
            if os.readlink(fd) == target:
                return True
        except FileNotFoundError:
            continue
    return False


def _unix_front_identity(path: str, process) -> tuple[int, int, str] | None:
    """Identify both the private path and the launched process's listening socket."""
    try:
        parent = Path(path).parent.lstat()
        endpoint = Path(path).lstat()
        if (process.poll() is not None or parent.st_uid != os.getuid()
                or parent.st_mode != stat.S_IFDIR | 0o700
                or endpoint.st_uid != os.getuid() or not stat.S_ISSOCK(endpoint.st_mode)):
            return None
        process_dir = Path("/proc", str(process.pid))
        rows = (process_dir / "net/unix").read_text().splitlines()
        for row in rows[1:]:
            fields = row.split(maxsplit=7)
            if (len(fields) == 8 and fields[7] == path
                    and fields[3:6] == ["00010000", "0001", "01"]
                    and _owns_socket(process_dir, fields[6])):
                return endpoint.st_dev, endpoint.st_ino, fields[6]
    except (OSError, UnicodeError):
        pass
    return None


def _private_bridge_bound(holder, holder_pid: str, bridge, bridge_command, port: int) -> bool:
    """Require the TCP listener to be the bridge we launched in this holder's netns."""
    if holder_pid != str(holder.pid) or holder.poll() is not None or bridge.poll() is not None:
        return False
    holder_dir = Path("/proc", holder_pid)
    bridge_dir = Path("/proc", str(bridge.pid))
    try:
        namespace = os.readlink(holder_dir / "ns/net")
        if namespace == os.readlink("/proc/self/ns/net") or namespace != os.readlink(bridge_dir / "ns/net"):
            return False
        command = (bridge_dir / "cmdline").read_bytes().rstrip(b"\0").split(b"\0")
        if command != [os.fsencode(arg) for arg in bridge_command]:
            return False
        address = int.from_bytes(b"\x7f\x00\x00\x01", sys.byteorder)
        endpoint = f"{address:08X}:{port:04X}"
        for row in (holder_dir / "net/tcp").read_text().splitlines()[1:]:
            fields = row.split()
            if (len(fields) >= 10 and fields[1] == endpoint and fields[3] == "0A"
                    and _owns_socket(bridge_dir, fields[9])):
                return True
    except (OSError, UnicodeError):
        pass
    return False


@contextlib.contextmanager
def isolated_network(
    policy: EgressPolicy | None = None,
    *,
    timeout_s: float | None = 3600.0,
    required: bool | None = None,
    seat_uid_map: bool = False,
    proxy_socket: str | None = None,
    proxy_port: int = 3128,
    private_proxy: SeatEgressProxy | None = None,
):
    """Hold a filtered network namespace open and yield an argv PREFIX for it.

    This is the piece the board found missing. `run_in_isolated_network` ran a script in a
    namespace and was never reachable from the launch path, so a seat's evidence claimed
    filtering that was never applied to it. A prefix composes with the existing spawn --
    argv, cwd, env, stdin and process-group handling all stay exactly as they were, and the
    provider lands inside the namespace instead of beside it.

    ``timeout_s`` bounds how long the holder survives and must EXCEED the leg budget: at a
    fixed 600s a long leg outlived its own namespace mid-run. Callers with a known deadline
    should pass it. ``None`` ties the holder and uplink to an owner pipe instead:
    context exit or abrupt owner death closes the pipe, with no thinking deadline.

    There are THREE ways this can fail -- the mechanism is absent, the namespace never
    comes up, and the rules fail to install -- and every one of them used to fall through to
    ``yield ()``. A caller-side ``require_egress_isolation()`` guards only the first, which
    is why the decision lives HERE, in the module that owns the policy: ``required`` makes
    all three raise :class:`EgressUnavailable`. It defaults to :func:`egress_required`.

    With ``required=False`` the degraded branches still ``yield ()`` and warn, so a
    best-effort caller can record truthfully rather than assume.

    ``seat_uid_map`` (agent-harness#1132, D8) is the jailed-seat variant: the holder's user
    namespace H is created WITHOUT a map and waits on a gate pipe while the parent maps it
    with ``newuidmap``/``newgidmap`` (H uid 0 = the operator, 1..count = the operator's
    subordinate range). Every other route keeps the historical ``--map-root-user`` holder
    byte-for-byte.

    ``proxy_socket`` (agent-harness#1170, the jailed Gemini seat, with ``seat_uid_map``) is a
    namespace with NO uplink: no slirp4netns, :func:`proxy_only_rules`, and one bridge from
    ``127.0.0.1:proxy_port`` inside the namespace to the proxy's unix socket on the host.
    Its capability check is the bridge answering and a public address having no route.
    ``private_proxy`` binds the Gemini bridge to its launch's front and tests it with
    a deliberately invalid authorization header.
    """
    if required is None:
        required = egress_required()
    if private_proxy is not None:
        if proxy_socket is not None or private_proxy.front_identity is None:
            raise EgressUnavailable("the private Gemini front is not bound to this launch")
        proxy_socket = private_proxy.socket
    if proxy_socket is not None and not seat_uid_map:
        raise ValueError("a proxy-only namespace is a jailed-seat namespace")

    def _degrade(reason: str):
        if required:
            raise EgressUnavailable(reason)
        warnings.warn(reason, RuntimeWarning, stacklevel=3)
        return ()

    if not egress_isolation_available():
        yield _degrade(
            "egress isolation unavailable; refusing to launch WITHOUT network restriction"
        )
        return

    try:
        addresses = host_addresses()
        helpers = {name: trusted_host_executable(name) for name in (
            "unshare", "slirp4netns", "iptables", "ip6tables", "bash", "mount", "touch", "sleep",
            "nsenter", "setpriv", "getent", "ip",
            *(("socat", "python3") if proxy_socket is not None else ()),
        )}
    except (EgressUnavailable, ValueError) as exc:
        yield _degrade(str(exc))
        return
    if proxy_socket is not None:
        rules = "\n".join([*(f"{helpers['iptables']} {rule}" for rule in proxy_only_rules(proxy_port)),
                           *(f"{helpers['ip6tables']} {rule}" for rule in proxy_only_ipv6_rules())])
    else:
        rules = "\n".join([*(f"{helpers['iptables']} {rule}" for rule in egress_rules(policy, host_addresses=addresses)),
                           *(f"{helpers['ip6tables']} {rule}" for rule in ipv6_egress_rules(addresses))])
    with tempfile.TemporaryDirectory(prefix="pl-egress-ns-") as work:
        ready = os.path.join(work, "ready")
        pidfile = os.path.join(work, "pid")
        # DNS. Denying 127.0.0.0/8 denies the host's stub resolver, and on any systemd
        # host `/etc/resolv.conf` says `nameserver 127.0.0.53`. Measured inside the
        # namespace before this: every NAME failed to resolve while `https://1.1.1.1`
        # returned 301 -- so "the public internet is reachable" was true of raw IPs and
        # false of everything a reviewer would actually do. The evidence table in this
        # module measured a bare IP, which is why six board rounds did not notice, and
        # the gemini seat in round 6 died on `lookup ... operation not permitted`.
        #
        # slirp4netns runs a DNS forwarder at 10.0.2.3, inside the uplink subnet that is
        # already ACCEPTed ahead of the 10/8 deny. Point the namespace at it -- which
        # needs a MOUNT namespace too, so `/etc/resolv.conf` can be replaced for the seat
        # without touching the host's.
        resolv = str(_write_namespace_resolver(Path(work)))
        Path(work, EGRESS_WORK_MARKER).touch()
        owner_read = owner_write = None
        holder = None
        slirp = None
        bridge = None
        gate_read = gate_write = None
        try:
            if seat_uid_map:
                from . import seat_uid
                from .panel_invoker import _infrastructure_launch, launch_provider, run_provider

                # Unmapped holder: the gate is read BEFORE anything that needs the map.
                gate_read, gate_write = os.pipe()
                owner_read, owner_write = os.pipe() if timeout_s is None else (None, None)
                lifetime = (f"read -r _owner_lifetime <&{owner_read}" if timeout_s is None
                            else f"{helpers['sleep']} {timeout_s}")
                # Infrastructure, not a provider: through the one launch interface, never
                # counted as a leg's provider spawn.
                with _infrastructure_launch():
                    holder = launch_provider(
                        [helpers["unshare"], "--user", "--net", "--mount", helpers["bash"], "-c",
                         f'read -r _gate <&{gate_read} || exit 8; '
                         f'echo $$ > {pidfile}; {helpers["touch"]} {ready}; {lifetime}'],
                        pass_fds=(gate_read,) if owner_read is None else (gate_read, owner_read),
                        close_fds=True,
                    )
                os.close(gate_read)
                gate_read = None
                try:
                    # The map can only be written once the holder IS in its new user
                    # namespace; `Popen` returns before `unshare` has made the call.
                    _wait_for_new_user_namespace(holder)
                    seat_uid.map_holder(holder.pid)
                    # The unmapped shell's exec loses its namespace capabilities under
                    # no_new_privs. Bind as the trusted parent admin after mapping, while
                    # the holder is still gated, rather than asking that shell to mount.
                    with _infrastructure_launch():
                        run_provider(
                            [helpers["nsenter"], "--net", "--mount", "-t", str(holder.pid),
                             "-U", "--preserve-credentials", helpers["mount"], "--bind",
                             resolv, "/etc/resolv.conf"],
                            capture_output=True, timeout=15, check=True,
                        )
                except (OSError, subprocess.SubprocessError, ValueError):
                    yield _degrade("network namespace did not come up; launch is UNISOLATED")
                    return
                os.write(gate_write, b"mapped\n")
                os.close(gate_write)
                gate_write = None
            elif timeout_s is None:
                from .panel_invoker import _infrastructure_launch, launch_provider

                owner_read, owner_write = os.pipe()
                # Infrastructure, not a provider: never counted as a leg's provider spawn.
                with _infrastructure_launch():
                    holder = launch_provider(
                        [helpers["unshare"], "--net", "--mount", "--map-root-user", helpers["bash"], "-c",
                         f'{helpers["mount"]} --bind {resolv} /etc/resolv.conf || exit 9; '
                         f'echo $$ > {pidfile}; {helpers["touch"]} {ready}; read -r _owner_lifetime'],
                        stdin=owner_read, close_fds=True,
                    )
            else:
                holder = subprocess.Popen(
                    [helpers["unshare"], "--net", "--mount", "--map-root-user", helpers["bash"], "-c",
                     f'{helpers["mount"]} --bind {resolv} /etc/resolv.conf || exit 9; '
                     f'echo $$ > {pidfile}; {helpers["touch"]} {ready}; {helpers["sleep"]} {timeout_s}'],
                )
            deadline = time.monotonic() + 15
            while not os.path.exists(ready) and time.monotonic() < deadline:
                time.sleep(0.05)
            if not os.path.exists(ready):
                yield _degrade("network namespace did not come up; launch is UNISOLATED")
                return
            nspid = Path(pidfile).read_text(encoding="utf-8").strip()

            if proxy_socket is not None:
                pass  # no uplink: the bridge below is the namespace's only way out
            elif timeout_s is None:
                with _infrastructure_launch():
                    slirp = launch_provider(
                        [helpers["slirp4netns"], "--configure", "--mtu=65520", "--enable-sandbox",
                         "--enable-seccomp", "--disable-host-loopback", f"--exit-fd={owner_read}",
                         nspid, "tap0"],
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                        pass_fds=(owner_read,), close_fds=True,
                    )
            else:
                slirp = subprocess.Popen(
                    [helpers["slirp4netns"], "--configure", "--mtu=65520", "--enable-sandbox", "--enable-seccomp",
                     "--disable-host-loopback", nspid, "tap0"],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                )
            if slirp is not None:
                time.sleep(2.5)  # the tap must be configured before traffic flows
            if slirp is not None and slirp.poll() is not None:
                yield _degrade(
                    f"slirp4netns exited ({slirp.returncode}) before the uplink was "
                    "usable; the namespace has no network"
                )
                return

            # `--mount` as well as `--net`: the seat must see the resolv.conf bound above,
            # or it inherits the host's 127.0.0.53 and resolves nothing.
            admin = (helpers["nsenter"], "--net", "--mount", "-t", nspid, "-U", "--preserve-credentials")
            # Apply the policy INSIDE the namespace, before anything else runs in it, and
            # CHECK it: a partially installed ruleset that still yielded a prefix would be
            # reported as applied filtering while leaving holes.
            installed = subprocess.run(
                [*admin, helpers["bash"], "-c",
                 f"set -e\n{helpers['ip']} link set lo up 2>/dev/null || true\n" + rules],
                capture_output=True, text=True, timeout=30,
            )
            if installed.returncode != 0:
                # A PARTIAL ruleset is the worst outcome of the three: the namespace is up,
                # so everything downstream looks isolated while specific denies are missing.
                yield _degrade(
                    "egress rules failed to install "
                    f"({installed.stderr.strip()[:120]}); launch is UNISOLATED"
                )
                return

            # The seat runs with the capability bounding set EMPTIED. Without this the
            # provider holds CAP_NET_ADMIN over the very namespace that confines it: board
            # round 3 demonstrated `iptables -F OUTPUT` taking qdrant from BLOCKED to 200 in
            # one command. Rules a reviewer can withdraw are a suggestion, not a boundary.
            # Emptying the BOUNDING set (not merely the effective one) means the capability
            # cannot be regained by re-exec either.
            prefix = (*admin, helpers["setpriv"], _EMPTY_BOUNDING_SET, "--inh-caps=-all", "--")

            # MEASURE THE CAPABILITY, NOT THE STEPS. Board round 9, codex: the resolver
            # bind's failure was suppressed with `2>/dev/null` and slirp was started
            # without checking it survived, so a namespace with no DNS and no uplink still
            # yielded a prefix that looked fine. That is exactly the round-6 failure --
            # every CLI seat died because nothing inside could resolve a name -- able to
            # recur silently.
            #
            # The lesson of that round was that the evidence measured `1.1.1.1`, a bare IP,
            # and reported it as reachability. So this does not check that the bind command
            # returned 0 or that slirp is running; it resolves a NAME inside the namespace
            # the seat will actually use. A working step is a proxy; a resolved name is the
            # capability.
            # Retried once, and the TIMEOUT caught. Board round 10: this tested only
            # `returncode != 0`, so `subprocess.TimeoutExpired` propagated past every
            # `_degrade` path and surfaced as an unhandled exception instead of a DEGRADED
            # leg -- a slow resolver escaped the channel built to report exactly this.
            # One name and one attempt also made a transient blip take down a whole round.
            if proxy_socket is not None:
                bridge_command = (
                    helpers["socat"], f"TCP4-LISTEN:{int(proxy_port)},bind=127.0.0.1,fork,reuseaddr",
                    f"UNIX-CONNECT:{proxy_socket}",
                )
                if private_proxy is not None and (
                    _unix_front_identity(proxy_socket, private_proxy.process)
                    != private_proxy.front_identity
                ):
                    raise EgressUnavailable("the private Gemini front is not bound to this launch")
                with _infrastructure_launch():
                    bridge = launch_provider(
                        [helpers["nsenter"], "--net", "-t", nspid, "-U", "--preserve-credentials",
                         *bridge_command],
                        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL, close_fds=True,
                    )
                if private_proxy is not None:
                    deadline = time.monotonic() + 5
                    while not _private_bridge_bound(holder, nspid, bridge, bridge_command, proxy_port):
                        if (bridge.poll() is not None or holder.poll() is not None
                                or time.monotonic() >= deadline):
                            raise EgressUnavailable("the private Gemini bridge is not bound to this launch")
                        time.sleep(0.05)
                    if (_unix_front_identity(proxy_socket, private_proxy.process)
                            != private_proxy.front_identity
                            or not _proxy_bridge_confines(prefix, helpers["python3"], proxy_port,
                                                          private=True)
                            or not _private_bridge_bound(holder, nspid, bridge, bridge_command, proxy_port)
                            or _unix_front_identity(proxy_socket, private_proxy.process)
                            != private_proxy.front_identity):
                        raise EgressUnavailable("the private Gemini bridge failed its readiness check")
                elif not _proxy_bridge_confines(prefix, helpers["python3"], proxy_port):
                    yield _degrade(
                        "the proxy-only namespace came up but its bridge does not answer, or a "
                        "public address is reachable without it"
                    )
                    return
                _BRIDGES[nspid] = bridge
                yield prefix
                return
            resolved = False
            for _attempt in range(2):
                try:
                    if subprocess.run(
                        [*prefix, helpers["getent"], "hosts", "github.com"],
                        capture_output=True, timeout=30,
                    ).returncode == 0:
                        resolved = True
                        break
                except subprocess.TimeoutExpired:
                    continue
            if not resolved:
                yield _degrade(
                    "the namespace came up but cannot resolve a hostname; a seat here "
                    "could reach raw IPs and nothing else (round-6 failure mode)"
                )
                return
            yield prefix
        finally:
            for gate in (gate_read, gate_write):
                if gate is not None:
                    os.close(gate)
            if owner_read is not None:
                os.close(owner_read)
            if owner_write is not None:
                os.close(owner_write)
            if bridge is not None:
                if _BRIDGES.get(nspid) is bridge:
                    del _BRIDGES[nspid]
                bridge.terminate()
                try:
                    bridge.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    bridge.kill()
                    bridge.wait(timeout=2)
            if slirp is not None:
                slirp.terminate()
            if holder is not None:
                holder.terminate()
            if timeout_s is None:
                for process in (slirp, holder):
                    if process is not None:
                        try:
                            process.wait(timeout=2)
                        except subprocess.TimeoutExpired:
                            process.kill()
                            process.wait(timeout=2)


# Run as the seat would be (the lockdown prefix): the bridge must answer a CONNECT with the
# proxy's own refusal of an unauthenticated client (407), and a public address must have no
# route. A namespace that passes only the first is not proxy-only.
_PROXY_BRIDGE_CHECK = (
    "import socket,sys\n"
    "port=int(sys.argv[1])\n"
    "for _ in range(50):\n"
    " try:\n"
    "  s=socket.create_connection(('127.0.0.1',port),2)\n"
    "  break\n"
    " except OSError:\n"
    "  import time; time.sleep(0.1)\n"
    "else:\n"
    " sys.exit(3)\n"
    "s.sendall(b'CONNECT phase-loop-bridge-check.invalid:443 HTTP/1.1\\r\\n"
    "Host: phase-loop-bridge-check.invalid:443\\r\\n\\r\\n')\n"
    "s.settimeout(10)\n"
    "head=s.recv(64)\n"
    "if not head.startswith(b'HTTP/1.1 407'):\n"
    " sys.exit(4)\n"
    "try:\n"
    " socket.create_connection(('1.1.1.1',443),3).close()\n"
    " sys.exit(5)\n"
    "except OSError:\n"
    " print('proxy-only')\n"
)


def _proxy_bridge_confines(prefix, python3: str, port: int, *, private: bool = False) -> bool:
    probe = _PROXY_BRIDGE_CHECK
    if private:
        probe = probe.replace(
            r"Host: phase-loop-bridge-check.invalid:443\r\n\r\n",
            r"Host: phase-loop-bridge-check.invalid:443\r\n"
            r"Proxy-Authorization: Basic c3J0Og==\r\n\r\n",
        )
        if probe == _PROXY_BRIDGE_CHECK:
            raise EgressUnavailable("the private Gemini readiness header was not installed")
    try:
        done = subprocess.run([*prefix, python3, "-I", "-S", "-c", probe, str(port)],
                              capture_output=True, text=True, timeout=60)
    except subprocess.TimeoutExpired:
        return False
    return done.returncode == 0 and done.stdout.strip() == "proxy-only"


def _wait_for_new_user_namespace(process: "subprocess.Popen[bytes]", timeout_s: float = 15.0) -> None:
    own = os.readlink("/proc/self/ns/user")
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise OSError("namespace holder exited before it was mapped")
        try:
            if os.readlink(f"/proc/{process.pid}/ns/user") != own:
                return
        except OSError:
            pass
        time.sleep(0.01)
    raise OSError("namespace holder never entered its user namespace")
