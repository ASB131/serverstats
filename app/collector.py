from __future__ import annotations

import base64
import errno
import json
import os
import re
import shutil
import socket
import subprocess
import time
from collections import deque
from typing import Any

import httpx

from app.config import (
    AUTOMATION_INTERVAL,
    DOCKER_SOCK,
    DRIVE_TEMP_INTERVAL,
    HOST_PROC,
    HOST_ROOT,
    HOST_SYS,
    SMART_PATH,
    SPEEDTEST_PATH,
)
from app.sockstats import tcp_byte_stats


SKIP_FS = {
    "autofs",
    "bpf",
    "cgroup",
    "cgroup2",
    "configfs",
    "debugfs",
    "devpts",
    "devtmpfs",
    "fusectl",
    "hugetlbfs",
    "iso9660",
    "mqueue",
    "overlay",
    "proc",
    "pstore",
    "rootfs",
    "rpc_pipefs",
    "securityfs",
    "squashfs",
    "sysfs",
    "tmpfs",
    "tracefs",
    "nsfs",
    "ramfs",
    "9p",
}

SKIP_MOUNT_PREFIXES = (
    "/proc",
    "/sys",
    "/dev",
    "/run",
    "/snap",
    "/parent-distro",
    "/mnt/host",
    "/usr/lib/wsl",
    "/usr/lib/modules",
)

VIRTUAL_IFACE_PREFIXES = ("lo", "veth", "br-", "docker", "virbr", "tun", "tap", "wg")
SKIP_DISK_PREFIXES = ("loop", "ram", "sr", "fd", "zram")

PINNED_SYSTEMD_UNITS = frozenset(
    {
        "fancontrol.service",
        "docker.service",
        "containerd.service",
        "smbd.service",
        "nmbd.service",
        "fail2ban.service",
        "ddclient.service",
        "smartd.service",
        "smartmontools.service",
        "nginx.service",
        "postgresql.service",
        "ssh.service",
    }
)

_CRON_ENV_LINE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
_PWM_REF = re.compile(r"^hwmon\d+/pwm\d+$", re.IGNORECASE)
_SYSFS_PWM_WRITE = re.compile(r"^/sys/class/hwmon/hwmon\d+/pwm\d+(_enable)?$", re.IGNORECASE)
_FANCONTROL_TUNABLE = (
    ("mintemp", "MINTEMP"),
    ("maxtemp", "MAXTEMP"),
    ("minstart", "MINSTART"),
    ("minstop", "MINSTOP"),
    ("minpwm", "MINPWM"),
    ("maxpwm", "MAXPWM"),
    ("average", "AVERAGE"),
)

_CRON_DOW_NAMES = ("Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat")


def _cron_field_label(value: str, names: tuple[str, ...] | None = None) -> str:
    value = value.strip()
    if value == "*":
        return ""
    if value.startswith("*/"):
        return f"every {value[2:]}"
    if names and value.isdigit():
        idx = int(value)
        if 0 <= idx < len(names):
            return names[idx]
        if names is _CRON_DOW_NAMES and idx == 7:
            return "Sun"
    if "-" in value and "," not in value:
        start, end = value.split("-", 1)
        if names and start.isdigit() and end.isdigit():
            return f"{names[int(start)]}–{names[int(end)]}"
        return f"{start}–{end}"
    return value


def _cron_time_label(minute: str, hour: str) -> str:
    if minute == "*" and hour == "*":
        return ""
    if minute.startswith("*/") and hour == "*":
        step = minute[2:]
        return f"every {step} minutes"
    if hour.startswith("*/") and minute in {"0", "00"}:
        return f"every {hour[2:]} hours"
    if minute.isdigit() and hour.isdigit():
        return f"{int(hour):02d}:{int(minute):02d}"
    if minute == "0" and hour == "*":
        return "every hour on the hour"
    if minute.isdigit() and hour == "*":
        return f"every hour at :{int(minute):02d}"
    return f"at {hour}:{minute}"


def _fancontrol_set_map_value(line: str, pwm_ref: str, value: int) -> str:
    key, _, rest = line.partition("=")
    if not key:
        return line
    tokens = rest.split()
    updated: list[str] = []
    found = False
    for token in tokens:
        if "=" not in token:
            continue
        ref, _old = token.split("=", 1)
        if ref == pwm_ref:
            updated.append(f"{ref}={int(value)}")
            found = True
        else:
            updated.append(token)
    if not found:
        updated.append(f"{pwm_ref}={int(value)}")
    return f"{key.strip()}=" + " ".join(updated)


def _humanize_cron_schedule(schedule: str) -> str:
    fields = schedule.split()
    if len(fields) != 5:
        return schedule
    minute, hour, dom, month, dow = fields
    if all(part == "*" for part in fields):
        return "Every minute"
    time_part = _cron_time_label(minute, hour)
    dom_part = _cron_field_label(dom)
    month_part = _cron_field_label(month)
    dow_part = _cron_field_label(dow, _CRON_DOW_NAMES)

    if dom == month == dow == "*" and time_part:
        if time_part.startswith("every "):
            return time_part[0].upper() + time_part[1:]
        return f"Daily at {time_part}"

    if dom == "*" and month == "*" and dow != "*" and time_part:
        when = dow_part or dow
        if time_part.startswith("every "):
            return f"{time_part[0].upper() + time_part[1:]} on {when}"
        return f"Weekly on {when} at {time_part}"

    if dom != "*" and month == "*" and dow == "*" and time_part:
        return f"Monthly on day(s) {dom} at {time_part}"

    if dom != "*" and dow != "*" and time_part:
        bits = [f"at {time_part}"] if not time_part.startswith("every") else [time_part]
        if dom_part or dom != "*":
            bits.append(f"day(s) {dom_part or dom}")
        if dow_part:
            bits.append(f"on {dow_part}")
        return " ".join(bits).capitalize()

    if month != "*" and time_part:
        return f"At {time_part}, month(s) {month_part or month}"

    parts = []
    if time_part:
        parts.append(time_part)
    if dom_part:
        parts.append(f"day {dom_part}")
    if month_part:
        parts.append(f"month {month_part}")
    if dow_part:
        parts.append(f"{dow_part}")
    return " · ".join(parts) if parts else schedule


def _read_text(path: str) -> str:
    with open(path, "r", encoding="utf-8", errors="replace") as handle:
        return handle.read()


def _read_lines(path: str) -> list[str]:
    return _read_text(path).splitlines()


def _parse_fancontrol_map(value: str) -> dict[str, str]:
    parsed: dict[str, str] = {}
    for part in value.split():
        if "=" not in part:
            continue
        key, item = part.split("=", 1)
        parsed[key.strip()] = item.strip()
    return parsed


def _split_hwmon_ref(ref: str) -> tuple[str, str]:
    parts = ref.split("/", 1)
    if len(parts) != 2:
        return "", ""
    return parts[0], parts[1]


def _hwmon_ref_path(ref: str) -> str:
    chip, attr = _split_hwmon_ref(ref)
    if not chip or not attr:
        return ""
    return os.path.join(HOST_SYS, "class", "hwmon", chip, attr)


def _map_int(mapping: dict[str, str], key: str) -> int | None:
    raw = mapping.get(key)
    if raw is None:
        return None
    try:
        return int(raw)
    except ValueError:
        return None


def _fan_pwm_number(ref: str, prefix: str) -> int | None:
    match = re.search(rf"{prefix}(\d+)", ref or "", re.IGNORECASE)
    if not match:
        return None
    try:
        return int(match.group(1))
    except ValueError:
        return None


def _pwm_enable_label(value: int | None) -> str:
    labels = {
        0: "off",
        1: "manual",
        2: "automatic",
        3: "on/off",
        4: "smart fan IV",
        5: "smart fan / firmware",
    }
    if value is None:
        return "—"
    return labels.get(value, f"mode {value}")


def _host_net_path(*parts: str) -> str:
    return os.path.join(HOST_PROC, "1", "net", *parts)


def _clk_tck() -> int:
    try:
        return os.sysconf("SC_CLK_TCK")
    except (AttributeError, ValueError):
        return 100


