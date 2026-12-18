"""Enforce a ``deny`` list on an open network, inside a sandbox, for the Agent's users only.

Daytona has no denylist, so Plural keeps one itself. During setup, as root,
remotely through the provider (:func:`enforce_deny_list`) or in the sandbox the
caller runs in, as a detached or live run does (:func:`install_local`):

1. :mod:`plural.sandbox.egress_proxy` starts as root on ``127.0.0.1``.
2. iptables rules that match each Agent user's UID (``-m owner``) send its
   outbound TCP to ports 80 and 443 to the proxy, which refuses denied hosts
   by SNI or ``Host`` and passes everything else through.
3. The same users may send DNS only to the resolvers in ``/etc/resolv.conf``
   and reach loopback; every other outbound packet of theirs is rejected,
   over IPv4 and IPv6.

The App host's user, root, and the sandbox's default user are not matched,
so an App still reaches a denied host such as its trading API. Rules apply
per UID, so an Agent user that could become root could remove them; the
isolation checks (ISO-2) are what rule that out.
"""

from __future__ import annotations

import asyncio
import json
import os
import secrets
import shlex
import shutil
import tempfile
from collections.abc import Awaitable, Callable, Sequence
from pathlib import Path

from plural.common import FrozenModel
from plural.sandbox.base import SandboxProvider
from plural.sandbox.models import ExecRequest, FileUpload, SandboxError, SandboxHandle

PROXY_PORT = 15001
EGRESS_DIR = "/opt/plural-egress"
CHAIN = "PLURAL_EGRESS"
INSTALL_PACKAGES = (
    "command -v iptables >/dev/null 2>&1 || "
    "{ command -v apt-get >/dev/null 2>&1 && "
    "DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-install-recommends iptables "
    ">/dev/null 2>&1 || { apt-get update -qq >/dev/null 2>&1 && "
    "DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-install-recommends iptables "
    ">/dev/null 2>&1; }; } || true"
)


class EgressEnforcement(FrozenModel):
    """What the setup put in place.

    Attributes:
        users: The Agent users whose traffic goes through the proxy.
        hosts: The expanded deny list the proxy enforces.
        port: The proxy's port.
        ipv6: ``"filtered"`` when ip6tables rejects the users' IPv6 egress,
            ``"absent"`` when the sandbox has no IPv6 beyond loopback.
    """

    users: tuple[str, ...]
    hosts: tuple[str, ...]
    port: int = PROXY_PORT
    ipv6: str = "filtered"


def _users_block(users: Sequence[str | int]) -> str:
    names = " ".join(shlex.quote(str(item)) for item in users)
    return (
        "uids=''\n"
        f"for name in {names}; do\n"
        '    case "$name" in\n'
        '        *[!0-9]*) uid=$(id -u "$name") || { echo "no user $name" >&2; exit 4; } ;;\n'
        "        *) uid=$name ;;\n"
        "    esac\n"
        '    [ "$uid" != 0 ] || { echo "$name is root" >&2; exit 4; }\n'
        '    uids="$uids $uid"\n'
        "done\n"
    )


_TO_PROXY = "-d 127.0.0.0/8 -p tcp --dport {port}"
"""A redirected connection, as the filter table sees it: to the proxy's port on loopback."""


def egress_rules(port: int = PROXY_PORT, *, table: str = "iptables") -> list[str]:
    """The iptables commands that build the chains the Agent users' traffic jumps to, in order.

    Returns:
        Shell command lines.
    """
    if table == "ip6tables":
        return [
            f"ip6tables -N {CHAIN} 2>/dev/null || ip6tables -F {CHAIN}",
            f"ip6tables -A {CHAIN} -o lo -j ACCEPT",
            f"ip6tables -A {CHAIN} -p tcp -j REJECT --reject-with tcp-reset",
            f"ip6tables -A {CHAIN} -j REJECT",
        ]
    return [
        f"iptables -t nat -N {CHAIN} 2>/dev/null || iptables -t nat -F {CHAIN}",
        f"iptables -t nat -A {CHAIN} -d 127.0.0.0/8 -j RETURN",
        f"iptables -t nat -A {CHAIN} -p tcp --dport 80 -j REDIRECT --to-ports {port}",
        f"iptables -t nat -A {CHAIN} -p tcp --dport 443 -j REDIRECT --to-ports {port}",
        f"iptables -N {CHAIN} 2>/dev/null || iptables -F {CHAIN}",
        f"iptables -A {CHAIN} -o lo -j ACCEPT",
        # A connection the nat rules redirected to the proxy still shows its first
        # route's interface here, not lo, so it is let through by where it now goes.
        f"iptables -A {CHAIN} {_TO_PROXY.format(port=port)} -j ACCEPT",
    ]


