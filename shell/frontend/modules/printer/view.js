window.PrinterView = (() => {
  'use strict';
  const API = '/api/printer';
  let root = null, timer = null, lastSlice = null;

  const $ = (id) => root.querySelector('#' + id);
  const esc = (s) => String(s ?? '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');

  async function call(path, opts = {}) {
    const r = await fetch(API + path, opts);
    let body = null;
    try { body = await r.json(); } catch (_) { /* empty */ }
    if (!r.ok) throw new Error((body && body.detail) || r.statusText);
    return body;
  }
  const post = (path, json) => call(path, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(json || {}) });

  function fmtSecs(s) {
    if (s == null) return '—';
    const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60);
    return h ? `${h}h ${m}m` : `${m}m`;
  }

  async function refreshStatus() {
    const st = await call('/status').catch((e) => ({ online: false, reason: e.message }));
    const stateEl = $('prn-state');
    if (!st.online) {
      stateEl.textContent = 'offline'; stateEl.className = 'prn-state prn-state--off';
      $('prn-status').innerHTML = `<div class="prn-muted">${esc(st.reason)}</div>`;
      $('prn-progress-wrap').hidden = true;
      return;
    }
    const p = st.printer || {}, j = st.job, jd = st.job_detail || {};
    stateEl.textContent = p.state || '?';
    stateEl.className = 'prn-state prn-state--' + String(p.state || '').toLowerCase();
    $('prn-status').innerHTML = `
      <div>Nozzle <b>${esc(p.temp_nozzle)}°</b> / ${esc(p.target_nozzle)}° · Bed <b>${esc(p.temp_bed)}°</b> / ${esc(p.target_bed)}° · Z ${esc(p.axis_z)} mm</div>
      ${j ? `<div>Job: <b>${esc((jd.file && (jd.file.display_name || jd.file.name)) || '#' + j.id)}</b> — ${esc(Math.round(j.progress || 0))}% · ${fmtSecs(j.time_remaining)} left</div>` : '<div class="prn-muted">No active job</div>'}`;
    $('prn-progress-wrap').hidden = !j;
    if (j) $('prn-progress').style.width = (j.progress || 0) + '%';
  }

  async function refreshFiles() {
    try {
      const f = await call('/files');
      const kids = (f.children || []).filter((c) => /\.b?gcode$/i.test(c.name || ''));
      $('prn-files').innerHTML = kids.length ? kids.map((c) => `
        <div class="prn-file"><span>${esc(c.display_name || c.name)}</span>
          <button class="prn-btn prn-btn--sm" data-print="${esc(c.name)}">▶ Print</button></div>`).join('')
        : '<div class="prn-muted">No gcode files</div>';
    } catch (e) { $('prn-files').innerHTML = `<div class="prn-muted">${esc(e.message)}</div>`; }
  }

  async function loadPresets() {
    const prof = await call('/profile').catch(() => ({}));
    $('prn-profile').textContent = JSON.stringify(prof, null, 2);
    const d = prof.defaults || {};
    const fill = async (sel, kind, def) => {
      try {
        const r = await call(`/presets?kind=${kind}`);
        $(sel).innerHTML = r.presets.map((n) => `<option ${n === def ? 'selected' : ''}>${esc(n)}</option>`).join('');
      } catch (e) { $(sel).innerHTML = `<option>${esc(def || '')}</option>`; }
    };
    await Promise.all([fill('prn-print', 'print', d.print_preset), fill('prn-filament', 'filament', d.filament_preset)]);
    const macros = await call('/macros').catch(() => ({}));
    $('prn-macros').innerHTML = Object.keys(macros).map((m) => `<button class="prn-btn prn-btn--sm" data-macro="${esc(m)}">${esc(m)}</button>`).join('');
  }

  async function loadConfig() {
    const c = await call('/config').catch(() => ({}));
    $('prn-host').value = c.host || '';
    $('prn-user').value = c.user || 'maker';
    if (!c.configured) $('prn-cfg').hidden = false;
  }

  async function doSlice() {
    const f = $('prn-model').files[0];
    const out = $('prn-slice-out');
    if (!f) { out.textContent = 'Pick a model file first.'; return; }
    const fd = new FormData();
    fd.append('file', f);
    fd.append('print_preset', $('prn-print').value);
    fd.append('filament_preset', $('prn-filament').value);
    fd.append('overrides', $('prn-ov').value.trim() || '{}');
    if ($('prn-scale').value.trim()) fd.append('scale', $('prn-scale').value.trim());
    fd.append('rotate', $('prn-rot').value || '0');
    fd.append('copies', $('prn-copies').value || '1');
    out.textContent = 'Slicing…';
    try {
      const r = await call('/slice', { method: 'POST', body: fd });
      lastSlice = r;
      const m = r.meta || {};
      out.innerHTML = `
        <div><b>${esc(r.filename)}</b> — ${esc(m.print_time)} · ${esc(m.filament_g)} g · ${esc((Number(m.filament_mm) / 1000).toFixed(2))} m</div>
        <div class="prn-muted">${esc(r.presets.print)} · ${esc(r.presets.filament)} · model ${esc((r.model.size_mm || []).join(' × '))} mm</div>
        ${(r.warnings || []).length ? `<div class="prn-warn">${r.warnings.map(esc).join('<br>')}</div>` : ''}
        <div class="prn-row">
          <button class="prn-btn" id="prn-upload">⬆ Upload only</button>
          <button class="prn-btn prn-btn--primary" id="prn-print-now">🖨 Upload &amp; print</button>
        </div>`;
      $('prn-upload').onclick = () => sendSlice(false);
      $('prn-print-now').onclick = () => sendSlice(true);
    } catch (e) { out.innerHTML = `<div class="prn-warn">${esc(e.message)}</div>`; }
  }

  async function sendSlice(printAfter) {
    if (!lastSlice) return;
    if (printAfter && !confirm(`Start printing ${lastSlice.filename}? Make sure the bed is clear.`)) return;
    try {
      await post('/print', { slice_id: lastSlice.id, print_after: printAfter });
      await Promise.all([refreshStatus(), refreshFiles()]);
    } catch (e) { alert(e.message); }
  }

  function bind() {
    $('prn-refresh').onclick = () => { refreshStatus(); refreshFiles(); };
    $('prn-cfg-btn').onclick = () => { $('prn-cfg').hidden = !$('prn-cfg').hidden; };
    $('prn-cfg-save').onclick = async () => {
      const body = { host: $('prn-host').value.trim(), user: $('prn-user').value.trim() || 'maker' };
      if ($('prn-pass').value) body.password = $('prn-pass').value;
      if ($('prn-key').value) body.api_key = $('prn-key').value;
      await post('/config', body).catch((e) => alert(e.message));
      $('prn-pass').value = ''; $('prn-key').value = '';
      refreshStatus(); refreshFiles();
    };
    $('prn-slice').onclick = doSlice;
    root.addEventListener('click', async (ev) => {
      const t = ev.target.closest('button');
      if (!t) return;
      try {
        if (t.dataset.job) {
          if (t.dataset.job === 'stop' && !confirm('Stop the current print?')) return;
          await post('/job/' + t.dataset.job);
        } else if (t.dataset.macro) {
          await post('/gcode', { macro: t.dataset.macro });
        } else if (t.dataset.print) {
          if (!confirm(`Print ${t.dataset.print}? Make sure the bed is clear.`)) return;
          await post('/print', { filename: t.dataset.print });
        } else return;
        setTimeout(refreshStatus, 800);
      } catch (e) { alert(e.message); }
    });
  }

  async function mount(el) {
    root = el;
    root.innerHTML = await (await fetch('/modules/printer/view.html')).text();
    bind();
    await loadConfig();
    refreshStatus(); refreshFiles(); loadPresets();
    timer = setInterval(refreshStatus, 5000);
  }

  function unmount() {
    clearInterval(timer); timer = null; root = null;
  }

  return { mount, unmount };
})();