class Collector:
    def __init__(self) -> None:
        self.prev_cpu: tuple[int, int] | None = None
        self.prev_cpu_cores: dict[str, tuple[int, int]] = {}
        self.cpu_static: dict[str, Any] | None = None
        self.prev_disk: dict[str, dict[str, float]] = {}
        self.prev_net: dict[str, tuple[int, int, int, int, int, int, float]] = {}
        self.prev_proc: dict[int, tuple[int, float]] = {}
        self.proc_cpu_hist: dict[tuple[int, str], deque[tuple[float, float]]] = {}
        self.prev_container: dict[str, dict[str, float]] = {}
        self.container_hist: dict[str, deque[tuple[float, float, float, float]]] = {}
        self.disk_usage: list[dict[str, Any]] = []
        self.drive_temps: list[dict[str, Any]] = []
        self.drive_temps_at = 0.0
        self.prev_vmstat: tuple[dict[str, int], float] | None = None
        self.speedtest_cache: tuple[float, dict[str, Any]] | None = None
        self.smart_cache: tuple[float, dict[str, Any]] | None = None
        self.automation_cache: tuple[float, dict[str, Any]] | None = None
        self.page_size = os.sysconf("SC_PAGE_SIZE") if hasattr(os, "sysconf") else 4096
        self.clk_tck = _clk_tck()
        self.ncpu = os.cpu_count() or 1

    def hostname(self) -> str:
        for path in (
            os.path.join(HOST_ROOT, "etc", "hostname"),
            os.path.join(HOST_PROC, "sys", "kernel", "hostname"),
        ):
            try:
                name = _read_text(path).strip()
                if name:
                    return name
            except OSError:
                continue
        return socket.gethostname()

    def uptime_seconds(self) -> float:
        try:
            return float(_read_text(os.path.join(HOST_PROC, "uptime")).split()[0])
        except (OSError, IndexError, ValueError):
            return 0.0

    def sample_system(self) -> dict[str, Any]:
        now = time.time()
        cpu_pct = self._cpu_percent()
        mem = self._memory()
        load1, load5, load15 = self._loadavg()
        disks = self._disk_io(now)
        interfaces = self._net_io(now)
        physical_ifaces = [iface for iface in interfaces if iface["physical"]]
        net_rx = sum(iface["rx_bps"] for iface in physical_ifaces) or sum(
            iface["rx_bps"] for iface in interfaces if iface["name"] != "lo"
        )
        net_tx = sum(iface["tx_bps"] for iface in physical_ifaces) or sum(
            iface["tx_bps"] for iface in interfaces if iface["name"] != "lo"
        )
        disk_read = sum(disk["read_bps"] for disk in disks)
        disk_write = sum(disk["write_bps"] for disk in disks)
        return {
            "ts": now,
            "hostname": self.hostname(),
            "uptime": self.uptime_seconds(),
            "cpu_pct": cpu_pct,
            "cpu_count": self.ncpu,
            "cpu": self._cpu_details(cpu_pct, load1, load5, load15),
            "load1": load1,
            "load5": load5,
            "load15": load15,
            "mem_used": mem["used"],
            "mem_total": mem["total"],
            "mem_available": mem["available"],
            "swap_used": mem["swap_used"],
            "swap_total": mem["swap_total"],
            "memory": mem,
            "temps": self._temps(),
            "disks": disks,
            "disk_read_bps": disk_read,
            "disk_write_bps": disk_write,
            "interfaces": interfaces,
            "network": self._network_details(interfaces),
            "net_rx_bps": net_rx,
            "net_tx_bps": net_tx,
            "smart": self._smart_results(),
            "fans": self._fans(),
            "automation": self._automation(),
        }

    def sample_system_idle(self) -> dict[str, Any]:
        """Lightweight metrics for history deltas when no dashboard client is connected."""
        now = time.time()
        cpu_pct = self._cpu_percent()
        mem = self._memory()
        load1, load5, load15 = self._loadavg()
        disks = self._disk_io(now)
        interfaces = self._net_io(now)
        physical_ifaces = [iface for iface in interfaces if iface["physical"]]
        net_rx = sum(iface["rx_bps"] for iface in physical_ifaces) or sum(
            iface["rx_bps"] for iface in interfaces if iface["name"] != "lo"
        )
        net_tx = sum(iface["tx_bps"] for iface in physical_ifaces) or sum(
            iface["tx_bps"] for iface in interfaces if iface["name"] != "lo"
        )
        disk_read = sum(disk["read_bps"] for disk in disks)
        disk_write = sum(disk["write_bps"] for disk in disks)
        physical = physical_ifaces or [
            iface for iface in interfaces if iface["name"] != "lo" and not iface["name"].startswith("veth")
        ]
        return {
            "ts": now,
            "hostname": self.hostname(),
            "uptime": self.uptime_seconds(),
            "cpu_pct": cpu_pct,
            "cpu_count": self.ncpu,
            "cpu": {
                "usage_pct": cpu_pct,
                "load1": load1,
                "load5": load5,
                "load15": load15,
                "cores": [],
            },
            "load1": load1,
            "load5": load5,
            "load15": load15,
            "mem_used": mem["used"],
            "mem_total": mem["total"],
            "mem_available": mem["available"],
            "swap_used": mem["swap_used"],
            "swap_total": mem["swap_total"],
            "memory": mem,
            "temps": [],
            "disks": disks,
            "disk_read_bps": disk_read,
            "disk_write_bps": disk_write,
            "interfaces": interfaces,
            "network": {
                "rx_pps": sum(float(iface.get("rx_pps") or 0) for iface in physical),
                "tx_pps": sum(float(iface.get("tx_pps") or 0) for iface in physical),
                "err_ps": sum(float(iface.get("err_ps") or 0) for iface in physical),
                "drop_ps": sum(float(iface.get("drop_ps") or 0) for iface in physical),
            },
            "net_rx_bps": net_rx,
            "net_tx_bps": net_tx,
            "smart": {"path": "", "results": []},
            "fans": {},
            "automation": {},
        }

    def enrich_system_for_db_sync(self, system: dict[str, Any]) -> None:
        network = dict(system.get("network") or {})
        network["speedtest"] = self._speedtest_results()
        system["network"] = network
        system["smart"] = self._smart_results()

    def refresh_disk_usage(self) -> list[dict[str, Any]]:
        mounts = self._mounts()
        usage: list[dict[str, Any]] = []
        seen: set[str] = set()
        for mount in mounts:
            key = f"{mount['device']}|{mount['mount']}"
            if key in seen:
                continue
            seen.add(key)
            target = self._rootfs_path(mount["mount"])
            try:
                stats = os.statvfs(target)
            except OSError:
                continue
            total = stats.f_frsize * stats.f_blocks
            free = stats.f_frsize * stats.f_bavail
            if total <= 0:
                continue
            used = total - free
            usage.append(
                {
                    "device": mount["device"],
                    "mount": mount["mount"],
                    "fstype": mount["fstype"],
                    "total": total,
                    "used": used,
                    "free": free,
                    "used_pct": (used / total) * 100.0,
                }
            )
        usage.sort(key=lambda item: (len(item["mount"]), item["mount"]))
        deduped: list[dict[str, Any]] = []
        seen_fs: set[tuple[str, int, int]] = set()
        for item in usage:
            key = (item["device"], item["total"], item["used"])
            if key in seen_fs:
                continue
            seen_fs.add(key)
            deduped.append(item)
        deduped.sort(key=lambda item: item["mount"])
        self.disk_usage = deduped
        return deduped

    def processes(self) -> list[dict[str, Any]]:
        now = time.time()
        current: dict[int, tuple[int, float]] = {}
        rows: list[dict[str, Any]] = []
        try:
            pids = [name for name in os.listdir(HOST_PROC) if name.isdigit()]
        except OSError:
            return []

        for pid_s in pids:
            pid = int(pid_s)
            stat_path = os.path.join(HOST_PROC, pid_s, "stat")
            try:
                stat = _read_text(stat_path)
            except OSError:
                continue
            parsed = _parse_pid_stat(stat)
            if not parsed:
                continue
            ticks = parsed["utime"] + parsed["stime"]
            current[pid] = (ticks, now)
            prev = self.prev_proc.get(pid)
            cpu_pct = 0.0
            if prev:
                dt = now - prev[1]
                if dt > 0:
                    cpu_pct = ((ticks - prev[0]) / self.clk_tck) / dt * 100.0
            rss = parsed["rss"] * self.page_size
            cpu_pct = max(cpu_pct, 0.0)
            key = (pid, parsed["name"])
            hist = self.proc_cpu_hist.setdefault(key, deque())
            hist.append((now, cpu_pct))
            cutoff = now - 60.0
            while hist and hist[0][0] < cutoff:
                hist.popleft()
            avg = sum(value for _ts, value in hist) / len(hist)
            rows.append(
                {
                    "pid": pid,
                    "name": parsed["name"],
                    "cpu_pct": cpu_pct,
                    "cpu_pct_1m": avg,
                    "rss": rss,
                    "state": parsed["state"],
                }
            )
        self.prev_proc = current
        live_keys = {(row["pid"], row["name"]) for row in rows}
        for key in list(self.proc_cpu_hist):
            if key not in live_keys:
                del self.proc_cpu_hist[key]
        rows.sort(key=lambda item: (item["cpu_pct"], item["rss"]), reverse=True)
        return rows

    def connections(self) -> list[dict[str, Any]]:
        inode_map = self._inode_map()
        users = self._users()
        byte_stats = tcp_byte_stats()
        rows: list[dict[str, Any]] = []
        rows.extend(self._parse_sock_table(_host_net_path("tcp"), "tcp", False, inode_map, users, byte_stats))
        rows.extend(self._parse_sock_table(_host_net_path("tcp6"), "tcp6", True, inode_map, users, byte_stats))
        rows.extend(self._parse_sock_table(_host_net_path("udp"), "udp", False, inode_map, users, byte_stats))
        rows.extend(self._parse_sock_table(_host_net_path("udp6"), "udp6", True, inode_map, users, byte_stats))
        listen_ports = {
            row["local_port"]
            for row in rows
            if row["state"] == "LISTEN" or row["direction"] == "listen"
        }
        for row in rows:
            if row["state"] == "ESTABLISHED":
                row["direction"] = "inbound" if row["local_port"] in listen_ports else "outbound"
        rows.sort(
            key=lambda item: (
                {"inbound": 0, "outbound": 1, "listen": 2}.get(item["direction"], 3),
                item["proto"],
                item["local_ip"],
                item["local_port"],
            )
        )
        return rows

    def containers(self) -> list[dict[str, Any]]:
        if not os.path.exists(DOCKER_SOCK):
            return []
        try:
            transport = httpx.HTTPTransport(uds=DOCKER_SOCK)
            with httpx.Client(transport=transport, timeout=2.5) as client:
                listed = client.get("http://docker/containers/json?all=1")
                listed.raise_for_status()
                containers = listed.json()
                out: list[dict[str, Any]] = []
                seen: set[str] = set()
                now = time.time()
                for item in containers:
                    cid = item.get("Id", "")
                    name = (item.get("Names") or ["/unknown"])[0].lstrip("/")
                    labels = item.get("Labels") or {}
                    state = item.get("State", "unknown")
                    cpu_pct = 0.0
                    mem_used = 0
                    mem_limit = 0
                    net_rx = 0
                    net_tx = 0
                    net_rx_bps = 0.0
                    net_tx_bps = 0.0
                    if state == "running":
                        stats = self._container_stats(client, cid)
                        cpu_pct = stats["cpu_pct"]
                        mem_used = int(stats["mem_used"])
                        mem_limit = int(stats["mem_limit"])
                        net_rx = int(stats["net_rx"])
                        net_tx = int(stats["net_tx"])
                        prev = self.prev_container.get(cid)
                        if prev:
                            dt = now - prev["ts"]
                            if dt > 0:
                                net_rx_bps = max(0.0, (net_rx - prev["rx"]) / dt)
                                net_tx_bps = max(0.0, (net_tx - prev["tx"]) / dt)
                                cpu_delta = stats["cpu_total"] - prev["cpu"]
                                system_delta = stats["system_cpu"] - prev["system"]
                                if stats["cpu_pct"] <= 0 and system_delta > 0 and cpu_delta >= 0:
                                    cpu_pct = (cpu_delta / system_delta) * stats["online_cpus"] * 100.0
                        self.prev_container[cid] = {
                            "ts": now,
                            "rx": float(net_rx),
                            "tx": float(net_tx),
                            "cpu": float(stats["cpu_total"]),
                            "system": float(stats["system_cpu"]),
                        }
                        hist = self.container_hist.setdefault(cid, deque())
                        hist.append((now, net_rx_bps, net_tx_bps, cpu_pct))
                        cutoff = now - 60.0
                        while hist and hist[0][0] < cutoff:
                            hist.popleft()
                        count = len(hist) or 1
                        net_rx_bps = sum(item[1] for item in hist) / count
                        net_tx_bps = sum(item[2] for item in hist) / count
                        cpu_pct = sum(item[3] for item in hist) / count
                        seen.add(cid)
                    out.append(
                        {
                            "id": cid[:12],
                            "name": name,
                            "project": labels.get("com.docker.compose.project") or "",
                            "service": labels.get("com.docker.compose.service") or "",
                            "image": item.get("Image", ""),
                            "state": state,
                            "status": item.get("Status", ""),
                            "cpu_pct": cpu_pct,
                            "mem_used": mem_used,
                            "mem_limit": mem_limit,
                            "net_rx": net_rx,
                            "net_tx": net_tx,
                            "net_rx_bps": net_rx_bps,
                            "net_tx_bps": net_tx_bps,
                        }
                    )
                self.prev_container = {
                    cid: sample for cid, sample in self.prev_container.items() if cid in seen
                }
                self.container_hist = {
                    cid: hist for cid, hist in self.container_hist.items() if cid in seen
                }
                out.sort(key=lambda row: (row["state"] != "running", row["name"]))
                return out
        except Exception:
            return []

    def _container_stats(self, client: httpx.Client, cid: str) -> dict[str, float]:
        empty = {
            "cpu_pct": 0.0,
            "cpu_total": 0.0,
            "system_cpu": 0.0,
            "online_cpus": 1.0,
            "mem_used": 0,
            "mem_limit": 0,
            "net_rx": 0,
            "net_tx": 0,
        }
        try:
            response = client.get(
                f"http://docker/containers/{cid}/stats?stream=false&one-shot=true"
            )
            response.raise_for_status()
            data = response.json()
        except Exception:
            return empty

        cpu_pct = 0.0
        cpu_total = 0.0
        system_cpu = 0.0
        online = 1.0
        try:
            cpu_total = float(data["cpu_stats"]["cpu_usage"]["total_usage"] or 0)
            system_cpu = float(data["cpu_stats"].get("system_cpu_usage") or 0)
            online = float(
                data["cpu_stats"].get("online_cpus")
                or len(data["cpu_stats"]["cpu_usage"].get("percpu_usage") or [1])
            )
            cpu_delta = cpu_total - float(
                ((data.get("precpu_stats") or {}).get("cpu_usage") or {}).get("total_usage") or 0
            )
            system_delta = system_cpu - float(
                (data.get("precpu_stats") or {}).get("system_cpu_usage") or 0
            )
            if system_delta > 0 and cpu_delta >= 0:
                cpu_pct = (cpu_delta / system_delta) * online * 100.0
        except (KeyError, TypeError, ZeroDivisionError, ValueError):
            cpu_pct = 0.0

        mem_used = 0
        mem_limit = 0
        try:
            mem_stats = data.get("memory_stats") or {}
            usage = int(mem_stats.get("usage") or 0)
            cache = int((mem_stats.get("stats") or {}).get("inactive_file") or 0)
            mem_used = max(usage - cache, 0)
            mem_limit = int(mem_stats.get("limit") or 0)
        except (TypeError, ValueError):
            pass

        net_rx = 0
        net_tx = 0
        for iface in (data.get("networks") or {}).values():
            net_rx += int(iface.get("rx_bytes") or 0)
            net_tx += int(iface.get("tx_bytes") or 0)

        return {
            "cpu_pct": cpu_pct,
            "cpu_total": cpu_total,
            "system_cpu": system_cpu,
            "online_cpus": online,
            "mem_used": mem_used,
            "mem_limit": mem_limit,
            "net_rx": net_rx,
            "net_tx": net_tx,
        }

    def _cpu_percent(self) -> float:
        try:
            first = _read_lines(os.path.join(HOST_PROC, "stat"))[0]
        except (OSError, IndexError):
            return 0.0
        parts = first.split()
        values = [int(v) for v in parts[1:]]
        idle = values[3] + (values[4] if len(values) > 4 else 0)
        total = sum(values)
        prev = self.prev_cpu
        self.prev_cpu = (idle, total)
        if not prev:
            return 0.0
        idle_delta = idle - prev[0]
        total_delta = total - prev[1]
        if total_delta <= 0:
            return 0.0
        return max(0.0, min(100.0, (1.0 - idle_delta / total_delta) * 100.0))

    def _cpu_usage_from_stat(self, values: list[int], prev: tuple[int, int] | None) -> tuple[float, tuple[int, int]]:
        idle = values[3] + (values[4] if len(values) > 4 else 0)
        total = sum(values)
        current = (idle, total)
        if not prev:
            return 0.0, current
        idle_delta = idle - prev[0]
        total_delta = total - prev[1]
        if total_delta <= 0:
            return 0.0, current
        return max(0.0, min(100.0, (1.0 - idle_delta / total_delta) * 100.0)), current

    def _per_cpu_usage(self) -> dict[str, float]:
        usage: dict[str, float] = {}
        current: dict[str, tuple[int, int]] = {}
        try:
            lines = _read_lines(os.path.join(HOST_PROC, "stat"))
        except OSError:
            return usage
        for line in lines:
            parts = line.split()
            if len(parts) < 5 or not parts[0].startswith("cpu") or parts[0] == "cpu":
                continue
            try:
                values = [int(v) for v in parts[1:]]
            except ValueError:
                continue
            pct, sample = self._cpu_usage_from_stat(values, self.prev_cpu_cores.get(parts[0]))
            current[parts[0]] = sample
            usage[parts[0]] = pct
        self.prev_cpu_cores = current
        return usage

    def _read_cpuinfo(self) -> list[dict[str, str]]:
        processors: list[dict[str, str]] = []
        current: dict[str, str] = {}
        try:
            lines = _read_lines(os.path.join(HOST_PROC, "cpuinfo"))
        except OSError:
            return processors
        for line in lines:
            if not line.strip():
                if current:
                    processors.append(current)
                    current = {}
                continue
            if ":" not in line:
                continue
            key, value = line.split(":", 1)
            current[key.strip()] = value.strip()
        if current:
            processors.append(current)
        return processors

    def _cpu_static_info(self) -> dict[str, Any]:
        if self.cpu_static is not None:
            return self.cpu_static
        processors = self._read_cpuinfo()
        first = processors[0] if processors else {}
        sockets = {item.get("physical id") for item in processors if item.get("physical id") is not None}
        cores = {
            (item.get("physical id"), item.get("core id"))
            for item in processors
            if item.get("core id") is not None
        }
        flags = first.get("flags", "").split()
        caches = self._cpu_caches()
        self.cpu_static = {
            "model": first.get("model name") or first.get("Processor") or first.get("cpu model") or "Unknown",
            "vendor": first.get("vendor_id") or first.get("CPU implementer") or "",
            "family": first.get("cpu family") or "",
            "model_id": first.get("model") or "",
            "stepping": first.get("stepping") or "",
            "microcode": first.get("microcode") or "",
            "cache_size": first.get("cache size") or "",
            "logical_cpus": len(processors) or self.ncpu,
            "physical_cores": len(cores) or len(processors) or self.ncpu,
            "sockets": len(sockets) or 1,
            "flags": flags,
            "caches": caches,
        }
        logical = int(self.cpu_static["logical_cpus"] or 1)
        physical = int(self.cpu_static["physical_cores"] or 1)
        self.cpu_static["threads_per_core"] = max(1, round(logical / physical))
        return self.cpu_static

    def _cpu_caches(self) -> list[dict[str, str]]:
        caches: list[dict[str, str]] = []
        root = os.path.join(HOST_SYS, "devices", "system", "cpu", "cpu0", "cache")
        try:
            indexes = sorted(os.listdir(root))
        except OSError:
            return caches
        for index in indexes:
            base = os.path.join(root, index)
            try:
                level = _read_text(os.path.join(base, "level")).strip()
                kind = _read_text(os.path.join(base, "type")).strip()
                size = _read_text(os.path.join(base, "size")).strip()
            except OSError:
                continue
            caches.append({"name": f"L{level} {kind}", "size": size})
        return caches

    def _cpu_core_id(self, cpu_name: str, processors: list[dict[str, str]]) -> tuple[int, int]:
        topology = os.path.join(HOST_SYS, "devices", "system", "cpu", cpu_name, "topology")
        package_id = 0
        core_id = int(cpu_name[3:]) if cpu_name[3:].isdigit() else 0
        try:
            package_id = int(_read_text(os.path.join(topology, "physical_package_id")).strip())
        except (OSError, ValueError):
            pass
        try:
            core_id = int(_read_text(os.path.join(topology, "core_id")).strip())
            return package_id, core_id
        except (OSError, ValueError):
            pass
        index = cpu_name[3:] if cpu_name[3:].isdigit() else ""
        match = next((item for item in processors if item.get("processor") == index), None) or {}
        try:
            package_id = int(match.get("physical id") or package_id)
        except ValueError:
            pass
        try:
            core_id = int(match.get("core id") or core_id)
        except ValueError:
            pass
        return package_id, core_id

    def _cpu_hwmon_temps(self) -> dict[str, Any]:
        package_temps: dict[int, float] = {}
        core_temps: dict[tuple[int, int], float] = {}
        hwmon_root = os.path.join(HOST_SYS, "class", "hwmon")
        try:
            chips = os.listdir(hwmon_root)
        except OSError:
            chips = []
        cpu_chips = {"coretemp", "k10temp", "zenpower", "cpu_thermal", "soc_thermal"}
        for chip in chips:
            base = os.path.join(hwmon_root, chip)
            try:
                chip_name = _read_text(os.path.join(base, "name")).strip()
            except OSError:
                continue
            if chip_name not in cpu_chips:
                continue
            package_id = 0
            try:
                entries = os.listdir(base)
            except OSError:
                continue
            labeled: list[tuple[str, float]] = []
            for entry in entries:
                if not (entry.startswith("temp") and entry.endswith("_input")):
                    continue
                prefix = entry[: -len("_input")]
                try:
                    celsius = int(_read_text(os.path.join(base, entry)).strip()) / 1000.0
                except (OSError, ValueError):
                    continue
                try:
                    label = _read_text(os.path.join(base, f"{prefix}_label")).strip()
                except OSError:
                    label = prefix
                labeled.append((label, celsius))
            for label, _celsius in labeled:
                package_match = re.search(r"Package id\s+(\d+)", label, re.I)
                if package_match:
                    package_id = int(package_match.group(1))
                    break
            for label, celsius in labeled:
                core_match = re.search(r"Core\s+(\d+)", label, re.I)
                if core_match:
                    core_temps[(package_id, int(core_match.group(1)))] = celsius
                    continue
                if re.search(r"Package id|Tctl|Tdie|Tccd", label, re.I) or label in {"temp1", "temp2"}:
                    if re.search(r"Package id|Tctl|Tdie", label, re.I) or chip_name != "coretemp":
                        current = package_temps.get(package_id)
                        package_temps[package_id] = celsius if current is None else max(current, celsius)
        package = None
        if package_temps:
            package = max(package_temps.values())
        elif core_temps:
            package = max(core_temps.values())
        return {"package": package, "packages": package_temps, "cores": core_temps}

    def _cpu_freq(self, cpu_name: str) -> dict[str, Any]:
        base = os.path.join(HOST_SYS, "devices", "system", "cpu", cpu_name, "cpufreq")
        info = {"freq_mhz": None, "min_mhz": None, "max_mhz": None, "governor": ""}
        mapping = {
            "freq_mhz": "scaling_cur_freq",
            "min_mhz": "cpuinfo_min_freq",
            "max_mhz": "cpuinfo_max_freq",
        }
        for key, filename in mapping.items():
            try:
                info[key] = int(_read_text(os.path.join(base, filename)).strip()) / 1000.0
            except (OSError, ValueError):
                info[key] = None
        try:
            info["governor"] = _read_text(os.path.join(base, "scaling_governor")).strip()
        except OSError:
            info["governor"] = ""
        return info

    def _cpu_details(self, cpu_pct: float, load1: float, load5: float, load15: float) -> dict[str, Any]:
        static = self._cpu_static_info()
        usage = self._per_cpu_usage()
        processors = self._read_cpuinfo()
        temps = self._cpu_hwmon_temps()
        cores: list[dict[str, Any]] = []
        names = sorted(usage, key=lambda name: int(name[3:]) if name[3:].isdigit() else 0)
        if not names:
            names = [f"cpu{index}" for index in range(int(static["logical_cpus"]))]
        for name in names:
            freq = self._cpu_freq(name)
            mhz = freq["freq_mhz"]
            if mhz is None:
                index = int(name[3:]) if name[3:].isdigit() else -1
                match = next((item for item in processors if item.get("processor") == str(index)), None)
                try:
                    mhz = float((match or {}).get("cpu MHz") or 0) or None
                except ValueError:
                    mhz = None
            package_id, core_id = self._cpu_core_id(name, processors)
            core_temp = temps["cores"].get((package_id, core_id))
            if core_temp is None:
                core_temp = temps["packages"].get(package_id)
            cores.append(
                {
                    "id": name,
                    "package_id": package_id,
                    "core_id": core_id,
                    "usage_pct": usage.get(name, 0.0),
                    "freq_mhz": mhz,
                    "min_mhz": freq["min_mhz"],
                    "max_mhz": freq["max_mhz"],
                    "governor": freq["governor"],
                    "temp_c": core_temp,
                }
            )
        freqs = [core["freq_mhz"] for core in cores if core["freq_mhz"]]
        core_temps = [core["temp_c"] for core in cores if core["temp_c"] is not None]
        governors = sorted({core["governor"] for core in cores if core["governor"]})
        return {
            **static,
            "usage_pct": cpu_pct,
            "load1": load1,
            "load5": load5,
            "load15": load15,
            "freq_mhz": (sum(freqs) / len(freqs)) if freqs else None,
            "min_mhz": next((core["min_mhz"] for core in cores if core["min_mhz"] is not None), None),
            "max_mhz": next((core["max_mhz"] for core in cores if core["max_mhz"] is not None), None),
            "governor": ", ".join(governors),
            "package_temp": temps["package"],
            "max_temp": max(core_temps) if core_temps else temps["package"],
            "cores": cores,
        }

    def _memory(self) -> dict[str, Any]:
        info = self._read_meminfo()
        total = info.get("MemTotal", 0)
        free = info.get("MemFree", 0)
        available = info.get("MemAvailable", free)
        cached = info.get("Cached", 0)
        buffers = info.get("Buffers", 0)
        reclaimable = info.get("SReclaimable", 0)
        swap_total = info.get("SwapTotal", 0)
        swap_free = info.get("SwapFree", 0)
        cache = cached + reclaimable
        apps = max(total - free - buffers - cache, 0)
        used = max(total - available, 0)
        paging = self._paging_rates()
        return {
            "total": total,
            "free": free,
            "available": available,
            "used": used,
            "apps": apps,
            "cached": cached,
            "buffers": buffers,
            "cache": cache,
            "swap_cached": info.get("SwapCached", 0),
            "active": info.get("Active", 0),
            "inactive": info.get("Inactive", 0),
            "active_anon": info.get("Active(anon)", 0),
            "inactive_anon": info.get("Inactive(anon)", 0),
            "active_file": info.get("Active(file)", 0),
            "inactive_file": info.get("Inactive(file)", 0),
            "unevictable": info.get("Unevictable", 0),
            "mlocked": info.get("Mlocked", 0),
            "dirty": info.get("Dirty", 0),
            "writeback": info.get("Writeback", 0),
            "anon_pages": info.get("AnonPages", 0),
            "mapped": info.get("Mapped", 0),
            "shmem": info.get("Shmem", 0),
            "kreclaimable": info.get("KReclaimable", 0),
            "slab": info.get("Slab", 0),
            "slab_reclaimable": reclaimable,
            "slab_unreclaimable": info.get("SUnreclaim", 0),
            "kernel_stack": info.get("KernelStack", 0),
            "page_tables": info.get("PageTables", 0),
            "sec_page_tables": info.get("SecPageTables", 0),
            "percpu": info.get("Percpu", 0),
            "hardware_corrupted": info.get("HardwareCorrupted", 0),
            "anon_huge_pages": info.get("AnonHugePages", 0),
            "shmem_huge_pages": info.get("ShmemHugePages", 0),
            "file_huge_pages": info.get("FileHugePages", 0),
            "hugepages_total": info.get("HugePages_Total", 0),
            "hugepages_free": info.get("HugePages_Free", 0),
            "hugepages_rsvd": info.get("HugePages_Rsvd", 0),
            "hugepages_surp": info.get("HugePages_Surp", 0),
            "hugepage_size": info.get("Hugepagesize", 0),
            "hugetlb": info.get("Hugetlb", 0),
            "commit_limit": info.get("CommitLimit", 0),
            "committed_as": info.get("Committed_AS", 0),
            "vmalloc_total": info.get("VmallocTotal", 0),
            "vmalloc_used": info.get("VmallocUsed", 0),
            "direct_map_4k": info.get("DirectMap4k", 0),
            "direct_map_2m": info.get("DirectMap2M", 0),
            "direct_map_1g": info.get("DirectMap1G", 0),
            "cma_total": info.get("CmaTotal", 0),
            "cma_free": info.get("CmaFree", 0),
            "swap_total": swap_total,
            "swap_free": swap_free,
            "swap_used": max(swap_total - swap_free, 0),
            "used_pct": (used / total) * 100.0 if total else 0.0,
            "swap_pct": ((swap_total - swap_free) / swap_total) * 100.0 if swap_total else 0.0,
            "fields": info,
            "swaps": self._swap_devices(),
            "paging": paging,
            "pressure": self._memory_pressure(),
            "numa": self._numa_nodes(),
            "hugepages": self._hugepage_pools(),
            "thp": self._transparent_hugepages(),
            "ksm": self._ksm(),
            "edac": self._edac(),
            "dimms": self._memory_dimms(),
            "memmap": self._memory_map(),
            "blocks": self._memory_blocks(),
            "zones": self._memory_zones(),
            "buddy": self._buddyinfo(),
            "tunables": self._vm_tunables(),
        }

    def _read_meminfo(self) -> dict[str, int]:
        info: dict[str, int] = {}
        counts = {"HugePages_Total", "HugePages_Free", "HugePages_Rsvd", "HugePages_Surp"}
        try:
            lines = _read_lines(os.path.join(HOST_PROC, "meminfo"))
        except OSError:
            return info
        for line in lines:
            if ":" not in line:
                continue
            key, raw = line.split(":", 1)
            parts = raw.strip().split()
            if not parts:
                continue
            try:
                value = int(parts[0])
            except ValueError:
                continue
            if key in counts:
                info[key] = value
            elif len(parts) > 1 and parts[1].lower() == "kb":
                info[key] = value * 1024
            else:
                info[key] = value
        return info

    def _swap_devices(self) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        try:
            lines = _read_lines(os.path.join(HOST_PROC, "swaps"))
        except OSError:
            return rows
        for line in lines[1:]:
            parts = line.split()
            if len(parts) < 5:
                continue
            try:
                size = int(parts[2]) * 1024
                used = int(parts[3]) * 1024
                priority = int(parts[4])
            except ValueError:
                continue
            rows.append(
                {
                    "name": parts[0],
                    "type": parts[1],
                    "size": size,
                    "used": used,
                    "free": max(size - used, 0),
                    "priority": priority,
                    "used_pct": (used / size) * 100.0 if size else 0.0,
                }
            )
        return rows

    def _read_vmstat(self) -> dict[str, int]:
        stats: dict[str, int] = {}
        try:
            lines = _read_lines(os.path.join(HOST_PROC, "vmstat"))
        except OSError:
            return stats
        for line in lines:
            parts = line.split()
            if len(parts) != 2:
                continue
            try:
                stats[parts[0]] = int(parts[1])
            except ValueError:
                continue
        return stats

    def _paging_rates(self) -> dict[str, Any]:
        now = time.time()
        current = self._read_vmstat()
        prev = self.prev_vmstat
        self.prev_vmstat = (current, now)
        keys = (
            "pgpgin",
            "pgpgout",
            "pswpin",
            "pswpout",
            "pgfault",
            "pgmajfault",
            "pgscan_kswapd",
            "pgscan_direct",
            "pgsteal_kswapd",
            "pgsteal_direct",
            "oom_kill",
        )
        rates = {key: 0.0 for key in keys}
        if prev:
            old, then = prev
            dt = now - then
            if dt > 0:
                for key in keys:
                    rates[key] = max(0.0, (current.get(key, 0) - old.get(key, 0)) / dt)
        return {
            "page_in_bps": rates["pgpgin"] * 1024.0,
            "page_out_bps": rates["pgpgout"] * 1024.0,
            "swap_in_bps": rates["pswpin"] * self.page_size,
            "swap_out_bps": rates["pswpout"] * self.page_size,
            "faults_ps": rates["pgfault"],
            "maj_faults_ps": rates["pgmajfault"],
            "scan_kswapd_ps": rates["pgscan_kswapd"],
            "scan_direct_ps": rates["pgscan_direct"],
            "steal_kswapd_ps": rates["pgsteal_kswapd"],
            "steal_direct_ps": rates["pgsteal_direct"],
            "oom_kills": current.get("oom_kill", 0),
            "counters": {key: current.get(key, 0) for key in keys},
        }

    def _memory_pressure(self) -> dict[str, Any]:
        path = os.path.join(HOST_PROC, "pressure", "memory")
        result = {"some": {}, "full": {}}
        try:
            lines = _read_lines(path)
        except OSError:
            return result
        for line in lines:
            parts = line.split()
            if not parts:
                continue
            kind = parts[0]
            values: dict[str, float] = {}
            for item in parts[1:]:
                if "=" not in item:
                    continue
                key, raw = item.split("=", 1)
                try:
                    values[key] = float(raw)
                except ValueError:
                    continue
            if kind in result:
                result[kind] = values
        return result

    def _numa_nodes(self) -> list[dict[str, Any]]:
        root = os.path.join(HOST_SYS, "devices", "system", "node")
        try:
            names = sorted(
                (name for name in os.listdir(root) if name.startswith("node") and name[4:].isdigit()),
                key=lambda name: int(name[4:]),
            )
        except OSError:
            return []
        nodes: list[dict[str, Any]] = []
        for name in names:
            base = os.path.join(root, name)
            info: dict[str, int] = {}
            try:
                for line in _read_lines(os.path.join(base, "meminfo")):
                    parts = line.replace(":", " ").split()
                    if len(parts) < 4:
                        continue
                    key = parts[2]
                    try:
                        value = int(parts[3])
                    except ValueError:
                        continue
                    info[key] = value if key.startswith("HugePages") else value * 1024
            except OSError:
                continue
            cpulist = ""
            try:
                cpulist = _read_text(os.path.join(base, "cpulist")).strip()
            except OSError:
                pass
            total = info.get("MemTotal", 0)
            free = info.get("MemFree", 0)
            used = info.get("MemUsed", max(total - free, 0))
            nodes.append(
                {
                    "id": name,
                    "cpus": cpulist,
                    "total": total,
                    "free": free,
                    "used": used,
                    "available_file": info.get("FilePages", 0),
                    "active": info.get("Active", 0),
                    "inactive": info.get("Inactive", 0),
                    "anon": info.get("Active(anon)", 0) + info.get("Inactive(anon)", 0),
                    "file": info.get("Active(file)", 0) + info.get("Inactive(file)", 0),
                    "dirty": info.get("Dirty", 0),
                    "slab": info.get("Slab", 0),
                    "hugepages_total": info.get("HugePages_Total", 0),
                    "hugepages_free": info.get("HugePages_Free", 0),
                }
            )
        return nodes

    def _hugepage_pools(self) -> list[dict[str, Any]]:
        root = os.path.join(HOST_SYS, "kernel", "mm", "hugepages")
        try:
            names = sorted(os.listdir(root))
        except OSError:
            return []
        pools: list[dict[str, Any]] = []
        for name in names:
            if not name.startswith("hugepages-"):
                continue
            base = os.path.join(root, name)
            size_kb = 0
            try:
                size_kb = int(name.split("-", 1)[1].replace("kB", ""))
            except ValueError:
                size_kb = 0
            pool = {"name": name, "size": size_kb * 1024}
            for key, filename in (
                ("total", "nr_hugepages"),
                ("free", "free_hugepages"),
                ("reserved", "resv_hugepages"),
                ("surplus", "surplus_hugepages"),
                ("overcommit", "nr_overcommit_hugepages"),
            ):
                try:
                    pool[key] = int(_read_text(os.path.join(base, filename)).strip())
                except (OSError, ValueError):
                    pool[key] = 0
            pools.append(pool)
        return pools

    def _read_sys_text(self, *parts: str) -> str:
        try:
            return _read_text(os.path.join(HOST_SYS, *parts)).strip()
        except OSError:
            return ""

    def _transparent_hugepages(self) -> dict[str, str]:
        base = ("kernel", "mm", "transparent_hugepage")
        return {
            "enabled": self._read_sys_text(*base, "enabled"),
            "defrag": self._read_sys_text(*base, "defrag"),
            "shmem_enabled": self._read_sys_text(*base, "shmem_enabled"),
        }

    def _ksm(self) -> dict[str, Any]:
        def number(name: str) -> int:
            raw = self._read_sys_text("kernel", "mm", "ksm", name)
            try:
                return int(raw)
            except ValueError:
                return 0

        return {
            "run": number("run"),
            "pages_shared": number("pages_shared"),
            "pages_sharing": number("pages_sharing"),
            "pages_unshared": number("pages_unshared"),
            "pages_volatile": number("pages_volatile"),
            "full_scans": number("full_scans"),
        }

    def _edac(self) -> dict[str, Any]:
        root = os.path.join(HOST_SYS, "devices", "system", "edac", "mc")
        controllers: list[dict[str, Any]] = []
        try:
            names = sorted(name for name in os.listdir(root) if name.startswith("mc"))
        except OSError:
            return {"controllers": [], "ce_count": 0, "ue_count": 0}
        total_ce = 0
        total_ue = 0
        for name in names:
            base = os.path.join(root, name)
            ce = self._read_int_file(os.path.join(base, "ce_count"))
            ue = self._read_int_file(os.path.join(base, "ue_count"))
            total_ce += ce
            total_ue += ue
            dimms: list[dict[str, Any]] = []
            try:
                entries = os.listdir(base)
            except OSError:
                entries = []
            for entry in sorted(entries):
                if not (entry.startswith("dimm") or entry.startswith("rank") or entry.startswith("csrow")):
                    continue
                dimm_base = os.path.join(base, entry)
                if not os.path.isdir(dimm_base):
                    continue
                dimms.append(
                    {
                        "id": entry,
                        "label": self._read_file_text(os.path.join(dimm_base, "dimm_label")),
                        "size_mb": self._read_int_file(os.path.join(dimm_base, "size")),
                        "type": self._read_file_text(os.path.join(dimm_base, "dimm_mem_type")),
                        "location": self._read_file_text(os.path.join(dimm_base, "dimm_location")),
                        "ce_count": self._read_int_file(os.path.join(dimm_base, "dimm_ce_count")),
                        "ue_count": self._read_int_file(os.path.join(dimm_base, "dimm_ue_count")),
                    }
                )
            controllers.append(
                {
                    "id": name,
                    "size_mb": self._read_int_file(os.path.join(base, "size_mb")),
                    "ce_count": ce,
                    "ue_count": ue,
                    "dimms": dimms,
                }
            )
        return {"controllers": controllers, "ce_count": total_ce, "ue_count": total_ue}

    def _memory_dimms(self) -> list[dict[str, Any]]:
        dimms = self._dmi_memory_devices()
        if dimms:
            return dimms
        return []

    def _dmi_roots(self) -> list[str]:
        roots = [
            os.path.join(HOST_SYS, "firmware", "dmi"),
            os.path.join(HOST_ROOT, "sys", "firmware", "dmi"),
        ]
        return [root for root in roots if os.path.isdir(root)]

    def _dmi_memory_devices(self) -> list[dict[str, Any]]:
        devices: list[dict[str, Any]] = []
        for root in self._dmi_roots():
            entries = os.path.join(root, "entries")
            try:
                names = sorted(os.listdir(entries))
            except OSError:
                names = []
            for name in names:
                if not name.startswith("17-"):
                    continue
                raw_path = os.path.join(entries, name, "raw")
                try:
                    with open(raw_path, "rb") as handle:
                        raw = handle.read()
                except OSError:
                    continue
                parsed = _parse_dmi_memory(raw)
                if parsed:
                    devices.append(parsed)
            if devices:
                return devices
            table_path = os.path.join(root, "tables", "DMI")
            try:
                with open(table_path, "rb") as handle:
                    table = handle.read()
            except OSError:
                continue
            devices = _parse_dmi_table_memory(table)
            if devices:
                return devices
        return devices

    def _memory_map(self) -> list[dict[str, Any]]:
        root = os.path.join(HOST_SYS, "firmware", "memmap")
        try:
            names = sorted((name for name in os.listdir(root) if name.isdigit()), key=int)
        except OSError:
            return []
        ranges: list[dict[str, Any]] = []
        for name in names:
            base = os.path.join(root, name)
            kind = self._read_file_text(os.path.join(base, "type"))
            start = self._read_file_text(os.path.join(base, "start"))
            end = self._read_file_text(os.path.join(base, "end"))
            try:
                start_n = int(start, 16) if start.lower().startswith("0x") else int(start)
                end_n = int(end, 16) if end.lower().startswith("0x") else int(end)
            except ValueError:
                continue
            size = max(end_n - start_n + 1, 0)
            ranges.append({"type": kind or "Unknown", "start": start, "end": end, "size": size})
        return ranges

    def _memory_blocks(self) -> dict[str, Any]:
        root = os.path.join(HOST_SYS, "devices", "system", "memory")
        block_size = 0
        raw_size = self._read_file_text(os.path.join(root, "block_size_bytes"))
        try:
            block_size = int(raw_size, 16) if raw_size else 0
        except ValueError:
            block_size = 0
        online = 0
        offline = 0
        try:
            names = os.listdir(root)
        except OSError:
            names = []
        for name in names:
            if not name.startswith("memory") or not name[6:].isdigit():
                continue
            state = self._read_file_text(os.path.join(root, name, "state"))
            if state == "online":
                online += 1
            elif state:
                offline += 1
        return {
            "block_size": block_size,
            "online": online,
            "offline": offline,
            "online_bytes": online * block_size,
        }

    def _memory_zones(self) -> list[dict[str, Any]]:
        try:
            lines = _read_lines(os.path.join(HOST_PROC, "zoneinfo"))
        except OSError:
            return []
        zones: list[dict[str, Any]] = []
        current: dict[str, Any] | None = None
        for line in lines:
            if line.startswith("Node "):
                if current:
                    zones.append(current)
                parts = line.replace(",", "").split()
                node = parts[1] if len(parts) > 1 else "0"
                zone = parts[3] if len(parts) > 3 else "unknown"
                current = {"node": f"node{node}", "zone": zone, "pages_free": 0, "pages_min": 0, "pages_low": 0, "pages_high": 0, "managed": 0, "present": 0}
                continue
            if current is None:
                continue
            parts = line.split()
            if len(parts) >= 2 and parts[0] == "pages" and parts[1] == "free" and len(parts) >= 3:
                try:
                    current["pages_free"] = int(parts[2])
                except ValueError:
                    pass
                continue
            if len(parts) == 2 and parts[0] in {"min", "low", "high", "managed", "present"}:
                try:
                    value = int(parts[1])
                except ValueError:
                    continue
                if parts[0] == "min":
                    current["pages_min"] = value
                elif parts[0] == "low":
                    current["pages_low"] = value
                elif parts[0] == "high":
                    current["pages_high"] = value
                elif parts[0] == "managed":
                    current["managed"] = value
                elif parts[0] == "present":
                    current["present"] = value
        if current:
            zones.append(current)
        for zone in zones:
            zone["free"] = zone["pages_free"] * self.page_size
            zone["managed_bytes"] = zone["managed"] * self.page_size
            zone["present_bytes"] = zone["present"] * self.page_size
        return [zone for zone in zones if zone["present"] or zone["managed"] or zone["pages_free"]]

    def _buddyinfo(self) -> list[dict[str, Any]]:
        try:
            lines = _read_lines(os.path.join(HOST_PROC, "buddyinfo"))
        except OSError:
            return []
        rows: list[dict[str, Any]] = []
        for line in lines:
            parts = line.replace(",", "").split()
            if len(parts) < 5 or parts[0] != "Node":
                continue
            try:
                orders = [int(value) for value in parts[4:]]
            except ValueError:
                continue
            free_pages = sum(count * (2 ** index) for index, count in enumerate(orders))
            rows.append(
                {
                    "node": f"node{parts[1]}",
                    "zone": parts[3] if len(parts) > 3 else "",
                    "orders": orders,
                    "free": free_pages * self.page_size,
                    "largest_order": max((index for index, count in enumerate(orders) if count), default=0),
                }
            )
        return rows

    def _vm_tunables(self) -> dict[str, str]:
        names = (
            "swappiness",
            "overcommit_memory",
            "overcommit_ratio",
            "overcommit_kbytes",
            "vfs_cache_pressure",
            "min_free_kbytes",
            "dirty_ratio",
            "dirty_background_ratio",
            "dirty_bytes",
            "dirty_background_bytes",
            "dirty_expire_centisecs",
            "dirty_writeback_centisecs",
            "nr_hugepages",
            "max_map_count",
            "watermark_scale_factor",
            "zone_reclaim_mode",
            "page-cluster",
        )
        values: dict[str, str] = {}
        for name in names:
            try:
                values[name] = _read_text(os.path.join(HOST_PROC, "sys", "vm", name)).strip()
            except OSError:
                continue
        return values

    def _read_file_text(self, path: str) -> str:
        try:
            return _read_text(path).strip()
        except OSError:
            return ""

    def _read_int_file(self, path: str) -> int:
        raw = self._read_file_text(path)
        try:
            return int(raw)
        except ValueError:
            return 0

    def _loadavg(self) -> tuple[float, float, float]:
        try:
            parts = _read_text(os.path.join(HOST_PROC, "loadavg")).split()
            return float(parts[0]), float(parts[1]), float(parts[2])
        except (OSError, IndexError, ValueError):
            return 0.0, 0.0, 0.0

    def _temps(self) -> list[dict[str, Any]]:
        temps: list[dict[str, Any]] = []
        disk_labels = self._disk_labels()
        now = time.time()
        refresh_drive_temps = (now - self.drive_temps_at) >= DRIVE_TEMP_INTERVAL or not self.drive_temps_at
        drive_temps: list[dict[str, Any]] = []
        hwmon_root = os.path.join(HOST_SYS, "class", "hwmon")
        try:
            chips = os.listdir(hwmon_root)
        except OSError:
            chips = []
        for chip in chips:
            base = os.path.join(hwmon_root, chip)
            block = self._hwmon_block(base)
            if block and not refresh_drive_temps:
                continue
            try:
                chip_name = _read_text(os.path.join(base, "name")).strip()
            except OSError:
                chip_name = chip
            try:
                entries = os.listdir(base)
            except OSError:
                continue
            for entry in entries:
                if not (entry.startswith("temp") and entry.endswith("_input")):
                    continue
                prefix = entry[: -len("_input")]
                try:
                    raw = int(_read_text(os.path.join(base, entry)).strip())
                except (OSError, ValueError):
                    continue
                label = chip_name
                label_path = os.path.join(base, f"{prefix}_label")
                try:
                    label = f"{chip_name} {_read_text(label_path).strip()}"
                except OSError:
                    label = f"{chip_name} {prefix}"
                if block:
                    label = disk_labels.get(block) or block
                reading = {"label": label, "celsius": raw / 1000.0}
                if block:
                    drive_temps.append(reading)
                else:
                    temps.append(reading)
        if refresh_drive_temps:
            self.drive_temps = drive_temps
            self.drive_temps_at = now
        temps.extend(self.drive_temps)

        thermal_root = os.path.join(HOST_SYS, "class", "thermal")
        try:
            zones = os.listdir(thermal_root)
        except OSError:
            zones = []
        for zone in zones:
            if not zone.startswith("thermal_zone"):
                continue
            base = os.path.join(thermal_root, zone)
            try:
                raw = int(_read_text(os.path.join(base, "temp")).strip())
                zone_type = _read_text(os.path.join(base, "type")).strip()
            except (OSError, ValueError):
                continue
            label = zone_type or zone
            if any(abs(item["celsius"] - raw / 1000.0) < 0.2 and label in item["label"] for item in temps):
                continue
            temps.append({"label": label, "celsius": raw / 1000.0})
        seen: dict[str, int] = {}
        for item in temps:
            count = seen.get(item["label"], 0) + 1
            seen[item["label"]] = count
            if count > 1:
                item["label"] = f"{item['label']} {count}"
        temps.sort(key=lambda item: item["label"])
        return temps

    def _hwmon_block(self, base: str) -> str:
        device = os.path.join(base, "device")
        if not os.path.exists(device):
            return ""
        real = os.path.realpath(device)
        for candidate in (
            os.path.join(real, "block"),
            os.path.join(os.path.dirname(real), "block"),
        ):
            try:
                names = sorted(os.listdir(candidate))
            except OSError:
                continue
            if names:
                return names[0]
        return ""

    def _fans(self) -> dict[str, Any]:
        config = self._read_fancontrol_config()
        chips = self._hwmon_fan_chips()
        return {
            "fancontrol": self._fancontrol_status(config),
            "chips": chips,
            "channels": self._fan_control_channels(config, chips),
        }

    def _fancontrol_status(self, config: dict[str, Any]) -> dict[str, Any]:
        wanted = os.path.join(
            HOST_ROOT, "etc", "systemd", "system", "multi-user.target.wants", "fancontrol.service"
        )
        running = False
        try:
            pid = int(_read_text(os.path.join(HOST_ROOT, "run", "fancontrol.pid")).strip())
            running = os.path.exists(os.path.join(HOST_PROC, str(pid)))
        except (OSError, ValueError):
            pass
        return {
            "running": running,
            "enabled": os.path.islink(wanted),
            "interval": config.get("interval"),
            "config_path": config.get("path"),
            "config_present": bool(config.get("maps")),
        }

    def _read_fancontrol_config(self) -> dict[str, Any]:
        path = os.path.join(HOST_ROOT, "etc", "fancontrol")
        if not os.path.isfile(path):
            return {}
        try:
            with open(path, encoding="utf-8", errors="replace") as handle:
                text = handle.read()
        except OSError:
            return {}
        text = text.replace("\r\n", "\n").replace("\r", "\n")
        maps: dict[str, dict[str, str]] = {}
        interval: int | None = None
        map_keys = {
            "DEVPATH",
            "DEVNAME",
            "FCTEMPS",
            "FCFANS",
            "MINTEMP",
            "MAXTEMP",
            "MINSTART",
            "MINSTOP",
            "MINPWM",
            "MAXPWM",
            "AVERAGE",
        }
        for line in text.splitlines():
            line = line.strip()
            if not line or "=" not in line:
                continue
            key, value = line.split("=", 1)
            key = key.strip()
            value = value.strip()
            if key == "INTERVAL":
                try:
                    interval = int(value)
                except ValueError:
                    pass
                continue
            if key in map_keys:
                maps[key] = _parse_fancontrol_map(value)
        return {"interval": interval, "maps": maps, "path": path}

    def _hwmon_fan_chips(self) -> list[dict[str, Any]]:
        chips: list[dict[str, Any]] = []
        root = os.path.join(HOST_SYS, "class", "hwmon")
        try:
            entries = sorted(os.listdir(root))
        except OSError:
            return chips
        for entry in entries:
            if not entry.startswith("hwmon"):
                continue
            base = os.path.join(root, entry)
            try:
                name = _read_text(os.path.join(base, "name")).strip()
            except OSError:
                name = entry
            sysfs_names = set(os.listdir(base))
            fans = self._hwmon_fan_entries(base, sysfs_names, "fan")
            pwms = self._hwmon_pwm_entries(base, sysfs_names)
            temps = self._hwmon_temp_entries(base, sysfs_names)
            if not (fans or pwms or temps):
                continue
            device = ""
            device_path = ""
            dev_link = os.path.join(base, "device")
            if os.path.exists(dev_link):
                device_path = os.path.realpath(dev_link)
                device = device_path.replace("/sys/devices/", "devices/", 1) if "/sys/devices/" in device_path else ""
            drive_label = self._hwmon_disk_label(entry) if name == "drivetemp" else ""
            chips.append(
                {
                    "hwmon": entry,
                    "name": name,
                    "device": device,
                    "drive_label": drive_label,
                    "fans": fans,
                    "pwms": pwms,
                    "temps": temps,
                }
            )
        chips.sort(key=lambda item: (0 if item["name"] in {"nct6798", "nct6775"} else 1, item["name"]))
        return chips

    def _hwmon_fan_entries(self, base: str, sysfs_names: set[str], prefix: str) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        for entry in sorted(sysfs_names):
            if not entry.startswith(f"{prefix}") or not entry.endswith("_input"):
                continue
            label = entry[: -len("_input")]
            rpm = self._read_sysfs_int(os.path.join(base, entry))
            fan: dict[str, Any] = {"id": label, "rpm": rpm}
            for suffix in ("_min", "_alarm"):
                path = os.path.join(base, f"{label}{suffix}")
                if os.path.exists(path):
                    fan[suffix[1:]] = self._read_sysfs_int(path)
            rows.append(fan)
        return rows

    def _hwmon_pwm_entries(self, base: str, sysfs_names: set[str]) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        for entry in sorted(sysfs_names):
            if not entry.startswith("pwm") or entry.count("_") > 0:
                continue
            raw = self._read_sysfs_int(os.path.join(base, entry))
            enable = None
            enable_path = os.path.join(base, f"{entry}_enable")
            if os.path.exists(enable_path):
                enable = self._read_sysfs_int(enable_path)
            rows.append(
                {
                    "id": entry,
                    "pwm": raw,
                    "pwm_pct": None if raw is None else round((raw / 255.0) * 100.0, 1),
                    "enable": enable,
                    "enable_label": _pwm_enable_label(enable),
                }
            )
        return rows

    def _hwmon_temp_entries(self, base: str, sysfs_names: set[str]) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        for entry in sorted(sysfs_names):
            if not entry.startswith("temp") or not entry.endswith("_input"):
                continue
            label_id = entry[: -len("_input")]
            raw = self._read_sysfs_int(os.path.join(base, entry))
            label = label_id
            label_path = os.path.join(base, f"{label_id}_label")
            try:
                label = _read_text(label_path).strip() or label
            except OSError:
                pass
            rows.append({"id": label_id, "label": label, "celsius": None if raw is None else raw / 1000.0})
        return rows

    def _fan_control_channels(self, config: dict[str, Any], chips: list[dict[str, Any]]) -> list[dict[str, Any]]:
        maps = config.get("maps") or {}
        fctemps = maps.get("FCTEMPS") or {}
        if not fctemps:
            return []
        fcfans = maps.get("FCFANS") or {}
        devname = maps.get("DEVNAME") or {}
        channels: list[dict[str, Any]] = []
        for pwm_ref in sorted(fctemps.keys()):
            temp_ref = fctemps[pwm_ref]
            fan_ref = fcfans.get(pwm_ref, "")
            pwm_chip, pwm_attr = _split_hwmon_ref(pwm_ref)
            pwm_id = pwm_attr
            temp_chip, _ = _split_hwmon_ref(temp_ref)
            chip_name = devname.get(temp_chip) or devname.get(pwm_chip) or self._hwmon_name(pwm_chip, chips)
            temp_label = self._hwmon_temp_label(temp_chip, temp_ref)
            channel = {
                "pwm": pwm_ref,
                "fan": fan_ref,
                "temp_sensor": temp_ref,
                "chip": pwm_chip,
                "chip_name": devname.get(pwm_chip) or self._hwmon_name(pwm_chip, chips),
                "temp_chip_name": chip_name,
                "temp_label": temp_label,
                "fan_rpm": self._read_hwmon_ref_int(fan_ref),
                "pwm_raw": self._read_hwmon_ref_int(pwm_ref),
                "pwm_enable": self._read_sysfs_int(
                    os.path.join(HOST_SYS, "class", "hwmon", pwm_chip, f"{pwm_id}_enable")
                )
                if pwm_chip and pwm_id
                else None,
                "temp_c": self._read_hwmon_ref_celsius(temp_ref),
            }
            if channel["pwm_raw"] is not None:
                channel["pwm_pct"] = round((channel["pwm_raw"] / 255.0) * 100.0, 1)
            channel["pwm_enable_label"] = _pwm_enable_label(channel["pwm_enable"])
            for src, key in (
                ("mintemp", "MINTEMP"),
                ("maxtemp", "MAXTEMP"),
                ("minstart", "MINSTART"),
                ("minstop", "MINSTOP"),
                ("minpwm", "MINPWM"),
                ("maxpwm", "MAXPWM"),
                ("average", "AVERAGE"),
            ):
                channel[src] = _map_int(maps.get(key) or {}, pwm_ref)
            if channel.get("average") is None:
                channel["average"] = 1
            channel["fan_number"] = _fan_pwm_number(fan_ref, "fan")
            channel["pwm_number"] = _fan_pwm_number(pwm_ref, "pwm")
            channel["temp_source_summary"] = self._fan_temp_source_summary(
                temp_chip, chip_name, temp_label
            )
            channel["drive_label"] = self._hwmon_disk_label(temp_chip) if chip_name == "drivetemp" else ""
            channels.append(channel)
        return channels

    def _fan_temp_source_summary(self, temp_chip: str, temp_chip_name: str, temp_label: str) -> str:
        known = {
            "SYSTIN": "Motherboard case air (SYSTIN)",
            "CPUTIN": "CPU socket thermistor (CPUTIN)",
        }
        if temp_label in known:
            return known[temp_label]
        if temp_chip_name == "coretemp":
            if temp_label.startswith("Package"):
                return "CPU package (coretemp)"
            if temp_label.startswith("Core"):
                return f"CPU {temp_label} (coretemp)"
        if temp_chip_name == "drivetemp":
            disk = self._hwmon_disk_label(temp_chip)
            return f"Drive heat — {disk}" if disk else "Drive temperature (drivetemp)"
        label = temp_label or "temperature"
        return f"{label} ({temp_chip_name})" if temp_chip_name else label

    def _hwmon_disk_label(self, chip: str) -> str:
        if not chip:
            return ""
        base = os.path.join(HOST_SYS, "class", "hwmon", chip)
        block = self._hwmon_block(base)
        if not block:
            return ""
        labels = self._disk_labels()
        name = labels.get(block) or block
        return name if name == block else f"{name} · {block}"

    def _hwmon_name(self, chip: str, chips: list[dict[str, Any]]) -> str:
        for item in chips:
            if item.get("hwmon") == chip:
                return str(item.get("name") or chip)
        return chip

    def _hwmon_temp_label(self, chip: str, temp_ref: str) -> str:
        _, attr = _split_hwmon_ref(temp_ref)
        if not chip or not attr:
            return temp_ref
        label_id = attr.removesuffix("_input")
        label_path = os.path.join(HOST_SYS, "class", "hwmon", chip, f"{label_id}_label")
        try:
            label = _read_text(label_path).strip()
            if label:
                return label
        except OSError:
            pass
        return label_id

    def _read_hwmon_ref_int(self, ref: str) -> int | None:
        path = _hwmon_ref_path(ref)
        return self._read_sysfs_int(path) if path else None

    def _read_hwmon_ref_celsius(self, ref: str) -> float | None:
        raw = self._read_hwmon_ref_int(ref)
        return None if raw is None else raw / 1000.0

    def _read_sysfs_int(self, path: str) -> int | None:
        try:
            return int(_read_text(path).strip())
        except (OSError, ValueError):
            return None

    def _write_host_sysfs_int(self, sysfs_path: str, value: int) -> None:
        path = sysfs_path if sysfs_path.startswith("/sys/") else f"/sys/{sysfs_path.lstrip('/')}"
        if not _SYSFS_PWM_WRITE.match(path):
            raise ValueError("invalid sysfs path")
        nsenter = shutil.which("nsenter")
        if not nsenter:
            raise OSError(errno.EROFS, "nsenter not available")
        proc = subprocess.run(
            [nsenter, "-t", "1", "-m", "--", "sh", "-c", f"printf '%s' '{int(value)}' > '{path}'"],
            capture_output=True,
            text=True,
            timeout=10,
            errors="replace",
        )
        if proc.returncode != 0:
            message = (proc.stderr or proc.stdout or "sysfs write failed").strip()
            raise OSError(errno.EIO, message)

    def set_fan_pwm(
        self,
        pwm_ref: str,
        *,
        duty_pct: int | None = None,
        duty_raw: int | None = None,
        enable: int | None = None,
    ) -> dict[str, Any]:
        pwm_ref = (pwm_ref or "").strip()
        if not _PWM_REF.match(pwm_ref):
            raise ValueError("invalid pwm reference")
        chip, attr = _split_hwmon_ref(pwm_ref)
        if not chip or not attr.lower().startswith("pwm"):
            raise ValueError("invalid pwm reference")
        base = os.path.join(HOST_SYS, "class", "hwmon", chip)
        pwm_path = os.path.join(base, attr)
        enable_path = os.path.join(base, f"{attr}_enable")
        if not os.path.exists(pwm_path):
            raise ValueError("pwm control not found on host")
        if duty_raw is None:
            if duty_pct is None:
                raise ValueError("duty or duty_raw required")
            duty_raw = int(round((int(duty_pct) / 100.0) * 255))
        duty_raw = max(0, min(255, int(duty_raw)))
        host_pwm = f"/sys/class/hwmon/{chip}/{attr}"
        host_enable = f"{host_pwm}_enable"
        if enable is not None and os.path.exists(enable_path):
            self._write_host_sysfs_int(host_enable, enable)
        elif os.path.exists(enable_path):
            self._write_host_sysfs_int(host_enable, 1)
        self._write_host_sysfs_int(host_pwm, duty_raw)
        return {
            "pwm": pwm_ref,
            "duty_raw": duty_raw,
            "duty_pct": round((duty_raw / 255.0) * 100.0, 1),
            "enable": self._read_sysfs_int(enable_path) if os.path.exists(enable_path) else enable,
        }

    def _write_host_etc_fancontrol(self, content: str) -> str:
        content = content.replace("\r\n", "\n").replace("\r", "\n")
        nsenter = shutil.which("nsenter")
        if not nsenter:
            raise OSError(errno.EROFS, "nsenter not available")
        encoded = base64.b64encode(content.encode("utf-8")).decode("ascii")
        backup = f"/etc/fancontrol.bak.dashboard.{int(time.time())}"
        script = (
            f"cp /etc/fancontrol {backup} && "
            f"printf '%s' '{encoded}' | base64 -d > /etc/fancontrol.tmp.dashboard && "
            f"mv /etc/fancontrol.tmp.dashboard /etc/fancontrol"
        )
        proc = subprocess.run(
            [nsenter, "-t", "1", "-m", "--", "sh", "-c", script],
            capture_output=True,
            text=True,
            timeout=30,
            errors="replace",
        )
        if proc.returncode != 0:
            message = (proc.stderr or proc.stdout or "fancontrol write failed").strip()
            raise OSError(errno.EIO, message)
        return backup

    def update_fancontrol_channel(self, pwm_ref: str, updates: dict[str, int]) -> dict[str, Any]:
        pwm_ref = (pwm_ref or "").strip()
        if not _PWM_REF.match(pwm_ref):
            raise ValueError("invalid pwm reference")
        allowed = {name for name, _key in _FANCONTROL_TUNABLE}
        filtered = {key: int(value) for key, value in updates.items() if key in allowed}
        if not filtered:
            raise ValueError("no settings to update")
        config_path = os.path.join(HOST_ROOT, "etc", "fancontrol")
        if not os.path.isfile(config_path):
            raise ValueError("fancontrol config not found on host")
        config = self._read_fancontrol_config()
        maps = config.get("maps") or {}
        if pwm_ref not in (maps.get("FCTEMPS") or {}):
            raise ValueError("pwm channel is not configured in fancontrol")
        reverse = {name: map_key for name, map_key in _FANCONTROL_TUNABLE}

        def current(map_key: str) -> int | None:
            return _map_int(maps.get(map_key) or {}, pwm_ref)

        mintemp = filtered.get("mintemp", current("MINTEMP"))
        maxtemp = filtered.get("maxtemp", current("MAXTEMP"))
        if mintemp is None or maxtemp is None:
            raise ValueError("MINTEMP and MAXTEMP must be set for this channel")
        if mintemp >= maxtemp:
            raise ValueError("MINTEMP must be less than MAXTEMP")
        for pwm_field in ("minpwm", "maxpwm", "minstart", "minstop"):
            if pwm_field in filtered and not 0 <= filtered[pwm_field] <= 255:
                raise ValueError(f"{pwm_field} must be between 0 and 255")
        if "average" in filtered:
            if filtered["average"] < 1 or filtered["average"] > 120:
                raise ValueError("AVERAGE must be between 1 and 120")

        key_to_field = {map_key: name for name, map_key in _FANCONTROL_TUNABLE}
        text = _read_text(config_path).replace("\r\n", "\n").replace("\r", "\n")
        lines = text.splitlines()
        out_lines: list[str] = []
        present_map_keys: set[str] = set()
        for line in lines:
            stripped = line.strip()
            if not stripped or "=" not in stripped:
                out_lines.append(line)
                continue
            map_key = stripped.split("=", 1)[0].strip()
            present_map_keys.add(map_key)
            field = key_to_field.get(map_key)
            if field and field in filtered:
                out_lines.append(_fancontrol_set_map_value(stripped, pwm_ref, filtered[field]))
            else:
                out_lines.append(line)
        append_lines: list[str] = []
        for name, map_key in _FANCONTROL_TUNABLE:
            if name in filtered and map_key not in present_map_keys:
                append_lines.append(_fancontrol_set_map_value(f"{map_key}=", pwm_ref, filtered[name]))
        new_text = "\n".join(out_lines)
        if append_lines:
            if new_text:
                new_text += "\n"
            new_text += "\n".join(append_lines)
        if text.endswith("\n"):
            new_text += "\n"
        backup = self._write_host_etc_fancontrol(new_text)
        restarted = self._run_host_systemctl(["restart", "fancontrol.service"], timeout=30) is not None
        if not restarted:
            raise OSError(errno.EIO, "fancontrol service restart failed")
        return {"pwm": pwm_ref, "updated": filtered, "backup": backup, "restarted": True}

    def _disk_io(self, now: float) -> list[dict[str, Any]]:
        disks: list[dict[str, Any]] = []
        try:
            lines = _read_lines(os.path.join(HOST_PROC, "diskstats"))
        except OSError:
            return []
        current: dict[str, dict[str, float]] = {}
        mounts = self._mounts()
        for line in lines:
            parts = line.split()
            if len(parts) < 14:
                continue
            name = parts[2]
            if name.startswith(SKIP_DISK_PREFIXES):
                continue
            if _is_partition(name):
                continue
            reads = int(parts[3])
            sectors_read = int(parts[5])
            writes = int(parts[7])
            sectors_written = int(parts[9])
            inflight = int(parts[11])
            io_ticks = int(parts[12])
            discards = int(parts[14]) if len(parts) > 14 else 0
            sectors_discarded = int(parts[16]) if len(parts) > 16 else 0
            current[name] = {
                "reads": float(reads),
                "writes": float(writes),
                "sectors_read": float(sectors_read),
                "sectors_written": float(sectors_written),
                "io_ticks": float(io_ticks),
                "ts": now,
            }
            prev = self.prev_disk.get(name)
            read_bps = 0.0
            write_bps = 0.0
            read_iops = 0.0
            write_iops = 0.0
            util_pct = 0.0
            if prev:
                dt = now - prev["ts"]
                if dt > 0:
                    read_bps = max(0.0, (sectors_read - prev["sectors_read"]) * 512 / dt)
                    write_bps = max(0.0, (sectors_written - prev["sectors_written"]) * 512 / dt)
                    read_iops = max(0.0, (reads - prev["reads"]) / dt)
                    write_iops = max(0.0, (writes - prev["writes"]) / dt)
                    util_pct = max(0.0, min(100.0, (io_ticks - prev["io_ticks"]) / (dt * 10.0)))
            details = self._drive_sysfs(name)
            disks.append(
                {
                    "name": name,
                    "label": "",
                    "read_bps": read_bps,
                    "write_bps": write_bps,
                    "read_bytes": sectors_read * 512,
                    "write_bytes": sectors_written * 512,
                    "read_iops": read_iops,
                    "write_iops": write_iops,
                    "util_pct": util_pct,
                    "inflight": inflight,
                    "reads": reads,
                    "writes": writes,
                    "discards": discards,
                    "discard_bytes": sectors_discarded * 512,
                    **details,
                    "partitions": self._drive_partitions(name, mounts),
                }
            )
        self.prev_disk = current
        labels = self._disk_labels()
        for disk in disks:
            disk["label"] = labels.get(disk["name"], "")
        disks.sort(key=lambda item: item["name"])
        return disks

    def _sysfs_text(self, *parts: str) -> str:
        try:
            return _read_text(os.path.join(HOST_SYS, *parts)).strip()
        except OSError:
            return ""

    def _sysfs_int(self, *parts: str) -> int | None:
        raw = self._sysfs_text(*parts)
        if not raw:
            return None
        try:
            return int(raw.split()[0])
        except ValueError:
            return None

    def _drive_sysfs(self, name: str) -> dict[str, Any]:
        sectors = self._sysfs_int("block", name, "size") or 0
        rotational = self._sysfs_text("block", name, "queue", "rotational")
        scheduler = self._sysfs_text("block", name, "queue", "scheduler")
        current_scheduler = ""
        if "[" in scheduler and "]" in scheduler:
            current_scheduler = scheduler.split("[", 1)[1].split("]", 1)[0]
        elif scheduler:
            current_scheduler = scheduler.split()[0]
        kind = "HDD" if rotational == "1" else "SSD"
        if name.startswith("nvme"):
            kind = "NVMe"
        elif name.startswith("vd") or name.startswith("xvd"):
            kind = "virtual"
        model = self._sysfs_text("block", name, "device", "model") or self._sysfs_text("block", name, "device", "name")
        return {
            "size_bytes": sectors * 512,
            "model": model,
            "vendor": self._sysfs_text("block", name, "device", "vendor"),
            "firmware": self._sysfs_text("block", name, "device", "rev") or self._sysfs_text("block", name, "device", "firmware_rev"),
            "serial": self._sysfs_text("block", name, "device", "serial"),
            "kind": kind,
            "rotational": rotational == "1",
            "removable": self._sysfs_text("block", name, "removable") == "1",
            "read_only": self._sysfs_text("block", name, "ro") == "1",
            "scheduler": current_scheduler,
            "logical_block": self._sysfs_int("block", name, "queue", "logical_block_size"),
            "physical_block": self._sysfs_int("block", name, "queue", "physical_block_size"),
            "nr_requests": self._sysfs_int("block", name, "queue", "nr_requests"),
            "read_ahead_kb": self._sysfs_int("block", name, "queue", "read_ahead_kb"),
            "write_cache": self._sysfs_text("block", name, "queue", "write_cache"),
            "discard_max_bytes": self._sysfs_int("block", name, "queue", "discard_max_bytes") or 0,
        }

    def _drive_partitions(self, name: str, mounts: list[dict[str, str]]) -> list[dict[str, Any]]:
        base = os.path.join(HOST_SYS, "block", name)
        try:
            entries = os.listdir(base)
        except OSError:
            return []
        mount_by_dev: dict[str, list[str]] = {}
        for mount in mounts:
            block = self._resolve_block(mount["device"])
            if not block:
                continue
            mount_by_dev.setdefault(block, []).append(mount["mount"])
        rows: list[dict[str, Any]] = []
        for entry in sorted(entries):
            part_dir = os.path.join(base, entry)
            if not os.path.exists(os.path.join(part_dir, "partition")):
                continue
            sectors = self._sysfs_int("block", name, entry, "size") or 0
            rows.append(
                {
                    "name": entry,
                    "size_bytes": sectors * 512,
                    "mounts": mount_by_dev.get(entry, []),
                    "read_only": self._sysfs_text("block", name, entry, "ro") == "1",
                }
            )
        if not rows and mount_by_dev.get(name):
            rows.append(
                {
                    "name": name,
                    "size_bytes": (self._sysfs_int("block", name, "size") or 0) * 512,
                    "mounts": mount_by_dev.get(name, []),
                    "read_only": self._sysfs_text("block", name, "ro") == "1",
                }
            )
        return rows

    def _disk_labels(self) -> dict[str, str]:
        grouped: dict[str, list[str]] = {}
        for mount in self._mounts():
            block = self._resolve_block(mount["device"])
            if not block:
                continue
            for disk in self._block_ancestors(block):
                names = grouped.setdefault(disk, [])
                if mount["mount"] not in names:
                    names.append(mount["mount"])
        labels: dict[str, str] = {}
        for disk, mounts in grouped.items():
            mounts.sort(key=lambda item: (item != "/", item))
            labels[disk] = ", ".join(mounts)
        return labels

    def _resolve_block(self, device: str) -> str | None:
        if not device.startswith("/dev/"):
            return None
        rel = device[5:]
        sys_block = os.path.join(HOST_SYS, "block")
        sys_class = os.path.join(HOST_SYS, "class", "block")
        if rel.startswith("mapper/"):
            want = rel.split("/", 1)[1]
            try:
                entries = os.listdir(sys_block)
            except OSError:
                return None
            for entry in entries:
                try:
                    dm_name = _read_text(os.path.join(sys_block, entry, "dm", "name")).strip()
                except OSError:
                    continue
                if dm_name == want:
                    return entry
            return None
        if os.path.exists(os.path.join(sys_class, rel)):
            return rel
        return None

    def smarts_for_disks(self, disks: list[dict[str, Any]], results: list[dict[str, Any]]) -> None:
        by_device: dict[str, dict[str, dict[str, Any]]] = {}
        by_serial: dict[str, dict[str, dict[str, Any]]] = {}
        for row in results or []:
            test_type = str(row.get("test_type") or "").lower()
            if test_type not in {"short", "long"}:
                continue
            device = _smart_device_name(row.get("device"))
            serial = str(row.get("serial") or "").strip()
            if device:
                by_device.setdefault(device, {})[test_type] = row
            if serial:
                by_serial.setdefault(serial, {})[test_type] = row
        for disk in disks:
            matched = dict(by_device.get(str(disk.get("name") or ""), {}))
            serial = str(disk.get("serial") or "").strip()
            if serial and serial in by_serial:
                for test_type, row in by_serial[serial].items():
                    matched.setdefault(test_type, row)
            latest = None
            for row in matched.values():
                if latest is None or float(row.get("ts") or 0) >= float(latest.get("ts") or 0):
                    latest = row
            disk["smart"] = {
                "short": matched.get("short"),
                "long": matched.get("long"),
                "latest": latest,
            }

    def filesystems_for_disks(self, disks: list[dict[str, Any]], usage: list[dict[str, Any]]) -> None:
        for disk in disks:
            disk["filesystems"] = []
        for fs in usage or []:
            block = self._resolve_block(str(fs.get("device") or ""))
            if not block:
                continue
            ancestors = self._block_ancestors(block)
            for disk in disks:
                if disk.get("name") in ancestors:
                    disk.setdefault("filesystems", []).append(fs)

    def _block_ancestors(self, name: str) -> set[str]:
        found: set[str] = set()
        stack = [name]
        sys_class = os.path.join(HOST_SYS, "class", "block")
        while stack:
            current = stack.pop()
            if not current or current in found:
                continue
            found.add(current)
            base = os.path.join(sys_class, current)
            if os.path.exists(os.path.join(base, "partition")):
                parent = os.path.basename(os.path.realpath(os.path.join(base, "..")))
                if parent and parent not in {"block", "class"}:
                    stack.append(parent)
            try:
                for slave in os.listdir(os.path.join(base, "slaves")):
                    stack.append(slave)
            except OSError:
                pass
        return found

    def _net_io(self, now: float) -> list[dict[str, Any]]:
        interfaces: list[dict[str, Any]] = []
        try:
            lines = _read_lines(_host_net_path("dev"))
        except OSError:
            return []
        current: dict[str, tuple[int, int, int, int, int, int, float]] = {}
        ipv4 = self._iface_ipv4()
        ipv6 = self._iface_ipv6()
        for line in lines[2:]:
            if ":" not in line:
                continue
            name, rest = line.split(":", 1)
            name = name.strip()
            cols = rest.split()
            if len(cols) < 16:
                continue
            rx = int(cols[0])
            rx_packets = int(cols[1])
            rx_errs = int(cols[2])
            rx_drop = int(cols[3])
            tx = int(cols[8])
            tx_packets = int(cols[9])
            tx_errs = int(cols[10])
            tx_drop = int(cols[11])
            current[name] = (rx, tx, rx_packets, tx_packets, rx_errs + tx_errs, rx_drop + tx_drop, now)
            prev = self.prev_net.get(name)
            rx_bps = 0.0
            tx_bps = 0.0
            rx_pps = 0.0
            tx_pps = 0.0
            err_ps = 0.0
            drop_ps = 0.0
            if prev:
                dt = now - prev[6]
                if dt > 0:
                    rx_bps = max(0.0, (rx - prev[0]) / dt)
                    tx_bps = max(0.0, (tx - prev[1]) / dt)
                    rx_pps = max(0.0, (rx_packets - prev[2]) / dt)
                    tx_pps = max(0.0, (tx_packets - prev[3]) / dt)
                    err_ps = max(0.0, ((rx_errs + tx_errs) - prev[4]) / dt)
                    drop_ps = max(0.0, ((rx_drop + tx_drop) - prev[5]) / dt)
            details = self._iface_sysfs(name)
            interfaces.append(
                {
                    "name": name,
                    "rx_bps": rx_bps,
                    "tx_bps": tx_bps,
                    "rx_bytes": rx,
                    "tx_bytes": tx,
                    "rx_packets": rx_packets,
                    "tx_packets": tx_packets,
                    "rx_errs": rx_errs,
                    "tx_errs": tx_errs,
                    "rx_drop": rx_drop,
                    "tx_drop": tx_drop,
                    "rx_fifo": int(cols[4]),
                    "tx_fifo": int(cols[12]),
                    "rx_frame": int(cols[5]),
                    "collisions": int(cols[13]),
                    "multicast": int(cols[7]),
                    "rx_pps": rx_pps,
                    "tx_pps": tx_pps,
                    "err_ps": err_ps,
                    "drop_ps": drop_ps,
                    "physical": _is_physical_iface(name),
                    "mac": details["mac"],
                    "mtu": details["mtu"],
                    "state": details["state"],
                    "speed_mbps": details["speed_mbps"],
                    "duplex": details["duplex"],
                    "carrier": details["carrier"],
                    "ipv4": ipv4.get(name, []),
                    "ipv6": ipv6.get(name, []),
                }
            )
        self.prev_net = current
        interfaces.sort(key=lambda item: (not item["physical"], item["name"]))
        return interfaces

    def _iface_sysfs(self, name: str) -> dict[str, Any]:
        base = os.path.join(HOST_SYS, "class", "net", name)
        speed = None
        raw_speed = self._read_file_text(os.path.join(base, "speed"))
        try:
            parsed = int(raw_speed)
            speed = parsed if parsed > 0 else None
        except ValueError:
            speed = None
        mtu = None
        try:
            mtu = int(self._read_file_text(os.path.join(base, "mtu")))
        except ValueError:
            mtu = None
        carrier = self._read_file_text(os.path.join(base, "carrier"))
        return {
            "mac": self._read_file_text(os.path.join(base, "address")),
            "mtu": mtu,
            "state": self._read_file_text(os.path.join(base, "operstate")) or "unknown",
            "speed_mbps": speed,
            "duplex": self._read_file_text(os.path.join(base, "duplex")),
            "carrier": carrier == "1",
        }

    def _iface_ipv4(self) -> dict[str, list[str]]:
        mapping: dict[str, list[str]] = {}
        routes = self._ipv4_routes()
        locals_ = self._local_ipv4()
        for addr in locals_:
            if addr.startswith("127."):
                mapping.setdefault("lo", [])
                if addr not in mapping["lo"]:
                    mapping["lo"].append(addr)
                continue
            matched = ""
            for route in routes:
                if route["gateway"] != "0.0.0.0":
                    continue
                if _ipv4_in_network(addr, route["destination"], route["mask"]):
                    matched = route["iface"]
                    break
            if matched:
                mapping.setdefault(matched, [])
                if addr not in mapping[matched]:
                    mapping[matched].append(addr)
        return mapping

    def _iface_ipv6(self) -> dict[str, list[str]]:
        mapping: dict[str, list[str]] = {}
        try:
            lines = _read_lines(_host_net_path("if_inet6"))
        except OSError:
            return mapping
        for line in lines:
            parts = line.split()
            if len(parts) < 6:
                continue
            raw = parts[0]
            name = parts[5]
            try:
                addr = socket.inet_ntop(socket.AF_INET6, bytes.fromhex(raw))
            except (ValueError, OSError):
                continue
            mapping.setdefault(name, [])
            if addr not in mapping[name]:
                mapping[name].append(addr)
        return mapping

    def _local_ipv4(self) -> list[str]:
        found: list[str] = []
        try:
            lines = _read_lines(_host_net_path("fib_trie"))
        except OSError:
            return found
        pending = ""
        for line in lines:
            stripped = line.strip()
            if stripped.startswith("|-- ") or stripped.startswith("+-- "):
                token = stripped.split()[1]
                pending = token.split("/", 1)[0]
                continue
            if "/32 host LOCAL" in stripped and pending and pending not in found:
                found.append(pending)
        return found

    def _ipv4_routes(self) -> list[dict[str, Any]]:
        routes: list[dict[str, Any]] = []
        try:
            lines = _read_lines(_host_net_path("route"))
        except OSError:
            return routes
        for line in lines[1:]:
            parts = line.split()
            if len(parts) < 8:
                continue
            routes.append(
                {
                    "iface": parts[0],
                    "destination": _hex_ipv4(parts[1]),
                    "gateway": _hex_ipv4(parts[2]),
                    "flags": parts[3],
                    "metric": int(parts[6]) if parts[6].isdigit() else 0,
                    "mask": _hex_ipv4(parts[7]),
                }
            )
        return routes

    def _network_details(self, interfaces: list[dict[str, Any]]) -> dict[str, Any]:
        routes = self._ipv4_routes()
        default = next((route for route in routes if route["destination"] == "0.0.0.0"), None)
        physical = [iface for iface in interfaces if iface["physical"]]
        up = [iface for iface in interfaces if iface.get("state") == "up" or iface.get("carrier")]
        return {
            "hostname": self.hostname(),
            "gateway": (default or {}).get("gateway") or "",
            "gateway_iface": (default or {}).get("iface") or "",
            "dns": self._dns_servers(),
            "routes": routes,
            "arp": self._arp_table(),
            "sockstat": self._sockstat(),
            "snmp": self._snmp_stats(),
            "local_ipv4": self._local_ipv4(),
            "interfaces_up": len(up),
            "physical_up": len([iface for iface in physical if iface.get("carrier") or iface.get("state") == "up"]),
            "rx_packets": sum(int(iface.get("rx_packets") or 0) for iface in physical),
            "tx_packets": sum(int(iface.get("tx_packets") or 0) for iface in physical),
            "rx_errs": sum(int(iface.get("rx_errs") or 0) for iface in physical),
            "tx_errs": sum(int(iface.get("tx_errs") or 0) for iface in physical),
            "rx_drop": sum(int(iface.get("rx_drop") or 0) for iface in physical),
            "tx_drop": sum(int(iface.get("tx_drop") or 0) for iface in physical),
            "rx_pps": sum(float(iface.get("rx_pps") or 0) for iface in physical),
            "tx_pps": sum(float(iface.get("tx_pps") or 0) for iface in physical),
            "err_ps": sum(float(iface.get("err_ps") or 0) for iface in physical),
            "drop_ps": sum(float(iface.get("drop_ps") or 0) for iface in physical),
            "speedtest": self._speedtest_results(),
        }

    def _host_join(self, *parts: str) -> str:
        return os.path.join(HOST_ROOT, *parts)

    def _automation(self) -> dict[str, Any]:
        now = time.time()
        if self.automation_cache and now - self.automation_cache[0] < AUTOMATION_INTERVAL:
            return self.automation_cache[1]
        cron_jobs = self._automation_cron_jobs()
        services = self._automation_units_from_wants(
            self._host_join("etc", "systemd", "system", "multi-user.target.wants"),
            ".service",
        )
        timers = self._automation_enabled_timers()
        unit_names = [row["name"] for row in services] + [row["name"] for row in timers]
        states, states_ok = self._systemd_show_many(unit_names)
        for row in services:
            state = states.get(row["name"], {})
            row["active"] = state.get("active") or "inactive"
            row["sub"] = state.get("sub") or ""
        for row in timers:
            state = states.get(row["name"], {})
            row["active"] = state.get("active") or "inactive"
            row["sub"] = state.get("sub") or ""
        services = self._sort_automation_units(services)
        timers = self._sort_automation_units(timers)
        failed = self._automation_failed_services()
        payload = {
            "cron": cron_jobs,
            "services": services,
            "timers": timers,
            "failed": failed,
            "systemd_states_ok": states_ok,
            "refreshed_at": now,
        }
        self.automation_cache = (now, payload)
        return payload

    def _automation_cron_jobs(self) -> list[dict[str, Any]]:
        jobs: list[dict[str, Any]] = []
        crontab_path = self._host_join("etc", "crontab")
        if os.path.isfile(crontab_path):
            try:
                jobs.extend(self._parse_crontab_text(_read_text(crontab_path), source="system", user_field=True))
            except OSError:
                pass
        cron_d = self._host_join("etc", "cron.d")
        if os.path.isdir(cron_d):
            for name in sorted(os.listdir(cron_d)):
                if name.startswith("."):
                    continue
                path = os.path.join(cron_d, name)
                if not os.path.isfile(path):
                    continue
                try:
                    jobs.extend(
                        self._parse_crontab_text(
                            _read_text(path),
                            source=f"cron.d/{name}",
                            user_field=True,
                        )
                    )
                except OSError:
                    continue
        spool = self._host_join("var", "spool", "cron", "crontabs")
        if os.path.isdir(spool):
            for name in sorted(os.listdir(spool)):
                if name.startswith("."):
                    continue
                path = os.path.join(spool, name)
                if not os.path.isfile(path):
                    continue
                try:
                    jobs.extend(
                        self._parse_crontab_text(
                            _read_text(path),
                            source=f"crontab:{name}",
                            user_field=False,
                            default_user=name,
                        )
                    )
                except OSError:
                    continue
        jobs.sort(key=lambda row: (row.get("user") or "", row.get("schedule") or "", row.get("command") or ""))
        return jobs

    def _parse_crontab_text(
        self,
        text: str,
        *,
        source: str,
        user_field: bool,
        default_user: str = "root",
    ) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        for raw in text.splitlines():
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            if _CRON_ENV_LINE.match(line):
                continue
            parts = line.split(None, 6 if user_field else 5)
            if user_field:
                if len(parts) < 7:
                    continue
                schedule = " ".join(parts[:5])
                user = parts[5]
                command = parts[6]
            else:
                if len(parts) < 6:
                    continue
                schedule = " ".join(parts[:5])
                user = default_user
                command = parts[5]
            rows.append(
                {
                    "source": source,
                    "user": user,
                    "schedule": schedule,
                    "schedule_human": _humanize_cron_schedule(schedule),
                    "command": command,
                }
            )
        return rows

    def _automation_enabled_timers(self) -> list[dict[str, Any]]:
        wants = self._host_join("etc", "systemd", "system", "timers.target.wants")
        rows: list[dict[str, Any]] = []
        if not os.path.isdir(wants):
            return rows
        try:
            names = sorted(os.listdir(wants))
        except OSError:
            return rows
        for name in names:
            if not name.endswith(".timer"):
                continue
            meta = self._systemd_unit_meta(name)
            timer_path = meta.get("path") or ""
            on_calendar = self._systemd_unit_value(timer_path, "Timer", "OnCalendar")
            boot_sec = self._systemd_unit_value(timer_path, "Timer", "OnBootSec")
            on_unit = self._systemd_unit_value(timer_path, "Timer", "Unit") or name[: -len(".timer")] + ".service"
            rows.append(
                {
                    "name": name,
                    "description": meta.get("description") or "",
                    "enabled": True,
                    "active": "unknown",
                    "sub": "",
                    "on_calendar": on_calendar or boot_sec or "",
                    "unit": on_unit,
                    "pinned": name in PINNED_SYSTEMD_UNITS or on_unit in PINNED_SYSTEMD_UNITS,
                }
            )
        return rows

    def _automation_units_from_wants(self, wants_dir: str, suffix: str) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        if not os.path.isdir(wants_dir):
            return rows
        try:
            names = sorted(os.listdir(wants_dir))
        except OSError:
            return rows
        for name in names:
            if not name.endswith(suffix):
                continue
            meta = self._systemd_unit_meta(name)
            rows.append(
                {
                    "name": name,
                    "description": meta.get("description") or "",
                    "enabled": True,
                    "active": "inactive",
                    "sub": "",
                    "pinned": name in PINNED_SYSTEMD_UNITS,
                }
            )
        return rows

    def _automation_failed_services(self) -> list[dict[str, Any]]:
        stdout = self._run_host_systemctl(
            ["list-units", "--state=failed", "--no-pager", "--plain", "--no-legend"],
            timeout=30,
        )
        if stdout is None:
            return []
        failed: list[dict[str, Any]] = []
        for line in stdout.strip().splitlines():
            line = line.strip()
            if not line:
                continue
            parts = line.split(None, 4)
            if len(parts) < 4:
                continue
            name = parts[0]
            sub = parts[3]
            desc = parts[4] if len(parts) > 4 else ""
            if not desc:
                desc = self._systemd_unit_meta(name).get("description") or ""
            failed.append(
                {
                    "name": name,
                    "description": desc,
                    "active": "failed",
                    "sub": sub,
                }
            )
        return failed

    def _sort_automation_units(self, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return sorted(
            rows,
            key=lambda row: (
                0 if row.get("pinned") else 1,
                (row.get("name") or "").lower(),
            ),
        )

    def _host_systemctl_argv(self) -> list[str]:
        if os.path.isfile(self._host_join("usr", "bin", "systemctl")):
            return ["/usr/bin/systemctl"]
        if os.path.isfile(self._host_join("bin", "systemctl")):
            return ["/bin/systemctl"]
        return []

    def _run_host_systemctl(self, args: list[str], timeout: float = 45) -> str | None:
        nsenter = shutil.which("nsenter")
        systemctl = self._host_systemctl_argv()
        if not nsenter or not systemctl:
            return None
        cmd = [nsenter, "-t", "1", "-m", "-p", "-i", "--", *systemctl, *args]
        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=timeout,
                errors="replace",
            )
        except (OSError, subprocess.TimeoutExpired):
            return None
        if proc.returncode != 0:
            return None
        return proc.stdout

    def _parse_systemctl_show_block(self, block: str) -> dict[str, str]:
        state = {"active": "inactive", "sub": "", "load": ""}
        for line in block.splitlines():
            if not line or "=" not in line:
                continue
            key, value = line.split("=", 1)
            if key == "ActiveState":
                state["active"] = value.strip()
            elif key == "SubState":
                state["sub"] = value.strip()
            elif key == "LoadState":
                state["load"] = value.strip()
        return state

    def _systemd_show_many(self, units: list[str]) -> tuple[dict[str, dict[str, str]], bool]:
        ordered = list(dict.fromkeys(unit for unit in units if unit))
        states: dict[str, dict[str, str]] = {
            unit: {"active": "inactive", "sub": "", "load": "not-found"} for unit in ordered
        }
        if not ordered:
            return states, True
        ok = False
        chunk_size = 40
        for offset in range(0, len(ordered), chunk_size):
            chunk = ordered[offset : offset + chunk_size]
            stdout = self._run_host_systemctl(
                [
                    "show",
                    "--no-pager",
                    *chunk,
                    "--property=ActiveState",
                    "--property=SubState",
                    "--property=LoadState",
                ],
                timeout=60,
            )
            if stdout is None:
                continue
            ok = True
            blocks = [block.strip() for block in stdout.strip().split("\n\n") if block.strip()]
            if len(blocks) == len(chunk):
                pairs = zip(chunk, blocks, strict=False)
            elif len(chunk) == 1 and blocks:
                pairs = [(chunk[0], blocks[0])]
            else:
                pairs = zip(chunk, blocks, strict=False)
            for unit, block in pairs:
                states[unit] = self._parse_systemctl_show_block(block)
        return states, ok

    def _systemd_unit_meta(self, unit: str) -> dict[str, str]:
        path = self._resolve_systemd_unit_path(unit)
        if not path:
            return {"path": "", "description": ""}
        description = self._systemd_unit_value(path, "Unit", "Description")
        return {"path": path, "description": description or ""}

    def _resolve_systemd_unit_path(self, unit: str) -> str:
        candidates = [
            self._host_join("etc", "systemd", "system", unit),
            self._host_join("lib", "systemd", "system", unit),
            self._host_join("usr", "lib", "systemd", "system", unit),
        ]
        wants_link = self._host_join("etc", "systemd", "system", "multi-user.target.wants", unit)
        if os.path.islink(wants_link):
            candidates.insert(0, wants_link)
        timer_link = self._host_join("etc", "systemd", "system", "timers.target.wants", unit)
        if os.path.islink(timer_link):
            candidates.insert(0, timer_link)
        for candidate in candidates:
            try:
                if os.path.islink(candidate):
                    resolved = os.path.realpath(candidate)
                    if os.path.isfile(resolved):
                        return resolved
                elif os.path.isfile(candidate):
                    return candidate
            except OSError:
                continue
        return ""

    def _systemd_unit_value(self, path: str, section: str, key: str) -> str:
        if not path or not os.path.isfile(path):
            return ""
        current = ""
        try:
            text = _read_text(path)
        except OSError:
            return ""
        for raw in text.splitlines():
            line = raw.strip()
            if not line or line.startswith("#") or line.startswith(";"):
                continue
            if line.startswith("[") and line.endswith("]"):
                current = line[1:-1].strip()
                continue
            if current != section or "=" not in line:
                continue
            name, value = line.split("=", 1)
            if name.strip() == key:
                return value.strip()
        return ""

    def _smart_results(self) -> dict[str, Any]:
        now = time.time()
        if self.smart_cache and now - self.smart_cache[0] < 30:
            return self.smart_cache[1]
        results: list[dict[str, Any]] = []
        seen: set[tuple[str, str, float]] = set()
        used_paths: list[str] = []
        for path in self._smart_paths():
            rows = self._read_smart_file(path)
            if not rows:
                continue
            used_paths.append(path)
            for row in rows:
                key = (str(row.get("device") or ""), str(row.get("test_type") or ""), float(row.get("ts") or 0))
                if key in seen:
                    continue
                seen.add(key)
                results.append(row)
        results.sort(key=lambda item: item.get("ts") or 0)
        payload = {
            "path": used_paths[0] if used_paths else "",
            "results": results,
        }
        self.smart_cache = (now, payload)
        return payload

    def _smart_paths(self) -> list[str]:
        roots: list[str] = []
        if SMART_PATH:
            roots.append(SMART_PATH)
            if not SMART_PATH.startswith(HOST_ROOT) and SMART_PATH.startswith("/"):
                roots.append(os.path.join(HOST_ROOT, SMART_PATH.lstrip("/")))
        roots.append(os.path.join(HOST_ROOT, "mnt", "ssd1_system", "Other", "Smart-test"))
        files: list[str] = []
        seen: set[str] = set()
        for root in roots:
            candidates = [root]
            if os.path.isdir(root):
                try:
                    names = sorted(os.listdir(root))
                except OSError:
                    names = []
                candidates = [
                    os.path.join(root, name)
                    for name in names
                    if name.endswith((".json", ".jsonl"))
                ]
            elif not root.endswith((".json", ".jsonl")):
                candidates = [root + ".json", root + ".jsonl", os.path.join(root, "smart.json")]
            for path in candidates:
                if path and path not in seen:
                    seen.add(path)
                    files.append(path)
        return files

    def _read_smart_file(self, path: str) -> list[dict[str, Any]]:
        try:
            raw = _read_text(path).strip()
        except OSError:
            return []
        if not raw:
            return []
        rows: list[Any] = []
        if raw[0] in "[{":
            try:
                parsed = json.loads(raw)
            except json.JSONDecodeError:
                parsed = None
            if isinstance(parsed, list):
                rows = parsed
            elif isinstance(parsed, dict):
                if isinstance(parsed.get("results"), list):
                    rows = parsed["results"]
                else:
                    rows = [parsed]
        if not rows:
            for line in raw.splitlines():
                line = line.strip()
                if not line:
                    continue
                try:
                    rows.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
        results = [_normalize_smart(row) for row in rows]
        return [row for row in results if row]

    def _speedtest_results(self) -> dict[str, Any]:
        now = time.time()
        if self.speedtest_cache and now - self.speedtest_cache[0] < 30:
            return self.speedtest_cache[1]
        results: list[dict[str, Any]] = []
        for path in self._speedtest_paths():
            results = self._read_speedtest_file(path)
            if results:
                break
        results.sort(key=lambda item: item.get("ts") or 0)
        payload = {
            "path": next((path for path in self._speedtest_paths() if os.path.exists(path)), ""),
            "latest": results[-1] if results else None,
            "history": results[-48:],
            "results": results,
        }
        self.speedtest_cache = (now, payload)
        return payload

    def _speedtest_paths(self) -> list[str]:
        paths = []
        if SPEEDTEST_PATH:
            paths.append(SPEEDTEST_PATH)
            if not SPEEDTEST_PATH.startswith(HOST_ROOT) and SPEEDTEST_PATH.startswith("/"):
                paths.append(os.path.join(HOST_ROOT, SPEEDTEST_PATH.lstrip("/")))
        paths.extend(
            [
                os.path.join(HOST_ROOT, "mnt", "ssd1_system", "Other", "Speed-test", "speedtest.jsonl"),
                os.path.join(HOST_ROOT, "mnt", "ssd1_system", "Other", "Speed-test", "speedtest.json"),
                os.path.join(HOST_ROOT, "var", "lib", "serverstats", "speedtest.jsonl"),
                os.path.join(HOST_ROOT, "var", "lib", "serverstats", "speedtest.json"),
            ]
        )
        seen: set[str] = set()
        unique: list[str] = []
        for path in paths:
            if path and path not in seen:
                seen.add(path)
                unique.append(path)
        return unique

    def _read_speedtest_file(self, path: str) -> list[dict[str, Any]]:
        try:
            raw = _read_text(path).strip()
        except OSError:
            return []
        if not raw:
            return []
        rows: list[Any] = []
        if raw[0] in "[{":
            try:
                parsed = json.loads(raw)
            except json.JSONDecodeError:
                parsed = None
            if isinstance(parsed, list):
                rows = parsed
            elif isinstance(parsed, dict):
                rows = parsed.get("results") if isinstance(parsed.get("results"), list) else [parsed]
        if not rows:
            for line in raw.splitlines():
                line = line.strip()
                if not line:
                    continue
                try:
                    rows.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
        results = [_normalize_speedtest(row) for row in rows]
        return [row for row in results if row]

    def _dns_servers(self) -> list[str]:
        servers: list[str] = []
        for path in (
            os.path.join(HOST_ROOT, "etc", "resolv.conf"),
            os.path.join(HOST_ROOT, "run", "resolvconf", "resolv.conf"),
            os.path.join(HOST_ROOT, "run", "systemd", "resolve", "resolv.conf"),
            os.path.join(HOST_PROC, "1", "root", "run", "resolvconf", "resolv.conf"),
        ):
            try:
                lines = _read_lines(path)
            except OSError:
                continue
            for line in lines:
                parts = line.split()
                if len(parts) >= 2 and parts[0] == "nameserver" and parts[1] not in servers:
                    servers.append(parts[1])
            if servers:
                return servers
        return servers

    def _arp_table(self) -> list[dict[str, str]]:
        rows: list[dict[str, str]] = []
        try:
            lines = _read_lines(_host_net_path("arp"))
        except OSError:
            return rows
        for line in lines[1:]:
            parts = line.split()
            if len(parts) < 6:
                continue
            rows.append(
                {
                    "ip": parts[0],
                    "mac": parts[3],
                    "iface": parts[5],
                    "flags": parts[2],
                }
            )
        return rows

    def _sockstat(self) -> dict[str, int]:
        stats: dict[str, int] = {}
        try:
            lines = _read_lines(_host_net_path("sockstat"))
        except OSError:
            return stats
        for line in lines:
            if ":" not in line:
                continue
            key, rest = line.split(":", 1)
            parts = rest.split()
            for index in range(0, len(parts) - 1, 2):
                try:
                    stats[f"{key.lower()}_{parts[index]}"] = int(parts[index + 1])
                except ValueError:
                    continue
        return stats

    def _snmp_stats(self) -> dict[str, dict[str, int]]:
        groups: dict[str, dict[str, int]] = {}
        try:
            lines = _read_lines(_host_net_path("snmp"))
        except OSError:
            return groups
        headers: dict[str, list[str]] = {}
        for line in lines:
            if ":" not in line:
                continue
            name, rest = line.split(":", 1)
            parts = rest.split()
            if name not in headers:
                headers[name] = parts
                continue
            values: dict[str, int] = {}
            for key, raw in zip(headers[name], parts):
                try:
                    values[key] = int(raw)
                except ValueError:
                    continue
            groups[name.lower()] = values
        return groups

    def _mounts(self) -> list[dict[str, str]]:
        mounts: list[dict[str, str]] = []
        path = os.path.join(HOST_PROC, "1", "mounts")
        try:
            lines = _read_lines(path)
        except OSError:
            try:
                lines = _read_lines(os.path.join(HOST_PROC, "mounts"))
            except OSError:
                return []
        for line in lines:
            parts = line.split()
            if len(parts) < 3:
                continue
            device, mount, fstype = parts[0], parts[1], parts[2]
            mount = mount.encode("utf-8").decode("unicode_escape")
            if fstype in SKIP_FS:
                continue
            if mount.startswith(SKIP_MOUNT_PREFIXES):
                continue
            mounts.append({"device": device, "mount": mount, "fstype": fstype})
        return mounts

    def _rootfs_path(self, mount: str) -> str:
        if mount == "/":
            return HOST_ROOT
        return os.path.join(HOST_ROOT, mount.lstrip("/"))

    def _inode_map(self) -> dict[str, dict[str, Any]]:
        mapping: dict[str, dict[str, Any]] = {}
        try:
            pids = [name for name in os.listdir(HOST_PROC) if name.isdigit()]
        except OSError:
            return mapping
        for pid_s in pids:
            fd_dir = os.path.join(HOST_PROC, pid_s, "fd")
            try:
                fds = os.listdir(fd_dir)
            except OSError:
                continue
            name = _process_name(pid_s)
            for fd in fds:
                try:
                    target = os.readlink(os.path.join(fd_dir, fd))
                except OSError:
                    continue
                if target.startswith("socket:[") and target.endswith("]"):
                    inode = target[8:-1]
                    mapping[inode] = {"pid": int(pid_s), "name": name}
        return mapping

    def _users(self) -> dict[int, str]:
        users: dict[int, str] = {}
        try:
            lines = _read_lines(os.path.join(HOST_ROOT, "etc", "passwd"))
        except OSError:
            return users
        for line in lines:
            parts = line.split(":")
            if len(parts) >= 3 and parts[2].isdigit():
                users[int(parts[2])] = parts[0]
        return users

    def _parse_sock_table(
        self,
        path: str,
        proto: str,
        ipv6: bool,
        inode_map: dict[str, dict[str, Any]],
        users: dict[int, str],
        byte_stats: dict[tuple[str, int, str, int], dict[str, int]],
    ) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        try:
            lines = _read_lines(path)
        except OSError:
            return rows
        for line in lines[1:]:
            parts = line.split()
            if len(parts) < 10:
                continue
            local_ip, local_port = _decode_addr_parts(parts[1], ipv6)
            remote_ip, remote_port = _decode_addr_parts(parts[2], ipv6)
            local = f"{local_ip}:{local_port}"
            remote = f"{remote_ip}:{remote_port}"
            state = _tcp_state(parts[3]) if proto.startswith("tcp") else "UNCONN"
            tx_queue, rx_queue = _decode_queue(parts[4])
            uid = int(parts[7]) if parts[7].isdigit() else None
            inode = parts[9]
            owner = inode_map.get(inode, {})
            direction = _direction(local, remote, state, proto)
            traffic = byte_stats.get((local_ip, local_port, remote_ip, remote_port), {})
            rows.append(
                {
                    "proto": proto,
                    "local": local,
                    "remote": remote,
                    "local_ip": local_ip,
                    "local_port": local_port,
                    "remote_ip": remote_ip,
                    "remote_port": remote_port,
                    "state": state,
                    "direction": direction,
                    "pid": owner.get("pid"),
                    "process": owner.get("name") or "",
                    "uid": uid,
                    "user": users.get(uid, str(uid) if uid is not None else ""),
                    "rx_bytes": traffic.get("rx_bytes"),
                    "tx_bytes": traffic.get("tx_bytes"),
                    "rx_queue": traffic.get("rx_queue", rx_queue),
                    "tx_queue": traffic.get("tx_queue", tx_queue),
                }
            )
        return rows


