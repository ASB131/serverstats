const state = {
  procFilter: "",
  connFilter: "",
  netConnFilter: "",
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
  hideVirtualIfaces: localStorage.getItem("hideVirtualIfaces") !== "0",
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
  pageRam: document.getElementById("page-ram"),
  pageNetwork: document.getElementById("page-network"),
  pageDrives: document.getElementById("page-drives"),
  pageFans: document.getElementById("page-fans"),
  pageSchedules: document.getElementById("page-schedules"),
};

document.getElementById("proc-filter").addEventListener("input", (event) => {
  state.procFilter = event.target.value.toLowerCase();
  if (state.lastLive) renderLive(state.lastLive);
});
document.getElementById("conn-filter").addEventListener("input", (event) => {
  state.connFilter = event.target.value.toLowerCase();
  if (state.lastLive) renderLive(state.lastLive);
});
document.getElementById("net-conn-filter").addEventListener("input", (event) => {
  state.netConnFilter = event.target.value.toLowerCase();
  if (state.lastLive) renderLive(state.lastLive);
});
const hideVirtualIfaces = document.getElementById("hide-virtual-ifaces");
if (hideVirtualIfaces) {
  hideVirtualIfaces.checked = state.hideVirtualIfaces;
  hideVirtualIfaces.addEventListener("change", (event) => {
    state.hideVirtualIfaces = event.target.checked;
    localStorage.setItem("hideVirtualIfaces", state.hideVirtualIfaces ? "1" : "0");
    if (state.lastLive) renderLive(state.lastLive);
  });
}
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

function cpuLivePoints() {
  return (state.lastLive && state.lastLive.cpu_sparklines) || [];
}

function renderCpuLiveCharts(data) {
  const sparks = cpuLivePoints();
  const timestamps = sparks.map((point) => point.ts);
  drawChart(document.getElementById("cpu-live-usage"), {
    max: 100,
    timestamps,
    yFormat: (value) => `${Math.round(value)}%`,
    series: [{ label: "CPU", values: sparks.map((point) => point.cpu_pct), color: COLORS.cpu }],
  });
  const freqMax = Math.max(
    Number((data.cpu || {}).max_mhz) || 0,
    ...sparks.map((point) => Number(point.cpu_freq_mhz) || 0)
  );
  drawChart(document.getElementById("cpu-live-freq"), {
    max: freqMax || undefined,
    timestamps,
    fill: false,
    yFormat: (value) => `${Math.round(value)}`,
    series: [{ label: "MHz", values: sparks.map((point) => point.cpu_freq_mhz), color: COLORS.read }],
  });
}

function renderCpuTempChart(data) {
  const empty = document.getElementById("cpu-temps-empty");
  const canvas = document.getElementById("cpu-live-temp");
  const sparks = cpuLivePoints();
  const values = sparks.map((point) => point.cpu_temp ?? cpuPackageTemp(data.temps));
  const hasTemp = values.some((value) => value != null);
  if (!hasTemp) {
    empty.hidden = false;
    canvas.hidden = true;
    empty.textContent = "No CPU sensors reported";
    return;
  }
  empty.hidden = true;
  canvas.hidden = false;
  drawChart(canvas, {
    timestamps: sparks.map((point) => point.ts),
    fill: false,
    yFormat: (value) => `${Number(value).toFixed(1)}°C`,
    series: [{ label: "CPU", values, color: tempColor(0) }],
  });
}

function renderCpuHistory(history) {
  const system = history.system || [];
  drawChart(document.getElementById("cpu-page-hist"), {
    max: 100,
    timestamps: system.map((p) => p.ts),
    yFormat: (value) => `${Math.round(value)}%`,
    series: [{ label: "CPU", values: system.map((p) => p.cpu_pct), color: COLORS.cpu }],
  });
  const freqMax = Math.max(
    0,
    ...system.map((p) => Number(p.cpu_freq_mhz) || 0),
    Number((state.lastLive && state.lastLive.data && state.lastLive.data.cpu && state.lastLive.data.cpu.max_mhz) || 0)
  );
  drawChart(document.getElementById("cpu-page-hist-freq"), {
    max: freqMax || undefined,
    timestamps: system.map((p) => p.ts),
    fill: false,
    yFormat: (value) => `${Math.round(value)}`,
    series: [{ label: "MHz", values: system.map((p) => p.cpu_freq_mhz), color: COLORS.read }],
  });
  const temps = history.temps || {};
  const tempValues = system.map((point) => {
    const map = {};
    Object.keys(temps).forEach((label) => {
      if (tempKind(label) !== "cpu") return;
      const row = nearestTemp(temps[label], point.ts);
      if (row) map[label] = row.celsius;
    });
    return cpuTempFromMap(map);
  });
  drawChart(document.getElementById("cpu-page-hist-temp"), {
    timestamps: system.map((p) => p.ts),
    fill: false,
    yFormat: (value) => `${Number(value).toFixed(1)}°C`,
    series: [{ label: "CPU", values: tempValues, color: tempColor(0) }],
  });
}

function ramLivePoints() {
  return (state.lastLive && state.lastLive.ram_sparklines) || [];
}

function fmtMaybeBytes(value) {
  if (value === null || value === undefined || value === "") return "—";
  return fmtBytes(value);
}

