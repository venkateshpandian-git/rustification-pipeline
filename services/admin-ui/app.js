const state = {
  apps: [],
  runs: [],
  selectedRunId: null,
  exec: null,
};

function badge(text) {
  const t = String(text || 'PENDING').toUpperCase();
  let cls = 'badge-gray';
  if (['PASS', 'FROZEN', 'VALIDATED', 'GO', 'COMPLETED', 'PROMOTED', 'VERIFIED', 'TRUE'].includes(t)) cls = 'badge-green';
  else if (['NEEDS_REVIEW', 'EXCEPTION_ONLY', 'CANARY', 'PAUSED', 'ROLLING_OUT', 'SHADOWING', 'VALIDATING'].includes(t)) cls = 'badge-amber';
  else if (['FAIL', 'ERROR', 'DRIFT_DETECTED', 'NO_GO', 'ROLLED_BACK', 'FAILED', 'UNFROZEN', 'FALSE'].includes(t)) cls = 'badge-red';
  else if (['STAGING', 'RUSTIFYING', 'RUNNING'].includes(t)) cls = 'badge-blue';
  return `<span class="badge ${cls}">${t}</span>`;
}

async function api(url, opts = {}) {
  const res = await fetch(url, { headers: { 'Content-Type': 'application/json' }, ...opts });
  const data = await res.json();
  if (!res.ok) throw new Error(data.error || res.statusText);
  return data;
}

function barHtml(label, value, max, color = '#2563eb') {
  const pct = max > 0 ? Math.max(2, Math.round((value / max) * 100)) : 0;
  return `<div class="bar-row">
    <div class="bar-label"><span>${label}</span><strong>${value}</strong></div>
    <div class="bar-track"><div class="bar-fill" style="width:${pct}%;background:${color}"></div></div>
  </div>`;
}

async function loadAll() {
  const [exec, appsRes, auditRes] = await Promise.all([
    api('/api/v1/reports/executive'),
    api('/api/v1/apps'),
    api('/api/v1/audit'),
  ]);
  state.exec = exec;
  state.apps = appsRes.apps || [];
  renderExecutive(exec);
  renderApps(state.apps);
  renderAudit(auditRes.events || []);

  // Collect runs from each app detail
  const details = await Promise.all(state.apps.map(a => api(`/api/v1/apps/${a.app_id}`)));
  state.runs = details.flatMap(d => (d.runs || []).map(r => ({ ...r, app_name: d.name })));
  if (!state.selectedRunId && state.runs.length > 0) state.selectedRunId = state.runs[0].run_id;
  renderRunPicker();
  if (state.selectedRunId) await renderSelectedRun(state.selectedRunId);
}

function renderExecutive(e) {
  document.getElementById('execKpis').innerHTML = `
    <div class="kpi"><div class="label">Onboarded Apps</div><div class="value">${e.total_apps}</div></div>
    <div class="kpi"><div class="label">Total Full Runs</div><div class="value">${e.total_runs}</div></div>
    <div class="kpi"><div class="label">Re-Migrations (ZDP)</div><div class="value">${e.remigrations}</div></div>
    <div class="kpi"><div class="label">Gates Passed</div><div class="value" style="color:#059669">${e.gate_counts.PASS}</div></div>
  `;
  const stageMax = Math.max(1, ...Object.values(e.by_stage || {}));
  document.getElementById('stageFunnel').innerHTML =
    Object.entries(e.by_stage || {}).map(([k, v]) => barHtml(k, v, stageMax, '#2563eb')).join('') || '<p class="hint">No apps onboarded yet.</p>';
  const langFreeze = [
    ...Object.entries(e.by_language || {}).map(([k, v]) => barHtml(`Language: ${k}`, v, e.total_apps || 1, '#6d28d9')),
    ...Object.entries(e.by_freeze_state || {}).map(([k, v]) => barHtml(`Freeze: ${k}`, v, e.total_apps || 1, k === 'FROZEN' ? '#059669' : '#d97706')),
  ].join('');
  document.getElementById('langFreeze').innerHTML = langFreeze || '<p class="hint">No data yet.</p>';
}

