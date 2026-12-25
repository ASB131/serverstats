const state = {
  procFilter: "",
  connFilter: "",
  procSort: { key: "cpu_pct", dir: "desc" },
  ifaceSort: { key: "rx_bps", dir: "desc" },
  driveTotals: {},
  ifaceTotals: {},
  historyDisks: {},
  diskLabels: {},
  tempHistory: {},
  lastLive: null,
  expandedGroups: new Set(),
};

const COLORS = {
  cpu: "#26bf94",
  mem: "#845adf",
  down: "#845adf",
  up: "#f5b849",
  read: "#23b7e5",
  write: "#e6533c",
  grid: "rgba(108, 117, 125, 0.16)",
  bg: "#ffffff",
  axis: "#8c9097",
};

const els = {
  cpu: document.getElementById("cpu"),
  cpuSub: document.getElementById("cpu-sub"),
  mem: document.getElementById("mem"),
  memSub: document.getElementById("mem-sub"),
  netDown: document.getElementById("net-down"),
  netUp: document.getElementById("net-up"),
  diskRead: document.getElementById("disk-read"),
  diskWrite: document.getElementById("disk-write"),
  tempsEmpty: document.getElementById("temps-empty"),
  tempsChart: document.getElementById("temps-chart"),
  drives: document.getElementById("drives"),
  filesystems: document.getElementById("filesystems"),
  ifaces: document.getElementById("ifaces"),
  conns: document.getElementById("conns"),
  connSummary: document.getElementById("conn-summary"),
  procSummary: document.getElementById("proc-summary"),
  procs: document.getElementById("procs"),
  containers: document.getElementById("container-rows"),
  tooltip: document.getElementById("chart-tooltip"),
};

document.getElementById("proc-filter").addEventListener("input", (event) => {
  state.procFilter = event.target.value.toLowerCase();
  if (state.lastLive) renderLive(state.lastLive);
});
document.getElementById("conn-filter").addEventListener("input", (event) => {
  state.connFilter = event.target.value.toLowerCase();
  if (state.lastLive) renderLive(state.lastLive);
});
els.containers.addEventListener("click", (event) => {
  const row = event.target.closest("tr.group-row");
  if (!row) return;
  const key = row.dataset.group;
  if (state.expandedGroups.has(key)) state.expandedGroups.delete(key);
  else state.expandedGroups.add(key);
  if (state.lastLive) renderLive(state.lastLive);
});
document.querySelectorAll("#processes th.sortable").forEach((header) => {
  header.addEventListener("click", () => {
    const key = header.dataset.sort;
    if (state.procSort.key === key) {
      state.procSort.dir = state.procSort.dir === "desc" ? "asc" : "desc";
    } else {
      state.procSort = { key, dir: key === "name" || key === "state" ? "asc" : "desc" };
    }
    document.querySelectorAll("#processes th.sortable").forEach((item) => {
      item.classList.remove("sorted", "asc", "desc");
    });
    header.classList.add("sorted", state.procSort.dir);
    if (state.lastLive) renderLive(state.lastLive);
  });
});
document.querySelectorAll("#network th.sortable").forEach((header) => {
  header.addEventListener("click", () => {
    const key = header.dataset.sort;
    if (state.ifaceSort.key === key) {
      state.ifaceSort.dir = state.ifaceSort.dir === "desc" ? "asc" : "desc";
    } else {
      state.ifaceSort = { key, dir: key === "name" ? "asc" : "desc" };
    }
    document.querySelectorAll("#network th.sortable").forEach((item) => {
      item.classList.remove("sorted", "asc", "desc");
    });
    header.classList.add("sorted", state.ifaceSort.dir);
    if (state.lastLive) renderLive(state.lastLive);
  });
});

function fmtBytes(value) {
  const units = ["B", "KB", "MB", "GB", "TB"];
  let n = Number(value) || 0;
  let i = 0;
  while (n >= 1024 && i < units.length - 1) {
    n /= 1024;
    i += 1;
  }
  return `${n.toFixed(n >= 10 || i === 0 ? 0 : 1)} ${units[i]}`;
}

function fmtFs(value) {
  return fmtBytes(value).replace(" ", "").toLowerCase();
}

function fmtRate(value) {
  return `${fmtBytes(value)}/s`;
}

