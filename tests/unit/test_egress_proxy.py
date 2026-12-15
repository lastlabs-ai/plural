"""The egress proxy reads the host an Agent asks for and refuses denied ones."""

from __future__ import annotations

import asyncio
import json
import socket
import ssl
import struct
from collections.abc import AsyncIterator
from pathlib import Path

import pytest

from plural.sandbox import egress_proxy
from plural.sandbox.egress_proxy import (
    TLS_ALERT_UNRECOGNIZED_NAME,
    DenyList,
    EgressProxy,
    Incomplete,
    Malformed,
    Policy,
    normalize_host,
    parse_http_hosts,
    parse_sni,
)


def _client_hello(server_name: str | None) -> bytes:
    """A real ClientHello, as Python's ssl module sends it."""
    context = ssl.create_default_context()
    if server_name is None:
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
    incoming, outgoing = ssl.MemoryBIO(), ssl.MemoryBIO()
    tls = context.wrap_bio(incoming, outgoing, server_hostname=server_name)
    with pytest.raises(ssl.SSLWantReadError):
        tls.do_handshake()
    return outgoing.read()


def _records(hello: bytes, size: int) -> bytes:
    """The same handshake split into TLS records of at most ``size`` bytes."""
    assert hello[0] == 22
    version = hello[1:3]
    body = hello[5 : 5 + int.from_bytes(hello[3:5], "big")]
    chunks = [body[index : index + size] for index in range(0, len(body), size)]
    return b"".join(b"\x16" + version + len(chunk).to_bytes(2, "big") + chunk for chunk in chunks)


def _hello_with_extensions(extensions: bytes) -> bytes:
    body = b"\x03\x03" + b"\x00" * 32 + b"\x00" + b"\x00\x02\x13\x01" + b"\x01\x00"
    body += len(extensions).to_bytes(2, "big") + extensions
    handshake = b"\x01" + len(body).to_bytes(3, "big") + body
    return b"\x16\x03\x01" + len(handshake).to_bytes(2, "big") + handshake


def _sni_extension(*names: bytes, kind: int = 0) -> bytes:
    entries = b"".join(bytes([kind]) + len(name).to_bytes(2, "big") + name for name in names)
    payload = len(entries).to_bytes(2, "big") + entries
    return b"\x00\x00" + len(payload).to_bytes(2, "big") + payload


def test_it_reads_the_server_name_from_a_real_client_hello() -> None:
    assert parse_sni(_client_hello("API.OpenAI.com")) == "api.openai.com"
    assert parse_sni(_client_hello(None)) is None


def test_a_client_hello_split_across_records_reads_the_same() -> None:
    hello = _client_hello("data.alpaca.markets")
    assert parse_sni(_records(hello, 7)) == "data.alpaca.markets"
    assert parse_sni(_records(hello, 1)) == "data.alpaca.markets"


def test_a_client_hello_that_has_not_fully_arrived_asks_for_more() -> None:
    hello = _records(_client_hello("example.com"), 50)
    for end in (0, 1, 4, 5, 6, 60, len(hello) - 1):
        with pytest.raises(Incomplete):
            parse_sni(hello[:end])
    assert parse_sni(hello) == "example.com"


@pytest.mark.parametrize(
    "data",
    [
        b"\x17\x03\x03\x00\x05hello",  # application data, not a handshake
        b"\x16\x02\x00\x00\x05hello",  # SSL 2 record version
        b"\x16\x03\x01\x00\x00",  # empty record
        b"\x16\x03\x01\x00\x04\x02\x00\x00\x00",  # ServerHello, not ClientHello
        b"\x16\x03\x01\x00\x06\x01\x00\x00\x02\x03\x03",  # ends inside the random
        b"\x16\x03\x01\x00\x04\x01\x01\x00\x00",  # claims a 64 KiB ClientHello
    ],
)
def test_bytes_that_are_not_a_client_hello_are_malformed(data: bytes) -> None:
    with pytest.raises(Malformed):
        parse_sni(data)


def test_a_client_hello_naming_two_hosts_or_a_bad_name_is_malformed() -> None:
    assert parse_sni(_hello_with_extensions(_sni_extension(b"example.com"))) == "example.com"
    assert parse_sni(_hello_with_extensions(_sni_extension(b"Example.COM."))) == "example.com"
    with pytest.raises(Malformed):
        parse_sni(_hello_with_extensions(_sni_extension(b"a.com", b"b.com")))
    with pytest.raises(Malformed):
        parse_sni(_hello_with_extensions(_sni_extension(b"a.com") + _sni_extension(b"b.com")))
    with pytest.raises(Malformed):
        parse_sni(_hello_with_extensions(_sni_extension("bücher.de".encode())))
    with pytest.raises(Malformed):
        parse_sni(_hello_with_extensions(_sni_extension(b"bad host")))
    with pytest.raises(Malformed):
        parse_sni(_hello_with_extensions(b"\x00\x00\x00\x09\x00"))
    assert parse_sni(_hello_with_extensions(_sni_extension(b"x", kind=1))) is None
    assert parse_sni(_hello_with_extensions(b"")) is None


