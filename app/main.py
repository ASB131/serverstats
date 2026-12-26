from __future__ import annotations

import asyncio
import time
from collections import deque
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from pydantic import BaseModel, Field, model_validator
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app.collector import Collector
from app.config import (
    DISK_USAGE_INTERVAL,
    HISTORY_FLUSH_SECONDS,
    IDLE_DB_SYNC_INTERVAL,
    IDLE_SAMPLE_INTERVAL,
    SAMPLE_INTERVAL,
)
from app import db


STATIC_DIR = Path(__file__).resolve().parent / "static"
LIVE_HISTORY = 120
CPU_LIVE_HISTORY = 300
RAM_LIVE_HISTORY = 300
NET_LIVE_HISTORY = 300
DRIVE_LIVE_HISTORY = 300


class Hub:
    def __init__(self) -> None:
        self.clients: set[WebSocket] = set()
        self.lock = asyncio.Lock()

    async def add(self, websocket: WebSocket) -> None:
        async with self.lock:
            self.clients.add(websocket)

    async def remove(self, websocket: WebSocket) -> None:
        async with self.lock:
            self.clients.discard(websocket)

    def watching(self) -> bool:
        return bool(self.clients)

    async def broadcast(self, payload: dict[str, Any]) -> None:
        stale: list[WebSocket] = []
        async with self.lock:
            clients = list(self.clients)
        for client in clients:
            try:
                await client.send_json(payload)
            except Exception:
                stale.append(client)
        for client in stale:
            await self.remove(client)


collector = Collector()
hub = Hub()
latest: dict[str, Any] = {}
live_points: deque[dict[str, Any]] = deque(maxlen=LIVE_HISTORY)
cpu_live_points: deque[dict[str, Any]] = deque(maxlen=CPU_LIVE_HISTORY)
ram_live_points: deque[dict[str, Any]] = deque(maxlen=RAM_LIVE_HISTORY)
net_live_points: deque[dict[str, Any]] = deque(maxlen=NET_LIVE_HISTORY)
drive_live_points: deque[dict[str, Any]] = deque(maxlen=DRIVE_LIVE_HISTORY)
pending_samples: list[dict[str, Any]] = []
pending_lock = asyncio.Lock()


def append_sparklines(system: dict[str, Any]) -> None:
    cpu = system.get("cpu") or {}
    memory = system.get("memory") or {}
    paging = memory.get("paging") or {}
    pressure = memory.get("pressure") or {}
    network = system.get("network") or {}
    live_points.append(
        {
            "ts": system["ts"],
            "cpu_pct": system["cpu_pct"],
            "cpu_freq_mhz": cpu.get("freq_mhz"),
            "cpu_temp": cpu.get("package_temp"),
            "mem_used": system["mem_used"],
            "mem_total": system["mem_total"],
            "net_rx_bps": system["net_rx_bps"],
            "net_tx_bps": system["net_tx_bps"],
            "disk_read_bps": system["disk_read_bps"],
            "disk_write_bps": system["disk_write_bps"],
            "disks": system["disks"],
        }
    )
    ram_live_points.append(
        {
            "ts": system["ts"],
            "mem_used": system["mem_used"],
            "mem_total": system["mem_total"],
            "mem_available": system["mem_available"],
            "mem_cached": memory.get("cache"),
            "swap_used": system["swap_used"],
            "swap_total": system["swap_total"],
            "page_in_bps": paging.get("page_in_bps"),
            "page_out_bps": paging.get("page_out_bps"),
            "swap_in_bps": paging.get("swap_in_bps"),
            "swap_out_bps": paging.get("swap_out_bps"),
            "faults_ps": paging.get("faults_ps"),
            "maj_faults_ps": paging.get("maj_faults_ps"),
            "pressure_some": (pressure.get("some") or {}).get("avg10"),
            "pressure_full": (pressure.get("full") or {}).get("avg10"),
        }
    )
    net_live_points.append(
        {
            "ts": system["ts"],
            "net_rx_bps": system["net_rx_bps"],
            "net_tx_bps": system["net_tx_bps"],
            "rx_pps": network.get("rx_pps"),
            "tx_pps": network.get("tx_pps"),
            "err_ps": network.get("err_ps"),
            "drop_ps": network.get("drop_ps"),
        }
    )
    drive_live_points.append(
        {
            "ts": system["ts"],
            "disk_read_bps": system["disk_read_bps"],
            "disk_write_bps": system["disk_write_bps"],
            "disks": [
                {
                    "name": disk.get("name"),
                    "label": disk.get("label"),
                    "read_bps": disk.get("read_bps"),
                    "write_bps": disk.get("write_bps"),
                    "util_pct": disk.get("util_pct"),
                }
                for disk in system.get("disks") or []
            ],
        }
    )
    cpu_live_points.append(
        {
            "ts": system["ts"],
            "cpu_pct": system["cpu_pct"],
            "cpu_freq_mhz": cpu.get("freq_mhz"),
            "cpu_temp": cpu.get("package_temp"),
            "cores": [
                {
                    "id": core.get("id"),
                    "core_id": core.get("core_id"),
                    "usage_pct": core.get("usage_pct"),
                    "freq_mhz": core.get("freq_mhz"),
                    "temp_c": core.get("temp_c"),
                }
                for core in (cpu.get("cores") or [])
            ],
        }
    )