function fmtTime(ts, compact) {
  if (!ts) return "";
  const date = new Date(ts * 1000);
  const hh = String(date.getHours()).padStart(2, "0");
  const mm = String(date.getMinutes()).padStart(2, "0");
  const ss = String(date.getSeconds()).padStart(2, "0");
  return compact ? `${hh}:${mm}:${ss}` : `${hh}:${mm}`;
}

function fmtTraffic(value) {
  if (value === null || value === undefined) return "—";
  return fmtBytes(value);
}

function diskTitle(disk) {
  const name = (disk && (disk.name || disk.device)) || "drive";
  const label = (disk && disk.label) || state.diskLabels[name] || "";
  return label ? `${label} (${name})` : name;
}

function diskLines(disks) {
  return (disks || []).map((disk) => {
    return `<span>${diskTitle(disk)}: R ${fmtRate(disk.read_bps || 0)} · W ${fmtRate(disk.write_bps || 0)}</span>`;
  });
}

function tempColor(index) {
  const palette = ["#e6533c", "#f5b849", "#26bf94", "#23b7e5", "#845adf", "#fd7e14", "#20c997", "#6f42c1", "#d63384", "#0dcaf0"];
  return palette[index % palette.length];
}

function rememberDiskLabels(disks) {
  (disks || []).forEach((disk) => {
    if (disk && disk.name && disk.label) state.diskLabels[disk.name] = disk.label;
  });
}

function appendLiveTemps(data) {
  const temps = data.temps || [];
  const ts = data.ts;
  if (!temps.length || !ts) return;
  temps.forEach((temp) => {
    const rows = state.tempHistory[temp.label] || [];
    if (rows.length && Math.abs((rows[rows.length - 1].ts || 0) - ts) < 0.2) {
      rows[rows.length - 1] = { ts, celsius: temp.celsius };
    } else {
      rows.push({ ts, celsius: temp.celsius });
    }
    const cutoff = ts - 24 * 3600;
    state.tempHistory[temp.label] = rows.filter((row) => row.ts >= cutoff).slice(-720);
  });
}

function renderTemps(data) {
  const temps = (data && data.temps) || [];
  if (!temps.length && !Object.keys(state.tempHistory).length) {
    els.tempsEmpty.hidden = false;
    els.tempsChart.hidden = true;
    els.tempsEmpty.textContent = "No sensors reported";
    return;
  }
  els.tempsEmpty.hidden = true;
  els.tempsChart.hidden = false;
  const liveLabels = new Set(((data && data.temps) || []).map((temp) => temp.label));
  const labels = Object.keys(state.tempHistory)
    .filter((label) => !liveLabels.size || liveLabels.has(label))
    .sort();
  const timestampSet = new Set();
  labels.forEach((label) => {
    (state.tempHistory[label] || []).forEach((row) => timestampSet.add(row.ts));
  });
  const timestamps = [...timestampSet].sort((a, b) => a - b);
  const series = labels.map((label, index) => {
    const rows = state.tempHistory[label] || [];
    const values = timestamps.map((ts) => {
      let best = rows[0];
      let bestDiff = Infinity;
      rows.forEach((row) => {
        const diff = Math.abs((row.ts || 0) - ts);
        if (diff < bestDiff) {
          best = row;
          bestDiff = diff;
        }
      });
      return best ? Number(best.celsius) || 0 : 0;
    });
    return { label, values, color: tempColor(index) };
  });
  drawChart(els.tempsChart, {
    timestamps,
    fill: false,
    yFormat: (value) => `${Number(value).toFixed(1)}°C`,
    series,
  });
}

function disksAtTime(ts) {
  return Object.keys(state.historyDisks || {}).sort().map((device) => {
    const rows = state.historyDisks[device] || [];
    if (!rows.length) return { name: device, read_bps: 0, write_bps: 0 };
    let best = rows[0];
    let bestDiff = Math.abs((rows[0].ts || 0) - ts);
    rows.forEach((row) => {
      const diff = Math.abs((row.ts || 0) - ts);
      if (diff < bestDiff) {
        best = row;
        bestDiff = diff;
      }
    });
    return {
      name: device,
      label: state.diskLabels[device] || "",
      read_bps: best.read_bps,
      write_bps: best.write_bps,
    };
  });
}

