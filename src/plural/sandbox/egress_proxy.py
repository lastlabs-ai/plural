"""A transparent egress proxy that refuses denied hosts on an open network.

Inside a sandbox, iptables sends the Agent's outbound port 80 and 443
connections here (see :mod:`plural.sandbox.egress`). The proxy reads the
server name from the TLS ClientHello (SNI) or the HTTP request, refuses a
denied host, and otherwise connects to the address the Agent asked for and
copies bytes both ways. It never terminates TLS, so it sees no content.

It runs as root from a single file with the standard library alone:

    python3 egress_proxy.py --port 15001 --deny-file deny.json --ready-file ready

A deny entry is a host name, which also denies its subdomains
(``api.openai.com``); a wildcard (``*.openai.azure.com`` denies subdomains
only, ``*-aiplatform.googleapis.com`` matches within one label); or an IP
address or CIDR range, matched against the address connected to.

This is best effort: an Agent on an open network can reach a denied service
through any host that relays for it. It stops direct use of a denied host.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import fnmatch
import ipaddress
import json
import socket
import struct
import sys
import time
from collections.abc import Callable, Iterable

MAX_HANDSHAKE = 65_536
"""Largest ClientHello the proxy reads before refusing the connection."""
MAX_HTTP_HEAD = 16_384
"""Largest HTTP request head the proxy reads before refusing the connection."""
READ_TIMEOUT_SECONDS = 10.0
CONNECT_TIMEOUT_SECONDS = 10.0
RESOLVE_TTL_SECONDS = 60.0
MAX_CONNECTIONS = 1_024
SO_ORIGINAL_DST = 80
TLS_ALERT_UNRECOGNIZED_NAME = b"\x15\x03\x01\x00\x02\x02\x70"
HTTP_FORBIDDEN = (
    b"HTTP/1.1 403 Forbidden\r\n"
    b"Content-Type: text/plain\r\n"
    b"Connection: close\r\n"
    b"Content-Length: 41\r\n\r\n"
    b"This Runtime's network denies this host.\n"
)


class Incomplete(Exception):
    """More bytes are needed before the name can be read."""


class Malformed(ValueError):
    """The bytes are not a request the proxy can read a name from."""


def normalize_host(value: str) -> str:
    """A host name as the proxy compares it: lower case, no port, no trailing dot.

    Returns:
        The normalized name, or an IP address in its standard form.

    Raises:
        Malformed: When ``value`` is not a host name or address.

    Examples:
        >>> normalize_host("API.OpenAI.com.")
        'api.openai.com'
        >>> normalize_host("[2001:DB8::1]:443")
        '2001:db8::1'
    """
    text = value.strip()
    if text.startswith("["):
        end = text.find("]")
        if end < 0:
            raise Malformed(f"unterminated IPv6 literal: {value!r}")
        text = text[1:end]
    elif text.count(":") == 1:
        text, _, port = text.partition(":")
        if not port.isdigit():
            raise Malformed(f"bad port in {value!r}")
    try:
        return str(ipaddress.ip_address(text))
    except ValueError:
        pass
    if text.endswith("."):
        text = text[:-1]
    try:
        text = text.encode("idna").decode("ascii") if not text.isascii() else text
    except UnicodeError as exc:
        raise Malformed(f"not a host name: {value!r}") from exc
    text = text.lower()
    labels = text.split(".")
    if not text or len(text) > 253 or any(not _label(item) for item in labels):
        raise Malformed(f"not a host name: {value!r}")
    return text


def _label(label: str) -> bool:
    if not 0 < len(label) <= 63 or label.startswith("-") or label.endswith("-"):
        return False
    return all(char.isalnum() or char in "-_" for char in label)


class DenyList:
    """Which hosts and addresses are denied.

    Examples:
        >>> deny = DenyList(["api.openai.com", "*.openai.azure.com", "10.0.0.0/8"])
        >>> deny.denies_host("API.openai.com."), deny.denies_host("eu.api.openai.com")
        (True, True)
        >>> deny.denies_host("openai.com"), deny.denies_host("openai.azure.com")
        (False, False)
        >>> deny.denies_host("acme.openai.azure.com"), deny.denies_address("10.1.2.3")
        (True, True)
    """

    def __init__(self, patterns: Iterable[str]) -> None:
        self.names: set[str] = set()
        self.subdomains: set[str] = set()
        self.globs: list[tuple[str, ...]] = []
        self.networks: list[ipaddress.IPv4Network | ipaddress.IPv6Network] = []
        for raw in patterns:
            pattern = raw.strip().lower()
            if pattern.endswith("."):
                pattern = pattern[:-1]
            if not pattern:
                continue
            try:
                self.networks.append(ipaddress.ip_network(pattern, strict=False))
                continue
            except ValueError:
                pass
            if pattern.startswith("*.") and "*" not in pattern[2:]:
                self.subdomains.add(normalize_host(pattern[2:]))
            elif "*" in pattern:
                labels = tuple(pattern.split("."))
                if any(not _label(item.replace("*", "a")) for item in labels):
                    raise ValueError(f"not a host pattern: {raw!r}")
                self.globs.append(labels)
            else:
                self.names.add(normalize_host(pattern))

    @property
    def resolvable(self) -> tuple[str, ...]:
        """The exact names, whose addresses the proxy also refuses."""
        return tuple(sorted(self.names))

    def denies_host(self, host: str) -> bool:
        """Whether a host name is denied, its subdomains included for a plain name.

        Returns:
            True when an entry matches.
        """
        try:
            name = normalize_host(host)
        except Malformed:
            return True
        with contextlib.suppress(ValueError):
            return self.denies_address(str(ipaddress.ip_address(name)))
        labels = name.split(".")
        for index in range(len(labels)):
            suffix = ".".join(labels[index:])
            if suffix in self.names or (index > 0 and suffix in self.subdomains):
                return True
        return any(
            len(glob) == len(labels)
            # No zip(strict=): the proxy runs on whatever Python the sandbox has.
            and all(fnmatch.fnmatchcase(label, part) for label, part in zip(labels, glob))  # noqa: B905
            for glob in self.globs
        )

    def denies_address(self, address: str) -> bool:
        """Whether an IP address is in a denied range.

        Returns:
            True when a CIDR or address entry contains it.
        """
        try:
            parsed = ipaddress.ip_address(address)
        except ValueError:
            return True
        return any(parsed in network for network in self.networks)


def parse_sni(data: bytes) -> str | None:
    """The server name in a TLS ClientHello, reassembled across records.

    Returns:
        The normalized name, or ``None`` when the ClientHello names none.

    Raises:
        Incomplete: When the ClientHello hasn't fully arrived.
        Malformed: When the bytes are not a well-formed ClientHello.
    """
    handshake = bytearray()
    offset = 0
    while True:
        if len(data) < offset + 5:
            raise Incomplete
        kind, major = data[offset], data[offset + 1]
        length = int.from_bytes(data[offset + 3 : offset + 5], "big")
        if kind != 22:
            raise Malformed("not a TLS handshake record")
        if major != 3:
            raise Malformed("not a TLS record version")
        if length == 0 or length > 18_432:
            raise Malformed("bad TLS record length")
        if len(data) < offset + 5 + length:
            raise Incomplete
        handshake += data[offset + 5 : offset + 5 + length]
        offset += 5 + length
        if len(handshake) >= 4:
            if handshake[0] != 1:
                raise Malformed("not a ClientHello")
            needed = 4 + int.from_bytes(handshake[1:4], "big")
            if needed > MAX_HANDSHAKE:
                raise Malformed("ClientHello too large")
            if len(handshake) >= needed:
                return _hello_server_name(bytes(handshake[4:needed]))


class _Cursor:
    def __init__(self, data: bytes) -> None:
        self.data = data
        self.offset = 0

    def take(self, count: int) -> bytes:
        end = self.offset + count
        if end > len(self.data):
            raise Malformed("truncated ClientHello")
        chunk = self.data[self.offset : end]
        self.offset = end
        return chunk

    def number(self, size: int) -> int:
        return int.from_bytes(self.take(size), "big")

    def vector(self, size: int) -> bytes:
        return self.take(self.number(size))

    @property
    def done(self) -> bool:
        return self.offset >= len(self.data)


def _hello_server_name(body: bytes) -> str | None:
    cursor = _Cursor(body)
    cursor.take(2 + 32)
    cursor.vector(1)
    if len(cursor.vector(2)) % 2:
        raise Malformed("odd cipher suite length")
    cursor.vector(1)
    if cursor.done:
        return None
    extensions = _Cursor(cursor.vector(2))
    if not cursor.done:
        raise Malformed("bytes after the extensions")
    found: str | None = None
    seen: set[int] = set()
    while not extensions.done:
        kind = extensions.number(2)
        payload = extensions.vector(2)
        if kind in seen:
            raise Malformed("repeated extension")
        seen.add(kind)
        if kind == 0:
            found = _server_name(payload)
    return found


def _server_name(payload: bytes) -> str | None:
    outer = _Cursor(payload)
    names = _Cursor(outer.vector(2))
    if not outer.done:
        raise Malformed("bytes after the server name list")
    found: str | None = None
    while not names.done:
        kind = names.number(1)
        value = names.vector(2)
        if kind != 0:
            continue
        if found is not None:
            raise Malformed("more than one host name")
        try:
            text = value.decode("ascii")
        except UnicodeDecodeError as exc:
            raise Malformed("non-ASCII server name") from exc
        found = normalize_host(text)
    return found


def parse_http_hosts(data: bytes) -> tuple[str, ...]:
    """Every host an HTTP request names: its Host header and an absolute or CONNECT target.

    Returns:
        The normalized names, empty when the request names none.

    Raises:
        Incomplete: When the request head hasn't fully arrived.
        Malformed: When it is not an HTTP/1 request head.
    """
    end = data.find(b"\r\n\r\n")
    if end < 0:
        if len(data) > MAX_HTTP_HEAD:
            raise Malformed("request head too large")
        raise Incomplete
    try:
        head = data[:end].decode("latin-1")
    except UnicodeDecodeError as exc:  # pragma: no cover - latin-1 decodes every byte
        raise Malformed("undecodable head") from exc
    lines = head.split("\r\n")
    parts = lines[0].split(" ")
    if len(parts) != 3 or not parts[2].startswith("HTTP/1."):
        raise Malformed("not an HTTP/1 request line")
    method, target = parts[0], parts[1]
    hosts: list[str] = []
    if method.upper() == "CONNECT":
        hosts.append(normalize_host(target))
    elif "://" in target:
        authority = target.split("://", 1)[1].split("/", 1)[0].rsplit("@", 1)[-1]
        hosts.append(normalize_host(authority))
    headers = [line.split(":", 1) for line in lines[1:]]
    values = [value.strip() for name, *rest in headers for value in rest if name.lower() == "host"]
    if any(len(item) != 2 for item in headers):
        raise Malformed("bad header line")
    if len(values) > 1:
        raise Malformed("more than one Host header")
    hosts.extend(normalize_host(value) for value in values)
    return tuple(dict.fromkeys(hosts))


def _is_address(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return False
    return True


class Policy:
    """Decides whether one connection may go through."""

    def __init__(self, deny: DenyList, *, now: Callable[[], float] = time.monotonic) -> None:
        self.deny = deny
        self.now = now
        self.denied_addresses: set[str] = set()
        self._resolved_at = -RESOLVE_TTL_SECONDS
        self._cache: dict[str, tuple[float, set[str]]] = {}

    async def resolve(self, host: str) -> set[str]:
        """The addresses a host has now, cached for a minute; empty when it has none.

        Returns:
            IP addresses as strings.
        """
        with contextlib.suppress(ValueError):
            return {str(ipaddress.ip_address(host))}
        cached = self._cache.get(host)
        if cached is not None and self.now() - cached[0] < RESOLVE_TTL_SECONDS:
            return cached[1]
        loop = asyncio.get_running_loop()
        try:
            infos = await asyncio.wait_for(
                loop.getaddrinfo(host, None, type=socket.SOCK_STREAM), READ_TIMEOUT_SECONDS
            )
        except (OSError, asyncio.TimeoutError, UnicodeError):
            infos = []
        found = {str(info[4][0]) for info in infos}
        self._cache[host] = (self.now(), found)
        return found

    async def refresh(self) -> None:
        """Re-resolve the denied names, at most once a minute."""
        if self.now() - self._resolved_at < RESOLVE_TTL_SECONDS:
            return
        self._resolved_at = self.now()
        found: set[str] = set()
        for name in self.deny.resolvable:
            found |= await self.resolve(name)
        self.denied_addresses = found

    async def refuse(self, hosts: tuple[str, ...], address: str) -> str | None:
        """Why a connection to ``address`` naming ``hosts`` is refused, or ``None``.

        A connection must name a host. It is refused when a host is denied,
        when the address is in a denied range, or when the address serves a
        denied name and no host name it gives resolves to it, so naming an
        allowed host doesn't reach a denied one's address. Another site that
        shares the address (a CDN's) still gets through.

        Returns:
            The reason, or ``None`` to let it through.
        """
        if not hosts:
            return "names no host"
        for host in hosts:
            if self.deny.denies_host(host):
                return f"{host} is denied"
        if self.deny.denies_address(address):
            return f"{address} is in a denied range"
        await self.refresh()
        if address in self.denied_addresses:
            for host in hosts:
                if not _is_address(host) and address in await self.resolve(host):
                    return None
            return f"{address} serves a denied host"
        return None


def original_destination(sock: socket.socket) -> tuple[str, int]:
    """The address a redirected connection was sent to, before iptables rewrote it.

    Returns:
        IPv4 address and port.
    """
    raw = sock.getsockopt(socket.SOL_IP, SO_ORIGINAL_DST, 16)
    port, packed = struct.unpack_from("!2xH4s", raw)
    return socket.inet_ntoa(packed), port


async def _read_name(reader: asyncio.StreamReader) -> tuple[bytes, bool, tuple[str, ...]]:
    buffer = b""
    limit = MAX_HANDSHAKE + 5 * 8
    while True:
        chunk = await asyncio.wait_for(reader.read(4096), READ_TIMEOUT_SECONDS)
        if not chunk:
            raise Malformed("closed before naming a host")
        buffer += chunk
        tls = buffer[0] == 22
        try:
            if tls:
                name = parse_sni(buffer)
                return buffer, True, (name,) if name else ()
            return buffer, False, parse_http_hosts(buffer)
        except Incomplete:
            if len(buffer) > limit:
                raise Malformed("too large") from None


async def _pipe(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    try:
        while True:
            chunk = await reader.read(65_536)
            if not chunk:
                break
            writer.write(chunk)
            await writer.drain()
    except (ConnectionError, OSError):
        pass
    finally:
        with contextlib.suppress(Exception):
            if writer.can_write_eof():
                writer.write_eof()


class EgressProxy:
    """The proxy server: one listener for redirected HTTP and HTTPS connections."""

    def __init__(
        self,
        policy: Policy,
        *,
        destination: Callable[[socket.socket], tuple[str, int]] = original_destination,
        log: Callable[[str], None] | None = None,
        allow_loopback: bool = False,
    ) -> None:
        self.policy = policy
        self.destination = destination
        self.allow_loopback = allow_loopback
        self.log = log or (lambda line: print(line, file=sys.stderr, flush=True))
        self._slots = asyncio.Semaphore(MAX_CONNECTIONS)

    async def handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        """Serve one redirected connection."""
        if self._slots.locked():
            writer.close()
            return
        async with self._slots:
            try:
                await self._serve(reader, writer)
            except (Malformed, asyncio.TimeoutError, ConnectionError, OSError) as exc:
                self.log(f"refused: {exc or type(exc).__name__}")
            finally:
                with contextlib.suppress(Exception):
                    writer.close()

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        sock = writer.get_extra_info("socket")
        address, port = self.destination(sock)
        if ipaddress.ip_address(address).is_loopback and not self.allow_loopback:
            raise Malformed(f"loopback destination {address}:{port}")
        buffer, tls, hosts = await _read_name(reader)
        reason = await self.policy.refuse(hosts, address)
        if reason is not None:
            self.log(f"denied {address}:{port}: {reason}")
            writer.write(TLS_ALERT_UNRECOGNIZED_NAME if tls else HTTP_FORBIDDEN)
            with contextlib.suppress(Exception):
                await writer.drain()
            return
        upstream_reader, upstream_writer = await asyncio.wait_for(
            asyncio.open_connection(address, port), CONNECT_TIMEOUT_SECONDS
        )
        try:
            upstream_writer.write(buffer)
            await upstream_writer.drain()
            await asyncio.gather(_pipe(reader, upstream_writer), _pipe(upstream_reader, writer))
        finally:
            with contextlib.suppress(Exception):
                upstream_writer.close()


async def serve(
    port: int, deny: DenyList, *, host: str = "127.0.0.1", ready_file: str | None = None
) -> None:
    """Listen on ``host:port`` until killed, writing ``ready_file`` once listening."""
    proxy = EgressProxy(Policy(deny))
    server = await asyncio.start_server(proxy.handle, host, port, reuse_address=True)
    if ready_file:
        with open(ready_file, "w", encoding="utf-8") as handle:
            handle.write(f"{port}\n")
    async with server:
        await server.serve_forever()


def main(argv: list[str] | None = None) -> int:
    """Run the proxy from the command line.

    Returns:
        The exit code.
    """
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--deny-file", required=True)
    parser.add_argument("--ready-file")
    args = parser.parse_args(argv)
    with open(args.deny_file, encoding="utf-8") as handle:
        deny = DenyList(json.load(handle))
    with contextlib.suppress(KeyboardInterrupt):
        asyncio.run(serve(args.port, deny, ready_file=args.ready_file))
    return 0


if __name__ == "__main__":  # pragma: no cover - runs inside a sandbox
    sys.exit(main())