def metrics_history_row(system: dict[str, Any], *, detailed: bool) -> dict[str, Any]:
    memory = system.get("memory") or {}
    paging = memory.get("paging") or {}
    pressure = memory.get("pressure") or {}
    row: dict[str, Any] = {
        "ts": system["ts"],
        "cpu_pct": system["cpu_pct"],
        "mem_used": system["mem_used"],
        "mem_total": system["mem_total"],
        "swap_used": system["swap_used"],
        "swap_total": system["swap_total"],
        "mem_available": system["mem_available"],
        "mem_cached": memory.get("cache"),
        "mem_buffers": memory.get("buffers"),
        "page_in_bps": paging.get("page_in_bps"),
        "page_out_bps": paging.get("page_out_bps"),
        "swap_in_bps": paging.get("swap_in_bps"),
        "swap_out_bps": paging.get("swap_out_bps"),
        "maj_faults_ps": paging.get("maj_faults_ps"),
        "pressure_some": (pressure.get("some") or {}).get("avg10"),
        "pressure_full": (pressure.get("full") or {}).get("avg10"),
        "load1": system["load1"],
        "net_rx_bps": system["net_rx_bps"],
        "net_tx_bps": system["net_tx_bps"],
        "disk_read_bps": system["disk_read_bps"],
        "disk_write_bps": system["disk_write_bps"],
        "cpu_freq_mhz": (system.get("cpu") or {}).get("freq_mhz"),
        "cores": [],
        "disks": [],
        "temps": [],
        "interfaces": [],
    }
    if detailed:
        row["cpu_freq_mhz"] = (system.get("cpu") or {}).get("freq_mhz")
        row["cores"] = (system.get("cpu") or {}).get("cores") or []
        row["disks"] = system["disks"]
        row["temps"] = system["temps"]
        row["interfaces"] = [
            iface
            for iface in system["interfaces"]
            if iface["name"] != "lo" and not iface["name"].startswith("veth")
        ]
    return row