DMI_MEMORY_TYPES = {
    0x01: "Other",
    0x02: "Unknown",
    0x03: "DRAM",
    0x0F: "SDRAM",
    0x12: "DDR",
    0x13: "DDR2",
    0x18: "DDR3",
    0x1A: "DDR4",
    0x1B: "LPDDR",
    0x1C: "LPDDR2",
    0x1D: "LPDDR3",
    0x1E: "LPDDR4",
    0x22: "DDR5",
    0x23: "LPDDR5",
}

DMI_FORM_FACTORS = {
    0x01: "Other",
    0x02: "Unknown",
    0x03: "SIMM",
    0x04: "SIP",
    0x05: "Chip",
    0x06: "DIP",
    0x07: "ZIP",
    0x08: "Proprietary",
    0x09: "DIMM",
    0x0A: "TSOP",
    0x0B: "Row of chips",
    0x0C: "RIMM",
    0x0D: "SODIMM",
    0x0E: "SRIMM",
    0x0F: "FB-DIMM",
    0x10: "Die",
}


def _dmi_strings(raw: bytes, length: int) -> list[str]:
    blob = raw[length:]
    if not blob:
        return []
    parts = blob.split(b"\x00")
    strings: list[str] = []
    for part in parts:
        if part == b"" and strings:
            break
        strings.append(part.decode("utf-8", errors="replace").strip())
    return strings


