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
  lastHistory: null,
  page: "home",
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
  tempsLegend: document.getElementById("temps-legend"),
  tempsNow: document.getElementById("temps-now"),
  drives: document.getElementById("drives"),
  filesystems: document.getElementById("filesystems"),
  ifaces: document.getElementById("ifaces"),
  conns: document.getElementById("conns"),
  connSummary: document.getElementById("conn-summary"),
  procSummary: document.getElementById("proc-summary"),
  procs: document.getElementById("procs"),
  containers: document.getElementById("container-rows"),
  tooltip: document.getElementById("chart-tooltip"),
  pageHome: document.getElementById("page-home"),
  pageCpu: document.getElementById("page-cpu"),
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
  const palette = ["#e6533c", "#845adf", "#23b7e5", "#f5b849", "#26bf94", "#fd7e14", "#6f42c1", "#d63384", "#0dcaf0", "#20c997"];
  return palette[index % palette.length];
}

function usableTemp(label, celsius) {
  const value = Number(celsius);
  if (!Number.isFinite(value) || value <= 0) return false;
  if (/calibration|AUXTIN/i.test(label || "")) return false;
  return true;
}

function tempKind(label) {
  const name = label || "";
  if (name.startsWith("/") || /^(sd|nvme|hd|vd|xvd|dm-)/.test(name)) return "drive";
  if (/coretemp|x86_pkg|PECI|CPUTIN|Package/i.test(name)) return "cpu";
  return "system";
}

function nearestTemp(rows, ts) {
  if (!rows || !rows.length) return null;
  let best = rows[0];
  let bestDiff = Math.abs((rows[0].ts || 0) - ts);
  rows.forEach((row) => {
    const diff = Math.abs((row.ts || 0) - ts);
    if (diff < bestDiff) {
      best = row;
      bestDiff = diff;
    }
  });
  return best;
}

function cpuTempFromMap(values) {
  const packageTemp = values["coretemp Package id 0"] ?? values["x86_pkg_temp"];
  if (packageTemp != null) return packageTemp;
  const cores = Object.keys(values)
    .filter((label) => /coretemp Core /i.test(label))
    .map((label) => values[label]);
  if (cores.length) return Math.max(...cores);
  const cpuish = Object.keys(values)
    .filter((label) => tempKind(label) === "cpu")
    .map((label) => values[label]);
  return cpuish.length ? Math.max(...cpuish) : null;
}

function systemTempFromMap(values) {
  if (values["nct6798 SYSTIN"] != null) return values["nct6798 SYSTIN"];
  const system = Object.keys(values)
    .filter((label) => tempKind(label) === "system")
    .map((label) => values[label]);
  return system.length ? system[0] : null;
}

function liveTempLabels() {
  const temps = (state.lastLive && state.lastLive.data && state.lastLive.data.temps) || [];
  return new Set(temps.map((temp) => temp.label));
}

function tempsAtTime(ts) {
  const allowed = liveTempLabels();
  return Object.keys(state.tempHistory)
    .sort()
    .filter((label) => !allowed.size || allowed.has(label))
    .map((label) => {
      const row = nearestTemp(state.tempHistory[label], ts);
      return row ? { label, celsius: Number(row.celsius) } : null;
    })
    .filter((temp) => temp && usableTemp(temp.label, temp.celsius));
}