async def sampler_loop() -> None:
    last_usage = 0.0
    last_flush = time.time()
    last_prune = 0.0
    last_idle_sample = 0.0
    last_idle_db = 0.0
    # Prime CPU/disk/net deltas so the first live sample is meaningful.
    collector.sample_system()
    collector.processes()
    await asyncio.sleep(SAMPLE_INTERVAL)

    while True:
        started = time.time()
        watching = hub.watching()

        if not watching and started - last_idle_sample < IDLE_SAMPLE_INTERVAL:
            elapsed = time.time() - started
            await asyncio.sleep(max(0.05, 1.0 - elapsed))
            continue

        if watching:
            system = await asyncio.to_thread(collector.sample_system)
            processes = await asyncio.to_thread(collector.processes)
            connections = await asyncio.to_thread(collector.connections)
            containers = await asyncio.to_thread(collector.containers)

            if started - last_usage >= DISK_USAGE_INTERVAL or not collector.disk_usage:
                await asyncio.to_thread(collector.refresh_disk_usage)
                last_usage = started

            await sync_speedtest(system)
            await sync_smart(system)

            disks = [dict(disk) for disk in system.get("disks") or []]
            collector.filesystems_for_disks(disks, collector.disk_usage)
            collector.smarts_for_disks(disks, (system.get("smart") or {}).get("latest") or [])
            snapshot = {
                **system,
                "disks": disks,
                "disk_usage": collector.disk_usage,
                "processes": processes,
                "connections": connections,
                "containers": containers,
                "watching": True,
            }
            latest.clear()
            latest.update(snapshot)
            append_sparklines(system)
            async with pending_lock:
                pending_samples.append(metrics_history_row(system, detailed=True))
            await hub.broadcast(
                {
                    "type": "live",
                    "data": snapshot,
                    "sparklines": list(live_points),
                    "cpu_sparklines": list(cpu_live_points),
                    "ram_sparklines": list(ram_live_points),
                    "net_sparklines": list(net_live_points),
                    "drive_sparklines": list(drive_live_points),
                }
            )
            sleep_for = SAMPLE_INTERVAL
        else:
            last_idle_sample = started
            system = await asyncio.to_thread(collector.sample_system_idle)
            prev = dict(latest) if latest else {}
            do_idle_db = started - last_idle_db >= IDLE_DB_SYNC_INTERVAL
            if do_idle_db:
                await asyncio.to_thread(collector.enrich_system_for_db_sync, system)
                await sync_speedtest(system)
                await sync_smart(system)
                last_idle_db = started
            else:
                system["smart"] = prev.get("smart") or system.get("smart") or {"path": "", "latest": []}
                network = dict(system.get("network") or {})
                prev_net = prev.get("network") or {}
                if "speedtest" in prev_net:
                    network["speedtest"] = prev_net["speedtest"]
                system["network"] = network

            disks = [dict(disk) for disk in system.get("disks") or []]
            collector.filesystems_for_disks(disks, collector.disk_usage)
            collector.smarts_for_disks(disks, (system.get("smart") or {}).get("latest") or [])
            snapshot = {
                **system,
                "disks": disks,
                "disk_usage": collector.disk_usage or prev.get("disk_usage") or [],
                "processes": [],
                "connections": [],
                "containers": prev.get("containers") or [],
                "fans": prev.get("fans") or {},
                "automation": prev.get("automation") or {},
                "watching": False,
            }
            latest.clear()
            latest.update(snapshot)
            async with pending_lock:
                pending_samples.append(metrics_history_row(system, detailed=False))
            sleep_for = 1.0

        if time.time() - last_flush >= HISTORY_FLUSH_SECONDS:
            await flush_history()
            last_flush = time.time()
        if time.time() - last_prune >= 300:
            await asyncio.to_thread(db.prune_history)
            last_prune = time.time()

        elapsed = time.time() - started
        await asyncio.sleep(max(0.05, sleep_for - elapsed))


async def sync_smart(system: dict[str, Any]) -> None:
    file_payload = system.get("smart") or {}
    file_results = file_payload.get("results") or []
    if file_results:
        await asyncio.to_thread(db.insert_smart_results, file_results)
    latest = await asyncio.to_thread(db.fetch_latest_smart_results)
    system["smart"] = {
        "path": file_payload.get("path") or "",
        "latest": latest,
    }