function drawChart(canvas, config) {
  const series = config.series || [];
  const timestamps = config.timestamps || [];
  const compact = Boolean(config.compact);
  const ctx = canvas.getContext("2d");
  const ratio = window.devicePixelRatio || 1;
  const width = canvas.clientWidth || 300;
  const height = canvas.clientHeight || canvas.height;
  canvas.width = Math.floor(width * ratio);
  canvas.height = Math.floor(height * ratio);
  ctx.setTransform(ratio, 0, 0, ratio, 0, 0);
  ctx.clearRect(0, 0, width, height);
  ctx.fillStyle = COLORS.bg;
  ctx.fillRect(0, 0, width, height);

  const padL = compact ? 50 : 58;
  const padR = 10;
  const padT = 10;
  const padB = compact ? 22 : 24;
  const plotW = Math.max(10, width - padL - padR);
  const plotH = Math.max(10, height - padT - padB);
  const maxHint = config.max || 0;
  let max = maxHint;
  series.forEach((item) => {
    (item.values || []).forEach((value) => {
      if (value > max) max = value;
    });
  });
  if (max <= 0) max = 1;
  const yFormat = config.yFormat || ((value) => String(Math.round(value)));

  ctx.strokeStyle = COLORS.grid;
  ctx.fillStyle = COLORS.axis;
  ctx.font = "11px Segoe UI, sans-serif";
  ctx.lineWidth = 1;
  ctx.textAlign = "right";
  ctx.textBaseline = "middle";
  for (let i = 0; i < 3; i += 1) {
    const value = max - (max / 2) * i;
    const y = padT + (plotH / 2) * i;
    ctx.beginPath();
    ctx.moveTo(padL, y);
    ctx.lineTo(width - padR, y);
    ctx.stroke();
    ctx.fillText(yFormat(value), padL - 6, y);
  }

  const pointCount = Math.max(...series.map((item) => (item.values || []).length), 0);
  ctx.textAlign = "center";
  ctx.textBaseline = "top";
  if (pointCount > 0) {
    const labels = [0, Math.floor((pointCount - 1) / 2), pointCount - 1];
    labels.forEach((index) => {
      const x = pointCount === 1 ? padL : padL + (index / (pointCount - 1)) * plotW;
      const label = timestamps[index] ? fmtTime(timestamps[index], compact) : "";
      if (label) ctx.fillText(label, x, padT + plotH + 4);
    });
  }

  series.forEach((item) => {
    const points = item.values || [];
    if (!points.length) return;
    ctx.beginPath();
    points.forEach((value, i) => {
      const x = points.length === 1 ? padL : padL + (i / (points.length - 1)) * plotW;
      const y = padT + plotH - (value / max) * plotH;
      if (i === 0) ctx.moveTo(x, y);
      else ctx.lineTo(x, y);
    });
    ctx.strokeStyle = item.color;
    ctx.lineWidth = 2;
    ctx.stroke();
    if (config.fill !== false) {
      ctx.lineTo(padL + plotW, padT + plotH);
      ctx.lineTo(padL, padT + plotH);
      ctx.closePath();
      ctx.fillStyle = `${item.color}22`;
      ctx.fill();
    }
  });

  canvas._chart = {
    series,
    timestamps,
    padL,
    padR,
    padT,
    padB,
    plotW,
    plotH,
    pointCount,
    yFormat,
    compact,
    max,
    hoverDetails: config.hoverDetails,
  };
  if (!canvas._hoverBound) {
    canvas.addEventListener("mousemove", onChartHover);
    canvas.addEventListener("mouseleave", hideTooltip);
    canvas._hoverBound = true;
  }
}