def _dmi_string(strings: list[str], index: int) -> str:
    if index <= 0 or index > len(strings):
        return ""
    value = strings[index - 1]
    if value.lower() in {"", "none", "unknown", "not specified", "to be filled by o.e.m.", "no dimm"}:
        return ""
    return value


def _parse_dmi_memory(raw: bytes) -> dict[str, Any] | None:
    if len(raw) < 0x15 or raw[0] != 17:
        return None
    length = raw[1]
    if length < 0x15 or len(raw) < length:
        return None
    strings = _dmi_strings(raw, length)
    size = int.from_bytes(raw[0x0C:0x0E], "little")
    size_bytes = 0
    if size == 0:
        return None
    if size == 0xFFFF:
        size_bytes = 0
    elif size == 0x7FFF and length >= 0x20:
        size_bytes = int.from_bytes(raw[0x1C:0x20], "little") * 1024 * 1024
    elif size & 0x8000:
        size_bytes = (size & 0x7FFF) * 1024
    else:
        size_bytes = size * 1024 * 1024
    speed = int.from_bytes(raw[0x15:0x17], "little") if length >= 0x17 else 0
    configured = int.from_bytes(raw[0x20:0x22], "little") if length >= 0x22 else 0
    voltage = int.from_bytes(raw[0x22:0x24], "little") if length >= 0x24 else 0
    mem_type = raw[0x12] if length > 0x12 else 0
    form = raw[0x0E] if length > 0x0E else 0
    return {
        "locator": _dmi_string(strings, raw[0x10] if length > 0x10 else 0),
        "bank": _dmi_string(strings, raw[0x11] if length > 0x11 else 0),
        "manufacturer": _dmi_string(strings, raw[0x17] if length > 0x17 else 0),
        "serial": _dmi_string(strings, raw[0x18] if length > 0x18 else 0),
        "part": _dmi_string(strings, raw[0x1A] if length > 0x1A else 0),
        "size": size_bytes,
        "type": DMI_MEMORY_TYPES.get(mem_type, f"Type {mem_type}" if mem_type else ""),
        "form_factor": DMI_FORM_FACTORS.get(form, ""),
        "speed_mts": speed,
        "configured_mts": configured,
        "voltage_mv": voltage,
        "data_width": int.from_bytes(raw[0x0A:0x0C], "little") if length >= 0x0C else 0,
        "total_width": int.from_bytes(raw[0x08:0x0A], "little") if length >= 0x0A else 0,
    }