def setup_script(
    users: Sequence[str | int],
    port: int = PROXY_PORT,
    *,
    egress_dir: str = EGRESS_DIR,
    owner: str = "-o root -g root",
) -> str:
    """The root shell script that starts the proxy and installs the rules, idempotently.

    Its argument is the staging folder holding ``egress_proxy.py`` and
    ``deny.json``. ``users`` are names or UIDs. Run again, in the same sandbox
    or after it restarted, it keeps a running proxy whose files are unchanged
    and chains that are intact, and only adds what is missing, so other
    Trials' connections aren't dropped. It exits non-zero, with the reason on
    stderr, when it can't enforce the list. On success it prints
    ``proxy=kept|started``, ``rules=kept|installed`` and ``ipv6=filtered|absent``.

    Args:
        users: The Agent users, by name or UID; never root.
        port: The proxy's port.
        egress_dir: Where the proxy and its deny list live, root-owned.
        owner: ``install`` flags that make them root's.

    Returns:
        The script.
    """
    if not users:
        raise ValueError("a deny list needs at least one Agent user")
    rules = "\n".join(egress_rules(port))
    rules6 = "\n".join(egress_rules(port, table="ip6tables"))
    directory = shlex.quote(egress_dir)
    to_proxy = _TO_PROXY.format(port=port)
    return f"""set -eu
stage=$1
dir={directory}
{INSTALL_PACKAGES}
command -v iptables >/dev/null 2>&1 || {{ echo "iptables is not installed" >&2; exit 3; }}
iptables -t nat -L OUTPUT -n >/dev/null 2>&1 || {{
    echo "iptables can't change this sandbox's rules (it needs NET_ADMIN)" >&2; exit 3; }}
command -v python3 >/dev/null 2>&1 || {{ echo "python3 is not installed" >&2; exit 3; }}
{_users_block(users)}
alive() {{
    [ -n "$1" ] && kill -0 "$1" 2>/dev/null || return 1
    {{ tr '\\000' ' ' <"/proc/$1/cmdline" 2>/dev/null || ps -o args= -p "$1" 2>/dev/null; }} \\
        | grep -q egress_proxy
}}
install -d -m 0755 {owner} "$dir"
changed=0
for file in egress_proxy.py deny.json; do
    if ! cmp -s "$stage/$file" "$dir/$file"; then
        install -m 0644 {owner} "$stage/$file" "$dir/$file"
        changed=1
    fi
done
rm -rf -- "$stage"
pid=$(cat "$dir/proxy.pid" 2>/dev/null || true)
if [ "$changed" = 0 ] && alive "$pid"; then
    echo proxy=kept
else
    if alive "$pid"; then
        kill "$pid" 2>/dev/null || true
        tries=0
        while kill -0 "$pid" 2>/dev/null; do
            tries=$((tries + 1))
            [ "$tries" -le 50 ] || kill -9 "$pid" 2>/dev/null || true
            sleep 0.1
        done
    fi
    rm -f "$dir/ready"
    nohup setsid python3 "$dir/egress_proxy.py" --port {port} \\
        --deny-file "$dir/deny.json" --ready-file "$dir/ready" \\
        >>"$dir/proxy.log" 2>&1 </dev/null &
    echo $! >"$dir/proxy.pid"
    tries=0
    until [ -s "$dir/ready" ]; do
        tries=$((tries + 1))
        if [ "$tries" -gt 100 ]; then
            echo "the egress proxy did not start" >&2
            tail -5 "$dir/proxy.log" >&2
            exit 5
        fi
        sleep 0.1
    done
    echo proxy=started
fi
if iptables -t nat -C {CHAIN} -p tcp --dport 443 -j REDIRECT --to-ports {port} 2>/dev/null \\
    && iptables -C {CHAIN} {to_proxy} -j ACCEPT 2>/dev/null \\
    && iptables -C {CHAIN} -j REJECT 2>/dev/null; then
    echo rules=kept
else
{_indent(rules)}
    for ns in $(awk '$1 == "nameserver" {{print $2}}' /etc/resolv.conf 2>/dev/null); do
        case "$ns" in
            *:*) continue ;;
            127.*) continue ;;
        esac
        iptables -A {CHAIN} -d "$ns" -p udp --dport 53 -j ACCEPT
        iptables -A {CHAIN} -d "$ns" -p tcp --dport 53 -j ACCEPT
    done
    iptables -A {CHAIN} -p tcp -j REJECT --reject-with tcp-reset
    iptables -A {CHAIN} -j REJECT
    echo rules=installed
fi
for uid in $uids; do
    iptables -t nat -C OUTPUT -m owner --uid-owner "$uid" -j {CHAIN} 2>/dev/null \\
        || iptables -t nat -I OUTPUT 1 -m owner --uid-owner "$uid" -j {CHAIN}
    iptables -C OUTPUT -m owner --uid-owner "$uid" -j {CHAIN} 2>/dev/null \\
        || iptables -I OUTPUT 1 -m owner --uid-owner "$uid" -j {CHAIN}
done
if command -v ip6tables >/dev/null 2>&1 && ip6tables -L OUTPUT -n >/dev/null 2>&1; then
    if ! ip6tables -C {CHAIN} -j REJECT 2>/dev/null; then
{_indent(_indent(rules6))}
    fi
    for uid in $uids; do
        ip6tables -C OUTPUT -m owner --uid-owner "$uid" -j {CHAIN} 2>/dev/null \\
            || ip6tables -I OUTPUT 1 -m owner --uid-owner "$uid" -j {CHAIN}
    done
    echo ipv6=filtered
elif awk '$6 != "lo" {{found=1}} END {{exit !found}}' /proc/net/if_inet6 2>/dev/null; then
    echo "IPv6 is up, but ip6tables can't filter it" >&2; exit 3
else
    echo ipv6=absent
fi
"""


