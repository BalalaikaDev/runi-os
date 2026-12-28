(function () {
  'use strict';

  const API = '/api/gigs';
  const STAGES = {
    new: 'New', shortlist: 'Shortlist', contacted: 'Contacted', talking: 'Talking',
    won: 'Won', upkeep: 'Upkeep', lost: 'Lost', skipped: 'Skipped',
  };
  const SOURCES = {
    freelancer: 'Freelancer.com', arbeitnow: 'Arbeitnow', upwork: 'Upwork', fiverr: 'Fiverr',
    malt: 'Malt', freelancermap: 'freelancermap', linkedin: 'LinkedIn', email: 'Email',
    referral: 'Referral', manual: 'Other',
  };
  const LANGS = { en: 'English', de: 'German', fi: 'Finnish' };
  // Opened by hand: these sites restrict automated access.
  const SEARCHES = [
    ['Upwork', 'https://www.upwork.com/nx/search/jobs/?q=power%20bi&sort=recency'],
    ['freelancermap', 'https://www.freelancermap.de/projekte/microsoft-power-bi'],
    ['LinkedIn posts', 'https://www.linkedin.com/search/results/content/?keywords=%22power%20bi%22%20freelancer%20gesucht&sortBy=%22date_posted%22'],
  ];

  let root = null, stage = 'new', leads = [], selected = null, pollTimer = null;

  const $ = (sel) => root.querySelector(sel);
  const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) =>
    ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  const eur = (n) => `${Math.round(n || 0).toLocaleString('en-GB')} €`;
  const toast = (msg, type) => window.Shell?.toast?.(msg, type);
  const options = (map, current) => Object.entries(map).map(([k, v]) =>
    `<option value="${k}"${k === current ? ' selected' : ''}>${v}</option>`).join('');

  async function api(path, method = 'GET', body) {
    const r = await fetch(API + path, {
      method,
      headers: body ? { 'Content-Type': 'application/json' } : undefined,
      body: body ? JSON.stringify(body) : undefined,
    });
    const data = await r.json().catch(() => ({}));
    if (!r.ok) {
      const d = data.detail;
      throw new Error(Array.isArray(d) ? d.map((e) => e.msg).join('; ') : d || `HTTP ${r.status}`);
    }
    return data;
  }

  async function run(fn) {
    try { return await fn(); } catch (e) { toast(e.message, 'error'); return null; }
  }

  function age(iso) {
    const h = (Date.now() - new Date(iso).getTime()) / 36e5;
    if (!iso || Number.isNaN(h)) return '';
    return h < 1 ? 'just now' : h < 24 ? `${Math.floor(h)}h ago` : `${Math.floor(h / 24)}d ago`;
  }

  // ── Stats, stages, follow-ups ───────────────────────────────────────────
  async function loadStats() {
    const s = await run(() => api('/stats'));
    if (!s || !root) return;
    $('#gp-goal-text').textContent = `Monthly upkeep ${eur(s.monthly_eur)} of ${eur(s.goal_eur)}`;
    $('#gp-goal-fill').style.width = `${Math.min(100, s.goal_eur ? s.monthly_eur / s.goal_eur * 100 : 0)}%`;
    $('#gp-stages').innerHTML = Object.entries(STAGES).map(([k, label]) =>
      `<button class="gp-stage" data-stage="${k}" aria-pressed="${k === stage}">${label}
         <span>${s.stages[k]}</span></button>`).join('');
    const due = $('#gp-due');
    due.hidden = !s.due.length;
    due.innerHTML = s.due.length ? `<strong>Follow up today:</strong> ` + s.due.map((d) =>
      `<button class="gp-link" data-open="${esc(d.id)}">${esc(d.title)}</button>`).join('') : '';
  }

  // ── List ────────────────────────────────────────────────────────────────
  async function loadLeads() {
    clearTimeout(pollTimer);
    const d = await run(() => api(`/leads?stage=${stage}`));
    if (!root) return;
    if (!d) { $('#gp-list').innerHTML = '<p class="gp-empty">Could not load leads. Is shell-backend running?</p>'; return; }
    leads = d.leads;
    renderList(d.refreshing);
    if (d.refreshing) pollTimer = setTimeout(() => { loadLeads(); loadStats(); }, 3000);
  }

  function renderList(refreshing) {
    $('#gp-list').innerHTML = leads.map((l) => `
      <button class="gp-card" data-open="${esc(l.id)}" aria-current="${l.id === selected?.id}">
        <span class="gp-score ${l.score >= 60 ? 'is-high' : l.score >= 35 ? 'is-mid' : ''}">${l.score}</span>
        <span class="gp-card-main">
          <span class="gp-card-title">${esc(l.title)}</span>
          <span class="gp-meta">${[
            SOURCES[l.source] || l.source, l.budget_text,
            l.bids != null ? `${l.bids} bids` : '', l.language !== 'en' ? LANGS[l.language] : '',
            age(l.posted_at || l.created_at),
          ].filter(Boolean).map(esc).join(' · ')}</span>
        </span>
      </button>`).join('') || `<p class="gp-empty">${refreshing ? 'Fetching leads…' :
        stage === 'new' ? 'No new leads. Refresh the feeds, or add one you found.' :
        `Nothing in ${STAGES[stage]} yet.`}</p>`;
  }

  // ── Detail ──────────────────────────────────────────────────────────────
  function renderIntro() {
    $('#gp-detail').innerHTML = `
      <h3>Search by hand</h3>
      <p class="gp-dim">These sites restrict automated access. Open a search, then paste good postings with Add lead.</p>
      <p class="gp-row">${SEARCHES.map(([n, u]) =>
        `<a class="gp-btn" href="${esc(u)}" target="_blank" rel="noopener noreferrer">${n}</a>`).join('')}</p>`;
  }

  function renderDetail() {
    const l = selected;
    if (!l) return renderIntro();
    $('#gp-detail').innerHTML = `
      <h3>${esc(l.title)}</h3>
      <p class="gp-dim">${esc([SOURCES[l.source] || l.source, l.budget_text].filter(Boolean).join(' · '))}
        ${/^https?:\/\//.test(l.url || '') ? `<a href="${esc(l.url)}" target="_blank" rel="noopener noreferrer">Open posting</a>` : ''}</p>
      <ul class="gp-reasons">${l.reasons.map(([p, why]) =>
        `<li class="${p > 0 ? 'is-plus' : p < 0 ? 'is-minus' : ''}"><b>${p > 0 ? '+' : ''}${p}</b> ${esc(why)}</li>`).join('')}</ul>

      <div class="gp-fields">
        <label>Stage<select data-field="stage">${options(STAGES, l.stage)}</select></label>
        <label>Follow up<input type="date" data-field="follow_up" value="${esc(l.follow_up)}"></label>
        <label>One-time €<input type="number" min="0" data-field="value_eur" value="${l.value_eur ?? ''}"></label>
        <label>Monthly €<input type="number" min="0" data-field="monthly_eur" value="${l.monthly_eur ?? ''}"></label>
        <label class="gp-wide">Client<input type="text" data-field="contact" value="${esc(l.contact)}"></label>
        <label class="gp-wide">Notes<textarea rows="2" data-field="notes">${esc(l.notes)}</textarea></label>
      </div>

      <h4>Message</h4>
      <div class="gp-row">
        <select id="gp-kind" aria-label="Message type">${options({ proposal: 'Proposal', reply: 'Reply', followup: 'Follow-up', upkeep: 'Upkeep offer' },
          { talking: 'reply', contacted: 'followup', won: 'upkeep' }[l.stage] || 'proposal')}</select>
        <select id="gp-lang" aria-label="Language">${options(LANGS, l.language || 'en')}</select>
        <button class="gp-btn gp-btn--main" id="gp-draft">Write draft</button>
        <button class="gp-btn" id="gp-copy">Copy</button>
      </div>
      <textarea id="gp-draft-text" rows="9" data-field="draft" aria-label="Draft"
        placeholder="Write a draft, edit it, then send it yourself on the platform.">${esc(l.draft)}</textarea>

      <h4>Posting</h4>
      <div class="gp-posting">${esc(l.description) || 'No text saved.'}</div>
      <button class="gp-btn gp-btn--danger" id="gp-delete">Delete lead</button>`;
  }

  function renderForm() {
    selected = null;
    $('#gp-detail').innerHTML = `
      <h3>Add lead</h3>
      <form id="gp-form" class="gp-fields">
        <label class="gp-wide">Title<input name="title" required maxlength="300"></label>
        <label class="gp-wide">Posting or message<textarea name="description" rows="9"></textarea></label>
        <label class="gp-wide">Link<input name="url" type="url" placeholder="https://"></label>
        <label>Where<select name="source">${options(SOURCES, 'upwork')}</select></label>
        <label>Client<input name="contact"></label>
        <label>Budget €<input name="budget_eur" type="number" min="0"></label>
        <label>Budget type<select name="budget_type">${options({ fixed: 'Fixed', hourly: 'Per hour' }, 'fixed')}</select></label>
        <div class="gp-wide gp-row">
          <button class="gp-btn gp-btn--main">Save lead</button>
          <button type="button" class="gp-btn" id="gp-cancel">Cancel</button>
        </div>
      </form>`;
    $('#gp-form input[name=title]').focus();
  }

  async function open(id) {
    const lead = await run(() => api(`/leads/${encodeURIComponent(id)}`));
    if (!lead || !root) return;
    selected = lead;
    renderDetail();
    root.querySelectorAll('.gp-card').forEach((c) => c.setAttribute('aria-current', String(c.dataset.open === id)));
  }

  async function save(field, raw) {
    const id = selected.id;
    const numeric = field === 'value_eur' || field === 'monthly_eur';
    const value = raw === '' && (numeric || field === 'follow_up') ? null : numeric ? Number(raw) : raw;
    const lead = await run(() => api(`/leads/${id}`, 'PATCH', { [field]: value }));
    if (!lead || !root) return;
    if (selected?.id === id) {
      selected = lead;
      if (field === 'stage') renderDetail();
    }
    if (field === 'stage') loadLeads();
    if (field !== 'notes' && field !== 'draft' && field !== 'contact') loadStats();
  }

  async function writeDraft(btn) {
    const id = selected.id;
    btn.disabled = true; btn.textContent = 'Writing…';
    const d = await run(() => api(`/leads/${id}/draft`, 'POST', { kind: $('#gp-kind').value, language: $('#gp-lang').value }));
    btn.disabled = false; btn.textContent = 'Write draft';
    if (d && selected?.id === id) { selected.draft = d.draft; $('#gp-draft-text').value = d.draft; }
  }

  async function refresh() {
    if (!root) return;
    const btn = $('#gp-refresh');
    btn.disabled = true; btn.textContent = 'Refreshing…';
    const d = await run(() => api('/refresh', 'POST'));
    if (!root) return;
    btn.disabled = false; btn.textContent = 'Refresh feeds';
    if (d) toast(d.errors.length ? `${d.added} new. Failed: ${d.errors.join(', ')}` : `${d.added} new leads`, d.errors.length ? 'error' : 'success');
    loadLeads(); loadStats();
  }

  // ── Events ──────────────────────────────────────────────────────────────
  async function onClick(e) {
    const t = e.target.closest('button');
    if (!t) return;
    if (t.dataset.open) return open(t.dataset.open);
    if (t.dataset.stage) {
      stage = t.dataset.stage; selected = null;
      renderIntro(); loadLeads(); loadStats();
      return;
    }
    if (t.id === 'gp-refresh') return refresh();
    if (t.id === 'gp-add') return renderForm();
    if (t.id === 'gp-cancel') return renderIntro();
    if (t.id === 'gp-draft') return writeDraft(t);
    if (t.id === 'gp-copy') {
      return run(async () => { await navigator.clipboard.writeText($('#gp-draft-text').value); toast('Copied', 'success'); });
    }
    if (t.id === 'gp-delete' && confirm('Delete this lead and its notes?')) {
      if (await run(() => api(`/leads/${selected.id}`, 'DELETE'))) {
        selected = null; renderIntro(); loadLeads(); loadStats();
      }
    }
  }

  async function onSubmit(e) {
    e.preventDefault();
    const f = Object.fromEntries(new FormData(e.target));
    f.budget_eur = f.budget_eur === '' ? null : Number(f.budget_eur);
    const d = await run(() => api('/leads', 'POST', f));
    if (!d) return;
    toast(d.created ? 'Lead saved' : 'Already in your pipeline', 'success');
    stage = d.lead.stage;
    await loadLeads(); loadStats(); open(d.lead.id);
  }

  window.GigsView = {
    async mount(el) {
      root = el;
      root.innerHTML = await (await fetch('/modules/gigs/view.html')).text();
      root.addEventListener('click', onClick);
      root.addEventListener('submit', onSubmit);
      root.addEventListener('change', onChange);
      renderIntro();
      await Promise.all([loadLeads(), loadStats()]);
    },
    unmount() {
      clearTimeout(pollTimer);
      root?.removeEventListener('click', onClick);
      root?.removeEventListener('submit', onSubmit);
      root?.removeEventListener('change', onChange);
      root = null; selected = null; stage = 'new';
    },
    refresh,
  };

  function onChange(e) {
    if (selected && e.target.dataset.field) save(e.target.dataset.field, e.target.value);
  }
})();