function onChartHover(event) {
  const canvas = event.currentTarget;
  const chart = canvas._chart;
  if (!chart || !chart.pointCount) return;
  const rect = canvas.getBoundingClientRect();
  const x = event.clientX - rect.left;
  const ratio = chart.pointCount === 1 ? 0 : (x - chart.padL) / chart.plotW;
  const index = Math.max(0, Math.min(chart.pointCount - 1, Math.round(ratio * (chart.pointCount - 1))));
  const valueLines = chart.series.map((item) => {
    const value = item.values[index];
    return `<span>${item.label}: ${chart.yFormat(value || 0)}</span>`;
  });
  const extra = typeof chart.hoverDetails === "function" ? chart.hoverDetails(index) : [];
  const time = chart.timestamps[index] ? fmtTime(chart.timestamps[index], true) : `Point ${index + 1}`;
  els.tooltip.hidden = false;
  els.tooltip.innerHTML = `<div class="tip-values">${valueLines.join("")}${extra.join("")}</div><span class="tip-time">${time}</span>`;

  const pointX = chart.pointCount === 1 ? chart.padL : chart.padL + (index / (chart.pointCount - 1)) * chart.plotW;
  let peak = 0;
  chart.series.forEach((item) => {
    const value = item.values[index] || 0;
    if (value > peak) peak = value;
  });
  const pointY = chart.padT + chart.plotH - (peak / chart.max) * chart.plotH;
  const viewX = rect.left + pointX;
  const viewY = rect.top + pointY;
  els.tooltip.style.transform = "translate(-50%, calc(-100% - 10px))";
  els.tooltip.style.left = `${viewX}px`;
  els.tooltip.style.top = `${viewY}px`;
  const tip = els.tooltip.getBoundingClientRect();
  let left = viewX;
  if (tip.left < 8) left += 8 - tip.left;
  if (tip.right > window.innerWidth - 8) left -= tip.right - (window.innerWidth - 8);
  els.tooltip.style.left = `${left}px`;
  if (tip.top < 8) {
    els.tooltip.style.transform = "translate(-50%, 12px)";
  }
}

function hideTooltip() {
  els.tooltip.hidden = true;
}

function compareValues(a, b, key, dir) {
  const left = a[key];
  const right = b[key];
  let result = 0;
  if (typeof left === "string" || typeof right === "string") {
    result = String(left || "").localeCompare(String(right || ""));
  } else {
    result = Number(left || 0) - Number(right || 0);
  }
  return dir === "asc" ? result : -result;
}

function renderDrives(disks) {
  rememberDiskLabels(disks);
  els.drives.innerHTML = (disks || []).map((disk) => {
    const total = state.driveTotals[disk.name] || {};
    const label = disk.label || state.diskLabels[disk.name] || "";
    const title = label
      ? `${label}<div class="sub">${disk.name}</div>`
      : disk.name;
    return `<tr>
      <td>${title}</td>
      <td>${fmtRate(disk.read_bps)}</td>
      <td>${fmtRate(disk.write_bps)}</td>
      <td>${fmtBytes(total.read_bytes || 0)}</td>
      <td>${fmtBytes(total.write_bytes || 0)}</td>
    </tr>`;
  }).join("") || `<tr><td colspan="5">No drives reported</td></tr>`;
}

function renderFilesystems(rows) {
  const items = rows || [];
  if (!items.length) {
    els.filesystems.innerHTML = "Waiting for first capacity refresh";
    return;
  }
  els.filesystems.innerHTML = items.map((fs) => {
    const pct = Math.max(0, Math.min(100, Number(fs.used_pct) || 0));
    const tone = pct >= 90 ? "bad" : pct >= 80 ? "warn" : "";
    return `<div class="fs-row">
      <div class="fs-name">
        <strong>${fs.mount}</strong>
        <small>${fs.device}</small>
        <div class="progress ${tone}"><span style="width:${pct}%"></span></div>
      </div>
      <div class="fs-stats">${fmtFs(fs.used)}/${fmtFs(fs.total)} - ${fmtFs(fs.free)} free</div>
    </div>`;
  }).join("");
}