def _indent(text: str) -> str:
    return "\n".join(f"    {line}" for line in text.splitlines())


def _proxy_source() -> bytes:
    return (Path(__file__).with_name("egress_proxy.py")).read_bytes()


async def enforce_deny_list(
    provider: SandboxProvider,
    handle: SandboxHandle,
    *,
    users: Sequence[str | None],
    hosts: Sequence[str],
    port: int = PROXY_PORT,
) -> EgressEnforcement:
    """Start the proxy and route ``users``' traffic through it, as root.

    Returns:
        What was put in place.

    Raises:
        SandboxError: When the sandbox can't enforce the list. The Trial must
            not run then: the Agent would reach the hosts it denies.
    """
    if not users or any(not item or item == "root" for item in users):
        raise SandboxError(
            f"Runtime {provider.name} can't enforce a deny list here: every Agent must run "
            "as an OS user of its own, apart from the App host, and this sandbox gave it none."
        )
    named = tuple(dict.fromkeys(item for item in users if item))
    local = getattr(provider, "enforce_deny_list", None)
    if local is not None:
        enforced: EgressEnforcement = await local(handle, users=named, hosts=tuple(hosts))
        return enforced
    stage = f"/tmp/plural-egress-{secrets.token_hex(8)}"
    await provider.upload_files(
        handle,
        [
            FileUpload(path="egress_proxy.py", data=_proxy_source(), mode=0o644),
            FileUpload(path="deny.json", data=json.dumps(list(hosts)).encode(), mode=0o644),
        ],
        root=stage,
    )
    result = await provider.exec(
        handle,
        ExecRequest(
            command=("sh", "-c", setup_script(named, port), "plural", stage),
            cwd="/",
            timeout_seconds=300,
            user="root",
        ),
    )
    output = (result.stdout + result.stderr).decode(errors="replace")
    if result.timed_out or result.exit_code != 0:
        raise SandboxError(
            f"Runtime {provider.name} could not enforce the deny list: "
            f"{output.strip()[-400:] or 'setup timed out'}"
        )
    ipv6 = "absent" if "ipv6=absent" in output else "filtered"
    return EgressEnforcement(users=named, hosts=tuple(hosts), port=port, ipv6=ipv6)


