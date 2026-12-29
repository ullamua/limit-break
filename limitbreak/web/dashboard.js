"use strict";

const $ = (id) => document.getElementById(id);
const esc = (value) => String(value ?? "").replace(/[&<>"']/g,
  (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const time = (ts) => ts ? new Date(ts * 1000).toLocaleString() : "never";
const percent = (n) => n == null ? "-" : `${Math.round(n * 100)}%`;
const number = (n) => n == null ? "-" : Math.round(n);
let tab = "overview";

for (const field of ["apiKey", "adminKey"]) {
  $(field).value = sessionStorage.getItem(field) || "";
  $(field).addEventListener("change", () => {
    sessionStorage.setItem(field, $(field).value);
    refresh();
  });
}

async function api(path, { method = "GET", body, admin = false } = {}) {
  const headers = {};
  if ($("apiKey").value) headers["X-API-Key"] = $("apiKey").value;
  if (admin) headers["X-Admin-Key"] = $("adminKey").value;
  if (body) headers["Content-Type"] = "application/json";
  const reply = await fetch(path, { method, headers, body: body && JSON.stringify(body) });
  const data = await reply.json();
  if (!reply.ok) {
    throw new Error(typeof data.detail === "string" ? data.detail : JSON.stringify(data.detail));
  }
  return data;
}

function table(id, heads, rows, empty) {
  $(id).innerHTML = `<thead><tr>${heads.map((h) => `<th>${h}</th>`).join("")}</tr></thead><tbody>${
    rows.join("") || `<tr><td colspan="${heads.length}" class="muted">${empty}</td></tr>`}</tbody>`;
}

const state = (outcome) => `<span class="${outcome === "ok" ? "ok" : "warn"}">${esc(outcome)}</span>`;
const action = (name, value, label) =>
  `<button class="btn quiet" data-do="${name}" data-id="${esc(value)}">${label}</button>`;
const stat = (value, label) => `<div class="stat"><b>${esc(value)}</b><small>${label}</small></div>`;

const views = {
  async overview() {
    const [health, sum] = await Promise.all([api("/health"), api("/v1/summary")]);
    $("version").textContent = health.version;
    $("stats").innerHTML = [
      stat(sum.total, "requests, last hour"), stat(percent(sum.success_rate), "success"),
      stat(number(sum.p50_ms), "p50 ms"), stat(number(sum.p95_ms), "p95 ms"),
      stat(sum.cached, "cache hits"), stat(health.proxies.healthy, "healthy proxies"),
    ].join("");
    $("outcomes").innerHTML = Object.entries(sum.outcomes)
      .map(([name, count]) => `${state(name)} ${count}`).join(" &nbsp; ") ||
      '<span class="muted">No requests in the last hour.</span>';
    const s = health.solvers;
    $("health").textContent = `storage: ${health.storage} · browser: ${s.browser ? "on" : "off"}`
      + ` · FlareSolverr: ${s.flaresolverr ? "on" : "off"}`
      + ` · CAPTCHA service: ${s.captcha_provider || "off"}`;
  },
  async requests() {
    const rows = await api("/v1/logs?limit=50");
    table("logs", ["time", "method", "status", "outcome", "url", "route", "tries", "ms", ""],
      rows.map((r) => `<tr><td>${time(r.ts)}</td><td>${esc(r.method)}</td><td>${r.status || "-"}</td>
        <td>${state(r.outcome)}</td><td class="wide" title="${esc(r.url)}">${esc(r.url)}</td>
        <td>${esc(r.solver || r.proxy || "direct")}</td><td>${r.attempts}</td><td>${number(r.ms)}</td>
        <td>${action("trace", r.trace_id, "Trace")}</td></tr>`), "No requests yet.");
  },
  async domains() {
    const rows = await api("/v1/domains");
    table("hosts", ["host", "requests", "success", "last seen", ""],
      rows.map((r) => `<tr><td>${esc(r.host)}</td><td>${r.requests}</td>
        <td>${percent(r.ok / r.requests)}</td><td>${time(r.last_seen)}</td>
        <td>${action("host", r.host, "Open")}</td></tr>`), "No hosts yet.");
  },
  async proxies() {
    const rows = await api("/v1/proxies");
    table("pool", ["proxy", "trust", "state", "p50", "p95", "transport", "content", "in use", ""],
      rows.map((r) => {
        const now = r.quarantined ? "quarantined" : r.cooling_down ? "cooling down"
          : r.healthy ? "healthy" : "down";
        return `<tr><td class="wide">${esc(r.proxy)}</td><td>${esc(r.tier)}</td>
          <td class="${now === "healthy" ? "ok" : "warn"}">${now}</td><td>${number(r.p50_ms)}</td>
          <td>${number(r.p95_ms)}</td><td>${percent(r.transport_success_rate)}</td>
          <td>${percent(r.content_success_rate)}</td><td>${r.in_flight}</td>
          <td>${action("removeProxy", r.id, "Remove")}</td></tr>`;
      }), "No proxies. Requests connect directly.");
  },
  async jobs() {
    const [jobs, handoffs, sessions, profiles] = await Promise.all(
      ["/v1/jobs", "/v1/handoffs", "/v1/sessions", "/v1/profiles"].map((p) => api(p)));
    table("jobList", ["job", "action", "status", "ok", "failed", "total", "created", ""],
      jobs.map((j) => `<tr><td>${esc(j.id)}</td><td>${esc(j.action)}</td><td>${esc(j.status)}</td>
        <td>${j.done}</td><td>${j.failed}</td><td>${j.total}</td><td>${time(j.created_at)}</td>
        <td>${action("job", j.id, "Results")} ${action("cancel", j.id, "Cancel")}</td></tr>`),
      "No jobs yet.");
    table("handoffs", ["host", "reason", "vendor", "url", "since", ""],
      handoffs.map((h) => `<tr><td>${esc(h.host)}</td><td>${esc(h.reason)}</td>
        <td>${esc(h.vendor || "-")}</td><td class="wide" title="${esc(h.url)}">${esc(h.url)}</td>
        <td>${time(h.created_at)}</td><td>${action("resolve", h.id, "Done")}</td></tr>`),
      "Nothing needs you.");
    table("sessions", ["name", "profile", "cookies", "sites", "expires", ""],
      sessions.map((s) => `<tr><td>${esc(s.session_id)}</td><td>${esc(s.profile)}</td>
        <td>${s.cookies}</td><td class="wide">${esc(s.domains.join(", "))}</td>
        <td>${time(s.expires_at)}</td><td>${action("revoke", s.session_id, "Revoke")}</td></tr>`),
      "No sessions.");
    table("profiles", ["name", "version", "host pattern", "fields"],
      profiles.map((p) => `<tr><td>${esc(p.name)}</td><td>${p.version}</td>
        <td>${esc(p.host_pattern || "-")}</td><td>${esc(Object.keys(p.rules).join(", "))}</td></tr>`),
      "No profiles.");
  },
};

async function refresh() {
  try {
    await views[tab]();
    $("notice").textContent = "";
  } catch (error) {
    $("notice").textContent = error.message;
  }
}

const show = (id, value) => {
  $(id).hidden = false;
  $(id).textContent = typeof value === "string" ? value : JSON.stringify(value, null, 2);
};

const actions = {
  trace: async (id) => show("trace", await api(`/v1/traces/${id}`)),
  host: async (host) => {
    $("budgetHost").value = host;
    show("hostDetail", await api(`/v1/domains/${encodeURIComponent(host)}`));
  },
  removeProxy: (id) => api(`/v1/admin/proxies/${id}`, { method: "DELETE", admin: true }),
  job: async (id) => show("jobDetail", await api(`/v1/jobs/${id}?limit=20`)),
  cancel: (id) => api(`/v1/jobs/${id}/cancel`, { method: "POST" }),
  resolve: (id) => api(`/v1/handoffs/${id}/resolve`, { method: "POST", body: {} }),
  revoke: (id) => api(`/v1/sessions/${encodeURIComponent(id)}`, { method: "DELETE" }),
};

async function guarded(button, work) {
  button.disabled = true;
  try {
    await work();
    await refresh();
  } catch (error) {
    $("notice").textContent = error.message;
  } finally {
    button.disabled = false;
  }
}

document.addEventListener("click", (event) => {
  const button = event.target.closest("button[data-do]");
  if (button) guarded(button, () => actions[button.dataset.do](button.dataset.id));
});

$("tabs").addEventListener("click", (event) => {
  const name = event.target.dataset.tab;
  if (!name) return;
  tab = name;
  for (const button of $("tabs").children) {
    button.setAttribute("aria-selected", button.dataset.tab === name);
  }
  for (const section of document.querySelectorAll("section")) {
    section.classList.toggle("on", section.id === name);
  }
  refresh();
});

const on = (id, work) => $(id).addEventListener("click", () => guarded($(id), work));

on("send", async () => {
  const kind = $("action").value;
  const body = { url: $("url").value.trim(), route: $("route").value };
  show("output", "Working...");
  try {
    const result = await api(`/v1/${kind}`, { method: "POST", body });
    if (result.body && result.body.length > 12000) {
      result.body = `${result.body.slice(0, 12000)}\n[cut]`;
    }
    show("output", result);
  } catch (error) {
    show("output", error.message);
  }
});
on("saveBudget", () => api(`/v1/admin/domains/${encodeURIComponent($("budgetHost").value)}`, {
  method: "PUT", admin: true,
  body: { rps: Number($("budgetRps").value), burst: Number($("budgetBurst").value) },
}));
const proxyEntry = () => ({ proxy: $("proxyUrl").value.trim(), tier: $("proxyTier").value });
on("addProxy", async () => {
  await api("/v1/admin/proxies/add", { method: "POST", admin: true, body: proxyEntry() });
  $("proxyUrl").value = "";
});
on("testProxy", async () => show("proxyOut",
  await api("/v1/proxies/test", { method: "POST", admin: true, body: proxyEntry() })));
on("checkProxies", () => api("/v1/admin/proxies/healthcheck", { method: "POST", admin: true }));
on("startJob", async () => {
  const requests = $("jobUrls").value.split("\n").map((u) => u.trim()).filter(Boolean)
    .map((url) => ({ url }));
  await api("/v1/jobs", { method: "POST", body: { action: $("jobAction").value, requests } });
  $("jobUrls").value = "";
});

refresh();
setInterval(() => { if (!document.hidden) refresh(); }, 6000);
