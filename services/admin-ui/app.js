const state = {
  apps: [],
  exec: null,
  flags: [],
  audits: [],
  logs: [],
  selectedApp: null,
  selectedRun: null,
  currentView: 'dashboard',
  runTab: 'build',
  govTab: 'audit',
};

const STAGES = ['INTAKE', 'RUSTIFYING', 'VALIDATING', 'STAGING', 'ROLLING_OUT', 'COMPLETED'];
const BUILD_STATIC_JOBS = ['RUST_ANYTHING_GATE', 'LEAN_ALLIUM', 'UNIT_BDD', 'SECURITY_QUALITY'];
const RUNTIME_JOBS = ['PERF_CONTRACT_DAST', 'STAGING_READINESS'];

function esc(v) {
  return String(v ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
}

function fmtDate(iso) {
  if (!iso) return '—';
  return new Date(iso).toLocaleString([], { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' });
}

function fmtSize(kb) {
  if (kb == null) return '—';
  return kb >= 1024 ? `${(kb / 1024).toFixed(2)} MB` : `${Number(kb).toFixed(1)} KB`;
}

function badge(text) {
  const t = String(text || 'PENDING').toUpperCase();
  let cls = 'badge-gray';
  if (['PASS', 'FROZEN', 'VALIDATED', 'GO', 'COMPLETED', 'PROMOTED', 'VERIFIED', 'TRUE'].includes(t)) cls = 'badge-green';
  else if (['NEEDS_REVIEW', 'EXCEPTION_ONLY', 'CANARY', 'PAUSED', 'ROLLING_OUT', 'SHADOWING', 'VALIDATING', 'WARN'].includes(t)) cls = 'badge-amber';
  else if (['FAIL', 'ERROR', 'DRIFT_DETECTED', 'NO_GO', 'ROLLED_BACK', 'FAILED', 'UNFROZEN', 'FALSE'].includes(t)) cls = 'badge-red';
  else if (['STAGING', 'RUSTIFYING', 'RUNNING', 'INFO'].includes(t)) cls = 'badge-blue';
  else if (['JAVA', 'DOTNET', 'INITIAL', 'ZERO_DAY_PATCH'].includes(t)) cls = 'badge-purple';
  return `<span class="badge ${cls}">${esc(t)}</span>`;
}

function barHtml(label, value, max, color = '#2563eb') {
  const pct = max > 0 ? Math.max(value > 0 ? 4 : 0, Math.round((value / max) * 100)) : 0;
  return `<div class="bar-row">
    <div class="bar-label"><span>${esc(label)}</span><strong>${esc(value)}</strong></div>
    <div class="bar-track"><div class="bar-fill" style="width:${pct}%;background:${color}"></div></div>
  </div>`;
}

async function api(url, opts = {}) {
  const res = await fetch(url, { headers: { 'Content-Type': 'application/json' }, ...opts });
  const data = await res.json();
  if (!res.ok) throw new Error(data.error || res.statusText);
  return data;
}

function setView(viewName) {
  state.currentView = viewName;
  document.querySelectorAll('.view').forEach(v => v.classList.remove('active'));
  document.getElementById(`view-${viewName}`).classList.add('active');

  document.querySelectorAll('#primaryNav .tab').forEach(t => {
    const isGov = viewName === 'governance';
    t.classList.toggle('active', (isGov && t.dataset.top === 'governance') || (!isGov && t.dataset.top === 'dashboard'));
  });
  renderBreadcrumbs();
}

function renderBreadcrumbs() {
  const bar = document.getElementById('breadcrumbBar');
  if (state.currentView === 'repo' && state.selectedApp) {
    bar.hidden = false;
    bar.innerHTML = `<button class="crumb-link" onclick="goDashboard()">Dashboard</button>
      <span class="crumb-sep">/</span><span>${esc(state.selectedApp.name)}</span>`;
  } else if (state.currentView === 'run' && state.selectedApp && state.selectedRun) {
    const label = state.selectedRun.run_code || state.selectedRun.run_id.slice(0, 8);
    bar.hidden = false;
    bar.innerHTML = `<button class="crumb-link" onclick="goDashboard()">Dashboard</button>
      <span class="crumb-sep">/</span>
      <button class="crumb-link" onclick="openRepo('${esc(state.selectedApp.app_id)}')">${esc(state.selectedApp.name)}</button>
      <span class="crumb-sep">/</span><span class="mono">${esc(label)}</span><span>(${esc(state.selectedRun.source_tag)})</span>`;
  } else {
    bar.hidden = true;
    bar.innerHTML = '';
  }
}

async function loadSystemStatus() {
  try {
    const s = await api('/api/v1/system/status');
    const el = document.getElementById('sysStatusPills');
    el.innerHTML = `
      <span class="badge ${s.db_backend === 'postgresql' ? 'badge-green' : 'badge-amber'}">DB: ${esc(s.db_backend)}</span>
      <span class="badge ${s.storage_backend === 's3-minio' ? 'badge-green' : 'badge-amber'}">S3: ${esc(s.storage_backend)} (${s.s3_object_count >= 0 ? s.s3_object_count : '?'})</span>
      <span class="badge ${s.k8s_traefik_enabled ? 'badge-blue' : 'badge-gray'}">Traefik: ${s.k8s_traefik_enabled ? 'live' : 'sim'}</span>
    `;
  } catch (_) {}
}

async function loadDashboard() {
  await loadSystemStatus();
  const [exec, appsRes] = await Promise.all([
    api('/api/v1/reports/executive'),
    api('/api/v1/apps'),
  ]);
  state.exec = exec;
  state.apps = appsRes.apps || [];
  renderDashboard();
}

function renderDashboard() {
  const e = state.exec;
  const frozenCount = (e.by_freeze_state || {}).FROZEN || 0;
  const completedCount = (e.by_stage || {}).COMPLETED || 0;
  document.getElementById('dashKpis').innerHTML = `
    <div class="kpi"><div class="label">Total Repositories</div><div class="value">${e.total_apps}</div><div class="sub">${frozenCount} frozen / read-only</div></div>
    <div class="kpi"><div class="label">Migration Runs</div><div class="value">${e.total_runs}</div><div class="sub">${e.remigrations} full re-runs (ZDP/change)</div></div>
    <div class="kpi"><div class="label">Gates Passed</div><div class="value" style="color:#059669">${e.gate_counts.PASS}</div><div class="sub">${e.gate_counts.FAIL} failed • ${e.gate_counts.NEEDS_REVIEW} review</div></div>
    <div class="kpi"><div class="label">Completed (100% Rust)</div><div class="value" style="color:#2563eb">${completedCount}</div><div class="sub">Active rollout: ${(e.by_stage || {}).ROLLING_OUT || 0}</div></div>
  `;

  const stageMax = Math.max(1, ...Object.values(e.by_stage || {}));
  document.getElementById('dashStageBars').innerHTML =
    STAGES.filter(s => (e.by_stage || {})[s]).map(s => barHtml(s, e.by_stage[s], stageMax, s === 'COMPLETED' ? '#059669' : '#2563eb')).join('') ||
    '<p class="hint">No migrations started yet.</p>';

  const metaBars = [
    ...Object.entries(e.by_language || {}).map(([k, v]) => barHtml(`Language: ${k}`, v, e.total_apps || 1, '#6d28d9')),
    ...Object.entries(e.by_freeze_state || {}).map(([k, v]) => barHtml(`Freeze: ${k}`, v, e.total_apps || 1, k === 'FROZEN' ? '#059669' : '#d97706')),
  ].join('');
  document.getElementById('dashMetaBars').innerHTML = metaBars || '<p class="hint">No repositories onboarded yet.</p>';

  renderReposTable();
}

function renderReposTable() {
  const q = (document.getElementById('repoSearch').value || '').toLowerCase();
  const lf = document.getElementById('langFilter').value;
  const rows = state.apps.filter(a => {
    if (lf && a.language !== lf) return false;
    if (!q) return true;
    return [a.name, a.app_id, a.owner_team, a.wave, a.repo_url, a.latest_run?.source_tag].join(' ').toLowerCase().includes(q);
  });

  document.querySelector('#reposTable tbody').innerHTML = rows.length ? rows.map(a => {
    const lr = a.latest_run;
    return `<tr onclick="openRepo('${esc(a.app_id)}')">
      <td><strong>${esc(a.name)}</strong><div class="mono" style="color:#64748b">${esc(a.app_id)}</div></td>
      <td>${badge(a.language)}<div class="hint">${esc(a.framework || a.runtime_version || '—')}</div></td>
      <td>${esc(a.owner_team)}<div class="hint">${esc(a.wave)}</div></td>
      <td>${badge(a.freeze_state)}<div class="hint">read-only: ${a.is_read_only ? 'yes' : 'no'}</div></td>
      <td>${lr ? `<strong class="mono">${esc(lr.run_code || lr.run_id.slice(0, 8))}</strong><div class="hint mono">${esc(lr.source_tag)}</div>` : '<span class="hint">No runs</span>'}</td>
      <td>${lr ? badge(lr.overall_stage) : badge('INTAKE')}</td>
      <td class="hint">${fmtDate(lr?.updated_at || a.updated_at)}</td>
    </tr>`;
  }).join('') : `<tr><td colspan="7" class="hint">No matching repositories. Click "+ New Repo / Run" to onboard one.</td></tr>`;
}

window.goDashboard = async () => {
  state.selectedApp = null;
  state.selectedRun = null;
  setView('dashboard');
  await loadDashboard();
};

window.openRepo = async (appId) => {
  state.selectedApp = await api(`/api/v1/apps/${appId}`);
  state.selectedRun = null;
  renderRepoDetail();
  setView('repo');
};

function renderRepoDetail() {
  const a = state.selectedApp;
  document.getElementById('repoHeaderCard').innerHTML = `
    <div class="header-flex">
      <div>
        <h2>${esc(a.name)} ${badge(a.freeze_state)}</h2>
        <p class="subtitle">${esc(a.description || 'No description provided yet.')}</p>
        <div class="mono" style="color:#64748b;margin-top:6px">${esc(a.repo_url)}</div>
      </div>
      <div class="header-actions">
        <button class="btn btn-secondary" onclick="checkFreeze('${esc(a.app_id)}')">Check Freeze</button>
        <button class="btn btn-secondary" onclick="toggleFreeze('${esc(a.app_id)}', ${!a.is_read_only})">${a.is_read_only ? 'Unfreeze (Mock)' : 'Freeze Repo'}</button>
      </div>
    </div>
  `;

  document.getElementById('repoMetaGrid').innerHTML = `
    <div class="meta-kv">
      <div class="meta-item"><div class="k">App ID</div><div class="v mono">${esc(a.app_id)}</div></div>
      <div class="meta-item"><div class="k">Owner / Wave</div><div class="v">${esc(a.owner_team)} • ${esc(a.wave)}</div></div>
      <div class="meta-item"><div class="k">Language / Framework</div><div class="v">${esc(a.language)} • ${esc(a.framework || '—')}</div></div>
      <div class="meta-item"><div class="k">Runtime Version</div><div class="v">${esc(a.runtime_version || '—')}</div></div>
      <div class="meta-item"><div class="k">Reachable</div><div class="v">${badge(a.is_reachable)}</div></div>
      <div class="meta-item"><div class="k">Read-Only (Freeze)</div><div class="v">${badge(a.is_read_only)}</div></div>
      <div class="meta-item"><div class="k">Latest Remote SHA</div><div class="v mono">${esc(a.latest_remote_sha || '—')}</div></div>
      <div class="meta-item"><div class="k">Last Checked</div><div class="v">${fmtDate(a.last_checked_at)}</div></div>
    </div>
  `;

  const counts = a.file_counts_json || {};
  const entries = Object.entries(counts);
  const totalFiles = entries.reduce((sum, [, n]) => sum + Number(n), 0);
  const maxFile = Math.max(1, ...entries.map(([, n]) => Number(n)));
  document.getElementById('repoFilesBreakdown').innerHTML = `
    <div class="meta-kv" style="margin-bottom:12px">
      <div class="meta-item"><div class="k">Repository Size</div><div class="v"><strong>${fmtSize(a.repo_size_kb)}</strong></div></div>
      <div class="meta-item"><div class="k">Total Files</div><div class="v"><strong>${totalFiles || '—'}</strong></div></div>
      <div class="meta-item"><div class="k">Lines of Code</div><div class="v"><strong>${a.loc != null ? a.loc.toLocaleString() : '—'}</strong></div></div>
      <div class="meta-item"><div class="k">Dependencies</div><div class="v"><strong>${a.dependency_count != null ? a.dependency_count : '—'}</strong></div></div>
    </div>
    ${entries.length ? entries.map(([ext, n]) => barHtml(ext, n, maxFile, '#6d28d9')).join('') : '<p class="hint">File breakdown will populate automatically when scanning a local repository path or GitHub API.</p>'}
  `;

  const runs = a.runs || [];
  document.querySelector('#repoRunsTable tbody').innerHTML = runs.length ? runs.map(r => `
    <tr onclick="openRun('${esc(r.run_id)}')">
      <td><strong class="mono">${esc(r.run_code || r.run_id.slice(0, 8))}</strong><div class="hint mono">${esc(r.run_id.slice(0, 8))}</div></td>
      <td class="mono">${esc(r.source_tag)} → ${esc(r.target_tag || '—')}</td>
      <td>${badge(r.trigger_reason)}</td>
      <td>${badge(r.conversion_status)}</td>
      <td>${badge(r.gate_status)}</td>
      <td>${badge(r.overall_stage)}</td>
      <td class="hint">${fmtDate(r.started_at)}</td>
    </tr>
  `).join('') : `<tr><td colspan="7" class="hint">No migration runs yet. Click "+ Start Full Re-Run".</td></tr>`;
}

window.openRun = async (runId) => {
  state.selectedRun = await api(`/api/v1/runs/${runId}`);
  if (!state.selectedApp || state.selectedApp.app_id !== state.selectedRun.app_id) {
    state.selectedApp = await api(`/api/v1/apps/${state.selectedRun.app_id}`);
  }
  renderRunDetail();
  setView('run');
};

function renderJobCard(j) {
  const summaryEntries = Object.entries(j.summary_json || {}).slice(0, 6);
  return `<div class="job-card">
    <div class="job-card-head">
      <div class="job-card-title mono">${esc(j.job_type)}</div>
      ${badge(j.status)}
    </div>
    <div class="job-metrics">
      ${summaryEntries.length ? summaryEntries.map(([k, v]) => `
        <div class="job-metric"><div class="mk">${esc(k)}</div><div class="mv">${esc(typeof v === 'object' ? JSON.stringify(v) : v)}</div></div>
      `).join('') : '<div class="hint">Waiting for job report…</div>'}
    </div>
    ${j.report_s3_uri ? `<div style="margin-top:8px"><button class="crumb-link mono" style="text-align:left;word-break:break-all" onclick="openReport('${esc(j.report_s3_uri)}')">${esc(j.report_s3_uri)} ↗</button></div>` : ''}
  </div>`;
}

function renderRunDetail() {
  const r = state.selectedRun;
  const stageIdx = STAGES.indexOf(r.overall_stage);
  const runLabel = r.run_code || r.run_id.slice(0, 8);
  const hasQueued = (r.jobs || []).some(j => j.status === 'QUEUED' || j.status === 'RUNNING');
  document.getElementById('runHeaderCard').innerHTML = `
    <div class="header-flex">
      <div>
        <h2><span class="mono">${esc(runLabel)}</span> — <span class="mono">${esc(r.source_tag)} → ${esc(r.target_tag || '—')}</span></h2>
        <div class="subtitle">DB ID: <span class="mono">${esc(r.run_id)}</span> • SHA: <span class="mono">${esc(r.source_commit_sha)}</span> • Trigger: ${esc(r.trigger_reason)} • Mode: ${esc(r.conversion_mode)}</div>
      </div>
      <div class="header-actions">
        ${hasQueued ? `<button class="btn btn-primary" onclick="executeQueuedRun('${esc(r.run_id)}')">▶ Run Pipeline Now</button>` : ''}
        ${badge(r.conversion_status)} ${badge(r.gate_status)} ${badge(r.overall_stage)}
        <button class="btn btn-secondary" onclick="exportRunEvidence('${esc(r.run_id)}')">Export Evidence</button>
      </div>
    </div>
    <div class="stepper">
      ${STAGES.map((s, i) => `<div class="step ${i < stageIdx || r.overall_stage === 'COMPLETED' ? 'done' : (i === stageIdx ? 'current' : '')}">${s}</div>`).join('')}
    </div>
  `;

  const jobs = r.jobs || [];
  const buildJobs = jobs.filter(j => BUILD_STATIC_JOBS.includes(j.job_type));
  const runtimeJobs = jobs.filter(j => RUNTIME_JOBS.includes(j.job_type));

  document.getElementById('buildJobsList').innerHTML = buildJobs.length ? buildJobs.map(renderJobCard).join('') : '<p class="hint">No build/static jobs recorded.</p>';
  document.getElementById('runtimeJobsList').innerHTML = runtimeJobs.length ? runtimeJobs.map(renderJobCard).join('') : '<p class="hint">No runtime validation jobs recorded yet.</p>';

  const art = r.artifact;
  document.getElementById('stagingArtifactBox').innerHTML = art ? `
    <div class="meta-bar">
      <span><strong>Digest:</strong> <span class="mono">${esc(art.image_digest)}</span></span>
      <span><strong>Rust:</strong> ${esc(art.rust_version || '—')}</span>
      <span><strong>Signed:</strong> ${badge(art.signed)}</span>
      <span><strong>Staging:</strong> ${badge(art.staging_status)}</span>
      <span><strong>Readiness:</strong> ${badge(art.readiness_decision)}</span>
      ${art.sbom_s3_uri ? `<span><strong>SBOM:</strong> <button class="crumb-link mono" onclick="openReport('${esc(art.sbom_s3_uri)}')">View in MinIO ↗</button></span>` : ''}
    </div>
    ${barHtml('Legacy Image (MB — with runtime)', art.legacy_image_mb || 0, Math.max(art.legacy_image_mb || 1, 250), '#64748b')}
    ${barHtml('Rust Image (MB — static binary, no runtime)', art.rust_image_mb || 0, Math.max(art.legacy_image_mb || 1, 250), '#059669')}
    <div class="weight-controls">
      <button class="btn btn-success" onclick="decideReadiness('${esc(r.run_id)}', 'GO')">Approve GO</button>
      <button class="btn btn-danger" onclick="decideReadiness('${esc(r.run_id)}', 'NO_GO')">Mark NO-GO</button>
    </div>
  ` : '<p class="hint">Artifact not yet published to registry for this run.</p>';

  const ro = r.rollout;
  document.getElementById('canaryControlBox').innerHTML = `
    <div class="meta-bar">
      <span><strong>Status:</strong> ${badge(ro ? ro.status : 'SHADOWING')}</span>
      <span><strong>Legacy Weight:</strong> ${ro ? ro.legacy_weight : 100}%</span>
      <span><strong>Rust Weight:</strong> ${ro ? ro.rust_weight : 0}%</span>
      <span><strong>Error Rate:</strong> ${ro && ro.error_rate_pct != null ? ro.error_rate_pct + '%' : '—'}</span>
      <span><strong>Rust p95:</strong> ${ro && ro.p95_latency_ms != null ? ro.p95_latency_ms + ' ms' : '—'}</span>
      <span><strong>Parity Diff:</strong> ${ro && ro.parity_diff_pct != null ? ro.parity_diff_pct + '%' : '—'}</span>
    </div>
    ${ro && ro.rollback_reason ? `<p style="color:#991b1b;font-size:13px"><strong>${esc(ro.rollback_reason)}</strong></p>` : ''}
    ${barHtml('Rust Canary Traffic Share (%)', ro ? ro.rust_weight : 0, 100, '#059669')}
    <div class="weight-controls">
      ${[0, 1, 10, 70, 100].map(w => `<button class="btn ${w === 100 ? 'btn-success' : 'btn-secondary'}" onclick="setWeight('${esc(r.run_id)}', ${w})">${w === 0 ? '0% Shadow' : w + '% Rust'}</button>`).join('')}
      <button class="btn btn-danger" onclick="setWeight('${esc(r.run_id)}', 0, true)">Emergency Rollback (0%)</button>
      <button class="btn btn-primary" onclick="probeTraffic('${esc(r.run_id)}')">Send 40 Live Test Requests</button>
    </div>
    <div id="probeResultBox"></div>
    ${r.traefik_sync ? `<p class="hint">Traefik sync: <strong>${r.traefik_sync.patched ? 'LIVE PATCHED' : 'SIMULATED'}</strong> — ${esc(r.traefik_sync.note)}</p>` : ''}
  `;

  const hist = r.rollout_history || [];
  document.querySelector('#rolloutHistoryTable tbody').innerHTML = hist.length ? hist.map(h => `
    <tr>
      <td class="hint">${fmtDate(h.updated_at)}</td>
      <td>${badge(h.status)}</td>
      <td class="mono">${h.legacy_weight}% / ${h.rust_weight}%</td>
      <td>${h.error_rate_pct ?? '—'}%</td>
      <td>${h.p95_latency_ms ?? '—'} ms</td>
      <td>${h.parity_diff_pct ?? '—'}%</td>
      <td class="hint">${esc(h.rollback_reason || '—')}</td>
    </tr>
  `).join('') : '<tr><td colspan="7" class="hint">No rollout weight events recorded yet.</td></tr>';
}

async function loadGovernance() {
  const [auditRes, flagsRes] = await Promise.all([
    api('/api/v1/audit'),
    api('/api/v1/flags'),
  ]);
  state.audits = auditRes.events || [];
  state.flags = flagsRes.flags || [];

  document.querySelector('#auditTable tbody').innerHTML = state.audits.map(ev => `
    <tr>
      <td class="hint">${fmtDate(ev.created_at)}</td>
      <td>${badge(ev.event_type)}</td>
      <td class="mono">${esc(ev.app_id || '—')}</td>
      <td class="mono">${ev.run_id ? esc(ev.run_id.slice(0, 8)) : '—'}</td>
      <td>${esc(ev.actor)}</td>
      <td class="mono" style="max-width:340px;word-break:break-word">${esc(typeof ev.payload_json === 'object' ? JSON.stringify(ev.payload_json) : ev.payload_json)}</td>
    </tr>
  `).join('');

  document.getElementById('flagsList').innerHTML = state.flags.map(f => `
    <div class="flag-card">
      <div>
        <div class="flag-title">${esc(f.label)}</div>
        <div class="flag-desc">${esc(f.description || '')}</div>
        <div class="flag-meta mono">${esc(f.flag_key)} • updated by ${esc(f.updated_by)} (${fmtDate(f.updated_at)})</div>
      </div>
      <label class="switch">
        <input type="checkbox" ${f.enabled ? 'checked' : ''} onchange="toggleFlag('${esc(f.flag_key)}', this.checked)" />
        <span class="slider"></span>
      </label>
    </div>
  `).join('');

  await loadLogs();
}

async function loadLogs() {
  const lvl = document.getElementById('logLevelFilter').value;
  const qs = lvl ? `?level=${encodeURIComponent(lvl)}` : '';
  const res = await api(`/api/v1/logs${qs}`);
  state.logs = res.logs || [];
  document.getElementById('logsConsole').innerHTML = state.logs.length ? state.logs.map(l => `
    <div class="log-line">
      <span style="color:#64748b;flex-shrink:0">${esc(l.ts.slice(11, 19))}</span>
      <span class="log-${esc(l.level)}" style="width:46px;flex-shrink:0;font-weight:700">${esc(l.level)}</span>
      <span style="color:#a7f3d0;width:130px;flex-shrink:0">${esc(l.service)}</span>
      <span style="word-break:break-all">${esc(l.message)}</span>
    </div>
  `).join('') : '<div style="color:#94a3b8">No logs matching filter.</div>';
}

window.checkFreeze = async (appId) => {
  await api(`/api/v1/apps/${appId}/freeze-check`, { method: 'POST', body: '{}' });
  await openRepo(appId);
};
window.toggleFreeze = async (appId, isRo) => {
  await api(`/api/v1/apps/${appId}/freeze-override`, { method: 'POST', body: JSON.stringify({ is_read_only: isRo }) });
  await openRepo(appId);
};
window.decideReadiness = async (runId, decision) => {
  state.selectedRun = await api(`/api/v1/runs/${runId}/readiness`, { method: 'POST', body: JSON.stringify({ decision, approved_by: 'admin-ui' }) });
  renderRunDetail();
};
window.setWeight = async (runId, rustWeight, isRollback = false) => {
  state.selectedRun = await api(`/api/v1/runs/${runId}/rollout/weight`, { method: 'POST', body: JSON.stringify({ rust_weight: rustWeight, is_rollback: isRollback }) });
  renderRunDetail();
};
window.probeTraffic = async (runId) => {
  const box = document.getElementById('probeResultBox');
  if (box) box.innerHTML = '<p class="hint">Sending 40 live requests through Traefik weighted router…</p>';
  const res = await api(`/api/v1/runs/${runId}/rollout/probe`, { method: 'POST', body: JSON.stringify({ count: 40 }) });
  if (!res.ok) {
    if (box) box.innerHTML = `<p style="color:#991b1b;font-size:12.5px">${esc(res.error || 'Probe failed')}</p>`;
    return;
  }
  const counts = Object.entries(res.counts || {}).map(([k, v]) => `<strong>${esc(k)}</strong>: ${v}`).join(' &nbsp;|&nbsp; ');
  if (box) {
    box.innerHTML = `<div class="meta-bar" style="margin-top:8px">
      <span><strong>Observed (40 reqs):</strong> ${counts}</span>
      <span><strong>p50:</strong> ${res.p50_ms} ms</span>
      <span><strong>p95:</strong> ${res.p95_ms} ms</span>
      <span><strong>Errors:</strong> ${res.errors} (${res.error_rate_pct}%)</span>
      <span><strong>Live Traefik:</strong> <span class="mono">${esc(JSON.stringify(res.live_weights))}</span></span>
    </div>`;
  }
};
window.executeQueuedRun = async (runId) => {
  state.selectedRun = await api(`/api/v1/runs/${runId}/execute`, { method: 'POST', body: '{}' });
  renderRunDetail();
};
window.toggleFlag = async (flagKey, enabled) => {
  await api(`/api/v1/flags/${flagKey}`, { method: 'POST', body: JSON.stringify({ enabled, actor: 'admin-ui' }) });
  await loadGovernance();
};
let lastReportObj = null;
window.openReport = async (uri) => {
  const modal = document.getElementById('reportModal');
  const title = document.getElementById('reportModalTitle');
  const meta = document.getElementById('reportModalMeta');
  const content = document.getElementById('reportModalContent');
  modal.hidden = false;
  title.textContent = uri.split('/').pop() || 'Validation Report';
  meta.textContent = `Loading from MinIO: ${uri}`;
  content.textContent = 'Fetching object…';
  lastReportObj = null;
  try {
    const obj = await api(`/api/v1/storage/object?uri=${encodeURIComponent(uri)}`);
    lastReportObj = obj;
    meta.textContent = `${obj.backend} • ${obj.content_type} • ${obj.size_bytes} bytes • ${obj.uri}`;
    content.textContent = obj.content;
  } catch (err) {
    meta.textContent = uri;
    content.textContent = `Could not load report: ${err.message}`;
  }
};
window.exportRunEvidence = async (runId) => {
  const bundle = await api(`/api/v1/runs/${runId}/evidence-bundle`);
  const blob = new Blob([JSON.stringify(bundle, null, 2)], { type: 'application/json' });
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = `evidence-${runId.slice(0, 8)}.json`;
  a.click();
};

// Navigation listeners
document.querySelectorAll('#primaryNav .tab').forEach(btn => {
  btn.addEventListener('click', async () => {
    if (btn.dataset.top === 'dashboard') {
      await goDashboard();
    } else {
      setView('governance');
      await loadGovernance();
    }
  });
});

document.querySelectorAll('#runSubtabs .subtab').forEach(btn => {
  btn.addEventListener('click', () => {
    document.querySelectorAll('#runSubtabs .subtab, .run-panel').forEach(el => el.classList.remove('active'));
    btn.classList.add('active');
    document.getElementById(`runpanel-${btn.dataset.runtab}`).classList.add('active');
  });
});

document.querySelectorAll('#govSubtabs .subtab').forEach(btn => {
  btn.addEventListener('click', () => {
    document.querySelectorAll('#govSubtabs .subtab, .gov-panel').forEach(el => el.classList.remove('active'));
    btn.classList.add('active');
    document.getElementById(`govpanel-${btn.dataset.govtab}`).classList.add('active');
  });
});

document.getElementById('repoSearch').addEventListener('input', renderReposTable);
document.getElementById('langFilter').addEventListener('change', renderReposTable);
document.getElementById('logLevelFilter').addEventListener('change', loadLogs);
document.getElementById('refreshLogsBtn').addEventListener('click', loadLogs);
document.getElementById('refreshBtn').addEventListener('click', async () => {
  if (state.currentView === 'dashboard') await loadDashboard();
  else if (state.currentView === 'repo' && state.selectedApp) await openRepo(state.selectedApp.app_id);
  else if (state.currentView === 'run' && state.selectedRun) await openRun(state.selectedRun.run_id);
  else await loadGovernance();
});

document.getElementById('repoNewRunBtn').addEventListener('click', async () => {
  if (!state.selectedApp) return;
  const tag = prompt('Source tag for full migration run:', `v1.2.0-zdp${(state.selectedApp.runs?.length || 0)}`);
  if (!tag) return;
  const run = await api(`/api/v1/apps/${state.selectedApp.app_id}/runs`, {
    method: 'POST',
    body: JSON.stringify({
      source_tag: tag,
      trigger_reason: tag.includes('zdp') ? 'ZERO_DAY_PATCH' : 'UPSTREAM_CHANGE',
      conversion_mode: 'FIXTURE',
    }),
  });
  await openRun(run.run_id);
});

document.getElementById('exportEvidenceBtn').addEventListener('click', async () => {
  const firstWithRun = state.apps.find(a => a.latest_run);
  if (!firstWithRun) return;
  await exportRunEvidence(firstWithRun.latest_run.run_id);
});

// New Repo / Start Run modal
const modal = document.getElementById('newRepoModal');
const modalErr = document.getElementById('modalError');
const closeModal = () => { modal.hidden = true; modalErr.hidden = true; };
document.getElementById('openNewRepoBtn').addEventListener('click', () => { modal.hidden = false; });
document.getElementById('closeModalBtn').addEventListener('click', closeModal);
document.getElementById('cancelModalBtn').addEventListener('click', closeModal);
document.getElementById('closeReportModalBtn').addEventListener('click', () => {
  document.getElementById('reportModal').hidden = true;
});
document.getElementById('reportModal').addEventListener('click', (ev) => {
  if (ev.target.id === 'reportModal') ev.target.hidden = true;
});
document.getElementById('downloadReportBtn').addEventListener('click', () => {
  if (!lastReportObj) return;
  const blob = new Blob([lastReportObj.content], { type: lastReportObj.content_type });
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = lastReportObj.key.split('/').pop() || 'report.txt';
  a.click();
});

document.getElementById('newRepoForm').addEventListener('submit', async (ev) => {
  ev.preventDefault();
  modalErr.hidden = true;
  const fd = new FormData(ev.target);
  const startNow = fd.get('start_run_now') === 'on';
  try {
    const payload = {
      app_id: fd.get('app_id').trim(),
      name: fd.get('name').trim(),
      repo_url: fd.get('repo_url').trim(),
      description: fd.get('description').trim(),
      owner_team: fd.get('owner_team').trim(),
      wave: fd.get('wave').trim(),
      language: fd.get('language'),
      framework: fd.get('framework').trim() || null,
      loc: fd.get('loc') ? Number(fd.get('loc')) : null,
      repo_size_kb: fd.get('repo_size_kb') ? Number(fd.get('repo_size_kb')) : null,
      is_read_only: fd.get('is_read_only') === 'on',
    };
    await api('/api/v1/apps', { method: 'POST', body: JSON.stringify(payload) });
    if (startNow) {
      await api(`/api/v1/apps/${payload.app_id}/runs`, {
        method: 'POST',
        body: JSON.stringify({ pre_freeze_tag: 'v1.0.0', source_tag: 'v1.0.0-freeze', trigger_reason: 'INITIAL', conversion_mode: 'FIXTURE' }),
      });
    }
    ev.target.reset();
    closeModal();
    await openRepo(payload.app_id);
  } catch (err) {
    modalErr.textContent = err.message;
    modalErr.hidden = false;
  }
});

loadDashboard().catch(err => console.error(err));