function renderIfaces(interfaces) {
  const rows = (interfaces || []).filter((iface) => iface.name !== "lo" && !iface.name.startsWith("veth"));
  if (!rows.length) {
    els.ifaces.innerHTML = `<tr><td colspan="5">No interfaces reported</td></tr>`;
    return;
  }
  const all = rows.reduce((sum, iface) => {
    const total = state.ifaceTotals[iface.name] || {};
    sum.rx_bps += Number(iface.rx_bps || 0);
    sum.tx_bps += Number(iface.tx_bps || 0);
    sum.rx_bytes += Number(total.rx_bytes || 0);
    sum.tx_bytes += Number(total.tx_bytes || 0);
    return sum;
  }, { rx_bps: 0, tx_bps: 0, rx_bytes: 0, tx_bytes: 0 });
  const allRow = `<tr class="all-row">
      <td>all</td>
      <td>${fmtRate(all.rx_bps)}</td>
      <td>${fmtRate(all.tx_bps)}</td>
      <td>${fmtBytes(all.rx_bytes)}</td>
      <td>${fmtBytes(all.tx_bytes)}</td>
    </tr>`;
  const sorted = rows.map((iface) => {
    const total = state.ifaceTotals[iface.name] || {};
    return {
      name: iface.name,
      physical: iface.physical,
      rx_bps: Number(iface.rx_bps || 0),
      tx_bps: Number(iface.tx_bps || 0),
      rx_bytes: Number(total.rx_bytes || 0),
      tx_bytes: Number(total.tx_bytes || 0),
    };
  }).sort((a, b) => compareValues(a, b, state.ifaceSort.key, state.ifaceSort.dir));
  els.ifaces.innerHTML = allRow + sorted.map((iface) => {
    return `<tr>
      <td>${iface.name}${iface.physical ? "" : " <span class='sub'>virtual</span>"}</td>
      <td>${fmtRate(iface.rx_bps)}</td>
      <td>${fmtRate(iface.tx_bps)}</td>
      <td>${fmtBytes(iface.rx_bytes)}</td>
      <td>${fmtBytes(iface.tx_bytes)}</td>
    </tr>`;
  }).join("");
}

function renderLive(payload) {
  state.lastLive = payload;
  const data = payload.data || {};
  const sparks = payload.sparklines || [];
  const sparkTs = sparks.map((p) => p.ts);
  els.cpu.textContent = `${(data.cpu_pct || 0).toFixed(1)}%`;
  els.cpuSub.textContent = `load ${Number(data.load1 || 0).toFixed(2)} ${Number(data.load5 || 0).toFixed(2)} ${Number(data.load15 || 0).toFixed(2)}`;
  const memPct = data.mem_total ? (data.mem_used / data.mem_total) * 100 : 0;
  els.mem.textContent = `${fmtBytes(data.mem_used)} / ${fmtBytes(data.mem_total)}`;
  els.memSub.textContent = `${memPct.toFixed(1)}% · swap ${fmtBytes(data.swap_used)} / ${fmtBytes(data.swap_total)}`;
  els.netDown.textContent = fmtRate(data.net_rx_bps);
  els.netUp.textContent = fmtRate(data.net_tx_bps);
  els.diskRead.textContent = fmtRate(data.disk_read_bps);
  els.diskWrite.textContent = fmtRate(data.disk_write_bps);

  drawChart(document.getElementById("spark-cpu"), {
    compact: true,
    max: 100,
    timestamps: sparkTs,
    yFormat: (value) => `${Math.round(value)}%`,
    series: [{ label: "CPU", values: sparks.map((p) => p.cpu_pct), color: COLORS.cpu }],
  });
  drawChart(document.getElementById("spark-mem"), {
    compact: true,
    max: 100,
    timestamps: sparkTs,
    yFormat: (value) => `${Math.round(value)}%`,
    series: [{ label: "Memory", values: sparks.map((p) => (p.mem_total ? (p.mem_used / p.mem_total) * 100 : 0)), color: COLORS.mem }],
  });
  drawChart(document.getElementById("spark-net"), {
    compact: true,
    timestamps: sparkTs,
    yFormat: fmtRate,
    series: [
      { label: "Download", values: sparks.map((p) => p.net_rx_bps), color: COLORS.down },
      { label: "Upload", values: sparks.map((p) => p.net_tx_bps), color: COLORS.up },
    ],
  });
  drawChart(document.getElementById("spark-disk"), {
    compact: true,
    timestamps: sparkTs,
    yFormat: fmtRate,
    series: [
      { label: "Read", values: sparks.map((p) => p.disk_read_bps), color: COLORS.read },
      { label: "Write", values: sparks.map((p) => p.disk_write_bps), color: COLORS.write },
    ],
    hoverDetails: (index) => diskLines((sparks[index] || {}).disks),
  });

  rememberDiskLabels(data.disks);
  appendLiveTemps(data);
  renderTemps(data);

  renderDrives(data.disks);
  renderFilesystems(data.disk_usage);
  renderIfaces(data.interfaces);

  const connections = data.connections || [];
  const inbound = connections.filter((row) => row.direction === "inbound").length;
  const outbound = connections.filter((row) => row.direction === "outbound").length;
  const listen = connections.filter((row) => row.direction === "listen").length;
  els.connSummary.innerHTML = `
    <span class="chip">Inbound ${inbound}</span>
    <span class="chip">Outbound ${outbound}</span>
    <span class="chip">Listening ${listen}</span>
    <span class="chip">Total ${connections.length}</span>
  `;

  const connFilter = state.connFilter;
  const visibleConnections = connections.filter((row) => {
    const hay = `${row.direction} ${row.proto} ${row.local_ip} ${row.local_port} ${row.remote_ip} ${row.remote_port} ${row.state} ${row.process} ${row.user}`.toLowerCase();
    return !connFilter || hay.includes(connFilter);
  }).slice(0, 300);
  els.conns.innerHTML = visibleConnections.map((row) => (
    `<tr>
      <td class="dir-${row.direction}">${row.direction}</td>
      <td>${row.proto}</td>
      <td>${row.local_ip || "—"}</td>
      <td>${row.local_port ?? "—"}</td>
      <td>${row.remote_ip || "—"}</td>
      <td>${row.remote_port ?? "—"}</td>
      <td>${row.state}</td>
      <td>${fmtTraffic(row.rx_bytes)}</td>
      <td>${fmtTraffic(row.tx_bytes)}</td>
      <td>${row.process || "—"}${row.pid ? ` (${row.pid})` : ""}</td>
      <td>${row.user || "—"}</td>
    </tr>`
  )).join("") || `<tr><td colspan="11">No connections</td></tr>`;

  const allProcesses = data.processes || [];
  const running = allProcesses.filter((row) => row.state === "R").length;
  const sleeping = allProcesses.filter((row) => row.state === "S" || row.state === "I").length;
  els.procSummary.innerHTML = `
    <span class="chip">Running ${running}</span>
    <span class="chip">Sleeping ${sleeping}</span>
    <span class="chip">Other ${Math.max(allProcesses.length - running - sleeping, 0)}</span>
    <span class="chip">Total ${allProcesses.length}</span>
  `;

  const procFilter = state.procFilter;
  const processes = allProcesses.filter((row) => {
    const hay = `${row.pid} ${row.name}`.toLowerCase();
    return !procFilter || hay.includes(procFilter);
  }).sort((a, b) => compareValues(a, b, state.procSort.key, state.procSort.dir)).slice(0, 200);
  els.procs.innerHTML = processes.map((row) => (
    `<tr><td>${row.pid}</td><td>${row.name}</td><td>${row.cpu_pct.toFixed(1)}%</td><td>${fmtBytes(row.rss)}</td><td>${row.state}</td></tr>`
  )).join("") || `<tr><td colspan="5">No processes</td></tr>`;

  els.containers.innerHTML = renderContainerRows(data.containers || []);
}

