from __future__ import annotations

import time
from typing import Any

import psycopg
from psycopg.rows import dict_row

from app.config import DATABASE_URL, HISTORY_HOURS, SMART_HISTORY_HOURS, SPEEDTEST_HISTORY_HOURS


SCHEMA = """
CREATE TABLE IF NOT EXISTS system_metrics (
    ts TIMESTAMPTZ PRIMARY KEY,
    cpu_pct REAL NOT NULL,
    mem_used BIGINT NOT NULL,
    mem_total BIGINT NOT NULL,
    swap_used BIGINT NOT NULL,
    swap_total BIGINT NOT NULL,
    load1 REAL NOT NULL,
    net_rx_bps REAL NOT NULL,
    net_tx_bps REAL NOT NULL,
    disk_read_bps REAL NOT NULL,
    disk_write_bps REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS disk_metrics (
    ts TIMESTAMPTZ NOT NULL,
    device TEXT NOT NULL,
    read_bps REAL NOT NULL,
    write_bps REAL NOT NULL,
    PRIMARY KEY (ts, device)
);

CREATE TABLE IF NOT EXISTS net_metrics (
    ts TIMESTAMPTZ NOT NULL,
    iface TEXT NOT NULL,
    rx_bps REAL NOT NULL,
    tx_bps REAL NOT NULL,
    rx_bytes BIGINT NOT NULL DEFAULT 0,
    tx_bytes BIGINT NOT NULL DEFAULT 0,
    PRIMARY KEY (ts, iface)
);

CREATE TABLE IF NOT EXISTS temp_metrics (
    ts TIMESTAMPTZ NOT NULL,
    sensor TEXT NOT NULL,
    celsius REAL NOT NULL,
    PRIMARY KEY (ts, sensor)
);

CREATE TABLE IF NOT EXISTS cpu_core_metrics (
    ts TIMESTAMPTZ NOT NULL,
    cpu TEXT NOT NULL,
    usage_pct REAL,
    freq_mhz REAL,
    temp_c REAL,
    core_id INTEGER,
    PRIMARY KEY (ts, cpu)
);

CREATE TABLE IF NOT EXISTS speedtest_results (
    ts TIMESTAMPTZ PRIMARY KEY,
    download_bps REAL,
    upload_bps REAL,
    download_mbps REAL,
    upload_mbps REAL,
    ping_ms REAL,
    jitter_ms REAL,
    isp TEXT,
    server TEXT,
    location TEXT,
    url TEXT
);

CREATE TABLE IF NOT EXISTS smart_results (
    ts TIMESTAMPTZ NOT NULL,
    device TEXT NOT NULL,
    test_type TEXT NOT NULL,
    serial TEXT,
    model TEXT,
    passed BOOLEAN,
    health TEXT,
    status TEXT,
    duration_seconds INTEGER,
    temperature_c REAL,
    power_on_hours INTEGER,
    reallocated INTEGER,
    pending INTEGER,
    uncorrectable INTEGER,
    crc_errors INTEGER,
    PRIMARY KEY (device, test_type, ts)
);

CREATE INDEX IF NOT EXISTS idx_disk_metrics_ts ON disk_metrics (ts);
CREATE INDEX IF NOT EXISTS idx_net_metrics_ts ON net_metrics (ts);
CREATE INDEX IF NOT EXISTS idx_temp_metrics_ts ON temp_metrics (ts);
CREATE INDEX IF NOT EXISTS idx_cpu_core_metrics_ts ON cpu_core_metrics (ts);
CREATE INDEX IF NOT EXISTS idx_smart_results_device ON smart_results (device, test_type, ts DESC);
"""

