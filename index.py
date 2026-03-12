"""
Dashboard — Vercel Serverless Function
=======================================
Serves a simple HTML dashboard at / that displays triage results.
Fetches from /api/triage and renders a sortable, filterable table.
"""

import json
from http.server import BaseHTTPRequestHandler

HTML = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Ticket Triage Dashboard</title>
<style>
  * { box-sizing: border-box; margin: 0; padding: 0; }
  body { font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif; background: #0f172a; color: #e2e8f0; padding: 20px; }
  .header { display: flex; justify-content: space-between; align-items: center; margin-bottom: 24px; }
  h1 { font-size: 24px; color: #f8fafc; }
  .run-btn { background: #3b82f6; color: white; border: none; padding: 10px 20px; border-radius: 8px; cursor: pointer; font-size: 14px; font-weight: 600; }
  .run-btn:hover { background: #2563eb; }
  .run-btn:disabled { background: #475569; cursor: wait; }
  .stats { display: grid; grid-template-columns: repeat(auto-fit, minmax(150px, 1fr)); gap: 12px; margin-bottom: 24px; }
  .stat-card { background: #1e293b; border-radius: 12px; padding: 16px; text-align: center; }
  .stat-num { font-size: 32px; font-weight: 700; }
  .stat-label { font-size: 12px; color: #94a3b8; margin-top: 4px; text-transform: uppercase; letter-spacing: 0.05em; }
  .solve { color: #4ade80; }
  .twilio { color: #f97316; }
  .dev { color: #a78bfa; }
  .manual { color: #fbbf24; }
  .filters { display: flex; gap: 8px; margin-bottom: 16px; flex-wrap: wrap; }
  .filter-btn { background: #1e293b; color: #94a3b8; border: 1px solid #334155; padding: 6px 14px; border-radius: 20px; cursor: pointer; font-size: 13px; }
  .filter-btn.active { background: #3b82f6; color: white; border-color: #3b82f6; }
  table { width: 100%; border-collapse: collapse; background: #1e293b; border-radius: 12px; overflow: hidden; }
  th { background: #0f172a; padding: 12px 16px; text-align: left; font-size: 12px; color: #64748b; text-transform: uppercase; letter-spacing: 0.05em; position: sticky; top: 0; }
  td { padding: 12px 16px; border-top: 1px solid #1e293b; font-size: 14px; vertical-align: top; }
  tr:hover { background: #1a2744; }
  .priority-urgent { color: #ef4444; font-weight: 700; }
  .priority-high { color: #f97316; font-weight: 600; }
  .priority-medium { color: #fbbf24; }
  .priority-low { color: #94a3b8; }
  .badge { display: inline-block; padding: 2px 8px; border-radius: 12px; font-size: 11px; font-weight: 600; }
  .badge-solve { background: #166534; color: #4ade80; }
  .badge-twilio { background: #7c2d12; color: #fb923c; }
  .badge-dev { background: #4c1d95; color: #c4b5fd; }
  .badge-manual { background: #713f12; color: #fde047; }
  .confidence-high { color: #4ade80; }
  .confidence-medium { color: #fbbf24; }
  .confidence-low { color: #f87171; }
  .draft-cell { max-width: 400px; max-height: 100px; overflow-y: auto; white-space: pre-wrap; font-size: 13px; color: #cbd5e1; }
  .draft-cell::-webkit-scrollbar { width: 4px; }
  .draft-cell::-webkit-scrollbar-thumb { background: #475569; border-radius: 2px; }
  .loading { text-align: center; padding: 60px; color: #64748b; }
  .loading .spinner { display: inline-block; width: 40px; height: 40px; border: 3px solid #334155; border-top-color: #3b82f6; border-radius: 50%; animation: spin 0.8s linear infinite; }
  @keyframes spin { to { transform: rotate(360deg); } }
  .timestamp { font-size: 12px; color: #64748b; }
  .expand-btn { background: none; border: 1px solid #475569; color: #94a3b8; padding: 2px 8px; border-radius: 4px; cursor: pointer; font-size: 11px; margin-top: 4px; }
  .expand-btn:hover { border-color: #3b82f6; color: #3b82f6; }
  .copy-btn { background: #334155; border: none; color: #94a3b8; padding: 4px 10px; border-radius: 4px; cursor: pointer; font-size: 11px; margin-top: 4px; }
  .copy-btn:hover { background: #3b82f6; color: white; }
  .copy-btn.copied { background: #166534; color: #4ade80; }
</style>
</head>
<body>

<div class="header">
  <div>
    <h1>Ticket Triage Dashboard</h1>
    <div class="timestamp" id="timestamp">Loading...</div>
  </div>
  <button class="run-btn" id="runBtn" onclick="runTriage()">Run Triage Now</button>
</div>

<div class="stats" id="stats">
  <div class="stat-card"><div class="stat-num" id="total">-</div><div class="stat-label">Total Tickets</div></div>
  <div class="stat-card"><div class="stat-num solve" id="solvable">-</div><div class="stat-label">Solvable</div></div>
  <div class="stat-card"><div class="stat-num twilio" id="twilio">-</div><div class="stat-label">Twilio Escalation</div></div>
  <div class="stat-card"><div class="stat-num dev" id="dev">-</div><div class="stat-label">Dev Escalation</div></div>
  <div class="stat-card"><div class="stat-num manual" id="manual">-</div><div class="stat-label">Manual Review</div></div>
</div>

<div class="filters">
  <button class="filter-btn active" onclick="filterBy('all', this)">All</button>
  <button class="filter-btn" onclick="filterBy('Solve', this)">Solvable</button>
  <button class="filter-btn" onclick="filterBy('Escalate to Twilio', this)">Twilio</button>
  <button class="filter-btn" onclick="filterBy('Escalate to Devs', this)">Dev</button>
  <button class="filter-btn" onclick="filterBy('Needs Manual Review', this)">Manual</button>
</div>

<div id="content">
  <div class="loading"><div class="spinner"></div><p style="margin-top:16px">Click "Run Triage Now" to start</p></div>
</div>

<script>
let allResults = [];

function badgeClass(rec) {
  if (rec === 'Solve') return 'badge-solve';
  if (rec === 'Escalate to Twilio') return 'badge-twilio';
  if (rec === 'Escalate to Devs') return 'badge-dev';
  return 'badge-manual';
}

function priorityClass(p) {
  return 'priority-' + p.toLowerCase();
}

function confidenceClass(c) {
  return 'confidence-' + c.toLowerCase();
}

function copyDraft(btn, text) {
  navigator.clipboard.writeText(text).then(() => {
    btn.textContent = 'Copied!';
    btn.classList.add('copied');
    setTimeout(() => { btn.textContent = 'Copy'; btn.classList.remove('copied'); }, 2000);
  });
}

function renderTable(results) {
  if (!results.length) {
    document.getElementById('content').innerHTML = '<div class="loading"><p>No tickets to display.</p></div>';
    return;
  }
  let html = `<table><thead><tr>
    <th>ID</th><th>Subject</th><th>Priority</th><th>Category</th>
    <th>Recommendation</th><th>Draft / Escalation</th><th>Similar Ticket</th><th>Confidence</th>
  </tr></thead><tbody>`;

  results.forEach(r => {
    const draft = (r.draft_response || '').replace(/</g, '&lt;').replace(/>/g, '&gt;');
    const shortDraft = draft.length > 200 ? draft.substring(0, 200) + '...' : draft;
    html += `<tr>
      <td><a href="https://gohighlevelassist.freshdesk.com/a/tickets/${r.ticket_id}" target="_blank" style="color:#60a5fa">#${r.ticket_id}</a></td>
      <td>${(r.subject || '').replace(/</g, '&lt;')}</td>
      <td class="${priorityClass(r.priority)}">${r.priority}</td>
      <td>${r.category}</td>
      <td><span class="badge ${badgeClass(r.recommendation)}">${r.recommendation}</span></td>
      <td>
        <div class="draft-cell">${shortDraft}</div>
        <button class="copy-btn" onclick="copyDraft(this, \`${draft.replace(/`/g, '\\`').replace(/\\/g, '\\\\')}\`)">Copy</button>
      </td>
      <td style="font-size:12px;color:#94a3b8">${r.similar_resolved_ticket || 'None'}</td>
      <td class="${confidenceClass(r.confidence)}">${r.confidence}</td>
    </tr>`;
  });

  html += '</tbody></table>';
  document.getElementById('content').innerHTML = html;
}

function filterBy(type, btn) {
  document.querySelectorAll('.filter-btn').forEach(b => b.classList.remove('active'));
  btn.classList.add('active');
  if (type === 'all') {
    renderTable(allResults);
  } else {
    renderTable(allResults.filter(r => r.recommendation === type));
  }
}

async function runTriage() {
  const btn = document.getElementById('runBtn');
  btn.disabled = true;
  btn.textContent = 'Running...';
  document.getElementById('content').innerHTML = '<div class="loading"><div class="spinner"></div><p style="margin-top:16px">Triaging tickets... This may take a minute.</p></div>';

  try {
    const resp = await fetch('/api/triage');
    const data = await resp.json();

    if (data.error) {
      document.getElementById('content').innerHTML = `<div class="loading"><p style="color:#f87171">Error: ${data.error}</p></div>`;
      return;
    }

    allResults = data.results || [];
    const s = data.summary || {};

    document.getElementById('total').textContent = s.total || 0;
    document.getElementById('solvable').textContent = s.solvable || 0;
    document.getElementById('twilio').textContent = s.escalate_twilio || 0;
    document.getElementById('dev').textContent = s.escalate_devs || 0;
    document.getElementById('manual').textContent = s.needs_manual_review || 0;
    document.getElementById('timestamp').textContent =
      `Last run: ${new Date(data.timestamp).toLocaleString()} | AI mode: ${data.ai_mode ? 'ON' : 'OFF'} | Knowledge base: ${data.knowledge_base_size} tickets`;

    renderTable(allResults);
  } catch (e) {
    document.getElementById('content').innerHTML = `<div class="loading"><p style="color:#f87171">Failed to run triage: ${e.message}</p></div>`;
  } finally {
    btn.disabled = false;
    btn.textContent = 'Run Triage Now';
  }
}
</script>
</body>
</html>"""


class handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        self.wfile.write(HTML.encode())