def test_it_reads_every_host_an_http_request_names() -> None:
    assert parse_http_hosts(b"GET / HTTP/1.1\r\nHost: Example.COM.:80\r\n\r\n") == ("example.com",)
    assert parse_http_hosts(b"GET http://api.openai.com/v1 HTTP/1.1\r\nHost: a.com\r\n\r\n") == (
        "api.openai.com",
        "a.com",
    )
    assert parse_http_hosts(b"CONNECT api.anthropic.com:443 HTTP/1.1\r\n\r\n") == (
        "api.anthropic.com",
    )
    assert parse_http_hosts(b"GET / HTTP/1.0\r\n\r\n") == ()
    assert parse_http_hosts(b"GET / HTTP/1.1\r\nhost: [2001:DB8::1]:80\r\n\r\n") == ("2001:db8::1",)


def test_an_http_request_that_is_incomplete_or_ambiguous_is_not_let_through() -> None:
    with pytest.raises(Incomplete):
        parse_http_hosts(b"GET / HTTP/1.1\r\nHost: example.com\r\n")
    with pytest.raises(Malformed):
        parse_http_hosts(b"GET / HTTP/1.1\r\nHost: a.com\r\nHost: b.com\r\n\r\n")
    with pytest.raises(Malformed):
        parse_http_hosts(b"SSH-2.0-OpenSSH\r\n\r\n")
    with pytest.raises(Malformed):
        parse_http_hosts(b"GET / HTTP/1.1\r\nbroken header\r\n\r\n")
    with pytest.raises(Malformed):
        parse_http_hosts(b"GET / HTTP/1.1\r\nX: " + b"a" * egress_proxy.MAX_HTTP_HEAD)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("Example.COM", "example.com"),
        ("example.com.", "example.com"),
        ("example.com:8443", "example.com"),
        ("10.0.0.1", "10.0.0.1"),
        ("[::1]", "::1"),
        ("bücher.de", "xn--bcher-kva.de"),
    ],
)
def test_host_names_compare_lower_case_without_a_port_or_trailing_dot(
    value: str, expected: str
) -> None:
    assert normalize_host(value) == expected


@pytest.mark.parametrize("value", ["", "a..b", "-a.com", "a b.com", "x" * 64 + ".com", "[::1"])
def test_a_string_that_is_no_host_name_is_malformed(value: str) -> None:
    with pytest.raises(Malformed):
        normalize_host(value)


def test_the_deny_list_matches_names_subdomains_wildcards_and_addresses() -> None:
    deny = DenyList(
        [
            "api.openai.com",
            "*.openai.azure.com",
            "bedrock-runtime.*.amazonaws.com",
            "*-aiplatform.googleapis.com",
            "Alpaca.Markets.",
            "203.0.113.0/24",
        ]
    )
    for host in (
        "api.openai.com",
        "API.OPENAI.COM.",
        "eu.api.openai.com",
        "acme.openai.azure.com",
        "bedrock-runtime.us-east-1.amazonaws.com",
        "us-central1-aiplatform.googleapis.com",
        "alpaca.markets",
        "paper-api.alpaca.markets",
        "203.0.113.9",
        "bad host name",
    ):
        assert deny.denies_host(host), host
    for host in (
        "openai.com",
        "platform.openai.com",
        "openai.azure.com",
        "s3.us-east-1.amazonaws.com",
        "bedrock-runtime.amazonaws.com",
        "aiplatform.googleapis.com.evil.com",
        "notalpaca.markets",
        "example.com",
        "198.51.100.1",
    ):
        assert not deny.denies_host(host), host
    assert deny.denies_address("203.0.113.200") and not deny.denies_address("8.8.8.8")
    assert deny.resolvable == ("alpaca.markets", "api.openai.com")
    with pytest.raises((ValueError, Malformed)):
        DenyList(["bad*pattern!.com"])


class _Resolver(Policy):
    def __init__(self, deny: DenyList, addresses: dict[str, set[str]]) -> None:
        super().__init__(deny)
        self.addresses = addresses

    async def resolve(self, host: str) -> set[str]:
        if host in self.addresses:
            return self.addresses[host]
        return await super().resolve(host) if host[0].isdigit() else set()


async def test_the_policy_refuses_a_denied_host_and_its_address_under_another_name() -> None:
    policy = _Resolver(
        DenyList(["api.openai.com"]),
        {
            "api.openai.com": {"203.0.113.10"},
            "example.com": {"198.51.100.7"},
            "cdn-neighbor.com": {"203.0.113.10"},
        },
    )
    assert await policy.refuse((), "198.51.100.7") == "names no host"
    assert await policy.refuse(("api.openai.com",), "198.51.100.7") == "api.openai.com is denied"
    assert await policy.refuse(("example.com",), "198.51.100.7") is None
    assert await policy.refuse(("example.com",), "203.0.113.10") == (
        "203.0.113.10 serves a denied host"
    )
    assert await policy.refuse(("203.0.113.10",), "203.0.113.10") == (
        "203.0.113.10 serves a denied host"
    )
    assert await policy.refuse(("cdn-neighbor.com",), "203.0.113.10") is None