function renderRamPage(data) {
  const mem = data.memory || {};
  const usedPct = mem.total ? (Number(mem.used || 0) / mem.total) * 100 : 0;
  document.getElementById("ram-page-used").textContent = fmtMaybeBytes(mem.used ?? data.mem_used);
  document.getElementById("ram-page-used-sub").textContent = `${usedPct.toFixed(1)}% of ${fmtMaybeBytes(mem.total ?? data.mem_total)}`;
  document.getElementById("ram-page-available").textContent = fmtMaybeBytes(mem.available ?? data.mem_available);
  document.getElementById("ram-page-available-sub").textContent = `free ${fmtMaybeBytes(mem.free)}`;
  document.getElementById("ram-page-cache").textContent = fmtMaybeBytes(mem.cache);
  document.getElementById("ram-page-cache-sub").textContent = `buffers ${fmtMaybeBytes(mem.buffers)}`;
  document.getElementById("ram-page-swap").textContent = `${fmtMaybeBytes(mem.swap_used ?? data.swap_used)} / ${fmtMaybeBytes(mem.swap_total ?? data.swap_total)}`;
  document.getElementById("ram-page-swap-sub").textContent = mem.swap_total ? `${Number(mem.swap_pct || 0).toFixed(1)}% used` : "no swap";

  const dimms = mem.dimms || [];
  const edac = mem.edac || {};
  const paging = mem.paging || {};
  const summary = [
    `${fmtMaybeBytes(mem.total ?? data.mem_total)} RAM`,
    dimms.length ? `${dimms.length} module${dimms.length === 1 ? "" : "s"}` : "",
    edac.controllers && edac.controllers.length ? `ECC CE ${edac.ce_count || 0} · UE ${edac.ue_count || 0}` : "",
    mem.hardware_corrupted ? `corrupted ${fmtBytes(mem.hardware_corrupted)}` : "",
    paging.oom_kills != null ? `OOM kills ${paging.oom_kills}` : "",
  ].filter(Boolean);
  document.getElementById("ram-page-summary").textContent = summary.join(" · ") || "—";

  const total = Number(mem.total || data.mem_total || 0) || 1;
  const parts = [
    { key: "apps", label: "Apps", value: Number(mem.apps || 0), color: "mem" },
    { key: "cache", label: "Cache", value: Number(mem.cache || 0), color: "cache" },
    { key: "buffers", label: "Buffers", value: Number(mem.buffers || 0), color: "buffers" },
    { key: "free", label: "Free", value: Number(mem.free || 0), color: "free" },
  ];
  document.getElementById("ram-stack").innerHTML = parts.map((part) => (
    `<span class="${part.key}" style="width:${Math.max(0, (part.value / total) * 100)}%"></span>`
  )).join("");
  document.getElementById("ram-stack-legend").innerHTML = parts.map((part) => (
    `<span><i class="swatch ${part.color}"></i>${part.label} ${fmtBytes(part.value)}</span>`
  )).join("");

  document.getElementById("ram-swaps").innerHTML = (mem.swaps || []).map((row) => (
    `<tr><td>${row.name}</td><td>${row.type}</td><td>${fmtBytes(row.used)}</td><td>${fmtBytes(row.size)}</td><td>${row.priority}</td></tr>`
  )).join("") || `<tr><td colspan="5">No swap devices</td></tr>`;

  const dimmPanel = document.getElementById("ram-dimm-panel");
  const dimmRows = dimms.length ? dimms : ((edac.controllers || []).flatMap((mc) => mc.dimms || []));
  dimmPanel.hidden = !dimmRows.length && !(edac.controllers || []).length;
  document.getElementById("ram-dimms").innerHTML = dimms.length
    ? dimms.map((row) => `<tr>
        <td>${row.locator || row.bank || "—"}<div class="sub">${row.form_factor || ""}</div></td>
        <td>${fmtMaybeBytes(row.size)}</td>
        <td>${row.type || "—"}</td>
        <td>${row.configured_mts || row.speed_mts ? `${row.configured_mts || row.speed_mts} MT/s` : "—"}</td>
        <td>${row.manufacturer || "—"}</td>
        <td>${row.part || "—"}</td>
      </tr>`).join("")
    : (edac.controllers || []).flatMap((mc) => (mc.dimms || []).map((row) => (
      `<tr><td>${row.label || row.id}</td><td>${row.size_mb ? `${row.size_mb} MB` : "—"}</td><td>${row.type || "—"}</td><td>—</td><td>—</td><td>CE ${row.ce_count || 0} · UE ${row.ue_count || 0}</td></tr>`
    ))).join("") || `<tr><td colspan="6">No DIMM firmware data reported</td></tr>`;

  const top = [...(data.processes || [])].sort((a, b) => Number(b.rss || 0) - Number(a.rss || 0)).slice(0, 8);
  document.getElementById("ram-procs").innerHTML = top.map((row) => (
    `<tr><td>${row.pid}</td><td>${row.name}</td><td>${fmtBytes(row.rss)}</td><td>${Number(row.cpu_pct || 0).toFixed(1)}%</td></tr>`
  )).join("") || `<tr><td colspan="4">No processes</td></tr>`;

  const containers = [...(data.containers || [])]
    .filter((row) => row.state === "running")
    .sort((a, b) => Number(b.mem_used || 0) - Number(a.mem_used || 0))
    .slice(0, 8);
  document.getElementById("ram-containers").innerHTML = containers.map((row) => (
    `<tr><td>${row.name}</td><td>${fmtBytes(row.mem_used)}${row.mem_limit ? ` / ${fmtBytes(row.mem_limit)}` : ""}</td><td>${row.state}</td></tr>`
  )).join("") || `<tr><td colspan="3">No running containers</td></tr>`;

  renderRamLiveCharts(data);
  if (state.lastHistory) renderRamHistory(state.lastHistory);
}

function renderRamLiveCharts(data) {
  const sparks = ramLivePoints();
  const timestamps = sparks.map((point) => point.ts);
  const memMax = Math.max(
    Number((data.memory || {}).total || data.mem_total || 0),
    ...sparks.map((point) => Number(point.mem_total) || 0)
  );
  drawChart(document.getElementById("ram-live-used"), {
    max: memMax || undefined,
    timestamps,
    yFormat: fmtBytes,
    series: [{ label: "Used", values: sparks.map((point) => point.mem_used), color: COLORS.mem }],
  });
  const swapMax = Math.max(
    Number((data.memory || {}).swap_total || data.swap_total || 0),
    ...sparks.map((point) => Number(point.swap_total) || 0)
  );
  drawChart(document.getElementById("ram-live-swap"), {
    max: swapMax || undefined,
    timestamps,
    yFormat: fmtBytes,
    series: [{ label: "Swap", values: sparks.map((point) => point.swap_used), color: COLORS.up }],
  });
  drawChart(document.getElementById("ram-live-paging"), {
    timestamps,
    fill: false,
    yFormat: fmtRate,
    series: [
      { label: "Page in", values: sparks.map((point) => point.page_in_bps), color: COLORS.read },
      { label: "Page out", values: sparks.map((point) => point.page_out_bps), color: COLORS.write },
      { label: "Swap in", values: sparks.map((point) => point.swap_in_bps), color: COLORS.down },
      { label: "Swap out", values: sparks.map((point) => point.swap_out_bps), color: COLORS.up },
    ],
  });
  const pressureEmpty = document.getElementById("ram-pressure-empty");
  const pressureLegend = document.getElementById("ram-pressure-legend");
  const pressureCanvas = document.getElementById("ram-live-pressure");
  const hasPressure = sparks.some((point) => point.pressure_some != null || point.pressure_full != null);
  pressureEmpty.hidden = hasPressure;
  pressureLegend.hidden = !hasPressure;
  pressureCanvas.hidden = !hasPressure;
  if (hasPressure) {
    drawChart(pressureCanvas, {
      timestamps,
      fill: false,
      yFormat: (value) => `${Number(value).toFixed(2)}%`,
      series: [
        { label: "Some", values: sparks.map((point) => point.pressure_some), color: COLORS.mem },
        { label: "Full", values: sparks.map((point) => point.pressure_full), color: COLORS.write },
      ],
    });
  }
  drawChart(document.getElementById("ram-live-faults"), {
    timestamps,
    fill: false,
    yFormat: (value) => `${Number(value).toFixed(1)}/s`,
    series: [{ label: "Major faults", values: sparks.map((point) => point.maj_faults_ps), color: COLORS.write }],
  });
}

function renderRamHistory(history) {
  const system = history.system || [];
  const timestamps = system.map((p) => p.ts);
  const memMax = Math.max(
    0,
    ...system.map((p) => Number(p.mem_total) || 0),
    Number((state.lastLive && state.lastLive.data && state.lastLive.data.mem_total) || 0)
  );
  drawChart(document.getElementById("ram-page-hist-used"), {
    max: memMax || undefined,
    timestamps,
    yFormat: fmtBytes,
    series: [{ label: "Memory", values: system.map((p) => p.mem_used), color: COLORS.mem }],
  });
  const swapMax = Math.max(
    0,
    ...system.map((p) => Number(p.swap_total) || 0),
    Number((state.lastLive && state.lastLive.data && state.lastLive.data.swap_total) || 0)
  );
  drawChart(document.getElementById("ram-page-hist-swap"), {
    max: swapMax || undefined,
    timestamps,
    yFormat: fmtBytes,
    series: [{ label: "Swap", values: system.map((p) => p.swap_used), color: COLORS.up }],
  });
  drawChart(document.getElementById("ram-page-hist-paging"), {
    timestamps,
    fill: false,
    yFormat: fmtRate,
    series: [
      { label: "Page in", values: system.map((p) => p.page_in_bps), color: COLORS.read },
      { label: "Page out", values: system.map((p) => p.page_out_bps), color: COLORS.write },
      { label: "Swap in", values: system.map((p) => p.swap_in_bps), color: COLORS.down },
      { label: "Swap out", values: system.map((p) => p.swap_out_bps), color: COLORS.up },
    ],
  });
  drawChart(document.getElementById("ram-page-hist-pressure"), {
    timestamps,
    fill: false,
    yFormat: (value) => `${Number(value).toFixed(2)}%`,
    series: [
      { label: "Some", values: system.map((p) => p.pressure_some), color: COLORS.mem },
      { label: "Full", values: system.map((p) => p.pressure_full), color: COLORS.write },
    ],
  });
  drawChart(document.getElementById("ram-page-hist-faults"), {
    timestamps,
    fill: false,
    yFormat: (value) => `${Number(value).toFixed(1)}/s`,
    series: [{ label: "Major faults", values: system.map((p) => p.maj_faults_ps), color: COLORS.write }],
  });
}

function netLivePoints() {
  return (state.lastLive && state.lastLive.net_sparklines) || [];
}