MIGRATIONS = """
ALTER TABLE disk_metrics ADD COLUMN IF NOT EXISTS read_bytes BIGINT NOT NULL DEFAULT 0;
ALTER TABLE disk_metrics ADD COLUMN IF NOT EXISTS write_bytes BIGINT NOT NULL DEFAULT 0;
ALTER TABLE net_metrics ADD COLUMN IF NOT EXISTS rx_bytes BIGINT NOT NULL DEFAULT 0;
ALTER TABLE net_metrics ADD COLUMN IF NOT EXISTS tx_bytes BIGINT NOT NULL DEFAULT 0;
ALTER TABLE system_metrics ADD COLUMN IF NOT EXISTS cpu_freq_mhz REAL;
ALTER TABLE system_metrics ADD COLUMN IF NOT EXISTS mem_available BIGINT;
ALTER TABLE system_metrics ADD COLUMN IF NOT EXISTS mem_cached BIGINT;
ALTER TABLE system_metrics ADD COLUMN IF NOT EXISTS mem_buffers BIGINT;
ALTER TABLE system_metrics ADD COLUMN IF NOT EXISTS page_in_bps REAL;
ALTER TABLE system_metrics ADD COLUMN IF NOT EXISTS page_out_bps REAL;
ALTER TABLE system_metrics ADD COLUMN IF NOT EXISTS swap_in_bps REAL;
ALTER TABLE system_metrics ADD COLUMN IF NOT EXISTS swap_out_bps REAL;
ALTER TABLE system_metrics ADD COLUMN IF NOT EXISTS maj_faults_ps REAL;
ALTER TABLE system_metrics ADD COLUMN IF NOT EXISTS pressure_some REAL;
ALTER TABLE system_metrics ADD COLUMN IF NOT EXISTS pressure_full REAL;
"""


def connect() -> psycopg.Connection:
    return psycopg.connect(DATABASE_URL, row_factory=dict_row)


def wait_for_db(timeout: float = 60.0) -> None:
    deadline = time.time() + timeout
    last_error: Exception | None = None
    while time.time() < deadline:
        try:
            with connect() as conn:
                conn.execute("SELECT 1")
            return
        except Exception as exc:  # noqa: BLE001
            last_error = exc
            time.sleep(1)
    raise RuntimeError(f"PostgreSQL did not become ready: {last_error}")


def init_db() -> None:
    with connect() as conn:
        conn.execute(SCHEMA)
        conn.execute(MIGRATIONS)
        conn.commit()