function containerCells(row, nameHtml) {
  return `<td>${nameHtml}</td>
      <td>${row.state}</td>
      <td>${Number(row.cpu_pct || 0).toFixed(1)}%</td>
      <td>${fmtBytes(row.mem_used)}${row.mem_limit ? ` / ${fmtBytes(row.mem_limit)}` : ""}</td>
      <td>${fmtRate(row.net_rx_bps || 0)}<div class="sub">${fmtBytes(row.net_rx || 0)}</div></td>
      <td>${fmtRate(row.net_tx_bps || 0)}<div class="sub">${fmtBytes(row.net_tx || 0)}</div></td>
      <td>${row.image}</td>
      <td>${row.status}</td>`;
}

function summarizeGroup(name, rows) {
  const running = rows.filter((row) => row.state === "running").length;
  const memUsed = rows.reduce((sum, row) => sum + Number(row.mem_used || 0), 0);
  return {
    name,
    state: running === rows.length ? "running" : `${running}/${rows.length} running`,
    cpu_pct: rows.reduce((sum, row) => sum + Number(row.cpu_pct || 0), 0),
    mem_used: memUsed,
    mem_limit: 0,
    net_rx: rows.reduce((sum, row) => sum + Number(row.net_rx || 0), 0),
    net_tx: rows.reduce((sum, row) => sum + Number(row.net_tx || 0), 0),
    net_rx_bps: rows.reduce((sum, row) => sum + Number(row.net_rx_bps || 0), 0),
    net_tx_bps: rows.reduce((sum, row) => sum + Number(row.net_tx_bps || 0), 0),
    image: `${rows.length} containers`,
    status: `${running} running`,
  };
}