function connectionRows(connections, filter) {
  return (connections || []).filter((row) => {
    const hay = `${row.direction} ${row.proto} ${row.local_ip} ${row.local_port} ${row.remote_ip} ${row.remote_port} ${row.state} ${row.process} ${row.user}`.toLowerCase();
    return !filter || hay.includes(filter);
  }).slice(0, 300).map((row) => (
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
}

function renderNetworkPage(data) {
  const net = data.network || {};
  const connections = data.connections || [];
  const interfaces = data.interfaces || [];
  const inbound = connections.filter((row) => row.direction === "inbound").length;
  const outbound = connections.filter((row) => row.direction === "outbound").length;
  const listen = connections.filter((row) => row.direction === "listen").length;
  document.getElementById("net-page-down").textContent = fmtRate(data.net_rx_bps || 0);
  document.getElementById("net-page-down-sub").textContent = `${Number(net.rx_pps || 0).toFixed(0)} pkt/s`;
  document.getElementById("net-page-up").textContent = fmtRate(data.net_tx_bps || 0);
  document.getElementById("net-page-up-sub").textContent = `${Number(net.tx_pps || 0).toFixed(0)} pkt/s`;
  document.getElementById("net-page-conns").textContent = String(connections.length);
  document.getElementById("net-page-conns-sub").textContent = `${inbound} in · ${outbound} out · ${listen} listen`;
  document.getElementById("net-page-ifaces").textContent = String(interfaces.filter((iface) => iface.name !== "lo").length);
  document.getElementById("net-page-ifaces-sub").textContent = `${net.interfaces_up || 0} up · ${net.physical_up || 0} physical up`;
  const gatewayIface = interfaces.find((iface) => iface.name === net.gateway_iface);
  const lanAddress = ((gatewayIface && gatewayIface.ipv4) || [])[0] || "";
  const dns = (net.dns || []).filter((ip) => ip !== "127.0.0.1" && ip !== "::1");
  document.getElementById("net-page-summary").textContent = [
    net.hostname || data.hostname || "",
    lanAddress,
    net.gateway ? `gateway ${net.gateway}${net.gateway_iface ? ` via ${net.gateway_iface}` : ""}` : "",
    dns.length ? `DNS ${dns.join(", ")}` : "",
  ].filter(Boolean).join(" · ") || "—";

  renderSpeedtest(net.speedtest || {});

  const listedIfaces = interfaces.filter((iface) => iface.name !== "lo" && !iface.name.startsWith("veth"));
  const visibleIfaces = listedIfaces.filter((iface) => !state.hideVirtualIfaces || iface.physical);
  const overall = listedIfaces.reduce((sum, iface) => {
    const total = state.ifaceTotals[iface.name] || {};
    sum.rx_bps += Number(iface.rx_bps || 0);
    sum.tx_bps += Number(iface.tx_bps || 0);
    sum.rx_bytes += Number(total.rx_bytes || 0);
    sum.tx_bytes += Number(total.tx_bytes || 0);
    if (iface.physical) sum.speed += Number(iface.speed_mbps) || 0;
    return sum;
  }, { rx_bps: 0, tx_bps: 0, rx_bytes: 0, tx_bytes: 0, speed: 0 });
  const gatewaySpeed = Number((gatewayIface && gatewayIface.speed_mbps) || 0);
  document.getElementById("net-ifaces").innerHTML = [
    renderIfaceRow({
      name: "all",
      physical: true,
      rx_bps: overall.rx_bps,
      tx_bps: overall.tx_bps,
      speed_mbps: gatewaySpeed || overall.speed,
      state: `${listedIfaces.length} interfaces`,
    }, { rx_bytes: overall.rx_bytes, tx_bytes: overall.tx_bytes }, true),
    ...visibleIfaces.map((iface) => renderIfaceRow(iface, state.ifaceTotals[iface.name] || {})),
  ].join("") || "No interfaces reported";

  document.getElementById("net-routes").innerHTML = (net.routes || []).map((route) => (
    `<tr><td>${route.iface}</td><td>${route.destination}</td><td>${route.gateway}</td><td>${route.mask}</td><td>${route.metric}</td></tr>`
  )).join("") || `<tr><td colspan="5">No routes reported</td></tr>`;

  document.getElementById("net-arp").innerHTML = (net.arp || []).map((row) => (
    `<tr><td>${row.ip}</td><td>${row.mac}</td><td>${row.iface}</td></tr>`
  )).join("") || `<tr><td colspan="3">No ARP entries</td></tr>`;

  const tcp = (net.snmp || {}).tcp || {};
  const udp = (net.snmp || {}).udp || {};
  const ip = (net.snmp || {}).ip || {};
  const sock = net.sockstat || {};
  document.getElementById("net-stats").innerHTML = [
    ["TCP established", tcp.CurrEstab ?? "—"],
    ["TCP active opens", tcp.ActiveOpens ?? "—"],
    ["TCP passive opens", tcp.PassiveOpens ?? "—"],
    ["TCP retransmits", tcp.RetransSegs ?? "—"],
    ["TCP in errors", tcp.InErrs ?? "—"],
    ["TCP resets out", tcp.OutRsts ?? "—"],
    ["UDP in", udp.InDatagrams ?? "—"],
    ["UDP out", udp.OutDatagrams ?? "—"],
    ["UDP errors", udp.InErrors ?? "—"],
    ["UDP no port", udp.NoPorts ?? "—"],
    ["IP receives", ip.InReceives ?? "—"],
    ["IP delivers", ip.InDelivers ?? "—"],
    ["IP discards", ip.InDiscards ?? "—"],
    ["IP header errors", ip.InHdrErrors ?? "—"],
    ["Sockets used", sock.sockets_used ?? "—"],
    ["TCP in use", sock.tcp_inuse ?? "—"],
    ["TCP time wait", sock.tcp_tw ?? "—"],
    ["UDP in use", sock.udp_inuse ?? "—"],
    ["Interface errors", (net.rx_errs || 0) + (net.tx_errs || 0)],
    ["Interface drops", (net.rx_drop || 0) + (net.tx_drop || 0)],
  ].map(([label, value]) => `<div><small>${label}</small><strong>${value}</strong></div>`).join("");

  const listeners = connections.filter((row) => row.direction === "listen" || row.state === "LISTEN");
  document.getElementById("net-listen").innerHTML = listeners.map((row) => (
    `<tr><td>${row.proto}</td><td>${row.local_ip || "—"}</td><td>${row.local_port ?? "—"}</td><td>${row.process || "—"}${row.pid ? ` (${row.pid})` : ""}</td></tr>`
  )).join("") || `<tr><td colspan="4">No listening ports</td></tr>`;

  document.getElementById("net-conn-summary").innerHTML = `
    <span class="chip">Inbound ${inbound}</span>
    <span class="chip">Outbound ${outbound}</span>
    <span class="chip">Listening ${listen}</span>
    <span class="chip">Total ${connections.length}</span>
  `;
  document.getElementById("net-conns").innerHTML = connectionRows(connections, state.netConnFilter);

  const containers = [...(data.containers || [])].sort((a, b) => (
    (Number(b.net_rx_bps || 0) + Number(b.net_tx_bps || 0)) - (Number(a.net_rx_bps || 0) + Number(a.net_tx_bps || 0))
  ));
  document.getElementById("net-containers").innerHTML = containers.map((row) => (
    `<tr>
      <td>${row.name}</td>
      <td>${row.state}</td>
      <td>${fmtRate(row.net_rx_bps || 0)}</td>
      <td>${fmtRate(row.net_tx_bps || 0)}</td>
      <td>${fmtBytes(row.net_rx || 0)}</td>
      <td>${fmtBytes(row.net_tx || 0)}</td>
    </tr>`
  )).join("") || `<tr><td colspan="6">No containers reported</td></tr>`;

  renderNetworkLiveCharts();
  if (state.lastHistory) renderNetworkHistory(state.lastHistory);
}

function fmtMbps(value) {
  if (value === null || value === undefined || value === "") return "—";
  return `${Number(value).toFixed(1)} Mbps`;
}

function renderIfaceRow(iface, total, overall = false) {
  const address = (iface.ipv4 || [])[0] || (iface.ipv6 || []).find((ip) => !String(ip).startsWith("fe80:")) || "";
  const speed = Number(iface.speed_mbps) || 0;
  const usedMbps = (Math.max(Number(iface.rx_bps) || 0, Number(iface.tx_bps) || 0) * 8) / 1_000_000;
  const pct = speed ? Math.max(0, Math.min(100, (usedMbps / speed) * 100)) : 0;
  const tone = pct >= 90 ? "bad" : pct >= 75 ? "warn" : "";
  const errors = (iface.rx_errs || 0) + (iface.tx_errs || 0);
  const drops = (iface.rx_drop || 0) + (iface.tx_drop || 0);
  const meta = [
    address,
    iface.state || "",
    speed ? `${speed} Mb/s` : "",
    errors ? `${errors} errors` : "",
    drops ? `${drops} drops` : "",
  ].filter(Boolean).join(" · ");
  return `<div class="fs-row${overall ? " all-row" : ""}">
    <div class="fs-name">
      <strong>${iface.name}${iface.physical || overall ? "" : " <span class='sub'>virtual</span>"}</strong>
      <small>${meta || "No address"}</small>
      ${speed ? `<div class="progress ${tone}"><span style="width:${pct}%"></span></div>` : ""}
    </div>
    <div class="fs-stats">
      ${fmtRate(iface.rx_bps)} down · ${fmtRate(iface.tx_bps)} up
      <small>${speed ? `${pct.toFixed(1)}% of ${speed} Mb/s · ` : ""}${fmtBytes(total.rx_bytes || 0)} / ${fmtBytes(total.tx_bytes || 0)} in 24h</small>
    </div>
  </div>`;
}

function renderSpeedtest(speedtest) {
  const empty = document.getElementById("speedtest-empty");
  const now = document.getElementById("speedtest-now");
  const latest = speedtest.latest;
  if (!latest) {
    empty.hidden = false;
    now.hidden = true;
    empty.textContent = "No speedtest results yet";
    return;
  }
  empty.hidden = true;
  now.hidden = false;
  document.getElementById("speedtest-down").textContent = fmtMbps(latest.download_mbps);
  document.getElementById("speedtest-up").textContent = fmtMbps(latest.upload_mbps);
  document.getElementById("speedtest-ping").textContent = latest.ping_ms == null ? "—" : `${Number(latest.ping_ms).toFixed(1)} ms`;
  document.getElementById("speedtest-jitter").textContent = latest.jitter_ms == null ? "jitter —" : `jitter ${Number(latest.jitter_ms).toFixed(1)} ms`;
  document.getElementById("speedtest-down-sub").textContent = latest.ts ? `last run ${fmtTime(latest.ts, true)}` : "last run —";
  document.getElementById("speedtest-server").textContent = latest.server || "server —";
  document.getElementById("speedtest-isp").textContent = latest.isp || "—";
  document.getElementById("speedtest-location").textContent = latest.location || "—";
}

function renderNetworkLiveCharts() {
  const sparks = netLivePoints();
  const timestamps = sparks.map((point) => point.ts);
  drawChart(document.getElementById("net-live-traffic"), {
    timestamps,
    yFormat: fmtRate,
    series: [
      { label: "Download", values: sparks.map((point) => point.net_rx_bps), color: COLORS.down },
      { label: "Upload", values: sparks.map((point) => point.net_tx_bps), color: COLORS.up },
    ],
  });
  drawChart(document.getElementById("net-live-packets"), {
    timestamps,
    fill: false,
    yFormat: (value) => `${Number(value).toFixed(0)}/s`,
    series: [
      { label: "In", values: sparks.map((point) => point.rx_pps), color: COLORS.down },
      { label: "Out", values: sparks.map((point) => point.tx_pps), color: COLORS.up },
      { label: "Errors", values: sparks.map((point) => point.err_ps), color: COLORS.write },
      { label: "Drops", values: sparks.map((point) => point.drop_ps), color: COLORS.read },
    ],
  });
}

function renderNetworkHistory(history) {
  const system = history.system || [];
  const speedtest = history.speedtest || [];
  drawChart(document.getElementById("net-page-hist"), {
    timestamps: system.map((p) => p.ts),
    yFormat: fmtRate,
    series: [
      { label: "Download", values: system.map((p) => p.net_rx_bps), color: COLORS.down },
      { label: "Upload", values: system.map((p) => p.net_tx_bps), color: COLORS.up },
    ],
  });
  drawChart(document.getElementById("net-page-hist-speedtest"), {
    timestamps: speedtest.map((row) => row.ts),
    fill: false,
    yFormat: (value) => `${Math.round(value)}`,
    series: [
      { label: "Download", values: speedtest.map((row) => row.download_mbps), color: COLORS.down },
      { label: "Upload", values: speedtest.map((row) => row.upload_mbps), color: COLORS.up },
    ],
  });
}

function driveLivePoints() {
  return (state.lastLive && state.lastLive.drive_sparklines) || [];
}

function driveTemp(disk, temps) {
  const names = [disk.name, disk.label].filter(Boolean);
  const match = (temps || []).find((temp) => names.some((name) => String(temp.label || "").includes(name)));
  return match ? match.celsius : null;
}

function fmtDateTime(ts) {
  if (!ts) return "—";
  const date = new Date(ts * 1000);
  return date.toLocaleString();
}

function smartOutcome(result) {
  if (!result) return "—";
  if (result.passed === true) return "passed";
  if (result.passed === false) return "failed";
  return result.status || "—";
}

function isSmartFailed(row) {
  if (!row) return false;
  if (row.passed === true) return false;
  const health = String(row.health || "").toUpperCase();
  if (health === "PASSED") return false;
  if (row.passed === false) return true;
  if (health === "FAILED") return true;
  const status = String(row.status || "").toLowerCase();
  if (status.includes("without error")) return false;
  return status.includes("fail") || /\berror\b/.test(status);
}

function isSmartPassed(row) {
  if (!row) return false;
  if (row.passed === true) return true;
  if (String(row.health || "").toUpperCase() === "PASSED") return true;
  const status = String(row.status || "").toLowerCase();
  return status.includes("completed without error") || status.includes("pass");
}

function driveSmartCardClass(smart) {
  const tests = [(smart && smart.short), (smart && smart.long)].filter(Boolean);
  if (!tests.length) return "";
  if (tests.some(isSmartFailed)) return "drive-card-smart-fail";
  if (tests.every(isSmartPassed)) return "drive-card-smart-pass";
  return "";
}

function smartSerial(disk) {
  const smart = disk.smart || {};
  const row = smart.latest || smart.short || smart.long;
  const serial = row && row.serial ? String(row.serial).trim() : "";
  return serial || "";
}

function renderDriveKvTable(rows) {
  return `<table class="drive-kv">
    <tbody>${rows.map(([label, value]) => `<tr><th scope="row">${label}</th><td>${value}</td></tr>`).join("")}</tbody>
  </table>`;
}

function renderDriveKvColumn(title, rows) {
  return `<section class="drive-col">
    <small class="drive-col-title">${title}</small>
    ${renderDriveKvTable(rows)}
  </section>`;
}

function renderDriveInfoColumn(disk, temp, serial, partsLine, filesystems) {
  const rows = [
    ["Model", disk.model || "—"],
    ["Vendor", disk.vendor || "—"],
    ["Firmware", disk.firmware || "—"],
    ["Type", disk.kind || "—"],
    ["Size", disk.size_bytes ? fmtBytes(disk.size_bytes) : "—"],
    ["Temp", temp == null ? "—" : `${Number(temp).toFixed(1)} °C`],
  ];
  if (serial) rows.push(["Serial", serial]);
  if (partsLine) rows.push(["Partitions", partsLine]);
  const fsHtml = (filesystems || []).map((fs) => {
    const pct = Math.max(0, Math.min(100, Number(fs.used_pct) || 0));
    const tone = pct >= 90 ? "bad" : pct >= 80 ? "warn" : "";
    return `<div class="drive-col-fs">
      <strong>${fs.mount}</strong>
      <span class="sub">${fs.fstype || "fs"} · ${fmtFs(fs.used)}/${fmtFs(fs.total)} · ${fmtFs(fs.free)} free</span>
      <div class="progress ${tone}"><span style="width:${pct}%"></span></div>
    </div>`;
  }).join("");
  return `<section class="drive-col">
    <small class="drive-col-title">Information</small>
    ${renderDriveKvTable(rows)}
    ${fsHtml ? `<div class="drive-col-fs-wrap">${fsHtml}</div>` : ""}
  </section>`;
}

function renderDriveHistoryColumn(disk, total) {
  const rows = [
    ["24h read", fmtBytes(total.read_bytes || 0)],
    ["24h write", fmtBytes(total.write_bytes || 0)],
    ["Read total", fmtBytes(disk.read_bytes || 0)],
    ["Write total", fmtBytes(disk.write_bytes || 0)],
    ["Read ops", disk.reads ?? "—"],
    ["Write ops", disk.writes ?? "—"],
  ];
  return renderDriveKvColumn("History", rows);
}

function renderDriveLiveColumn(disk, util, tone) {
  const rows = [
    ["Read", fmtRate(disk.read_bps)],
    ["Write", fmtRate(disk.write_bps)],
    ["Read IOPS", Number(disk.read_iops || 0).toFixed(0)],
    ["Write IOPS", Number(disk.write_iops || 0).toFixed(0)],
    ["Busy", `<span>${Number(util).toFixed(1)}%</span><div class="progress ${tone}"><span style="width:${util}%"></span></div>`],
  ];
  return renderDriveKvColumn("Live", rows);
}

function renderDriveSmartSection(smart) {
  const latest = (smart && smart.latest) || null;
  const shortTest = (smart && smart.short) || null;
  const longTest = (smart && smart.long) || null;
  if (!latest && !shortTest && !longTest) {
    return `<section class="drive-smart-block"><small class="drive-col-title">SMART</small><div class="drive-empty">No stored SMART results yet</div></section>`;
  }
  const health = (latest && latest.health) || (latest && latest.passed === true ? "PASSED" : latest && latest.passed === false ? "FAILED" : "—");
  const healthClass = health === "FAILED" || (latest && latest.passed === false) ? "bad" : health === "PASSED" || (latest && latest.passed === true) ? "good" : "";
  const rows = [
    ["Health", `<span class="${healthClass}">${health}</span>`],
    ["Short test", shortTest ? `${smartOutcome(shortTest)} · ${fmtDateTime(shortTest.ts)}` : "—"],
    ["Long test", longTest ? `${smartOutcome(longTest)} · ${fmtDateTime(longTest.ts)}` : "—"],
    ["Reallocated", latest && latest.reallocated != null ? latest.reallocated : "—"],
    ["Pending", latest && latest.pending != null ? latest.pending : "—"],
    ["Uncorrectable", latest && latest.uncorrectable != null ? latest.uncorrectable : "—"],
    ["CRC errors", latest && latest.crc_errors != null ? latest.crc_errors : "—"],
    ["Power-on hours", latest && latest.power_on_hours != null ? latest.power_on_hours : "—"],
  ];
  return `<section class="drive-smart-block"><small class="drive-col-title">SMART</small>${renderDriveKvTable(rows)}</section>`;
}

function fmtRpm(rpm) {
  const value = Number(rpm);
  if (!Number.isFinite(value)) return "—";
  return Math.round(value).toLocaleString();
}

function fanSpinDuration(rpm) {
  const value = Number(rpm) || 0;
  if (value <= 0) return null;
  return `${Math.max(0.12, Math.min(2.4, 1500 / value)).toFixed(3)}s`;
}

function fanTempSensorLabel(channel) {
  return channel.temp_source_summary || channel.temp_label || "Temperature sensor";
}

const FAN_ICON_SRC = "/static/fan-icon.png?v=3";

function fanChannelKey(channel) {
  return channel.pwm || `fan-${channel.fan_number ?? "?"}`;
}

function updateFanSpin(spin, rpm) {
  const duration = fanSpinDuration(rpm);
  const prev = Number(spin.dataset.rpm);
  const next = Number(rpm) || 0;
  if (duration) {
    spin.classList.remove("stopped");
    if (!Number.isFinite(prev) || Math.abs(prev - next) >= 30) {
      spin.style.setProperty("--fan-duration", duration);
      spin.dataset.rpm = String(next);
    }
  } else {
    spin.classList.add("stopped");
    spin.dataset.rpm = "0";
  }
}

function applyFanChannelData(card, channel) {
  const temp = channel.temp_c != null ? `${Number(channel.temp_c).toFixed(1)} °C` : "—";
  const fanNumber = channel.fan_number != null ? String(channel.fan_number) : "—";
  const pwmPct = channel.pwm_pct != null ? channel.pwm_pct : 0;
  const pwmLabel = channel.pwm_pct != null ? `${channel.pwm_pct}%` : "—";
  updateFanSpin(card.querySelector(".fan-channel-spin"), channel.fan_rpm);
  card.querySelector('[data-field="fan-number"]').textContent = fanNumber;
  card.querySelector('[data-field="temp-sensor"]').textContent = fanTempSensorLabel(channel);
  card.querySelector('[data-field="rpm"]').textContent = fmtRpm(channel.fan_rpm);
  card.querySelector('[data-field="pwm-label"]').textContent = pwmLabel;
  card.querySelector('[data-field="pwm-bar"]').style.width = `${Math.max(0, Math.min(100, pwmPct))}%`;
  card.querySelector('[data-field="temperature"]').textContent = temp;
}

const fanModalState = {
  channel: null,
  snapshot: null,
};

async function postFanPwm(body) {
  const response = await fetch("/api/fans/pwm", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  const payload = await response.json().catch(() => ({}));
  if (!response.ok) {
    const detail = payload.detail;
    throw new Error(typeof detail === "string" ? detail : response.statusText || "Request failed");
  }
  return payload;
}

function setFanModalStatus(message, tone) {
  const el = document.getElementById("fan-modal-status");
  if (!message) {
    el.hidden = true;
    el.textContent = "";
    el.className = "fan-modal-status";
    return;
  }
  el.hidden = false;
  el.textContent = message;
  el.className = `fan-modal-status ${tone || ""}`;
}

function fanChannelTitle(channel) {
  const parts = [];
  if (channel.pwm_number != null) parts.push(`PWM ${channel.pwm_number}`);
  if (channel.fan_number != null) parts.push(`Fan ${channel.fan_number}`);
  if (channel.chip_name) parts.push(channel.chip_name);
  return parts.join(" · ") || channel.pwm || "Fan channel";
}

function fillFancontrolForm(channel) {
  const form = document.getElementById("fancontrol-form");
  if (!form) return;
  const fields = ["mintemp", "maxtemp", "minpwm", "maxpwm", "minstart", "minstop", "average"];
  for (const name of fields) {
    const input = form.elements.namedItem(name);
    if (!input || channel[name] == null) continue;
    input.value = String(channel[name]);
  }
}

function openFanSettingsModal(channel) {
  fanModalState.channel = channel;
  fanModalState.snapshot = {
    pwm: channel.pwm,
    pwm_raw: channel.pwm_raw,
    pwm_enable: channel.pwm_enable,
  };
  document.getElementById("fan-modal-title").textContent = fanChannelTitle(channel);
  document.getElementById("fan-modal-subtitle").textContent = fanTempSensorLabel(channel);
  const interval = state.lastLive?.data?.fans?.fancontrol?.interval;
  document.getElementById("fan-modal-interval").textContent = interval != null ? String(interval) : "—";
  fillFancontrolForm(channel);
  setFanModalStatus("", "");
  document.getElementById("fan-settings-modal").hidden = false;
}

async function saveFancontrolSettings(event) {
  event.preventDefault();
  const channel = fanModalState.channel;
  if (!channel?.pwm) return;
  const form = event.target;
  const body = { pwm: channel.pwm };
  for (const name of ["mintemp", "maxtemp", "minpwm", "maxpwm", "minstart", "minstop", "average"]) {
    const input = form.elements.namedItem(name);
    if (!input || input.value === "") continue;
    body[name] = Number(input.value);
  }
  const saveBtn = document.getElementById("fan-modal-save");
  saveBtn.disabled = true;
  setFanModalStatus("Saving to /etc/fancontrol…", "");
  try {
    const response = await fetch("/api/fans/fancontrol", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    const payload = await response.json().catch(() => ({}));
    if (!response.ok) {
      const detail = payload.detail;
      throw new Error(typeof detail === "string" ? detail : response.statusText || "Save failed");
    }
    setFanModalStatus(`Saved. Backup: ${payload.backup || "on host"}. fancontrol restarted.`, "ok");
  } catch (err) {
    setFanModalStatus(err.message || "Could not save fancontrol", "bad");
  } finally {
    saveBtn.disabled = false;
  }
}

async function closeFanSettingsModal() {
  const snap = fanModalState.snapshot;
  document.getElementById("fan-settings-modal").hidden = true;
  fanModalState.channel = null;
  fanModalState.snapshot = null;
  if (!snap || !snap.pwm) return;
  try {
    const body = { pwm: snap.pwm };
    if (snap.pwm_raw != null) body.duty_raw = snap.pwm_raw;
    if (snap.pwm_enable != null) body.enable = snap.pwm_enable;
    await postFanPwm(body);
  } catch (_err) {
    /* fancontrol may already have restored */
  }
}

async function runFanTestFull() {
  const channel = fanModalState.channel;
  if (!channel || !channel.pwm) return;
  const testBtn = document.getElementById("fan-modal-test");
  testBtn.disabled = true;
  setFanModalStatus("Setting fan to 100%…", "");
  try {
    await postFanPwm({ pwm: channel.pwm, duty: 100 });
    setFanModalStatus("PWM set to 100%. Watch which fan speeds up.", "ok");
  } catch (err) {
    setFanModalStatus(err.message || "Could not set PWM", "bad");
  } finally {
    testBtn.disabled = false;
  }
}

function initFanSettingsModal() {
  document.getElementById("fancontrol-form")?.addEventListener("submit", saveFancontrolSettings);
  document.getElementById("fan-modal-test")?.addEventListener("click", () => {
    runFanTestFull();
  });
  document.getElementById("fans-channels")?.addEventListener("click", (event) => {
    const settings = event.target.closest("[data-action=fan-settings]");
    if (!settings) return;
    const card = settings.closest("[data-fan-channel]");
    if (!card) return;
    const key = card.dataset.fanChannel;
    const channels = state.lastLive?.data?.fans?.channels || [];
    const channel = channels.find((row) => fanChannelKey(row) === key);
    if (channel) openFanSettingsModal(channel);
  });
  document.querySelectorAll("[data-action=fan-modal-close]").forEach((el) => {
    el.addEventListener("click", () => {
      closeFanSettingsModal();
    });
  });
}

function buildFanChannelElement(channel) {
  const article = document.createElement("article");
  article.className = "fan-channel-card";
  article.dataset.fanChannel = fanChannelKey(channel);
  article.innerHTML = `<div class="fan-channel-head">
    <button type="button" class="fan-settings-btn" data-action="fan-settings">Settings</button>
  </div><div class="fan-channel-layout">
    <div class="fan-channel-spin stopped" aria-hidden="true" data-rpm="0">
      <img class="fan-blades-img" src="${FAN_ICON_SRC}" width="96" height="96" alt="" />
    </div>
    <dl class="fan-channel-stats">
      <div><dt>Fan number</dt><dd data-field="fan-number">—</dd></div>
      <div><dt>Temperature sensor</dt><dd data-field="temp-sensor">—</dd></div>
      <div><dt>RPM</dt><dd data-field="rpm">—</dd></div>
      <div class="fan-pwm-duty"><dt>PWM duty</dt><dd><div class="fan-pwm-meter"><div class="usage-bar"><span data-field="pwm-bar"></span></div><strong data-field="pwm-label">—</strong></div></dd></div>
      <div><dt>Temperature</dt><dd data-field="temperature">—</dd></div>
    </dl>
  </div>`;
  applyFanChannelData(article, channel);
  return article;
}

function updateFanChannels(container, channels) {
  const existing = new Map();
  container.querySelectorAll("[data-fan-channel]").forEach((el) => {
    existing.set(el.dataset.fanChannel, el);
  });
  const seen = new Set();
  for (const channel of channels) {
    const key = fanChannelKey(channel);
    seen.add(key);
    let card = existing.get(key);
    if (!card) {
      card = buildFanChannelElement(channel);
      container.appendChild(card);
    } else {
      applyFanChannelData(card, channel);
    }
  }
  for (const [key, el] of existing) {
    if (!seen.has(key)) el.remove();
  }
}

function fanPwmModeShort(label) {
  const value = String(label || "").toLowerCase();
  if (value === "manual") return "fancontrol";
  if (value.includes("firmware") || value.includes("smart fan")) return "firmware";
  if (value === "off") return "off";
  return label || "—";
}

function isUsefulBoardTemp(temp) {
  const celsius = temp.celsius;
  const label = String(temp.label || temp.id || "");
  if (celsius == null || celsius <= 1) return false;
  if (/^PCH_CHIP_CPU_MAX|^PCH_CPU_TEMP$/i.test(label)) return false;
  if (/calibration/i.test(label)) return false;
  return true;
}

function renderFanSensorRows(items, rowFn) {
  if (!items.length) return "";
  return items.map(rowFn).join("");
}

function renderMotherboardSensors(chip) {
  if (!chip) return "";
  const fans = (chip.fans || []).filter((fan) => Number(fan.rpm) > 0 || ["fan1", "fan2", "fan4", "fan5"].includes(fan.id));
  const fanRows = renderFanSensorRows(fans, (fan) => {
    const rpm = fan.rpm != null ? fmtRpm(fan.rpm) : "—";
    return `<tr><td>${fan.id.replace(/^fan/, "Fan ")}</td><td>${rpm}</td></tr>`;
  });
  const pwms = (chip.pwms || []).filter((pwm) => /^pwm[1-5]$/.test(pwm.id));
  const pwmRows = renderFanSensorRows(pwms, (pwm) => (
    `<tr><td>${pwm.id.replace("pwm", "PWM ")}</td><td>${pwm.pwm_pct != null ? `${pwm.pwm_pct}%` : "—"}</td><td>${fanPwmModeShort(pwm.enable_label)}</td></tr>`
  ));
  const temps = (chip.temps || []).filter(isUsefulBoardTemp);
  const tempRows = renderFanSensorRows(temps, (temp) => (
    `<tr><td>${temp.label || temp.id}</td><td>${Number(temp.celsius).toFixed(1)} °C</td></tr>`
  ));
  return `<article class="fan-sensor-card">
    <h3>Motherboard <small>nct6798</small></h3>
    <div class="fan-sensor-cols">
      ${fanRows ? `<section><small class="fan-col-title">Fans</small><table class="compact-table"><tbody>${fanRows}</tbody></table></section>` : ""}
      ${pwmRows ? `<section><small class="fan-col-title">PWM outputs</small><table class="compact-table"><thead><tr><th>Output</th><th>Duty</th><th>Mode</th></tr></thead><tbody>${pwmRows}</tbody></table></section>` : ""}
      ${tempRows ? `<section><small class="fan-col-title">Board temperatures</small><table class="compact-table"><tbody>${tempRows}</tbody></table></section>` : ""}
    </div>
  </article>`;
}

function renderCpuSensors(chip) {
  if (!chip) return "";
  const temps = chip.temps || [];
  const pkg = temps.find((temp) => String(temp.label || "").startsWith("Package"));
  const cores = temps.filter((temp) => String(temp.label || "").startsWith("Core"));
  const coreCells = cores.map((temp) => (
    `<span class="fan-cpu-core"><small>${temp.label}</small><strong>${Number(temp.celsius).toFixed(1)}°</strong></span>`
  )).join("");
  const pkgTemp = pkg && pkg.celsius != null ? `${Number(pkg.celsius).toFixed(1)} °C` : "—";
  return `<article class="fan-sensor-card fan-sensor-card-cpu">
    <h3>CPU <small>coretemp</small></h3>
    <p class="fan-cpu-package"><small>Package</small><strong>${pkgTemp}</strong></p>
    ${coreCells ? `<div class="fan-cpu-cores">${coreCells}</div>` : ""}
  </article>`;
}

function renderDriveSensors(chips) {
  const drives = (chips || []).filter((chip) => chip.name === "drivetemp");
  if (!drives.length) return "";
  const rows = drives
    .map((chip) => {
      const temp = (chip.temps || [])[0];
      const celsius = temp && temp.celsius != null ? `${Number(temp.celsius).toFixed(1)} °C` : "—";
      const name = chip.drive_label || chip.hwmon;
      return { name, celsius, sort: name.toLowerCase() };
    })
    .sort((a, b) => a.sort.localeCompare(b.sort))
    .map((row) => `<tr><td>${row.name}</td><td>${row.celsius}</td></tr>`)
    .join("");
  return `<article class="fan-sensor-card">
    <h3>Drives <small>drivetemp</small></h3>
    <table class="compact-table fan-drive-table"><thead><tr><th>Drive</th><th>Temp</th></tr></thead><tbody>${rows}</tbody></table>
  </article>`;
}

function renderMiscSensor(chip, title) {
  if (!chip) return "";
  const temp = (chip.temps || [])[0];
  if (!temp || temp.celsius == null) return "";
  const label = temp.label && temp.label !== "temp1" ? temp.label : title;
  return `<div class="fan-misc-sensor"><strong>${label}</strong><span>${Number(temp.celsius).toFixed(1)} °C</span></div>`;
}

function renderFansHwmon(chips) {
  const list = chips || [];
  const motherboard = list.find((chip) => chip.name === "nct6798" || chip.name === "nct6775");
  const cpu = list.find((chip) => chip.name === "coretemp");
  const acpi = list.find((chip) => chip.name === "acpitz_0");
  const wifi = list.find((chip) => chip.name && chip.name.startsWith("iwlwifi"));
  const blocks = [
    renderMotherboardSensors(motherboard),
    renderCpuSensors(cpu),
    renderDriveSensors(list),
  ].filter(Boolean);
  const misc = [renderMiscSensor(acpi, "ACPI"), renderMiscSensor(wifi, "Wi-Fi")].filter(Boolean);
  if (misc.length) {
    blocks.push(`<article class="fan-sensor-card fan-sensor-card-misc"><h3>Other</h3><div class="fan-misc-list">${misc.join("")}</div></article>`);
  }
  return blocks.join("") || '<div class="chips">No hwmon sensors reported</div>';
}

function htmlEscape(value) {
  return String(value ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function schedulesStateClass(active, sub) {
  const state = String(active || "").toLowerCase();
  const subState = String(sub || "").toLowerCase();
  if (state === "active" && subState === "waiting") return "waiting";
  if (state === "active") return "active";
  if (state === "failed") return "failed";
  if (state === "waiting") return "waiting";
  if (state === "inactive" || state === "not-found") return "inactive";
  return "unknown";
}

function formatSchedulesState(row) {
  const active = row.active || "unknown";
  const sub = row.sub ? ` · ${row.sub}` : "";
  return `<span class="schedules-state ${schedulesStateClass(active, row.sub)}">${htmlEscape(active)}${htmlEscape(sub)}</span>`;
}

function renderSchedulesPage(data) {
  const auto = data.automation || {};
  const cron = auto.cron || [];
  const timers = auto.timers || [];
  const services = auto.services || [];
  const failed = auto.failed || [];
  const banner = document.getElementById("schedules-failed-banner");
  banner.hidden = false;
  if (auto.systemd_states_ok === false) {
    banner.className = "fans-status-banner warn";
    banner.textContent = "Service state unavailable — rebuild the dashboard image and recreate the container (needs nsenter + host systemctl)";
  } else if (failed.length) {
    banner.className = "fans-status-banner bad";
    banner.textContent = `${failed.length} failed service${failed.length === 1 ? "" : "s"}: ${failed.map((row) => row.name).join(", ")}`;
  } else {
    banner.className = "fans-status-banner ok";
    banner.textContent = "No failed systemd units detected";
  }

  const running = services.filter((row) => row.active === "active" && row.sub === "running").length;
  document.getElementById("schedules-overview-grid").innerHTML = [
    ["Cron jobs", String(cron.length)],
    ["Timers", String(timers.length)],
    ["Enabled services", String(services.length)],
    ["Running", String(running)],
  ].map(([label, value]) => `<div><small>${label}</small><strong>${value}</strong></div>`).join("");

  const cronEmpty = document.getElementById("schedules-cron-empty");
  const cronTable = document.getElementById("schedules-cron-table");
  const cronBody = document.getElementById("schedules-cron-body");
  const hasCron = cron.length > 0;
  cronEmpty.hidden = hasCron;
  cronTable.hidden = !hasCron;
  if (hasCron) {
    cronBody.innerHTML = cron.map((row) => (
      `<tr><td>${htmlEscape(row.schedule)}</td><td>${htmlEscape(row.schedule_human || row.schedule)}</td>`
      + `<td>${htmlEscape(row.user)}</td>`
      + `<td class="sched-cmd">${htmlEscape(row.command)}</td><td>${htmlEscape(row.source)}</td></tr>`
    )).join("");
  }

  const timersEmpty = document.getElementById("schedules-timers-empty");
  const timersTable = document.getElementById("schedules-timers-table");
  const timersBody = document.getElementById("schedules-timers-body");
  const hasTimers = timers.length > 0;
  timersEmpty.hidden = hasTimers;
  timersTable.hidden = !hasTimers;
  if (hasTimers) {
    timersBody.innerHTML = timers.map((row) => (
      `<tr class="${row.pinned ? "pinned" : ""}"><td>${htmlEscape(row.name)}</td>`
      + `<td>${htmlEscape(row.on_calendar || "—")}</td><td class="sched-cmd">${htmlEscape(row.unit)}</td>`
      + `<td>${formatSchedulesState(row)}</td></tr>`
    )).join("");
  }

  const servicesEmpty = document.getElementById("schedules-services-empty");
  const servicesTable = document.getElementById("schedules-services-table");
  const servicesBody = document.getElementById("schedules-services-body");
  const hasServices = services.length > 0;
  servicesEmpty.hidden = hasServices;
  servicesTable.hidden = !hasServices;
  if (hasServices) {
    servicesBody.innerHTML = services.map((row) => (
      `<tr class="${row.pinned ? "pinned" : ""}"><td>${htmlEscape(row.name)}</td>`
      + `<td>${htmlEscape(row.description || "—")}</td><td>${formatSchedulesState(row)}</td></tr>`
    )).join("");
  }

}

function renderFansPage(data) {
  const fans = data.fans || {};
  const fc = fans.fancontrol || {};
  const channels = fans.channels || [];
  const chips = fans.chips || [];
  const banner = document.getElementById("fans-status-banner");
  const running = Boolean(fc.running);
  const configPresent = Boolean(fc.config_present);
  let bannerClass = "warn";
  let bannerText = "No fancontrol config on host";
  if (configPresent && running) {
    bannerClass = "ok";
    const interval = fc.interval != null ? `${fc.interval}s` : "10s";
    bannerText = `Running · ${channels.length} channel${channels.length === 1 ? "" : "s"} · updates every ${interval}`;
  } else if (configPresent && !running) {
    bannerClass = "bad";
    bannerText = "Stopped — fans are not following /etc/fancontrol";
  } else if (!configPresent) {
    bannerClass = "warn";
    bannerText = "Sensors only — no /etc/fancontrol";
  }
  banner.className = `fans-status-banner ${bannerClass}`;
  banner.textContent = bannerText;

  document.getElementById("fans-status-grid").innerHTML = [
    ["Service", running ? "Running" : "Stopped"],
    ["Boot", fc.enabled ? "Enabled" : "Disabled"],
    ["Interval", fc.interval != null ? `${fc.interval}s` : "—"],
    ["Channels", String(channels.length)],
  ].map(([label, value]) => `<div><small>${label}</small><strong>${value}</strong></div>`).join("");

  const channelsEmpty = document.getElementById("fans-channels-empty");
  const channelsEl = document.getElementById("fans-channels");
  const hasChannels = channels.length > 0;
  channelsEmpty.hidden = hasChannels;
  channelsEl.hidden = !hasChannels;
  if (hasChannels) {
    updateFanChannels(channelsEl, channels);
  } else {
    channelsEl.replaceChildren();
  }

  document.getElementById("fans-chips").innerHTML = renderFansHwmon(chips);
}

function renderDrivesPage(payload) {
  const data = payload.data || {};
  const disks = data.disks || [];
  const temps = data.temps || [];
  const readIops = disks.reduce((sum, disk) => sum + Number(disk.read_iops || 0), 0);
  const writeIops = disks.reduce((sum, disk) => sum + Number(disk.write_iops || 0), 0);
  const capacity = disks.reduce((sum, disk) => sum + Number(disk.size_bytes || 0), 0);
  const busiest = [...disks].sort((a, b) => Number(b.util_pct || 0) - Number(a.util_pct || 0))[0];
  document.getElementById("drives-page-read").textContent = fmtRate(data.disk_read_bps || 0);
  document.getElementById("drives-page-read-sub").textContent = `${readIops.toFixed(0)} IOPS`;
  document.getElementById("drives-page-write").textContent = fmtRate(data.disk_write_bps || 0);
  document.getElementById("drives-page-write-sub").textContent = `${writeIops.toFixed(0)} IOPS`;
  document.getElementById("drives-page-count").textContent = String(disks.length);
  document.getElementById("drives-page-count-sub").textContent = capacity ? fmtBytes(capacity) : "capacity —";
  document.getElementById("drives-page-busy").textContent = busiest ? (busiest.label || busiest.name) : "—";
  document.getElementById("drives-page-busy-sub").textContent = busiest ? `${Number(busiest.util_pct || 0).toFixed(1)}% util` : "util —";

  document.getElementById("drives-list").innerHTML = disks.map((disk) => {
    const total = state.driveTotals[disk.name] || {};
    const temp = driveTemp(disk, temps);
    const util = Math.max(0, Math.min(100, Number(disk.util_pct) || 0));
    const tone = util >= 90 ? "bad" : util >= 75 ? "warn" : "";
    const title = disk.label ? `${disk.label}` : disk.name;
    const parts = (disk.partitions || []).map((part) => (
      `${part.name} ${fmtBytes(part.size_bytes || 0)}${part.mounts && part.mounts.length ? ` · ${part.mounts.join(", ")}` : ""}`
    )).join(" · ");
    const serial = smartSerial(disk);
    const smartClass = driveSmartCardClass(disk.smart);
    return `<article class="drive-card${smartClass ? ` ${smartClass}` : ""}">
      <h3>${title}${disk.label ? ` <span class="sub">${disk.name}</span>` : ""}</h3>
      <div class="drive-columns">
        ${renderDriveInfoColumn(disk, temp, serial, parts, disk.filesystems || [])}
        ${renderDriveHistoryColumn(disk, total)}
        ${renderDriveLiveColumn(disk, util, tone)}
      </div>
      ${renderDriveSmartSection(disk.smart)}
    </article>`;
  }).join("") || "No drives reported";

  renderDrivesLiveCharts();
  if (state.lastHistory) renderDrivesHistory(state.lastHistory);
}

function renderDrivesLiveCharts() {
  const sparks = driveLivePoints();
  const timestamps = sparks.map((point) => point.ts);
  drawChart(document.getElementById("drives-live-io"), {
    timestamps,
    yFormat: fmtRate,
    series: [
      { label: "Read", values: sparks.map((point) => point.disk_read_bps), color: COLORS.read },
      { label: "Write", values: sparks.map((point) => point.disk_write_bps), color: COLORS.write },
    ],
    hoverDetails: (index) => diskLines((sparks[index] || {}).disks),
  });
  const names = [...new Set(sparks.flatMap((point) => (point.disks || []).map((disk) => disk.name)).filter(Boolean))];
  const palette = [COLORS.read, COLORS.write, COLORS.down, COLORS.up, COLORS.cpu, COLORS.mem];
  drawChart(document.getElementById("drives-live-util"), {
    timestamps,
    fill: false,
    yFormat: (value) => `${Math.round(value)}%`,
    series: names.map((name, index) => ({
      label: name,
      values: sparks.map((point) => {
        const disk = (point.disks || []).find((item) => item.name === name);
        return disk ? disk.util_pct : null;
      }),
      color: palette[index % palette.length],
    })),
  });
}

function renderDrivesHistory(history) {
  const system = history.system || [];
  drawChart(document.getElementById("drives-page-hist"), {
    timestamps: system.map((p) => p.ts),
    yFormat: fmtRate,
    series: [
      { label: "Read", values: system.map((p) => p.disk_read_bps), color: COLORS.read },
      { label: "Write", values: system.map((p) => p.disk_write_bps), color: COLORS.write },
    ],
    hoverDetails: (index) => diskLines(disksAtTime(system[index] && system[index].ts)),
  });
}

function showPage(page) {
  state.page = page === "cpu" || page === "ram" || page === "network" || page === "drives" || page === "fans" || page === "schedules" ? page : "home";
  els.pageHome.hidden = state.page !== "home";
  els.pageCpu.hidden = state.page !== "cpu";
  els.pageRam.hidden = state.page !== "ram";
  els.pageNetwork.hidden = state.page !== "network";
  els.pageDrives.hidden = state.page !== "drives";
  els.pageFans.hidden = state.page !== "fans";
  els.pageSchedules.hidden = state.page !== "schedules";
  document.querySelectorAll(".sidebar a").forEach((link) => {
    link.classList.toggle("active", link.dataset.page === state.page);
  });
  if (state.lastLive) renderLive(state.lastLive);
  if (state.lastHistory) {
    if (state.page === "cpu") renderCpuHistory(state.lastHistory);
    else if (state.page === "ram") renderRamHistory(state.lastHistory);
    else if (state.page === "network") renderNetworkHistory(state.lastHistory);
    else if (state.page === "drives") renderDrivesHistory(state.lastHistory);
    else loadHistory();
  }
}

function pageFromHash() {
  if (location.hash === "#cpu") return "cpu";
  if (location.hash === "#ram") return "ram";
  if (location.hash === "#network") return "network";
  if (location.hash === "#drives") return "drives";
  if (location.hash === "#fans") return "fans";
  if (location.hash === "#schedules") return "schedules";
  return "home";
}

function renderLive(payload) {
  state.lastLive = payload;
  const data = payload.data || {};
  appendLiveTemps(data);
  if (state.page === "cpu") {
    renderCpuPage(data);
    return;
  }
  if (state.page === "ram") {
    renderRamPage(data);
    return;
  }
  if (state.page === "network") {
    renderNetworkPage(data);
    return;
  }
  if (state.page === "drives") {
    renderDrivesPage(payload);
    return;
  }
  if (state.page === "fans") {
    renderFansPage(data);
    return;
  }
  if (state.page === "schedules") {
    renderSchedulesPage(data);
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
    if (state.page === "ram") renderRamHistory(history);
    if (state.page === "network") renderNetworkHistory(history);
    if (state.page === "drives") renderDrivesHistory(history);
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

initFanSettingsModal();
connect();
loadHistory();
setInterval(loadHistory, 30000);
window.addEventListener("hashchange", () => showPage(pageFromHash()));
showPage(pageFromHash());
window.addEventListener("resize", () => {
  if (state.lastLive) renderLive(state.lastLive);
  loadHistory();
});