def insert_samples(samples: list[dict[str, Any]]) -> None:
    if not samples:
        return
    with connect() as conn:
        with conn.cursor() as cur:
            cur.executemany(
                """
                INSERT INTO system_metrics (
                    ts, cpu_pct, mem_used, mem_total, swap_used, swap_total, load1,
                    net_rx_bps, net_tx_bps, disk_read_bps, disk_write_bps, cpu_freq_mhz,
                    mem_available, mem_cached, mem_buffers, page_in_bps, page_out_bps,
                    swap_in_bps, swap_out_bps, maj_faults_ps, pressure_some, pressure_full
                ) VALUES (
                    to_timestamp(%(ts)s), %(cpu_pct)s, %(mem_used)s, %(mem_total)s,
                    %(swap_used)s, %(swap_total)s, %(load1)s, %(net_rx_bps)s,
                    %(net_tx_bps)s, %(disk_read_bps)s, %(disk_write_bps)s, %(cpu_freq_mhz)s,
                    %(mem_available)s, %(mem_cached)s, %(mem_buffers)s, %(page_in_bps)s,
                    %(page_out_bps)s, %(swap_in_bps)s, %(swap_out_bps)s, %(maj_faults_ps)s,
                    %(pressure_some)s, %(pressure_full)s
                )
                ON CONFLICT (ts) DO NOTHING
                """,
                samples,
            )
            disk_rows = []
            net_rows = []
            temp_rows = []
            core_rows = []
            for sample in samples:
                for core in sample.get("cores", []):
                    core_rows.append(
                        {
                            "ts": sample["ts"],
                            "cpu": core["id"],
                            "usage_pct": core.get("usage_pct"),
                            "freq_mhz": core.get("freq_mhz"),
                            "temp_c": core.get("temp_c"),
                            "core_id": core.get("core_id"),
                        }
                    )
                for temp in sample.get("temps", []):
                    temp_rows.append(
                        {
                            "ts": sample["ts"],
                            "sensor": temp["label"],
                            "celsius": temp["celsius"],
                        }
                    )
                for disk in sample.get("disks", []):
                    disk_rows.append(
                        {
                            "ts": sample["ts"],
                            "device": disk["name"],
                            "read_bps": disk["read_bps"],
                            "write_bps": disk["write_bps"],
                            "read_bytes": disk.get("read_bytes", 0),
                            "write_bytes": disk.get("write_bytes", 0),
                        }
                    )
                for iface in sample.get("interfaces", []):
                    net_rows.append(
                        {
                            "ts": sample["ts"],
                            "iface": iface["name"],
                            "rx_bps": iface["rx_bps"],
                            "tx_bps": iface["tx_bps"],
                            "rx_bytes": iface.get("rx_bytes", 0),
                            "tx_bytes": iface.get("tx_bytes", 0),
                        }
                    )
            if disk_rows:
                cur.executemany(
                    """
                    INSERT INTO disk_metrics (ts, device, read_bps, write_bps, read_bytes, write_bytes)
                    VALUES (
                        to_timestamp(%(ts)s), %(device)s, %(read_bps)s, %(write_bps)s,
                        %(read_bytes)s, %(write_bytes)s
                    )
                    ON CONFLICT (ts, device) DO NOTHING
                    """,
                    disk_rows,
                )
            if net_rows:
                cur.executemany(
                    """
                    INSERT INTO net_metrics (ts, iface, rx_bps, tx_bps, rx_bytes, tx_bytes)
                    VALUES (
                        to_timestamp(%(ts)s), %(iface)s, %(rx_bps)s, %(tx_bps)s,
                        %(rx_bytes)s, %(tx_bytes)s
                    )
                    ON CONFLICT (ts, iface) DO NOTHING
                    """,
                    net_rows,
                )
            if temp_rows:
                cur.executemany(
                    """
                    INSERT INTO temp_metrics (ts, sensor, celsius)
                    VALUES (to_timestamp(%(ts)s), %(sensor)s, %(celsius)s)
                    ON CONFLICT (ts, sensor) DO NOTHING
                    """,
                    temp_rows,
                )
            if core_rows:
                cur.executemany(
                    """
                    INSERT INTO cpu_core_metrics (ts, cpu, usage_pct, freq_mhz, temp_c, core_id)
                    VALUES (
                        to_timestamp(%(ts)s), %(cpu)s, %(usage_pct)s, %(freq_mhz)s,
                        %(temp_c)s, %(core_id)s
                    )
                    ON CONFLICT (ts, cpu) DO NOTHING
                    """,
                    core_rows,
                )
        conn.commit()


def prune_history() -> None:
    with connect() as conn:
        conn.execute(
            "DELETE FROM system_metrics WHERE ts < NOW() - (%s * INTERVAL '1 hour')",
            (HISTORY_HOURS,),
        )
        conn.execute(
            "DELETE FROM disk_metrics WHERE ts < NOW() - (%s * INTERVAL '1 hour')",
            (HISTORY_HOURS,),
        )
        conn.execute(
            "DELETE FROM net_metrics WHERE ts < NOW() - (%s * INTERVAL '1 hour')",
            (HISTORY_HOURS,),
        )
        conn.execute(
            "DELETE FROM temp_metrics WHERE ts < NOW() - (%s * INTERVAL '1 hour')",
            (HISTORY_HOURS,),
        )
        conn.execute(
            "DELETE FROM cpu_core_metrics WHERE ts < NOW() - (%s * INTERVAL '1 hour')",
            (HISTORY_HOURS,),
        )
        conn.execute(
            "DELETE FROM speedtest_results WHERE ts < NOW() - (%s * INTERVAL '1 hour')",
            (SPEEDTEST_HISTORY_HOURS,),
        )
        conn.execute(
            "DELETE FROM smart_results WHERE ts < NOW() - (%s * INTERVAL '1 hour')",
            (SMART_HISTORY_HOURS,),
        )
        conn.commit()