def _parse_dmi_table_memory(table: bytes) -> list[dict[str, Any]]:
    devices: list[dict[str, Any]] = []
    offset = 0
    while offset + 4 <= len(table):
        length = table[offset + 1]
        if length < 4:
            break
        end = offset + length
        while end + 1 < len(table) and not (table[end] == 0 and table[end + 1] == 0):
            end += 1
        end = min(end + 2, len(table))
        parsed = _parse_dmi_memory(table[offset:end])
        if parsed:
            devices.append(parsed)
        if table[offset] == 127:
            break
        offset = end
    return devices


def _parse_pid_stat(stat: str) -> dict[str, Any] | None:
    try:
        rparen = stat.rfind(")")
        lparen = stat.find("(")
        name = stat[lparen + 1 : rparen]
        rest = stat[rparen + 2 :].split()
        return {
            "name": name,
            "state": rest[0],
            "utime": int(rest[11]),
            "stime": int(rest[12]),
            "rss": int(rest[21]),
        }
    except (ValueError, IndexError):
        return None


def _process_name(pid: str) -> str:
    try:
        comm = _read_text(os.path.join(HOST_PROC, pid, "comm")).strip()
        if comm:
            return comm
    except OSError:
        pass
    return pid


def _is_partition(name: str) -> bool:
    if name.startswith("nvme") and "p" in name:
        return True
    if name.startswith("mmcblk") and "p" in name:
        return True
    if name[:-1].startswith(("sd", "hd", "vd", "xvd")) and name[-1].isdigit():
        return True
    return False