function renderContainerRows(containers) {
  if (!containers.length) return `<tr><td colspan="8">No containers reported</td></tr>`;
  const groups = new Map();
  containers.forEach((row) => {
    const key = row.project || `container:${row.name}`;
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(row);
  });
  return [...groups.entries()].sort((a, b) => a[0].localeCompare(b[0])).map(([key, rows]) => {
    rows.sort((a, b) => a.name.localeCompare(b.name));
    if (rows.length === 1) {
      const row = rows[0];
      const label = row.project
        ? `${row.project}<div class="sub">${row.name}</div>`
        : row.name;
      return `<tr>${containerCells(row, label)}</tr>`;
    }
    const expanded = state.expandedGroups.has(key);
    const summary = summarizeGroup(rows[0].project || key, rows);
    const groupRow = `<tr class="group-row" data-group="${key}">
      ${containerCells(summary, `<span class="expand-icon">${expanded ? "▾" : "▸"}</span>${summary.name}<div class="sub">${rows.length} containers</div>`)}
    </tr>`;
    if (!expanded) return groupRow;
    const children = rows.map((row) => (
      `<tr class="child-row">${containerCells(row, `${row.name}<div class="sub">${row.service || row.image}</div>`)}</tr>`
    )).join("");
    return groupRow + children;
  }).join("");
}

async function loadHistory() {
  try {
    const response = await fetch("/api/history");
    const history = await response.json();
    const system = history.system || [];
    const timestamps = system.map((p) => p.ts);
    state.driveTotals = {};
    (history.drive_totals || []).forEach((row) => {
      state.driveTotals[row.device] = row;
    });
    state.ifaceTotals = {};
    (history.iface_totals || []).forEach((row) => {
      state.ifaceTotals[row.iface] = row;
    });
    state.historyDisks = history.disks || {};
    state.tempHistory = history.temps || {};
    if (state.lastLive) {
      const live = state.lastLive.data || {};
      rememberDiskLabels(live.disks || []);
      appendLiveTemps(live);
      renderTemps(live);
      renderDrives(live.disks || []);
      renderIfaces(live.interfaces || []);
    } else {
      renderTemps({});
    }

    drawChart(document.getElementById("hist-cpu"), {
      max: 100,
      timestamps,
      yFormat: (value) => `${Math.round(value)}%`,
      series: [{ label: "CPU", values: system.map((p) => p.cpu_pct), color: COLORS.cpu }],
    });
    const memMax = Math.max(
      0,
      ...system.map((p) => Number(p.mem_total) || 0),
      Number((state.lastLive && state.lastLive.data && state.lastLive.data.mem_total) || 0)
    );
    drawChart(document.getElementById("hist-mem"), {
      max: memMax || undefined,
      timestamps,
      yFormat: fmtBytes,
      series: [{ label: "Memory", values: system.map((p) => p.mem_used), color: COLORS.mem }],
    });
    drawChart(document.getElementById("hist-net"), {
      timestamps,
      yFormat: fmtRate,
      series: [
        { label: "Download", values: system.map((p) => p.net_rx_bps), color: COLORS.down },
        { label: "Upload", values: system.map((p) => p.net_tx_bps), color: COLORS.up },
      ],
    });
    drawChart(document.getElementById("hist-disk"), {
      timestamps,
      yFormat: fmtRate,
      series: [
        { label: "Read", values: system.map((p) => p.disk_read_bps), color: COLORS.read },
        { label: "Write", values: system.map((p) => p.disk_write_bps), color: COLORS.write },
      ],
      hoverDetails: (index) => diskLines(disksAtTime(timestamps[index])),
    });
  } catch (_err) {
    // History will fill in after the first samples land in PostgreSQL.
  }
}

function connect() {
  const proto = location.protocol === "https:" ? "wss" : "ws";
  const socket = new WebSocket(`${proto}://${location.host}/ws`);
  socket.addEventListener("message", (event) => {
    const payload = JSON.parse(event.data);
    if (payload.type === "live") renderLive(payload);
  });
  socket.addEventListener("close", () => {
    setTimeout(connect, 1500);
  });
}

connect();
loadHistory();
setInterval(loadHistory, 30000);
window.addEventListener("resize", () => {
  if (state.lastLive) renderLive(state.lastLive);
  loadHistory();
});