def insert_speedtest_results(results: list[dict[str, Any]]) -> None:
    rows = [row for row in results if row.get("ts") is not None]
    if not rows:
        return
    with connect() as conn:
        with conn.cursor() as cur:
            cur.executemany(
                """
                INSERT INTO speedtest_results (
                    ts, download_bps, upload_bps, download_mbps, upload_mbps,
                    ping_ms, jitter_ms, isp, server, location, url
                ) VALUES (
                    to_timestamp(%(ts)s), %(download_bps)s, %(upload_bps)s,
                    %(download_mbps)s, %(upload_mbps)s, %(ping_ms)s, %(jitter_ms)s,
                    %(isp)s, %(server)s, %(location)s, %(url)s
                )
                ON CONFLICT (ts) DO NOTHING
                """,
                rows,
            )
        conn.commit()


def insert_smart_results(results: list[dict[str, Any]]) -> None:
    rows = [row for row in results if row.get("ts") is not None and row.get("device") and row.get("test_type")]
    if not rows:
        return
    with connect() as conn:
        with conn.cursor() as cur:
            cur.executemany(
                """
                INSERT INTO smart_results (
                    ts, device, test_type, serial, model, passed, health, status,
                    duration_seconds, temperature_c, power_on_hours, reallocated,
                    pending, uncorrectable, crc_errors
                ) VALUES (
                    to_timestamp(%(ts)s), %(device)s, %(test_type)s, %(serial)s, %(model)s,
                    %(passed)s, %(health)s, %(status)s, %(duration_seconds)s, %(temperature_c)s,
                    %(power_on_hours)s, %(reallocated)s, %(pending)s, %(uncorrectable)s, %(crc_errors)s
                )
                ON CONFLICT (device, test_type, ts) DO NOTHING
                """,
                rows,
            )
        conn.commit()


def fetch_latest_smart_results() -> list[dict[str, Any]]:
    with connect() as conn:
        rows = conn.execute(
            """
            SELECT DISTINCT ON (device, test_type)
                   EXTRACT(EPOCH FROM ts) AS ts, device, test_type, serial, model,
                   passed, health, status, duration_seconds, temperature_c,
                   power_on_hours, reallocated, pending, uncorrectable, crc_errors
            FROM smart_results
            WHERE ts >= NOW() - (%s * INTERVAL '1 hour')
            ORDER BY device, test_type, ts DESC
            """,
            (SMART_HISTORY_HOURS,),
        ).fetchall()
    latest = [dict(row) for row in rows]
    for row in latest:
        row["ts"] = float(row["ts"]) if row.get("ts") is not None else None
    return latest


def fetch_speedtest_results(limit: int = 48) -> list[dict[str, Any]]:
    with connect() as conn:
        rows = conn.execute(
            """
            SELECT EXTRACT(EPOCH FROM ts) AS ts, download_bps, upload_bps,
                   download_mbps, upload_mbps, ping_ms, jitter_ms,
                   isp, server, location, url
            FROM speedtest_results
            WHERE ts >= NOW() - (%s * INTERVAL '1 hour')
            ORDER BY ts DESC
            LIMIT %s
            """,
            (SPEEDTEST_HISTORY_HOURS, limit),
        ).fetchall()
    history = [dict(row) for row in reversed(rows)]
    for row in history:
        row["ts"] = float(row["ts"]) if row.get("ts") is not None else None
    return history