async def sync_speedtest(system: dict[str, Any]) -> None:
    network = system.get("network") or {}
    file_payload = network.get("speedtest") or {}
    file_results = file_payload.get("results") or file_payload.get("history") or []
    if file_results:
        await asyncio.to_thread(db.insert_speedtest_results, file_results)
    history = await asyncio.to_thread(db.fetch_speedtest_results)
    network["speedtest"] = {
        "path": file_payload.get("path") or "",
        "latest": history[-1] if history else file_payload.get("latest"),
        "history": history,
    }
    system["network"] = network


async def flush_history() -> None:
    async with pending_lock:
        batch = list(pending_samples)
        pending_samples.clear()
    if batch:
        await asyncio.to_thread(db.insert_samples, batch)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    await asyncio.to_thread(db.wait_for_db)
    await asyncio.to_thread(db.init_db)
    task = asyncio.create_task(sampler_loop())
    try:
        yield
    finally:
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        await flush_history()


app = FastAPI(title="Server Dashboard", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


@app.get("/")
async def index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/api/snapshot")
async def snapshot() -> dict[str, Any]:
    return latest


@app.get("/api/history")
async def history() -> dict[str, Any]:
    return await asyncio.to_thread(db.fetch_history)


class FanPwmRequest(BaseModel):
    pwm: str = Field(..., min_length=3, max_length=64)
    duty: int | None = Field(default=None, ge=0, le=100)
    duty_raw: int | None = Field(default=None, ge=0, le=255)
    enable: int | None = Field(default=None, ge=0, le=255)


@app.post("/api/fans/pwm")
async def fan_pwm(body: FanPwmRequest) -> dict[str, Any]:
    try:
        return await asyncio.to_thread(
            collector.set_fan_pwm,
            body.pwm,
            duty_pct=body.duty,
            duty_raw=body.duty_raw,
            enable=body.enable,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except OSError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


class FancontrolChannelUpdate(BaseModel):
    pwm: str = Field(..., min_length=3, max_length=64)
    mintemp: int | None = Field(default=None, ge=0, le=150)
    maxtemp: int | None = Field(default=None, ge=0, le=150)
    minstart: int | None = Field(default=None, ge=0, le=255)
    minstop: int | None = Field(default=None, ge=0, le=255)
    minpwm: int | None = Field(default=None, ge=0, le=255)
    maxpwm: int | None = Field(default=None, ge=0, le=255)
    average: int | None = Field(default=None, ge=1, le=120)

    @model_validator(mode="after")
    def require_fields(self) -> FancontrolChannelUpdate:
        if all(
            value is None
            for value in (
                self.mintemp,
                self.maxtemp,
                self.minstart,
                self.minstop,
                self.minpwm,
                self.maxpwm,
                self.average,
            )
        ):
            raise ValueError("at least one fancontrol field is required")
        return self


@app.post("/api/fans/fancontrol")
async def fancontrol_update(body: FancontrolChannelUpdate) -> dict[str, Any]:
    updates: dict[str, int] = {}
    for key in ("mintemp", "maxtemp", "minstart", "minstop", "minpwm", "maxpwm", "average"):
        value = getattr(body, key)
        if value is not None:
            updates[key] = value
    try:
        return await asyncio.to_thread(collector.update_fancontrol_channel, body.pwm, updates)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except OSError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@app.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket) -> None:
    await websocket.accept()
    await hub.add(websocket)
    try:
        if latest:
            await websocket.send_json(
                {
                    "type": "live",
                    "data": latest,
                    "sparklines": list(live_points),
                    "cpu_sparklines": list(cpu_live_points),
                    "ram_sparklines": list(ram_live_points),
                    "net_sparklines": list(net_live_points),
                    "drive_sparklines": list(drive_live_points),
                }
            )
        while True:
            await websocket.receive_text()
    except WebSocketDisconnect:
        pass
    finally:
        await hub.remove(websocket)