class NetworkEnforcement(FrozenModel):
    """A deny list enforced in the sandbox this process runs in.

    Attributes:
        hosts: The expanded deny list the proxy enforces.
        agent_uids: The users whose traffic goes through the proxy.
        exempt_uids: Users that must never be matched, such as the App host's.
            Root is always exempt.
        port: The proxy's port.
        ipv6: ``"filtered"`` or ``"absent"``.
        changed: False when the proxy and rules were already in place, as
            after another Trial in the same sandbox.
        enforced: Always True on return; a Trial records it as
            ``TrustFacts.egress_enforced``.
    """

    hosts: tuple[str, ...]
    agent_uids: tuple[int, ...]
    exempt_uids: tuple[int, ...] = ()
    port: int = PROXY_PORT
    ipv6: str = "filtered"
    changed: bool = True
    enforced: bool = True


Runner = Callable[[Sequence[str]], Awaitable[tuple[int, bytes]]]


async def _run_command(command: Sequence[str]) -> tuple[int, bytes]:
    process = await asyncio.create_subprocess_exec(
        *command,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )
    try:
        output, _ = await asyncio.wait_for(process.communicate(), 300)
    except asyncio.TimeoutError:
        process.kill()
        await process.wait()
        return 124, b"setup timed out"
    return process.returncode or 0, output


async def install_local(
    hosts: Sequence[str],
    agent_uids: Sequence[int],
    exempt_uids: Sequence[int] = (),
    *,
    port: int = PROXY_PORT,
    run: Runner | None = None,
    egress_dir: str = EGRESS_DIR,
    owner: str = "-o root -g root",
) -> NetworkEnforcement:
    """Enforce ``hosts`` for ``agent_uids`` in the sandbox this process runs in.

    The detached run's provider and the live runner call this. It runs the
    same root script as :func:`enforce_deny_list`, through ``sudo -n`` unless
    this process is root, and is idempotent.

    Returns:
        What is in place.

    Raises:
        SandboxError: When the list can't be enforced, or a UID is root or exempt.
    """
    agents = tuple(dict.fromkeys(int(uid) for uid in agent_uids))
    exempt = tuple(dict.fromkeys(int(uid) for uid in exempt_uids))
    if not agents or 0 in agents:
        raise SandboxError("A deny list needs Agent users of their own, never root.")
    overlap = sorted(set(agents) & set(exempt))
    if overlap:
        raise SandboxError(
            f"UID {overlap[0]} is both an Agent user and exempt; the App host must not "
            "share the Agent's user."
        )
    stage = Path(tempfile.mkdtemp(prefix="plural-egress-"))
    try:
        stage.chmod(0o755)
        (stage / "egress_proxy.py").write_bytes(_proxy_source())
        (stage / "deny.json").write_text(json.dumps(list(hosts)), encoding="utf-8")
        script = setup_script(agents, port, egress_dir=egress_dir, owner=owner)
        command: tuple[str, ...] = ("sh", "-c", script, "plural", str(stage))
        if os.geteuid() != 0:
            command = ("sudo", "-n", *command)
        code, raw = await (run or _run_command)(command)
    finally:
        shutil.rmtree(stage, ignore_errors=True)
    output = raw.decode(errors="replace")
    if code != 0:
        raise SandboxError(
            f"Plural could not enforce the deny list in this sandbox: "
            f"{output.strip()[-400:] or 'setup failed'}"
        )
    return NetworkEnforcement(
        hosts=tuple(hosts),
        agent_uids=agents,
        exempt_uids=exempt,
        port=port,
        ipv6="absent" if "ipv6=absent" in output else "filtered",
        changed="proxy=kept" not in output or "rules=kept" not in output,
    )


__all__ = [
    "CHAIN",
    "EGRESS_DIR",
    "PROXY_PORT",
    "EgressEnforcement",
    "NetworkEnforcement",
    "egress_rules",
    "enforce_deny_list",
    "install_local",
    "setup_script",
]