function renderApps(apps) {
  const tbody = document.querySelector('#appsTable tbody');
  tbody.innerHTML = apps.map(a => {
    const lr = a.latest_run;
    return `<tr>
      <td><strong>${a.name}</strong><div class="mono">${a.app_id}</div></td>
      <td>${a.owner_team}<div class="hint">${a.wave}</div></td>
      <td>${a.language}<div class="hint">${a.framework || ''} • ${a.runtime_version || ''}</div></td>
      <td>${a.loc || '—'} LOC<div class="hint">${a.dependency_count || 0} deps</div></td>
      <td>${badge(a.is_reachable)}</td>
      <td>${badge(a.freeze_state)}<div class="hint">read_only: ${a.is_read_only}</div></td>
      <td>${lr ? `<span class="mono">${lr.source_tag}</span><div class="hint">Attempt #${lr.attempt_number} • ${lr.overall_stage}</div>` : '—'}</td>
      <td>
        <button class="btn" onclick="checkFreeze('${a.app_id}')">Check Freeze</button>
        <button class="btn btn-primary" onclick="startFullRun('${a.app_id}')">Full Re-Run</button>
      </td>
    </tr>`;
  }).join('');
}

function renderRunPicker() {
  const sel = document.getElementById('runPicker');
  sel.innerHTML = state.runs.map(r =>
    `<option value="${r.run_id}" ${r.run_id === state.selectedRunId ? 'selected' : ''}>${r.app_id} — Attempt #${r.attempt_number} (${r.source_tag}) [${r.overall_stage}]</option>`
  ).join('');
  sel.onchange = async () => {
    state.selectedRunId = sel.value;
    await renderSelectedRun(state.selectedRunId);
  };
}

async function renderSelectedRun(runId) {
  const run = await api(`/api/v1/runs/${runId}`);
  document.getElementById('runMeta').innerHTML = `
    <span><strong>Stage:</strong> ${badge(run.overall_stage)}</span>
    <span><strong>Conversion:</strong> ${badge(run.conversion_status)}</span>
    <span><strong>Gate:</strong> ${badge(run.gate_status)}</span>
    <span><strong>Tag:</strong> <span class="mono">${run.source_tag} → ${run.target_tag || '—'}</span></span>
    <span><strong>SHA:</strong> <span class="mono">${run.source_commit_sha}</span></span>
  `;
  document.querySelector('#jobsTable tbody').innerHTML = (run.jobs || []).map(j => `
    <tr>
      <td class="mono">${j.job_type}</td>
      <td>${badge(j.status)}</td>
      <td>${j.is_required ? 'Yes' : 'Optional'}</td>
      <td class="mono">${JSON.stringify(j.summary_json)}</td>
      <td class="mono">${j.report_s3_uri || '—'}</td>
    </tr>
  `).join('');

  // Staging view
  const art = run.artifact;
  document.getElementById('stagingBody').innerHTML = art ? `
    <div class="meta-bar">
      <span><strong>Digest:</strong> <span class="mono">${art.image_digest}</span></span>
      <span><strong>Signed:</strong> ${badge(art.signed)}</span>
      <span><strong>Staging:</strong> ${badge(art.staging_status)}</span>
      <span><strong>Decision:</strong> ${badge(art.readiness_decision)}</span>
    </div>
    ${barHtml('Legacy Image (MB — with runtime)', art.legacy_image_mb || 0, Math.max(art.legacy_image_mb || 1, 250), '#64748b')}
    ${barHtml('Rust Image (MB — static, no runtime)', art.rust_image_mb || 0, Math.max(art.legacy_image_mb || 1, 250), '#059669')}
    <div class="weight-controls">
      <button class="btn btn-success" onclick="decideReadiness('${run.run_id}', 'GO')">Approve GO</button>
      <button class="btn btn-danger" onclick="decideReadiness('${run.run_id}', 'NO_GO')">Mark NO-GO</button>
    </div>
  ` : '<p class="hint">Artifact not yet published for this run.</p>';

  // Rollout view
  const ro = run.rollout;
  document.getElementById('rolloutBody').innerHTML = `
    <div class="meta-bar">
      <span><strong>Status:</strong> ${badge(ro ? ro.status : 'SHADOWING')}</span>
      <span><strong>Legacy Weight:</strong> ${ro ? ro.legacy_weight : 100}%</span>
      <span><strong>Rust Weight:</strong> ${ro ? ro.rust_weight : 0}%</span>
      <span><strong>Error Rate:</strong> ${ro && ro.error_rate_pct != null ? ro.error_rate_pct + '%' : '—'}</span>
      <span><strong>Rust p95:</strong> ${ro && ro.p95_latency_ms != null ? ro.p95_latency_ms + ' ms' : '—'}</span>
      <span><strong>Parity Diff:</strong> ${ro && ro.parity_diff_pct != null ? ro.parity_diff_pct + '%' : '—'}</span>
    </div>
    ${ro && ro.rollback_reason ? `<p style="color:#991b1b;font-size:13px"><strong>${ro.rollback_reason}</strong></p>` : ''}
    ${barHtml('Rust Canary Traffic Share (%)', ro ? ro.rust_weight : 0, 100, '#059669')}
    <div class="weight-controls">
      ${[0, 1, 10, 70, 100].map(w => `<button class="btn ${w === 100 ? 'btn-success' : 'btn-secondary'}" onclick="setWeight('${run.run_id}', ${w})">${w === 0 ? '0% Shadow' : w + '% Rust'}</button>`).join('')}
      <button class="btn btn-danger" onclick="setWeight('${run.run_id}', 0, true)">Emergency Rollback (0%)</button>
    </div>
  `;
}

function renderAudit(events) {
  document.querySelector('#auditTable tbody').innerHTML = events.map(ev => `
    <tr>
      <td class="mono">${ev.created_at}</td>
      <td>${badge(ev.event_type)}</td>
      <td class="mono">${ev.app_id || '—'}</td>
      <td class="mono">${ev.run_id ? ev.run_id.slice(0, 8) : '—'}</td>
      <td>${ev.actor}</td>
      <td class="mono">${ev.payload_json}</td>
    </tr>
  `).join('');
}

window.checkFreeze = async (appId) => {
  await api(`/api/v1/apps/${appId}/freeze-check`, { method: 'POST', body: '{}' });
  await loadAll();
};
window.startFullRun = async (appId) => {
  const tag = prompt('Source tag for full re-run (e.g. v1.2.0-zdp1):', 'v1.2.0-zdp1');
  if (!tag) return;
  const run = await api(`/api/v1/apps/${appId}/runs`, {
    method: 'POST',
    body: JSON.stringify({ source_tag: tag, trigger_reason: tag.includes('zdp') ? 'ZERO_DAY_PATCH' : 'UPSTREAM_CHANGE', conversion_mode: 'FIXTURE' }),
  });
  state.selectedRunId = run.run_id;
  await loadAll();
};
window.decideReadiness = async (runId, decision) => {
  await api(`/api/v1/runs/${runId}/readiness`, { method: 'POST', body: JSON.stringify({ decision, approved_by: 'admin-ui' }) });
  await loadAll();
};
window.setWeight = async (runId, rustWeight, isRollback = false) => {
  await api(`/api/v1/runs/${runId}/rollout/weight`, { method: 'POST', body: JSON.stringify({ rust_weight: rustWeight, is_rollback: isRollback }) });
  await loadAll();
};

document.querySelectorAll('.tab').forEach(btn => {
  btn.addEventListener('click', () => {
    document.querySelectorAll('.tab, .view').forEach(el => el.classList.remove('active'));
    btn.classList.add('active');
    document.getElementById(`view-${btn.dataset.view}`).classList.add('active');
  });
});
document.getElementById('refreshBtn').addEventListener('click', loadAll);
document.getElementById('exportEvidenceBtn').addEventListener('click', async () => {
  if (!state.selectedRunId) return;
  const bundle = await api(`/api/v1/runs/${state.selectedRunId}/evidence-bundle`);
  const blob = new Blob([JSON.stringify(bundle, null, 2)], { type: 'application/json' });
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = `evidence-${state.selectedRunId.slice(0, 8)}.json`;
  a.click();
});

loadAll().catch(err => console.error(err));
