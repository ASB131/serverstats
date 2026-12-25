from __future__ import annotations

import os
import re
import socket
import time
from collections import deque
from typing import Any

import httpx

from app.config import DOCKER_SOCK, HOST_PROC, HOST_ROOT, HOST_SYS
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


def _read_text(path: str) -> str:
    with open(path, "r", encoding="utf-8", errors="replace") as handle:
        return handle.read()


def _read_lines(path: str) -> list[str]:
    return _read_text(path).splitlines()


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
        self.prev_disk: dict[str, tuple[int, int, float]] = {}
        self.prev_net: dict[str, tuple[int, int, float]] = {}
        self.prev_proc: dict[int, tuple[int, float]] = {}
        self.proc_cpu_hist: dict[tuple[int, str], deque[tuple[float, float]]] = {}
        self.prev_container: dict[str, dict[str, float]] = {}
        self.disk_usage: list[dict[str, Any]] = []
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
            "temps": self._temps(),
            "disks": disks,
            "disk_read_bps": disk_read,
            "disk_write_bps": disk_write,
            "interfaces": interfaces,
            "net_rx_bps": net_rx,
            "net_tx_bps": net_tx,
        }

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

    def _memory(self) -> dict[str, int]:
        info: dict[str, int] = {}
        try:
            for line in _read_lines(os.path.join(HOST_PROC, "meminfo")):
                key, raw = line.split(":", 1)
                info[key] = int(raw.strip().split()[0]) * 1024
        except (OSError, ValueError):
            return {
                "total": 0,
                "available": 0,
                "used": 0,
                "swap_used": 0,
                "swap_total": 0,
            }
        total = info.get("MemTotal", 0)
        available = info.get("MemAvailable", info.get("MemFree", 0))
        swap_total = info.get("SwapTotal", 0)
        swap_free = info.get("SwapFree", 0)
        return {
            "total": total,
            "available": available,
            "used": max(total - available, 0),
            "swap_total": swap_total,
            "swap_used": max(swap_total - swap_free, 0),
        }

    def _loadavg(self) -> tuple[float, float, float]:
        try:
            parts = _read_text(os.path.join(HOST_PROC, "loadavg")).split()
            return float(parts[0]), float(parts[1]), float(parts[2])
        except (OSError, IndexError, ValueError):
            return 0.0, 0.0, 0.0

    def _temps(self) -> list[dict[str, Any]]:
        temps: list[dict[str, Any]] = []
        disk_labels = self._disk_labels()
        hwmon_root = os.path.join(HOST_SYS, "class", "hwmon")
        try:
            chips = os.listdir(hwmon_root)
        except OSError:
            chips = []
        for chip in chips:
            base = os.path.join(hwmon_root, chip)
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
                block = self._hwmon_block(base)
                if block:
                    label = disk_labels.get(block) or block
                temps.append({"label": label, "celsius": raw / 1000.0})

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

    def _disk_io(self, now: float) -> list[dict[str, Any]]:
        disks: list[dict[str, Any]] = []
        try:
            lines = _read_lines(os.path.join(HOST_PROC, "diskstats"))
        except OSError:
            return []
        current: dict[str, tuple[int, int, float]] = {}
        for line in lines:
            parts = line.split()
            if len(parts) < 14:
                continue
            name = parts[2]
            if name.startswith(SKIP_DISK_PREFIXES):
                continue
            if _is_partition(name):
                continue
            sectors_read = int(parts[5])
            sectors_written = int(parts[9])
            current[name] = (sectors_read, sectors_written, now)
            prev = self.prev_disk.get(name)
            read_bps = 0.0
            write_bps = 0.0
            if prev:
                dt = now - prev[2]
                if dt > 0:
                    read_bps = max(0.0, (sectors_read - prev[0]) * 512 / dt)
                    write_bps = max(0.0, (sectors_written - prev[1]) * 512 / dt)
            disks.append(
                {
                    "name": name,
                    "label": "",
                    "read_bps": read_bps,
                    "write_bps": write_bps,
                    "read_bytes": sectors_read * 512,
                    "write_bytes": sectors_written * 512,
                }
            )
        self.prev_disk = current
        labels = self._disk_labels()
        for disk in disks:
            disk["label"] = labels.get(disk["name"], "")
        disks.sort(key=lambda item: item["name"])
        return disks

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
        current: dict[str, tuple[int, int, float]] = {}
        for line in lines[2:]:
            if ":" not in line:
                continue
            name, rest = line.split(":", 1)
            name = name.strip()
            cols = rest.split()
            if len(cols) < 9:
                continue
            rx = int(cols[0])
            tx = int(cols[8])
            current[name] = (rx, tx, now)
            prev = self.prev_net.get(name)
            rx_bps = 0.0
            tx_bps = 0.0
            if prev:
                dt = now - prev[2]
                if dt > 0:
                    rx_bps = max(0.0, (rx - prev[0]) / dt)
                    tx_bps = max(0.0, (tx - prev[1]) / dt)
            interfaces.append(
                {
                    "name": name,
                    "rx_bps": rx_bps,
                    "tx_bps": tx_bps,
                    "rx_bytes": rx,
                    "tx_bytes": tx,
                    "physical": _is_physical_iface(name),
                }
            )
        self.prev_net = current
        interfaces.sort(key=lambda item: (not item["physical"], item["name"]))
        return interfaces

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
