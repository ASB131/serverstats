from __future__ import annotations

import os
import socket
import struct
from typing import Any

from app.config import HOST_PROC


NETLINK_SOCK_DIAG = 4
SOCK_DIAG_BY_FAMILY = 20
NLM_F_REQUEST = 1
NLM_F_DUMP = 0x300
NLMSG_DONE = 3
NLMSG_ERROR = 2
INET_DIAG_INFO = 2
TCPF_ALL = 0xFFF

# tcp_info offsets for bytes_acked / bytes_received on modern kernels.
_TCP_INFO_MIN = 136


def tcp_byte_stats() -> dict[tuple[str, int, str, int], dict[str, int]]:
    try:
        return _with_host_netns(_dump_tcp_stats)
    except OSError:
        return {}


def _with_host_netns(fn):
    ns_path = os.path.join(HOST_PROC, "1", "ns", "net")
    host_ns = os.open(ns_path, os.O_RDONLY)
    self_ns = os.open("/proc/self/ns/net", os.O_RDONLY)
    try:
        os.setns(host_ns, 0)
        return fn()
    finally:
        try:
            os.setns(self_ns, 0)
        finally:
            os.close(host_ns)
            os.close(self_ns)


def _dump_tcp_stats() -> dict[tuple[str, int, str, int], dict[str, int]]:
    stats: dict[tuple[str, int, str, int], dict[str, int]] = {}
    stats.update(_dump_family(socket.AF_INET))
    stats.update(_dump_family(socket.AF_INET6))
    return stats


def _dump_family(family: int) -> dict[tuple[str, int, str, int], dict[str, int]]:
    sock = socket.socket(socket.AF_NETLINK, socket.SOCK_DGRAM, NETLINK_SOCK_DIAG)
    try:
        req = struct.pack(
            "=BBBBI",
            family,
            socket.IPPROTO_TCP,
            1 << (INET_DIAG_INFO - 1),
            0,
            TCPF_ALL,
        ) + (b"\x00" * 48)
        header = struct.pack("=IHHII", 16 + len(req), SOCK_DIAG_BY_FAMILY, NLM_F_REQUEST | NLM_F_DUMP, 1, 0)
        sock.send(header + req)
        out: dict[tuple[str, int, str, int], dict[str, int]] = {}
        while True:
            data = sock.recv(1 << 20)
            offset = 0
            done = False
            while offset + 16 <= len(data):
                length, msg_type, _flags, _seq, _pid = struct.unpack_from("=IHHII", data, offset)
                if length < 16:
                    done = True
                    break
                payload = data[offset + 16 : offset + length]
                if msg_type == NLMSG_DONE:
                    done = True
                    break
                if msg_type == NLMSG_ERROR:
                    done = True
                    break
                parsed = _parse_diag(payload, family)
                if parsed:
                    key, values = parsed
                    out[key] = values
                offset += (length + 3) & ~3
            if done:
                break
        return out
    finally:
        sock.close()


def _parse_diag(payload: bytes, family: int) -> tuple[tuple[str, int, str, int], dict[str, int]] | None:
    if len(payload) < 72:
        return None
    # inet_diag_msg is 72 bytes
    sport, dport = struct.unpack_from("!HH", payload, 4)
    if family == socket.AF_INET:
        src = socket.inet_ntop(socket.AF_INET, payload[8:12])
        dst = socket.inet_ntop(socket.AF_INET, payload[24:28])
    else:
        src = socket.inet_ntop(socket.AF_INET6, payload[8:24])
        dst = socket.inet_ntop(socket.AF_INET6, payload[24:40])
    rqueue, wqueue = struct.unpack_from("=II", payload, 56)
    attrs = payload[72:]
    bytes_acked = 0
    bytes_received = 0
    pos = 0
    while pos + 4 <= len(attrs):
        attr_len, attr_type = struct.unpack_from("=HH", attrs, pos)
        if attr_len < 4:
            break
        value = attrs[pos + 4 : pos + attr_len]
        if attr_type == INET_DIAG_INFO and len(value) >= _TCP_INFO_MIN:
            bytes_acked = struct.unpack_from("=Q", value, 120)[0]
            bytes_received = struct.unpack_from("=Q", value, 128)[0]
        pos += (attr_len + 3) & ~3
    return (src, sport, dst, dport), {
        "rx_bytes": bytes_received,
        "tx_bytes": bytes_acked,
        "rx_queue": rqueue,
        "tx_queue": wqueue,
    }
