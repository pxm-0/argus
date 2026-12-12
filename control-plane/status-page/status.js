"use strict";
// D035 public status page. Renders only /api/public-status, and only as text nodes.
const POLL_MS = 60000;
const HEALTH = { healthy: "Healthy", failing: "Failing", stale: "Stale", unknown: "Unknown" };

function el(tag, text, className) {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  if (className) node.className = className;
  return node;
}

function withDot(text, tone) {
  const cell = el("td", undefined, tone);
  cell.append(el("span", undefined, "dot"), document.createTextNode(text));
  return cell;
}

function ago(iso) {
  if (!iso) return "Never";
  const seconds = Math.max(0, (Date.now() - Date.parse(iso)) / 1000);
  if (seconds < 90) return "just now";
  if (seconds < 5400) return `${Math.round(seconds / 60)} min ago`;
  if (seconds < 129600) return `${Math.round(seconds / 3600)} h ago`;
  return `${Math.round(seconds / 86400)} days ago`;
}

function uptime(seconds) {
  if (seconds == null) return "–";
  const days = Math.floor(seconds / 86400);
  const hours = Math.floor((seconds % 86400) / 3600);
  return days ? `${days}d ${hours}h` : `${hours}h`;
}

function percent(value) {
  return value == null ? "–" : `${value}%`;
}

function render(status) {
  const services = document.getElementById("services");
  services.replaceChildren(...status.workloads.map((item) => {
    const row = el("tr");
    const release = item.inSync === true ? ["Up to date", "ok"] : item.inSync === false ? ["Rollout pending", "warn"] : ["–", ""];
    row.append(el("td", item.label), withDot(HEALTH[item.health] || "Unknown", item.health), el("td", ago(item.checkedAt), "time"), withDot(...release));
    return row;
  }));
  const failing = status.workloads.filter((item) => item.health === "failing").length;
  const overall = document.getElementById("overall");
  overall.textContent = failing ? `${failing} service${failing === 1 ? "" : "s"} failing` : "All checked services healthy";
  overall.style.color = failing ? "var(--red)" : "var(--green)";
  const unlisted = document.getElementById("unlisted");
  unlisted.hidden = !status.unlistedWorkloads;
  unlisted.textContent = `${status.unlistedWorkloads} private service${status.unlistedWorkloads === 1 ? " is" : "s are"} not listed.`;
  const host = status.host;
  const tiles = [
    [uptime(host.uptimeSeconds), "Uptime"],
    [host.load.one == null ? "–" : String(host.load.one), "Load (1 min)"],
    [percent(host.cpuPercent), "CPU"],
    [percent(host.memoryPercent), "Memory"],
    [percent(host.diskPercent), "Disk"],
    [status.openAlerts == null ? "–" : String(status.openAlerts), "Open alerts"],
  ];
  document.getElementById("host").replaceChildren(...tiles.map(([value, label]) => {
    const tile = el("div", undefined, "tile");
    tile.append(el("b", value), el("span", label));
    return tile;
  }));
  document.getElementById("updated").textContent = `Updated ${new Date(status.generatedAt).toLocaleString()}`;
}

async function refresh() {
  try {
    const response = await fetch("/api/public-status", { cache: "no-store", credentials: "omit" });
    if (!response.ok) throw new Error(String(response.status));
    render(await response.json());
    document.getElementById("error").hidden = true;
  } catch (error) {
    document.getElementById("error").hidden = false;
    document.getElementById("overall").textContent = "Status unavailable";
  } finally {
    setTimeout(refresh, POLL_MS);
  }
}

refresh();