class _Upstream:
    def __init__(self) -> None:
        self.received = bytearray()
        self.connections = 0

    async def handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.connections += 1
        data = await reader.read(65_536)
        self.received += data
        writer.write(b"upstream:" + data[:4])
        await writer.drain()
        writer.close()


@pytest.fixture
async def proxied() -> AsyncIterator[tuple[int, _Upstream]]:
    upstream = _Upstream()
    upstream_server = await asyncio.start_server(upstream.handle, "127.0.0.1", 0)
    upstream_port = upstream_server.sockets[0].getsockname()[1]
    policy = _Resolver(DenyList(["api.openai.com", "alpaca.markets"]), {})
    proxy = EgressProxy(
        policy,
        destination=lambda _sock: ("127.0.0.1", upstream_port),
        log=lambda _line: None,
        allow_loopback=True,
    )
    proxy_server = await asyncio.start_server(proxy.handle, "127.0.0.1", 0)
    try:
        yield proxy_server.sockets[0].getsockname()[1], upstream
    finally:
        proxy_server.close()
        upstream_server.close()


async def _exchange(port: int, data: bytes) -> bytes:
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    writer.write(data)
    await writer.drain()
    try:
        reply = await asyncio.wait_for(reader.read(65_536), 5)
    except ConnectionResetError:
        reply = b""
    writer.close()
    return reply


async def test_an_allowed_host_passes_through_byte_for_byte(
    proxied: tuple[int, _Upstream],
) -> None:
    port, upstream = proxied
    hello = _client_hello("example.com")
    assert await _exchange(port, hello) == b"upstream:" + hello[:4]
    assert bytes(upstream.received) == hello
    request = b"GET / HTTP/1.1\r\nHost: example.com\r\n\r\n"
    assert await _exchange(port, request) == b"upstream:GET "


async def test_a_denied_host_is_refused_and_never_reaches_upstream(
    proxied: tuple[int, _Upstream],
) -> None:
    port, upstream = proxied
    assert await _exchange(port, _client_hello("api.openai.com")) == TLS_ALERT_UNRECOGNIZED_NAME
    reply = await _exchange(port, b"GET / HTTP/1.1\r\nHost: paper-api.alpaca.markets\r\n\r\n")
    assert reply.startswith(b"HTTP/1.1 403")
    assert await _exchange(port, _client_hello(None)) == TLS_ALERT_UNRECOGNIZED_NAME
    assert upstream.connections == 0


async def test_the_real_handler_refuses_loopback_and_unredirected_connections() -> None:
    lines: list[str] = []
    proxy = EgressProxy(
        Policy(DenyList([])), destination=lambda _sock: ("127.0.0.1", 80), log=lines.append
    )
    server = await asyncio.start_server(proxy.handle, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    assert await _exchange(port, b"GET / HTTP/1.1\r\nHost: example.com\r\n\r\n") == b""
    assert any("loopback destination" in line for line in lines)

    def unredirected(sock: socket.socket) -> tuple[str, int]:
        raise OSError("no original destination")

    proxy.destination = unredirected
    assert await _exchange(port, b"GET / HTTP/1.1\r\nHost: example.com\r\n\r\n") == b""
    server.close()


def test_the_original_destination_is_read_from_the_redirected_socket() -> None:
    class _Socket:
        def getsockopt(self, level: int, option: int, size: int) -> bytes:
            assert (option, size) == (egress_proxy.SO_ORIGINAL_DST, 16)
            return struct.pack("!HH4s8x", socket.AF_INET, 443, socket.inet_aton("93.184.215.14"))

    assert egress_proxy.original_destination(_Socket()) == ("93.184.215.14", 443)  # type: ignore[arg-type]


def test_the_proxy_runs_from_its_own_file_with_the_standard_library_alone(tmp_path: Path) -> None:
    source = Path(egress_proxy.__file__).read_text(encoding="utf-8")
    imports = {
        line.split()[1].split(".")[0]
        for line in source.splitlines()
        if line.startswith(("import ", "from "))
    }
    assert imports <= {
        "__future__",
        "argparse",
        "asyncio",
        "collections",
        "contextlib",
        "fnmatch",
        "ipaddress",
        "json",
        "socket",
        "struct",
        "sys",
        "time",
    }
    deny = tmp_path / "deny.json"
    deny.write_text(json.dumps(["api.openai.com"]))
    with pytest.raises(SystemExit):
        egress_proxy.main(["--help"])