def _smart_device_name(value: Any) -> str:
    text = str(value or "").strip()
    if text.startswith("/dev/"):
        text = text[5:]
    return text.split("/")[-1]


def _smart_int(value: Any) -> int | None:
    if value is None or value == "":
        return None
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return None


def _smart_float(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _ata_attr(table: Any, attr_id: int) -> int | None:
    if not isinstance(table, list):
        return None
    for item in table:
        if not isinstance(item, dict):
            continue
        if _smart_int(item.get("id")) != attr_id:
            continue
        raw = item.get("raw")
        if isinstance(raw, dict) and raw.get("value") is not None:
            return _smart_int(raw.get("value"))
        return _smart_int(item.get("raw_value") or item.get("value"))
    return None


def _smart_test_type(value: Any) -> str:
    text = str(value or "").strip().lower()
    if "long" in text or "extended" in text:
        return "long"
    if "short" in text:
        return "short"
    return ""


def _normalize_smart(row: Any) -> dict[str, Any] | None:
    if not isinstance(row, dict):
        return None
    raw = row.get("smartctl") if isinstance(row.get("smartctl"), dict) else row
    device_info = raw.get("device") if isinstance(raw.get("device"), dict) else {}
    device = _smart_device_name(
        row.get("device")
        or row.get("device_path")
        or device_info.get("name")
        or device_info.get("info_name")
    )
    test_type = _smart_test_type(row.get("test_type") or row.get("type"))
    self_test = _latest_smart_self_test(raw, test_type)
    if not test_type and self_test:
        test_type = _smart_test_type(self_test.get("type"))
    if not device or test_type not in {"short", "long"}:
        return None
    ts = _speedtest_ts(row.get("timestamp") or row.get("ts") or row.get("updated"))
    if ts is None and isinstance(raw.get("local_time"), dict):
        ts = _smart_float(raw["local_time"].get("asctime"))
        if ts is None:
            ts = _speedtest_ts(raw["local_time"].get("asctime"))
    if ts is None:
        return None
    health_passed = None
    if isinstance(raw.get("smart_status"), dict) and "passed" in raw["smart_status"]:
        health_passed = bool(raw["smart_status"].get("passed"))
    passed = row.get("passed")
    if passed is None and self_test:
        passed = self_test.get("passed")
    if passed is None:
        passed = health_passed
    status = row.get("status") or (self_test.get("status") if self_test else "") or ""
    ata = raw.get("ata_smart_attributes") if isinstance(raw.get("ata_smart_attributes"), dict) else {}
    table = ata.get("table")
    nvme = raw.get("nvme_smart_health_information_log") if isinstance(raw.get("nvme_smart_health_information_log"), dict) else {}
    temperature = row.get("temperature_c")
    if temperature is None and isinstance(raw.get("temperature"), dict):
        temperature = raw["temperature"].get("current")
    if temperature is None:
        temperature = nvme.get("temperature")
    power_on = row.get("power_on_hours")
    if power_on is None and isinstance(raw.get("power_on_time"), dict):
        power_on = raw["power_on_time"].get("hours")
    if power_on is None:
        power_on = nvme.get("power_on_hours")
    reallocated = row.get("reallocated")
    if reallocated is None:
        reallocated = _ata_attr(table, 5)
    pending = row.get("pending")
    if pending is None:
        pending = _ata_attr(table, 197)
    uncorrectable = row.get("uncorrectable")
    if uncorrectable is None:
        uncorrectable = _ata_attr(table, 198)
        if uncorrectable is None:
            uncorrectable = nvme.get("media_errors")
    crc_errors = row.get("crc_errors")
    if crc_errors is None:
        crc_errors = _ata_attr(table, 199)
    health = row.get("health")
    if not health and health_passed is not None:
        health = "PASSED" if health_passed else "FAILED"
    return {
        "ts": ts,
        "device": device,
        "test_type": test_type,
        "serial": str(row.get("serial") or raw.get("serial_number") or "").strip(),
        "model": str(row.get("model") or raw.get("model_name") or "").strip(),
        "passed": None if passed is None else bool(passed),
        "health": str(health or ""),
        "status": str(status or ""),
        "duration_seconds": _smart_int(row.get("duration_seconds") or (self_test.get("duration_seconds") if self_test else None)),
        "temperature_c": _smart_float(temperature),
        "power_on_hours": _smart_int(power_on),
        "reallocated": _smart_int(reallocated),
        "pending": _smart_int(pending),
        "uncorrectable": _smart_int(uncorrectable),
        "crc_errors": _smart_int(crc_errors),
    }


def _latest_smart_self_test(raw: dict[str, Any], wanted: str) -> dict[str, Any] | None:
    entries: list[dict[str, Any]] = []
    ata_log = raw.get("ata_smart_self_test_log") if isinstance(raw.get("ata_smart_self_test_log"), dict) else {}
    standard = ata_log.get("standard") if isinstance(ata_log.get("standard"), dict) else {}
    for item in standard.get("table") or []:
        if not isinstance(item, dict):
            continue
        type_info = item.get("type") if isinstance(item.get("type"), dict) else {}
        status_info = item.get("status") if isinstance(item.get("status"), dict) else {}
        entries.append(
            {
                "type": type_info.get("string") or item.get("type"),
                "status": status_info.get("string") or item.get("status"),
                "passed": status_info.get("passed"),
            }
        )
    nvme_log = raw.get("nvme_self_test_log") if isinstance(raw.get("nvme_self_test_log"), dict) else {}
    for item in nvme_log.get("table") or []:
        if not isinstance(item, dict):
            continue
        code = item.get("self_test_code") if isinstance(item.get("self_test_code"), dict) else {}
        result = item.get("self_test_result") if isinstance(item.get("self_test_result"), dict) else {}
        entries.append(
            {
                "type": code.get("string") or item.get("self_test_code"),
                "status": result.get("string") or item.get("self_test_result"),
                "passed": result.get("value") == 0 if result.get("value") is not None else None,
            }
        )
    for entry in entries:
        kind = _smart_test_type(entry.get("type"))
        if wanted and kind != wanted:
            continue
        if kind in {"short", "long"}:
            return entry
    return None


def _normalize_speedtest(row: Any) -> dict[str, Any] | None:
    if not isinstance(row, dict):
        return None
    download = row.get("download")
    upload = row.get("upload")
    ping = row.get("ping")
    download_bps = _speedtest_bandwidth(download if isinstance(download, dict) else {"bandwidth": download or row.get("download_bps")})
    upload_bps = _speedtest_bandwidth(upload if isinstance(upload, dict) else {"bandwidth": upload or row.get("upload_bps")})
    if download_bps is None and upload_bps is None:
        return None
    latency = None
    jitter = None
    if isinstance(ping, dict):
        latency = ping.get("latency")
        jitter = ping.get("jitter")
    elif ping is not None:
        latency = ping
    latency = row.get("ping_ms", latency)
    jitter = row.get("jitter_ms", jitter)
    server = row.get("server") if isinstance(row.get("server"), dict) else {}
    ts = _speedtest_ts(row.get("timestamp") or row.get("ts"))
    return {
        "ts": ts,
        "download_bps": download_bps,
        "upload_bps": upload_bps,
        "download_mbps": (download_bps * 8 / 1_000_000) if download_bps is not None else None,
        "upload_mbps": (upload_bps * 8 / 1_000_000) if upload_bps is not None else None,
        "ping_ms": float(latency) if latency is not None else None,
        "jitter_ms": float(jitter) if jitter is not None else None,
        "isp": row.get("isp") or "",
        "server": server.get("name") or row.get("server_name") or "",
        "location": ", ".join(part for part in [server.get("location"), server.get("country")] if part),
        "url": ((row.get("result") or {}) if isinstance(row.get("result"), dict) else {}).get("url") or row.get("url") or "",
    }


def _speedtest_bandwidth(value: Any) -> float | None:
    if value is None or value == "":
        return None
    if isinstance(value, dict):
        if value.get("bandwidth") is not None or value.get("bytes_per_second") is not None:
            raw = value.get("bandwidth", value.get("bytes_per_second"))
            try:
                return float(raw)
            except (TypeError, ValueError):
                return None
        if value.get("mbps") is not None:
            try:
                return float(value["mbps"]) * 1_000_000 / 8
            except (TypeError, ValueError):
                return None
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number > 10_000:
        return number
    return number * 1_000_000 / 8


def _speedtest_ts(value: Any) -> float | None:
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).replace("Z", "+00:00")
    try:
        from datetime import datetime

        return datetime.fromisoformat(text).timestamp()
    except ValueError:
        return None