def fetch_history(max_points: int = 720) -> dict[str, Any]:
    with connect() as conn:
        system_rows = conn.execute(
            """
            SELECT EXTRACT(EPOCH FROM ts) AS ts, cpu_pct, mem_used, mem_total,
                   swap_used, swap_total, mem_available, mem_cached, mem_buffers,
                   page_in_bps, page_out_bps, swap_in_bps, swap_out_bps,
                   maj_faults_ps, pressure_some, pressure_full,
                   net_rx_bps, net_tx_bps, disk_read_bps, disk_write_bps, load1,
                   cpu_freq_mhz
            FROM system_metrics
            WHERE ts >= NOW() - (%s * INTERVAL '1 hour')
            ORDER BY ts
            """,
            (HISTORY_HOURS,),
        ).fetchall()
        disk_rows = conn.execute(
            """
            SELECT EXTRACT(EPOCH FROM ts) AS ts, device, read_bps, write_bps,
                   read_bytes, write_bytes
            FROM disk_metrics
            WHERE ts >= NOW() - (%s * INTERVAL '1 hour')
            ORDER BY ts
            """,
            (HISTORY_HOURS,),
        ).fetchall()
        drive_totals = conn.execute(
            """
            SELECT device,
                   EXTRACT(EPOCH FROM MIN(ts)) AS first_ts,
                   EXTRACT(EPOCH FROM MAX(ts)) AS last_ts,
                   (ARRAY_AGG(read_bytes ORDER BY ts) FILTER (WHERE read_bytes > 0 OR write_bytes > 0))[1] AS first_read,
                   (ARRAY_AGG(read_bytes ORDER BY ts DESC) FILTER (WHERE read_bytes > 0 OR write_bytes > 0))[1] AS last_read,
                   (ARRAY_AGG(write_bytes ORDER BY ts) FILTER (WHERE read_bytes > 0 OR write_bytes > 0))[1] AS first_write,
                   (ARRAY_AGG(write_bytes ORDER BY ts DESC) FILTER (WHERE read_bytes > 0 OR write_bytes > 0))[1] AS last_write,
                   COALESCE(SUM(read_bps), 0) AS read_bps_sum,
                   COALESCE(SUM(write_bps), 0) AS write_bps_sum,
                   COALESCE(AVG(read_bps), 0) AS read_bps_avg,
                   COALESCE(AVG(write_bps), 0) AS write_bps_avg,
                   COALESCE(MAX(read_bps), 0) AS read_bps_peak,
                   COALESCE(MAX(write_bps), 0) AS write_bps_peak
            FROM disk_metrics
            WHERE ts >= NOW() - (%s * INTERVAL '1 hour')
            GROUP BY device
            ORDER BY device
            """,
            (HISTORY_HOURS,),
        ).fetchall()
        net_rows = conn.execute(
            """
            SELECT EXTRACT(EPOCH FROM ts) AS ts, iface, rx_bps, tx_bps, rx_bytes, tx_bytes
            FROM net_metrics
            WHERE ts >= NOW() - (%s * INTERVAL '1 hour')
            ORDER BY ts
            """,
            (HISTORY_HOURS,),
        ).fetchall()
        temp_rows = conn.execute(
            """
            SELECT EXTRACT(EPOCH FROM ts) AS ts, sensor, celsius
            FROM temp_metrics
            WHERE ts >= NOW() - (%s * INTERVAL '1 hour')
            ORDER BY ts
            """,
            (HISTORY_HOURS,),
        ).fetchall()
        core_rows = conn.execute(
            """
            SELECT EXTRACT(EPOCH FROM ts) AS ts, cpu, usage_pct, freq_mhz, temp_c, core_id
            FROM cpu_core_metrics
            WHERE ts >= NOW() - (%s * INTERVAL '1 hour')
            ORDER BY ts
            """,
            (HISTORY_HOURS,),
        ).fetchall()
        speedtest_rows = conn.execute(
            """
            SELECT EXTRACT(EPOCH FROM ts) AS ts, download_mbps, upload_mbps, ping_ms
            FROM speedtest_results
            WHERE ts >= NOW() - (%s * INTERVAL '1 hour')
            ORDER BY ts
            """,
            (HISTORY_HOURS,),
        ).fetchall()
        iface_totals = conn.execute(
            """
            SELECT iface,
                   (ARRAY_AGG(rx_bytes ORDER BY ts) FILTER (WHERE rx_bytes > 0 OR tx_bytes > 0))[1] AS first_rx,
                   (ARRAY_AGG(rx_bytes ORDER BY ts DESC) FILTER (WHERE rx_bytes > 0 OR tx_bytes > 0))[1] AS last_rx,
                   (ARRAY_AGG(tx_bytes ORDER BY ts) FILTER (WHERE rx_bytes > 0 OR tx_bytes > 0))[1] AS first_tx,
                   (ARRAY_AGG(tx_bytes ORDER BY ts DESC) FILTER (WHERE rx_bytes > 0 OR tx_bytes > 0))[1] AS last_tx,
                   COALESCE(SUM(rx_bps), 0) AS rx_bps_sum,
                   COALESCE(SUM(tx_bps), 0) AS tx_bps_sum
            FROM net_metrics
            WHERE ts >= NOW() - (%s * INTERVAL '1 hour')
            GROUP BY iface
            ORDER BY iface
            """,
            (HISTORY_HOURS,),
        ).fetchall()

    system = _downsample(system_rows, max_points)
    return {
        "hours": HISTORY_HOURS,
        "system": system,
        "disks": _group_downsample(disk_rows, "device", max_points),
        "interfaces": _group_downsample(net_rows, "iface", max_points),
        "temps": _group_downsample(temp_rows, "sensor", max_points),
        "cores": _group_downsample(core_rows, "cpu", max_points),
        "drive_totals": [_drive_total(row) for row in drive_totals],
        "iface_totals": [_iface_total(row) for row in iface_totals],
        "speedtest": [_clean_row(row) for row in speedtest_rows],
    }