function historyValueMap(ts) {
  const values = {};
  tempsAtTime(ts).forEach((temp) => {
    values[temp.label] = temp.celsius;
  });
  return values;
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

function renderTempNow(temps) {
  const groups = { cpu: [], system: [], drive: [] };
  temps.filter((temp) => usableTemp(temp.label, temp.celsius)).forEach((temp) => {
    groups[tempKind(temp.label)].push(temp);
  });
  const titles = { cpu: "CPU", system: "System", drive: "Drives" };
  els.tempsNow.innerHTML = ["cpu", "system", "drive"].map((key) => {
    const rows = groups[key].sort((a, b) => a.label.localeCompare(b.label));
    if (!rows.length) return "";
    return `<div class="temp-group"><h3>${titles[key]}</h3><div class="chips">${
      rows.map((temp) => `<span class="chip">${temp.label}: ${Number(temp.celsius).toFixed(1)}°C</span>`).join("")
    }</div></div>`;
  }).join("");
  els.tempsNow.hidden = !els.tempsNow.innerHTML;
}

function renderTemps(data) {
  const temps = ((data && data.temps) || []).filter((temp) => usableTemp(temp.label, temp.celsius));
  if (!temps.length && !Object.keys(state.tempHistory).length) {
    els.tempsEmpty.hidden = false;
    els.tempsChart.hidden = true;
    els.tempsLegend.hidden = true;
    els.tempsNow.hidden = true;
    els.tempsEmpty.textContent = "No sensors reported";
    return;
  }
  els.tempsEmpty.hidden = true;
  els.tempsChart.hidden = false;
  const liveLabels = new Set(temps.map((temp) => temp.label));
  const sourceLabels = Object.keys(state.tempHistory).filter((label) => {
    if (!usableTemp(label, 1)) return false;
    return !liveLabels.size || liveLabels.has(label) || (state.tempHistory[label] || []).length;
  });
  const timestampSet = new Set();
  sourceLabels.forEach((label) => {
    (state.tempHistory[label] || []).forEach((row) => timestampSet.add(row.ts));
  });
  const timestamps = [...timestampSet].sort((a, b) => a - b);
  const driveLabels = (temps.length
    ? temps.filter((temp) => tempKind(temp.label) === "drive").map((temp) => temp.label)
    : sourceLabels.filter((label) => tempKind(label) === "drive")
  ).sort();
  const series = [];
  const cpuValues = timestamps.map((ts) => cpuTempFromMap(historyValueMap(ts)));
  const systemValues = timestamps.map((ts) => systemTempFromMap(historyValueMap(ts)));
  if (cpuValues.some((value) => value != null)) {
    series.push({ label: "CPU", values: cpuValues.map((value) => value || 0), color: tempColor(0) });
  }
  if (systemValues.some((value) => value != null)) {
    series.push({ label: "System", values: systemValues.map((value) => value || 0), color: tempColor(1) });
  }
  if (driveLabels.length) {
    series.push({
      label: "Drives",
      values: timestamps.map((ts) => {
        const values = driveLabels.map((label) => {
          const row = nearestTemp(state.tempHistory[label], ts);
          return row ? Number(row.celsius) : null;
        }).filter((value) => value != null && value > 0);
        return values.length ? Math.max(...values) : 0;
      }),
      color: tempColor(2),
    });
  }
  els.tempsLegend.hidden = !series.length;
  els.tempsLegend.innerHTML = series.map((item) => (
    `<span><i class="swatch" style="background:${item.color}"></i>${item.label}</span>`
  )).join("");
  drawChart(els.tempsChart, {
    timestamps,
    fill: false,
    yFormat: (value) => `${Number(value).toFixed(1)}°C`,
    series,
    hoverSeries: false,
    hoverDetails: (index) => tempsAtTime(timestamps[index]).map((temp) => (
      `<span>${temp.label}: ${Number(temp.celsius).toFixed(1)}°C</span>`
    )),
  });
  renderTempNow(temps.length ? temps : tempsAtTime(timestamps[timestamps.length - 1] || 0));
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
      if (value == null || !Number.isFinite(Number(value))) return;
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
    let drawing = false;
    let started = false;
    let firstX = padL;
    let lastX = padL;
    points.forEach((value, i) => {
      if (value == null || !Number.isFinite(Number(value))) {
        drawing = false;
        return;
      }
      const x = points.length === 1 ? padL : padL + (i / (points.length - 1)) * plotW;
      const y = padT + plotH - (Number(value) / max) * plotH;
      if (!drawing) {
        ctx.moveTo(x, y);
        drawing = true;
      } else {
        ctx.lineTo(x, y);
      }
      if (!started) {
        firstX = x;
        started = true;
      }
      lastX = x;
    });
    ctx.strokeStyle = item.color;
    ctx.lineWidth = item.width || 2;
    ctx.stroke();
    if (config.fill !== false && started) {
      ctx.lineTo(lastX, padT + plotH);
      ctx.lineTo(firstX, padT + plotH);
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
    hoverSeries: config.hoverSeries,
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
  const valueLines = chart.hoverSeries === false ? [] : chart.series.map((item) => {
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

function fmtMhz(value) {
  if (value === null || value === undefined || value === "") return "—";
  return `${Math.round(Number(value))} MHz`;
}

function cpuPackageTemp(temps) {
  const values = {};
  (temps || []).forEach((temp) => {
    values[temp.label] = temp.celsius;
  });
  return cpuTempFromMap(values);
}

function fmtTemp(value) {
  if (value === null || value === undefined || value === "") return "—";
  return `${Number(value).toFixed(1)}°C`;
}

function tempClass(value) {
  const temp = Number(value);
  if (!Number.isFinite(temp)) return "";
  if (temp >= 85) return "hot";
  if (temp >= 70) return "warm";
  return "";
}

function renderCpuPage(data) {
  const cpu = data.cpu || {};
  const usage = document.getElementById("cpu-page-usage");
  const load = document.getElementById("cpu-page-load");
  const freq = document.getElementById("cpu-page-freq");
  const freqSub = document.getElementById("cpu-page-freq-sub");
  const cores = document.getElementById("cpu-page-cores");
  const coresSub = document.getElementById("cpu-page-cores-sub");
  const temp = document.getElementById("cpu-page-temp");
  const tempSub = document.getElementById("cpu-page-temp-sub");
  usage.textContent = `${Number(cpu.usage_pct || data.cpu_pct || 0).toFixed(1)}%`;
  load.textContent = `load ${Number(cpu.load1 || data.load1 || 0).toFixed(2)} ${Number(cpu.load5 || data.load5 || 0).toFixed(2)} ${Number(cpu.load15 || data.load15 || 0).toFixed(2)}`;
  freq.textContent = fmtMhz(cpu.freq_mhz);
  freqSub.textContent = `min ${fmtMhz(cpu.min_mhz)} · max ${fmtMhz(cpu.max_mhz)}`;
  cores.textContent = `${cpu.physical_cores || data.cpu_count || "—"} cores`;
  coresSub.textContent = `${cpu.logical_cpus || data.cpu_count || "—"} threads · ${cpu.sockets || 1} socket${(cpu.sockets || 1) === 1 ? "" : "s"}`;
  const packageTemp = cpu.package_temp ?? cpuPackageTemp(data.temps);
  const hottest = cpu.max_temp ?? packageTemp;
  temp.textContent = fmtTemp(packageTemp);
  temp.className = tempClass(packageTemp);
  tempSub.textContent = hottest == null ? "package" : `hottest ${fmtTemp(hottest)}`;
  document.getElementById("cpu-page-model").textContent = [
    cpu.model || "Unknown CPU",
    cpu.vendor || "",
    cpu.governor ? `governor ${cpu.governor}` : "",
  ].filter(Boolean).join(" · ");

  document.getElementById("cpu-cores").innerHTML = (cpu.cores || []).map((core) => {
    const pct = Math.max(0, Math.min(100, Number(core.usage_pct) || 0));
    return `<article class="core-tile">
      <div class="core-tile-top"><strong>${core.id}</strong><span class="${tempClass(core.temp_c)}">${fmtTemp(core.temp_c)}</span></div>
      <div class="core-tile-usage">${pct.toFixed(0)}%</div>
      <div class="usage-bar"><span style="width:${pct}%"></span></div>
      <small>${fmtMhz(core.freq_mhz)}</small>
    </article>`;
  }).join("") || `<p class="hint">No logical CPUs reported</p>`;

  const top = [...(data.processes || [])].sort((a, b) => (
    Number(b.cpu_pct_1m ?? b.cpu_pct ?? 0) - Number(a.cpu_pct_1m ?? a.cpu_pct ?? 0)
  )).slice(0, 8);
  document.getElementById("cpu-procs").innerHTML = top.map((row) => (
    `<tr><td>${row.pid}</td><td>${row.name}</td><td>${Number(row.cpu_pct_1m ?? row.cpu_pct ?? 0).toFixed(1)}%</td><td>${fmtBytes(row.rss)}</td></tr>`
  )).join("") || `<tr><td colspan="4">No processes</td></tr>`;

  renderCpuLiveCharts(data);
  renderCpuTempChart(data);
  if (state.lastHistory) renderCpuHistory(state.lastHistory);
}

function coreColor(index) {
  const hue = Math.round((index * 47) % 360);
  return `hsl(${hue} 62% 42%)`;
}

function cpuLivePoints() {
  return (state.lastLive && state.lastLive.cpu_sparklines) || [];
}

function logicalCpuIds(points, fallback) {
  const ids = new Set();
  (fallback || []).forEach((core) => ids.add(core.id));
  points.forEach((point) => (point.cores || []).forEach((core) => ids.add(core.id)));
  return [...ids].sort((a, b) => Number(String(a).replace("cpu", "")) - Number(String(b).replace("cpu", "")));
}

function physicalCoreIds(points, fallback) {
  const ids = new Set();
  const add = (core) => {
    if (core && core.core_id != null) ids.add(Number(core.core_id));
  };
  (fallback || []).forEach(add);
  points.forEach((point) => (point.cores || []).forEach(add));
  return [...ids].sort((a, b) => a - b);
}

function coreValueAt(point, cpuId, key) {
  const match = (point.cores || []).find((core) => core.id === cpuId);
  return match ? match[key] : null;
}

function physicalTempAt(point, coreId) {
  const match = (point.cores || []).find((core) => Number(core.core_id) === Number(coreId) && core.temp_c != null);
  return match ? match.temp_c : null;
}

function renderLegend(id, series) {
  const legend = document.getElementById(id);
  if (!legend) return;
  legend.hidden = !series.length;
  legend.innerHTML = series.map((item) => (
    `<span><i class="swatch" style="background:${item.color}"></i>${item.label}</span>`
  )).join("");
}

function usageSeries(points, ids) {
  return [
    { label: "Overall", values: points.map((point) => point.cpu_pct), color: "#1d2433", width: 2.5 },
    ...ids.map((id, index) => ({
      label: id,
      values: points.map((point) => coreValueAt(point, id, "usage_pct")),
      color: coreColor(index),
      width: 1.4,
    })),
  ];
}

function freqSeries(points, ids) {
  return [
    { label: "Overall", values: points.map((point) => point.cpu_freq_mhz), color: "#1d2433", width: 2.5 },
    ...ids.map((id, index) => ({
      label: id,
      values: points.map((point) => coreValueAt(point, id, "freq_mhz")),
      color: coreColor(index),
      width: 1.4,
    })),
  ];
}

function tempSeries(points, coreIds) {
  return [
    { label: "Overall", values: points.map((point) => point.cpu_temp), color: "#1d2433", width: 2.5 },
    ...coreIds.map((coreId, index) => ({
      label: `Core ${coreId}`,
      values: points.map((point) => physicalTempAt(point, coreId)),
      color: coreColor(index),
      width: 1.4,
    })),
  ];
}

function renderCpuLiveCharts(data) {
  const sparks = cpuLivePoints();
  const timestamps = sparks.map((point) => point.ts);
  const ids = logicalCpuIds(sparks, (data.cpu || {}).cores);
  const usage = usageSeries(sparks, ids);
  renderLegend("cpu-live-usage-legend", usage);
  drawChart(document.getElementById("cpu-live-usage"), {
    max: 100,
    timestamps,
    fill: false,
    yFormat: (value) => `${Math.round(value)}%`,
    series: usage,
  });
  const freqMax = Math.max(
    Number((data.cpu || {}).max_mhz) || 0,
    ...sparks.flatMap((point) => [Number(point.cpu_freq_mhz) || 0, ...((point.cores || []).map((core) => Number(core.freq_mhz) || 0))])
  );
  const freq = freqSeries(sparks, ids);
  renderLegend("cpu-live-freq-legend", freq);
  drawChart(document.getElementById("cpu-live-freq"), {
    max: freqMax || undefined,
    timestamps,
    fill: false,
    yFormat: (value) => `${Math.round(value)}`,
    series: freq,
  });
}

function renderCpuTempChart(data) {
  const empty = document.getElementById("cpu-temps-empty");
  const legend = document.getElementById("cpu-temps-legend");
  const canvas = document.getElementById("cpu-live-temp");
  const sparks = cpuLivePoints();
  const hasTemp = sparks.some((point) => point.cpu_temp != null || (point.cores || []).some((core) => core.temp_c != null));
  if (!hasTemp) {
    empty.hidden = false;
    legend.hidden = true;
    canvas.hidden = true;
    empty.textContent = "No CPU sensors reported";
    return;
  }
  empty.hidden = true;
  canvas.hidden = false;
  const series = tempSeries(sparks, physicalCoreIds(sparks, (data.cpu || {}).cores));
  renderLegend("cpu-temps-legend", series);
  drawChart(canvas, {
    timestamps: sparks.map((point) => point.ts),
    fill: false,
    yFormat: (value) => `${Number(value).toFixed(1)}°C`,
    series,
  });
}

function historyCorePoints(history) {
  const grouped = history.cores || {};
  const ids = Object.keys(grouped).sort((a, b) => Number(a.replace("cpu", "")) - Number(b.replace("cpu", "")));
  const timestamps = (history.system || []).map((point) => point.ts);
  return timestamps.map((ts) => ({
    ts,
    cores: ids.map((id) => {
      const row = nearestTemp(
        (grouped[id] || []).map((item) => ({ ts: item.ts, celsius: 1, ...item })),
        ts
      );
      return row ? { id, core_id: row.core_id, usage_pct: row.usage_pct, freq_mhz: row.freq_mhz, temp_c: row.temp_c } : { id };
    }),
  }));
}

function renderCpuHistory(history) {
  const system = history.system || [];
  const corePoints = historyCorePoints(history);
  const ids = logicalCpuIds(corePoints, []);
  const usage = [
    { label: "Overall", values: system.map((point) => point.cpu_pct), color: "#1d2433", width: 2.5 },
    ...ids.map((id, index) => ({
      label: id,
      values: corePoints.map((point) => coreValueAt(point, id, "usage_pct")),
      color: coreColor(index),
      width: 1.4,
    })),
  ];
  renderLegend("cpu-page-hist-legend", usage);
  drawChart(document.getElementById("cpu-page-hist"), {
    max: 100,
    timestamps: system.map((p) => p.ts),
    fill: false,
    yFormat: (value) => `${Math.round(value)}%`,
    series: usage,
  });
  const freqMax = Math.max(
    0,
    ...system.map((p) => Number(p.cpu_freq_mhz) || 0),
    ...corePoints.flatMap((point) => (point.cores || []).map((core) => Number(core.freq_mhz) || 0)),
    Number((state.lastLive && state.lastLive.data && state.lastLive.data.cpu && state.lastLive.data.cpu.max_mhz) || 0)
  );
  const freq = [
    { label: "Overall", values: system.map((point) => point.cpu_freq_mhz), color: "#1d2433", width: 2.5 },
    ...ids.map((id, index) => ({
      label: id,
      values: corePoints.map((point) => coreValueAt(point, id, "freq_mhz")),
      color: coreColor(index),
      width: 1.4,
    })),
  ];
  renderLegend("cpu-page-hist-freq-legend", freq);
  drawChart(document.getElementById("cpu-page-hist-freq"), {
    max: freqMax || undefined,
    timestamps: system.map((p) => p.ts),
    fill: false,
    yFormat: (value) => `${Math.round(value)}`,
    series: freq,
  });
  const tempPoints = system.map((point, index) => ({
    ts: point.ts,
    cpu_temp: (() => {
      const temps = history.temps || {};
      const map = {};
      Object.keys(temps).forEach((label) => {
        if (tempKind(label) !== "cpu") return;
        const row = nearestTemp(temps[label], point.ts);
        if (row) map[label] = row.celsius;
      });
      return cpuTempFromMap(map);
    })(),
    cores: (corePoints[index] && corePoints[index].cores) || [],
  }));
  const coreIds = physicalCoreIds(tempPoints, []);
  const temp = tempSeries(tempPoints, coreIds);
  const hasTemp = temp.some((item) => (item.values || []).some((value) => value != null));
  renderLegend("cpu-page-hist-temp-legend", hasTemp ? temp : []);
  drawChart(document.getElementById("cpu-page-hist-temp"), {
    timestamps: system.map((p) => p.ts),
    fill: false,
    yFormat: (value) => `${Number(value).toFixed(1)}°C`,
    series: hasTemp ? temp : [],
  });
}

function showPage(page) {
  state.page = page === "cpu" ? "cpu" : "home";
  els.pageHome.hidden = state.page !== "home";
  els.pageCpu.hidden = state.page !== "cpu";
  document.querySelectorAll(".sidebar a").forEach((link) => {
    link.classList.toggle("active", link.dataset.page === state.page);
  });
  if (state.lastLive) renderLive(state.lastLive);
  if (state.lastHistory) {
    if (state.page === "cpu") renderCpuHistory(state.lastHistory);
    else loadHistory();
  }
}

function pageFromHash() {
  return location.hash === "#cpu" ? "cpu" : "home";
}

function renderLive(payload) {
  state.lastLive = payload;
  const data = payload.data || {};
  appendLiveTemps(data);
  if (state.page === "cpu") {
    renderCpuPage(data);
    return;
  }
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
    state.lastHistory = history;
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
    if (state.page === "cpu") renderCpuHistory(history);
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
window.addEventListener("hashchange", () => showPage(pageFromHash()));
showPage(pageFromHash());
window.addEventListener("resize", () => {
  if (state.lastLive) renderLive(state.lastLive);
  loadHistory();
});