def _hex_ipv4(value: str) -> str:
    try:
        raw = int(value, 16)
        return socket.inet_ntoa(raw.to_bytes(4, "little"))
    except (ValueError, OSError):
        return value


def _ipv4_in_network(addr: str, network: str, mask: str) -> bool:
    try:
        addr_n = int.from_bytes(socket.inet_aton(addr), "big")
        net_n = int.from_bytes(socket.inet_aton(network), "big")
        mask_n = int.from_bytes(socket.inet_aton(mask), "big")
        return (addr_n & mask_n) == (net_n & mask_n)
    except OSError:
        return False


def _is_physical_iface(name: str) -> bool:
    if name == "lo" or name.startswith("veth"):
        return False
    return not name.startswith(VIRTUAL_IFACE_PREFIXES)


def _decode_addr_parts(value: str, ipv6: bool) -> tuple[str, int]:
    ip_hex, port_hex = value.split(":")
    port = int(port_hex, 16)
    if ipv6:
        raw = bytes.fromhex(ip_hex)
        # /proc/net uses little-endian 32-bit words
        words = [raw[i : i + 4][::-1] for i in range(0, 16, 4)]
        packed = b"".join(words)
        ip = socket.inet_ntop(socket.AF_INET6, packed)
    else:
        raw = bytes.fromhex(ip_hex)[::-1]
        ip = socket.inet_ntop(socket.AF_INET, raw)
    return ip, port