def _drive_total(row: dict[str, Any]) -> dict[str, Any]:
    first_read = int(row["first_read"] or 0)
    last_read = int(row["last_read"] or 0)
    first_write = int(row["first_write"] or 0)
    last_write = int(row["last_write"] or 0)
    read_bytes = max(last_read - first_read, 0)
    write_bytes = max(last_write - first_write, 0)
    if read_bytes == 0 and write_bytes == 0:
        read_bytes = int(float(row["read_bps_sum"] or 0))
        write_bytes = int(float(row["write_bps_sum"] or 0))
    return {
        "device": row["device"],
        "read_bytes": read_bytes,
        "write_bytes": write_bytes,
        "first_ts": float(row["first_ts"] or 0),
        "last_ts": float(row["last_ts"] or 0),
    }


def _iface_total(row: dict[str, Any]) -> dict[str, Any]:
    first_rx = int(row["first_rx"] or 0)
    last_rx = int(row["last_rx"] or 0)
    first_tx = int(row["first_tx"] or 0)
    last_tx = int(row["last_tx"] or 0)
    rx_bytes = max(last_rx - first_rx, 0)
    tx_bytes = max(last_tx - first_tx, 0)
    if rx_bytes == 0 and tx_bytes == 0:
        rx_bytes = int(float(row["rx_bps_sum"] or 0))
        tx_bytes = int(float(row["tx_bps_sum"] or 0))
    return {
        "iface": row["iface"],
        "rx_bytes": rx_bytes,
        "tx_bytes": tx_bytes,
    }


def _downsample(rows: list[dict[str, Any]], max_points: int) -> list[dict[str, Any]]:
    if len(rows) <= max_points:
        return [_clean_row(row) for row in rows]
    bucket_size = len(rows) / max_points
    out: list[dict[str, Any]] = []
    for i in range(max_points):
        start = int(i * bucket_size)
        end = int((i + 1) * bucket_size)
        chunk = rows[start:end] or [rows[min(start, len(rows) - 1)]]
        out.append(_average_rows(chunk))
    return out


def _group_downsample(
    rows: list[dict[str, Any]], key: str, max_points: int
) -> dict[str, list[dict[str, Any]]]:
    grouped: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        grouped.setdefault(row[key], []).append(row)
    return {name: _downsample(items, max_points) for name, items in grouped.items()}


def _average_rows(rows: list[dict[str, Any]]) -> dict[str, Any]:
    keys = [k for k in rows[0].keys() if k != "ts" and not isinstance(rows[0][k], str)]
    avg = {}
    for key in keys:
        values = [float(row[key]) for row in rows if row[key] is not None]
        avg[key] = (sum(values) / len(values)) if values else None
    avg["ts"] = float(rows[len(rows) // 2]["ts"])
    for k, v in rows[0].items():
        if isinstance(v, str):
            avg[k] = v
    return avg


def _clean_row(row: dict[str, Any]) -> dict[str, Any]:
    out = {}
    for k, v in row.items():
        if hasattr(v, "as_integer_ratio") or type(v).__name__ == "Decimal":
            out[k] = float(v)
        else:
            out[k] = v
    return out
