"""Enforce a ``deny`` list on an open network, inside a sandbox, for the Agent's users only.

Daytona has no denylist, so Plural keeps one itself. During setup, as root:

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

import json
import secrets
import shlex
from collections.abc import Sequence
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


def _users_block(users: Sequence[str]) -> str:
    names = " ".join(shlex.quote(item) for item in users)
    return (
        "uids=''\n"
        f"for name in {names}; do\n"
        '    uid=$(id -u "$name") || { echo "no user $name" >&2; exit 4; }\n'
        '    [ "$uid" != 0 ] || { echo "$name is root" >&2; exit 4; }\n'
        '    uids="$uids $uid"\n'
        "done\n"
    )


def egress_rules(port: int = PROXY_PORT, *, table: str = "iptables") -> list[str]:
    """The iptables commands that route and limit the Agent users' traffic, in order.

    Each uses ``$uid`` for one user, and ``$ns`` for one resolver, as the
    setup script loops over them.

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
    ]


def setup_script(users: Sequence[str], port: int = PROXY_PORT) -> str:
    """The root shell script that starts the proxy and installs the rules.

    Its arguments are the staging folder holding ``egress_proxy.py`` and
    ``deny.json``. It exits non-zero, with the reason on stderr, when it can't
    enforce the list, and prints ``ipv6=filtered`` or ``ipv6=absent`` when it can.

    Returns:
        The script.
    """
    if not users:
        raise ValueError("a deny list needs at least one Agent user")
    rules = "\n".join(egress_rules(port))
    rules6 = "\n".join(egress_rules(port, table="ip6tables"))
    return f"""set -eu
stage=$1
{INSTALL_PACKAGES}
command -v iptables >/dev/null 2>&1 || {{ echo "iptables is not installed" >&2; exit 3; }}
iptables -t nat -L OUTPUT -n >/dev/null 2>&1 || {{
    echo "iptables can't change this sandbox's rules (it needs NET_ADMIN)" >&2; exit 3; }}
command -v python3 >/dev/null 2>&1 || {{ echo "python3 is not installed" >&2; exit 3; }}
{_users_block(users)}
install -d -m 0755 -o root -g root {EGRESS_DIR}
install -m 0644 -o root -g root "$stage/egress_proxy.py" {EGRESS_DIR}/egress_proxy.py
install -m 0644 -o root -g root "$stage/deny.json" {EGRESS_DIR}/deny.json
rm -rf -- "$stage"
rm -f {EGRESS_DIR}/ready
nohup setsid python3 {EGRESS_DIR}/egress_proxy.py --port {port} \\
    --deny-file {EGRESS_DIR}/deny.json --ready-file {EGRESS_DIR}/ready \\
    >>{EGRESS_DIR}/proxy.log 2>&1 </dev/null &
tries=0
until [ -s {EGRESS_DIR}/ready ]; do
    tries=$((tries + 1))
    if [ "$tries" -gt 100 ]; then
        echo "the egress proxy did not start" >&2
        tail -5 {EGRESS_DIR}/proxy.log >&2
        exit 5
    fi
    sleep 0.1
done
{rules}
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
for uid in $uids; do
    iptables -t nat -C OUTPUT -m owner --uid-owner "$uid" -j {CHAIN} 2>/dev/null \\
        || iptables -t nat -I OUTPUT 1 -m owner --uid-owner "$uid" -j {CHAIN}
    iptables -C OUTPUT -m owner --uid-owner "$uid" -j {CHAIN} 2>/dev/null \\
        || iptables -I OUTPUT 1 -m owner --uid-owner "$uid" -j {CHAIN}
done
if command -v ip6tables >/dev/null 2>&1 && ip6tables -L OUTPUT -n >/dev/null 2>&1; then
{_indent(rules6)}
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


__all__ = [
    "CHAIN",
    "EGRESS_DIR",
    "PROXY_PORT",
    "EgressEnforcement",
    "egress_rules",
    "enforce_deny_list",
    "setup_script",
]