def _decode_addr(value: str, ipv6: bool) -> str:
    ip, port = _decode_addr_parts(value, ipv6)
    return f"{ip}:{port}"


def _decode_queue(value: str) -> tuple[int, int]:
    try:
        tx_hex, rx_hex = value.split(":")
        return int(tx_hex, 16), int(rx_hex, 16)
    except ValueError:
        return 0, 0


def _tcp_state(code: str) -> str:
    states = {
        "01": "ESTABLISHED",
        "02": "SYN_SENT",
        "03": "SYN_RECV",
        "04": "FIN_WAIT1",
        "05": "FIN_WAIT2",
        "06": "TIME_WAIT",
        "07": "CLOSE",
        "08": "CLOSE_WAIT",
        "09": "LAST_ACK",
        "0A": "LISTEN",
        "0B": "CLOSING",
        "0C": "NEW_SYN_RECV",
    }
    return states.get(code.upper(), code)


def _direction(local: str, remote: str, state: str, proto: str) -> str:
    remote_ip_port = remote.rsplit(":", 1)
    remote_port = remote_ip_port[-1] if remote_ip_port else "0"
    remote_ip = remote_ip_port[0] if remote_ip_port else ""
    unspecified = remote_ip in {"0.0.0.0", "::"} and remote_port == "0"
    if state == "LISTEN" or (proto.startswith("udp") and unspecified):
        return "listen"
    local_port = int(local.rsplit(":", 1)[-1])
    remote_port_n = int(remote_port or 0)
    if remote_port_n and local_port < remote_port_n:
        return "inbound"
    if remote_port_n:
        return "outbound"
    return "other"
