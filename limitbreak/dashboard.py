"""Built-in single-file web dashboard.

Served at ``/`` and ``/dashboard``. Uses no build step — vanilla HTML/CSS/JS,
talks to the same JSON endpoints the API exposes. Covers:

  - Live proxy pool stats (auto-refresh every 5 s).
  - Recent request log with status + latency.
  - Hourly summary (success rate, avg latency, cache hits).
  - "Try a request" form that hits ``/v1/fetch`` directly so you can verify
    everything works without leaving the browser.
"""

from __future__ import annotations

DASHBOARD_HTML = r"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <title>limit-break</title>
  <meta name="viewport" content="width=device-width,initial-scale=1" />
  <style>
    :root {
      --bg: #0b0d12;
      --panel: #11141b;
      --panel-2: #161a23;
      --border: #232836;
      --text: #e6e9f0;
      --muted: #8b94a8;
      --accent: #ff5b5b;
      --accent-2: #6cf2c1;
      --warn: #ffb84d;
      --bad: #ff6b6b;
      --good: #6cf2c1;
    }
    * { box-sizing: border-box; }
    html, body {
      margin: 0; padding: 0;
      background: var(--bg); color: var(--text);
      font: 14px/1.45 ui-sans-serif, system-ui, -apple-system, "Segoe UI",
            Roboto, "Helvetica Neue", Arial, sans-serif;
    }
    a { color: var(--accent-2); text-decoration: none; }
    a:hover { text-decoration: underline; }
    header {
      padding: 18px 24px;
      border-bottom: 1px solid var(--border);
      display: flex; align-items: center; justify-content: space-between;
      background: linear-gradient(180deg, #11141b 0%, #0b0d12 100%);
    }
    header h1 {
      margin: 0; font-size: 20px; letter-spacing: .5px;
      font-weight: 700;
    }
    header h1 span { color: var(--accent); }
    header small {
      display: block; color: var(--muted); font-weight: 400; font-size: 12px;
      letter-spacing: .3px; margin-top: 2px;
    }
    .key-input {
      background: var(--panel-2); border: 1px solid var(--border);
      color: var(--text); padding: 6px 10px; border-radius: 6px;
      font: inherit; min-width: 220px;
    }
    main {
      max-width: 1180px; margin: 0 auto; padding: 24px;
      display: grid; gap: 18px;
      grid-template-columns: repeat(12, 1fr);
    }
    .card {
      background: var(--panel); border: 1px solid var(--border);
      border-radius: 10px; padding: 16px 18px;
    }
    .card h2 {
      margin: 0 0 12px; font-size: 13px; text-transform: uppercase;
      letter-spacing: 1.2px; color: var(--muted); font-weight: 600;
    }
    .stat-row { display: flex; gap: 18px; flex-wrap: wrap; }
    .stat {
      flex: 1 1 130px;
      background: var(--panel-2); border-radius: 8px;
      padding: 12px 14px; min-width: 130px;
    }
    .stat .v { font-size: 22px; font-weight: 700; }
    .stat .l { color: var(--muted); font-size: 11px; text-transform: uppercase;
               letter-spacing: 1px; margin-top: 4px; }
    .ok  { color: var(--good); }
    .warn { color: var(--warn); }
    .bad { color: var(--bad); }
    .col-12 { grid-column: span 12; }
    .col-6  { grid-column: span 6; }
    .col-4  { grid-column: span 4; }
    .col-8  { grid-column: span 8; }
    @media (max-width: 880px) {
      .col-6, .col-4, .col-8 { grid-column: span 12; }
    }
    table {
      width: 100%; border-collapse: collapse; font-size: 12.5px;
    }
    table th, table td {
      padding: 6px 8px; border-bottom: 1px solid var(--border);
      text-align: left; vertical-align: top;
    }
    table th { color: var(--muted); font-weight: 600; }
    table td.url { font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
                   max-width: 360px; overflow: hidden; text-overflow: ellipsis;
                   white-space: nowrap; }
    .pill {
      display: inline-block; padding: 2px 8px; border-radius: 999px;
      font-size: 11px; font-weight: 600;
    }
    .pill-ok   { background: rgba(108,242,193,.15); color: var(--good); }
    .pill-warn { background: rgba(255,184,77,.15); color: var(--warn); }
    .pill-bad  { background: rgba(255,107,107,.15); color: var(--bad); }
    .pill-muted{ background: rgba(139,148,168,.15); color: var(--muted); }
    button {
      background: var(--accent); color: white; border: none;
      padding: 8px 14px; border-radius: 6px; cursor: pointer;
      font: inherit; font-weight: 600; letter-spacing: .3px;
    }
    button.secondary {
      background: transparent; color: var(--text);
      border: 1px solid var(--border);
    }
    button:disabled { opacity: 0.5; cursor: wait; }
    label { display: block; color: var(--muted); font-size: 12px;
            margin: 8px 0 4px; }
    input[type=text], textarea, select {
      width: 100%; background: var(--panel-2); color: var(--text);
      border: 1px solid var(--border); border-radius: 6px;
      padding: 8px 10px; font: inherit;
    }
    textarea { font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
               font-size: 12.5px; min-height: 110px; resize: vertical; }
    .row { display: flex; gap: 10px; }
    .row > * { flex: 1; }
    pre.out {
      background: #06080c; border: 1px solid var(--border);
      border-radius: 6px; padding: 12px; max-height: 360px; overflow: auto;
      font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
      font-size: 12px; white-space: pre-wrap; word-break: break-all;
    }
    .footer {
      grid-column: span 12; text-align: center; color: var(--muted);
      font-size: 12px; padding: 8px 0 24px;
    }
  </style>
</head>
<body>
  <header>
    <div>
      <h1><span>limit</span>-break</h1>
      <small>self-hosted scraping & API gateway</small>
    </div>
    <div>
      <label style="display:inline-block;color:var(--muted);font-size:11px;margin-right:6px">X-API-Key</label>
      <input class="key-input" id="apiKey" placeholder="(optional)" />
    </div>
  </header>

  <main>
    <section class="card col-8">
      <h2>Proxy pool</h2>
      <div class="stat-row" id="poolStats">
        <div class="stat"><div class="v" id="pTotal">–</div><div class="l">total</div></div>
        <div class="stat"><div class="v ok" id="pHealthy">–</div><div class="l">healthy</div></div>
        <div class="stat"><div class="v warn" id="pCooldown">–</div><div class="l">cooldown</div></div>
        <div class="stat"><div class="v" id="pSchemes">–</div><div class="l">by scheme</div></div>
      </div>
      <div style="margin-top:12px;display:flex;gap:8px;align-items:center;">
        <button id="refreshBtn" class="secondary">Refresh free pool now</button>
        <span id="refreshMsg" class="pill pill-muted" style="display:none"></span>
        <span style="margin-left:auto;color:var(--muted);font-size:11px">version <span id="ver">…</span></span>
      </div>
    </section>

    <section class="card col-4">
      <h2>Last hour</h2>
      <div class="stat-row">
        <div class="stat"><div class="v" id="hTotal">–</div><div class="l">requests</div></div>
        <div class="stat"><div class="v ok" id="hSuccess">–</div><div class="l">success rate</div></div>
        <div class="stat"><div class="v" id="hMs">–</div><div class="l">avg ms</div></div>
      </div>
    </section>

    <section class="card col-12">
      <h2>Try a request</h2>
      <div class="row">
        <div>
          <label>URL</label>
          <input type="text" id="reqUrl" placeholder="https://httpbin.org/get" value="https://httpbin.org/get"/>
        </div>
        <div style="max-width:140px">
          <label>Method</label>
          <select id="reqMethod">
            <option>GET</option><option>POST</option><option>PUT</option>
            <option>PATCH</option><option>DELETE</option><option>HEAD</option>
          </select>
        </div>
      </div>
      <div class="row">
        <div>
          <label>Use proxy</label>
          <select id="reqUseProxy">
            <option value="true">yes (rotate pool)</option>
            <option value="false">no (direct)</option>
          </select>
        </div>
        <div>
          <label>Cache TTL (sec)</label>
          <input type="text" id="reqTtl" value="0" />
        </div>
        <div>
          <label>Impersonate</label>
          <select id="reqImp">
            <option value="">(random)</option>
            <option>chrome131</option><option>chrome124</option>
            <option>chrome120</option><option>safari17_0</option>
            <option>firefox133</option>
          </select>
        </div>
      </div>
      <label>Body (text or JSON, only for POST/PUT/PATCH)</label>
      <textarea id="reqBody" placeholder="(empty)"></textarea>
      <div style="margin:10px 0;display:flex;gap:8px;">
        <button id="sendBtn">Send</button>
        <button id="clearBtn" class="secondary">Clear</button>
        <span id="reqMeta" class="pill pill-muted" style="display:none"></span>
      </div>
      <pre class="out" id="reqOut">(no request yet)</pre>
    </section>

    <section class="card col-12">
      <h2>Recent requests</h2>
      <div style="overflow:auto">
      <table>
        <thead>
          <tr>
            <th>time</th><th>method</th><th>status</th><th>url</th>
            <th>proxy</th><th>imp/solver</th><th>attempts</th><th>ms</th>
            <th>cached</th><th>error</th>
          </tr>
        </thead>
        <tbody id="logsTbody"><tr><td colspan="10" style="color:var(--muted)">loading…</td></tr></tbody>
      </table>
      </div>
    </section>

    <div class="footer">
      <a href="/docs" target="_blank">OpenAPI docs</a> · <a href="/health" target="_blank">/health</a>
      · <a href="https://github.com/" target="_blank">github</a>
    </div>
  </main>

  <script>
    const $ = (id) => document.getElementById(id);
    function getKey() { return $('apiKey').value.trim(); }
    function adminKey() { return new URLSearchParams(location.search).get('admin') || ''; }
    function withKey(opts={}) {
      const h = Object.assign({}, opts.headers || {});
      const k = getKey(); if (k) h['X-API-Key'] = k;
      return Object.assign({}, opts, { headers: h });
    }
    function pillForStatus(s) {
      if (!s) return '<span class="pill pill-muted">–</span>';
      if (s >= 200 && s < 300) return `<span class="pill pill-ok">${s}</span>`;
      if (s >= 300 && s < 400) return `<span class="pill pill-muted">${s}</span>`;
      if (s >= 400 && s < 500) return `<span class="pill pill-warn">${s}</span>`;
      return `<span class="pill pill-bad">${s}</span>`;
    }
    function fmtTs(ts) {
      if (!ts) return '–';
      const d = new Date(ts * 1000);
      const pad = (n) => String(n).padStart(2,'0');
      return pad(d.getHours()) + ':' + pad(d.getMinutes()) + ':' + pad(d.getSeconds());
    }

    async function loadStats() {
      try {
        const r = await fetch('./health');
        const j = await r.json();
        $('ver').textContent = j.version || '?';
        const p = j.proxies || {};
        $('pTotal').textContent = p.total ?? '–';
        $('pHealthy').textContent = p.healthy ?? '–';
        $('pCooldown').textContent = p.cooldown ?? '–';
        const schemes = p.by_scheme || {};
        $('pSchemes').textContent = Object.keys(schemes).length
          ? Object.entries(schemes).map(([k,v])=>`${k}:${v}`).join(' · ')
          : '–';
      } catch(e) { console.warn(e); }
      try {
        const r = await fetch('./v1/summary', withKey());
        if (r.ok) {
          const s = await r.json();
          $('hTotal').textContent = s.total ?? 0;
          $('hSuccess').textContent = s.success_rate == null ? '–'
            : Math.round(s.success_rate * 100) + '%';
          $('hMs').textContent = s.avg_ms ? Math.round(s.avg_ms) : '–';
        }
      } catch(e) { console.warn(e); }
    }

    async function loadLogs() {
      try {
        const r = await fetch('./v1/logs?limit=30', withKey());
        if (!r.ok) {
          $('logsTbody').innerHTML =
            `<tr><td colspan="10" style="color:var(--muted)">need API key (or open auth) to view logs</td></tr>`;
          return;
        }
        const rows = await r.json();
        if (!rows.length) {
          $('logsTbody').innerHTML =
            `<tr><td colspan="10" style="color:var(--muted)">no requests yet</td></tr>`;
          return;
        }
        $('logsTbody').innerHTML = rows.map(r => `
          <tr>
            <td>${fmtTs(r.ts)}</td>
            <td>${r.method || ''}</td>
            <td>${pillForStatus(r.status)}</td>
            <td class="url" title="${(r.url||'').replace(/"/g,'&quot;')}">${r.url || ''}</td>
            <td style="color:var(--muted);font-size:11px">${r.proxy ? r.proxy : '<i>direct</i>'}</td>
            <td style="font-size:11px">${(r.solver || r.impersonate || '–')}</td>
            <td>${r.attempts ?? ''}</td>
            <td>${r.ms ? Math.round(r.ms) : ''}</td>
            <td>${r.cached ? '<span class="pill pill-ok">yes</span>' : ''}</td>
            <td style="color:var(--bad);font-size:11px">${r.error || ''}</td>
          </tr>`).join('');
      } catch(e) { console.warn(e); }
    }

    $('refreshBtn').onclick = async () => {
      const ak = adminKey() || prompt('Enter LIMITBREAK_ADMIN_KEY (also accepts ?admin=… in URL):') || '';
      if (!ak) return;
      const btn = $('refreshBtn'); btn.disabled = true;
      const msg = $('refreshMsg'); msg.style.display = 'inline-block';
      msg.textContent = 'refreshing…'; msg.className = 'pill pill-muted';
      try {
        const r = await fetch('./v1/admin/proxies/refresh', {
          method: 'POST', headers: { 'X-Admin-Key': ak }
        });
        const j = await r.json();
        if (r.ok) {
          msg.textContent = `+${j.added} new entries (total ${j.total})`;
          msg.className = 'pill pill-ok';
          loadStats();
        } else {
          msg.textContent = j.detail || 'failed';
          msg.className = 'pill pill-bad';
        }
      } catch(e) {
        msg.textContent = 'error: ' + e.message;
        msg.className = 'pill pill-bad';
      } finally {
        btn.disabled = false;
        setTimeout(() => { msg.style.display = 'none'; }, 6000);
      }
    };

    $('sendBtn').onclick = async () => {
      const url = $('reqUrl').value.trim();
      const method = $('reqMethod').value;
      const useProxy = $('reqUseProxy').value === 'true';
      const cacheTtl = parseInt($('reqTtl').value || '0', 10) || 0;
      const impersonate = $('reqImp').value || null;
      const body = $('reqBody').value;
      if (!url) return;
      const payload = {
        url, method, use_proxy: useProxy, cache_ttl: cacheTtl,
        impersonate: impersonate || null,
        body: body && method !== 'GET' && method !== 'HEAD' ? body : null,
      };
      $('sendBtn').disabled = true;
      $('reqOut').textContent = 'sending…';
      $('reqMeta').style.display = 'none';
      try {
        const r = await fetch('./v1/fetch', withKey({
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(payload),
        }));
        const j = await r.json();
        const meta = $('reqMeta');
        meta.style.display = 'inline-block';
        meta.className = j.status >= 200 && j.status < 400 ? 'pill pill-ok'
                       : j.status >= 400 ? 'pill pill-warn' : 'pill pill-bad';
        meta.textContent = `${j.status||'?'} · ${Math.round(j.ms||0)}ms · `
          + `attempts=${j.attempts||0}`
          + (j.proxy ? ` · proxy ok` : ` · direct`)
          + (j.solver ? ` · solver=${j.solver}` : '')
          + (j.cached ? ' · cached' : '');
        let display = j.body;
        try { display = JSON.stringify(JSON.parse(display), null, 2); } catch {}
        $('reqOut').textContent = display && display.length > 12000
          ? display.slice(0, 12000) + '\n...[truncated]' : display;
        loadLogs(); loadStats();
      } catch(e) {
        $('reqOut').textContent = 'error: ' + e.message;
      } finally {
        $('sendBtn').disabled = false;
      }
    };
    $('clearBtn').onclick = () => {
      $('reqOut').textContent = '(no request yet)';
      $('reqMeta').style.display = 'none';
    };

    loadStats(); loadLogs();
    setInterval(loadStats, 5000);
    setInterval(loadLogs, 7000);
  </script>
</body>
</html>
"""
