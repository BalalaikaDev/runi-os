/* ─────────────────────────────────────────────────────────────────────────
 * Graph Doctor module — mount / unmount.
 *
 * Exposes DoctorView.mount(root) and DoctorView.unmount().
 *
 * Features:
 *  • Run the read-only graph checks (GET /api/doctor/run)
 *  • One card per check: severity, count, why it matters, sample rows
 *  • Twin groups (one thing stored as several nodes) shown as node chips
 *  • Copy a check's Cypher with parameters filled in, for Neo4j Browser
 *  • Id migration: show the plan (GET /api/doctor/identity/plan) and, after
 *    typing MIGRATE, apply it (POST /api/doctor/identity/apply — this writes)
 * ─────────────────────────────────────────────────────────────────────── */

window.DoctorView = (function () {
    'use strict';

    const state = {
        result:   null,    // last /run response
        running:  false,
        hidePass: false,
        open:     {},      // check id -> expanded?
        view:     'checks', // 'checks' | 'plan' (the id migration)
        plan:     null,    // last /identity/plan response
        applied:  null,    // last /identity/apply response
    };

    const STATUS_LABEL = { found: 'found', pass: 'ok', info: 'info', error: 'error' };

    // ── Data loading ───────────────────────────────────────────────────
    async function run() {
        if (state.running) return;
        state.running = true;
        state.view = 'checks';

        const btn = document.getElementById('doctor-run-btn');
        if (btn) { btn.disabled = true; btn.textContent = '⏳ Checking…'; }
        showRunning();

        try {
            state.result = await Shell.api('/api/doctor/run');
            // Open what needs attention, keep the rest folded
            state.open = {};
            for (const c of state.result.checks || []) {
                if (c.status === 'found' && c.severity === 'high') state.open[c.id] = true;
            }
            render();
        } catch (e) {
            showError('Checks failed: ' + e.message);
            Shell.toast('Graph Doctor failed: ' + e.message, 'error');
        } finally {
            state.running = false;
            if (btn) { btn.disabled = false; btn.textContent = '▶ Run checks'; }
        }
    }

    // ── Rendering ──────────────────────────────────────────────────────
    function render() {
        const res  = state.result;
        const body = document.getElementById('doctor-body');
        if (!res || !body) return;

        const ranAt = document.getElementById('doctor-ran-at');
        if (ranAt) ranAt.textContent = res.ran_at
            ? 'ran ' + new Date(res.ran_at).toLocaleTimeString()
            : '';

        renderSummary(res.summary || {});

        const checks = (res.checks || []).filter(c => !(state.hidePass && c.status === 'pass'));
        if (!checks.length) {
            body.innerHTML = `<div class="doctor-placeholder">
                <div class="doctor-placeholder-icon">✓</div>
                <div>Every check passed.</div></div>`;
            return;
        }
        body.innerHTML = checks.map(renderCard).join('');

        body.querySelectorAll('.doctor-card-head').forEach(el => {
            el.addEventListener('click', () => {
                const id = el.parentElement.dataset.id;
                state.open[id] = !state.open[id];
                el.parentElement.classList.toggle('open', state.open[id]);
            });
        });
        body.querySelectorAll('[data-copy]').forEach(btn => {
            btn.addEventListener('click', (e) => {
                e.stopPropagation();
                copyCypher(btn.dataset.copy);
            });
        });
    }

    function renderSummary(s) {
        const bar = document.getElementById('doctor-summary');
        if (!bar) return;
        const sev = s.found_by_severity || {};
        const pill = (cls, txt) => `<span class="doctor-pill ${cls}">${escapeHtml(txt)}</span>`;
        bar.classList.remove('hidden');
        bar.innerHTML = [
            sev.high   ? pill('sev-high',   `${sev.high} high`)     : '',
            sev.medium ? pill('sev-medium', `${sev.medium} medium`) : '',
            sev.low    ? pill('sev-low',    `${sev.low} low`)       : '',
            pill('st-pass', `${s.pass || 0} ok`),
            s.error    ? pill('st-error',   `${s.error} could not run`) : '',
            pill('', `${s.info || 0} info`),
        ].join('');
    }

    function renderCard(c) {
        const count = c.status === 'error' ? '!' : (c.n ?? '—');
        const open  = state.open[c.id] ? 'open' : '';
        return `<div class="doctor-card sev-${escapeHtml(c.severity)} st-${escapeHtml(c.status)} ${open}"
                     data-id="${escapeHtml(c.id)}">
            <div class="doctor-card-head">
                <span class="doctor-count">${escapeHtml(count)}</span>
                <span class="doctor-card-title">${escapeHtml(c.title)}</span>
                <span class="doctor-tag sev">${escapeHtml(c.severity)}</span>
                <span class="doctor-tag st">${escapeHtml(STATUS_LABEL[c.status] || c.status)}</span>
            </div>
            <div class="doctor-card-body">
                <p class="doctor-why">${escapeHtml(c.why)}</p>
                ${c.fix ? `<p class="doctor-fix"><strong>What to do:</strong> ${escapeHtml(c.fix)}</p>` : ''}
                ${c.error ? `<p class="doctor-error">${escapeHtml(c.error)}</p>` : ''}
                ${renderExtras(c)}
                ${c.kind === 'twins' ? renderTwins(c.rows || []) : renderTable(c.rows || [])}
                <div class="doctor-card-foot">
                    ${rowsNote(c)}
                    <span style="flex:1"></span>
                    <span class="doctor-dim">${escapeHtml(c.ms ?? '?')} ms</span>
                    ${c.cypher ? `<button class="doctor-btn" data-copy="${escapeHtml(c.id)}"
                        title="Copy this check's Cypher with values filled in">⧉ Cypher</button>` : ''}
                </div>
            </div>
        </div>`;
    }

    function rowsNote(c) {
        const shown = (c.rows || []).length;
        if (!shown || c.n == null) return '';
        // Grouped checks show fewer rows than the count on purpose (rows are groups)
        return `<span class="doctor-dim">${shown} row${shown === 1 ? '' : 's'} shown</span>`;
    }

    function renderExtras(c) {
        const parts = [];
        const tally = (title, obj) => {
            const keys = Object.keys(obj || {});
            if (!keys.length) return;
            parts.push(`<span class="doctor-dim">${escapeHtml(title)}:</span> ` + keys
                .sort((a, b) => obj[b] - obj[a])
                .map(k => `<span class="doctor-chip">${escapeHtml(k)} ${escapeHtml(obj[k])}</span>`)
                .join(' '));
        };
        tally('by kind', c.by_family);
        tally('why they differ', c.by_reason);
        if ((c.truncated_families || []).length) {
            parts.push(`<span class="doctor-error">scan capped for: ${
                escapeHtml(c.truncated_families.join(', '))} (more twins may exist)</span>`);
        }
        return parts.length ? `<div class="doctor-extras">${parts.join('<br>')}</div>` : '';
    }

    function renderTwins(groups) {
        if (!groups.length) return '';
        return `<div class="doctor-twins">` + groups.map(g => `
            <div class="doctor-twin">
                <span class="doctor-chip family">${escapeHtml(g.family)}</span>
                ${(g.members || []).map(m => `
                    <span class="doctor-node" title="${escapeHtml(
                        (m.sources || []).length ? 'sources: ' + m.sources.join(', ') : 'no source recorded')}">
                        <span class="doctor-node-label">${escapeHtml(m.label)}</span>
                        <span class="doctor-node-id">${escapeHtml(m.id)}</span>
                        ${m.text && m.text !== m.id
                            ? `<span class="doctor-node-text">${escapeHtml(m.text)}</span>` : ''}
                    </span>`).join('')}
                ${(g.reasons || []).map(r =>
                    `<span class="doctor-chip reason">${escapeHtml(r)}</span>`).join('')}
            </div>`).join('') + `</div>`;
    }

    function renderTable(rows) {
        if (!rows.length) return '';
        const cols = [];
        for (const r of rows) for (const k of Object.keys(r)) if (!cols.includes(k)) cols.push(k);
        return `<div class="doctor-table-wrap"><table class="doctor-table">
            <thead><tr>${cols.map(k => `<th>${escapeHtml(k)}</th>`).join('')}</tr></thead>
            <tbody>${rows.map(r => `<tr>${cols.map(k =>
                `<td>${escapeHtml(cell(r[k]))}</td>`).join('')}</tr>`).join('')}</tbody>
        </table></div>`;
    }

    function cell(v) {
        if (v == null) return '';
        if (Array.isArray(v)) return v.map(cell).join(' · ');
        if (typeof v === 'object') return JSON.stringify(v);
        return String(v);
    }

    // ── Id migration (plan is read-only; apply writes) ─────────────────
    async function loadPlan() {
        if (state.running) return;
        state.running = true;
        state.view = 'plan';
        showRunning('Working out the plan…');
        try {
            state.plan = await Shell.api('/api/doctor/identity/plan?limit=200');
            state.applied = null;
            renderPlan();
        } catch (e) {
            showError('Could not build the plan: ' + e.message);
        } finally {
            state.running = false;
        }
    }

    function renderPlan() {
        const p    = state.plan;
        const body = document.getElementById('doctor-body');
        if (!p || !body) return;
        document.getElementById('doctor-summary')?.classList.add('hidden');

        const s     = p.summary || {};
        const todo  = (s.merge || 0) + (s.rekey || 0);
        const pill  = (cls, txt) => `<span class="doctor-pill ${cls}">${escapeHtml(txt)}</span>`;
        const shown = (p.actions || []).length;
        const capped = (p.truncated_families || []).length;

        body.innerHTML = `
            <div class="doctor-card doctor-plan open st-${todo ? 'found sev-high' : 'pass'}">
                <div class="doctor-card-body">
                    <p class="doctor-why"><strong>Domain / IP id migration.</strong>
                    Every domain and IP becomes one node under one id
                    (<code>domain_…</code> / <code>ip_…</code>, the recipe most crawlers already use);
                    <code>IPAddress</code> becomes <code>IP</code>. People and companies are not touched.
                    This page only shows the plan.</p>
                    <div class="doctor-extras">
                        ${pill(s.merge ? 'sev-high' : '', `${s.merge || 0} to merge`)}
                        ${pill(s.rekey ? 'sev-medium' : '', `${s.rekey || 0} to re-key`)}
                        ${pill('', `${s.nodes_absorbed || 0} nodes folded away`)}
                        ${pill('st-pass', `${s.already_ok || 0} already fine`)}
                        ${pill(s.unresolved ? 'sev-low' : '', `${s.unresolved || 0} left alone`)}
                    </div>
                    ${capped ? `<p class="doctor-error">Scan capped for: ${
                        escapeHtml(p.truncated_families.join(', '))}. The plan is incomplete and can't be applied.</p>` : ''}
                    ${renderApplied()}
                    ${todo && !capped && !state.applied ? `
                    <div class="doctor-apply">
                        <p class="doctor-fix"><strong>Applying changes the graph and can't be undone here.</strong>
                        Take a Neo4j dump first. Each merge moves the edges onto one node, deletes the
                        others and keeps their old ids in <code>former_ids</code>.</p>
                        <input id="doctor-apply-confirm" class="doctor-input" placeholder="type MIGRATE"
                               autocomplete="off" spellcheck="false">
                        <button id="doctor-apply-btn" class="doctor-btn" disabled>Apply ${todo} change${todo === 1 ? '' : 's'}</button>
                        <span class="doctor-dim">plan ${escapeHtml(p.fingerprint)}</span>
                    </div>` : ''}
                </div>
            </div>
            ${shown ? `<div class="doctor-twins">${p.actions.map(renderAction).join('')}</div>` : ''}
            ${shown < todo ? `<p class="doctor-dim">${shown} of ${todo} changes shown.</p>` : ''}
            ${(p.unresolved || []).length ? `
                <p class="doctor-why" style="margin-top:1rem;font-size:0.82rem"><strong>Left alone</strong>: nothing on these
                nodes says for certain which domain or IP they are.</p>
                ${renderTable(p.unresolved.map(u => ({ id: u.id, labels: u.labels })))}` : ''}`;

        const input = document.getElementById('doctor-apply-confirm');
        const btn   = document.getElementById('doctor-apply-btn');
        if (input && btn) {
            input.addEventListener('input', () => { btn.disabled = input.value.trim() !== 'MIGRATE'; });
            btn.addEventListener('click', () => applyPlan());
        }
    }

    function renderAction(a) {
        const node = (id, cls) => `<span class="doctor-node ${cls}"><span class="doctor-node-id">${escapeHtml(id)}</span></span>`;
        const gone = (a.absorb_ids || []).map(id => node(id, 'gone')).join('');
        const keep = a.keep_id === a.target_id
            ? node(a.target_id, 'kept')
            : node(a.keep_id, 'gone') + `<span class="doctor-dim">→</span>` + node(a.target_id, 'kept');
        return `<div class="doctor-twin">
            <span class="doctor-chip family">${escapeHtml(a.kind)}</span>
            <span class="doctor-node-text" style="min-width:11rem">${escapeHtml(a.value)}</span>
            ${gone}${gone ? `<span class="doctor-dim">into</span>` : ''}${keep}
            ${a.relabel ? `<span class="doctor-chip reason">label → ${a.family === 'ip' ? 'IP' : 'Domain'}</span>` : ''}
        </div>`;
    }

    function renderApplied() {
        const r = state.applied;
        if (!r) return '';
        const d = r.done || {};
        const errs = r.errors || [], skipped = r.skipped || [];
        return `<p class="doctor-fix"><strong>Applied:</strong> ${escapeHtml(d.merge || 0)} merged,
                ${escapeHtml(d.rekey || 0)} re-keyed${skipped.length ? `, ${skipped.length} skipped (changed since the plan)` : ''}${
                errs.length ? `, ${errs.length} failed` : ''}.${r.stopped_early ? ' Stopped early after repeated errors.' : ''}
                Below is the plan for what is left; click 🔧 Id migration again to work on it.</p>
                ${errs.length ? renderTable(errs) : ''}`;
    }

    async function applyPlan() {
        const p = state.plan;
        if (!p || state.running) return;
        state.running = true;
        const btn = document.getElementById('doctor-apply-btn');
        if (btn) { btn.disabled = true; btn.textContent = '⏳ Applying…'; }
        try {
            const applied = await Shell.api('/api/doctor/identity/apply', {
                method: 'POST',
                body: JSON.stringify({ fingerprint: p.fingerprint, confirm: 'MIGRATE' }),
            });
            state.plan = await Shell.api('/api/doctor/identity/plan?limit=200');
            state.applied = applied;
            Shell.toast('Id migration applied', 'success');
        } catch (e) {
            // 409 = the graph changed since this plan was built; nothing was written
            Shell.toast(e.message.startsWith('409')
                ? 'The graph changed since this plan was built. Nothing was applied; reload the plan.'
                : 'Apply failed: ' + e.message, 'error');
        } finally {
            state.running = false;
            renderPlan();
        }
    }

    function showRunning(msg) {
        const body = document.getElementById('doctor-body');
        if (body) body.innerHTML = `
            <div class="doctor-placeholder">
                <div class="doctor-spinner"></div>
                <div>${escapeHtml(msg || 'Scanning the graph…')}</div>
                <div class="doctor-dim" style="font-size:0.78rem">
                    Checks run one at a time so the app stays responsive.</div>
            </div>`;
    }

    function showError(msg) {
        const body = document.getElementById('doctor-body');
        if (body) body.innerHTML = `
            <div class="doctor-placeholder" style="color:var(--danger)">
                <div class="doctor-placeholder-icon">⚠️</div>
                <div>${escapeHtml(msg)}</div>
            </div>`;
    }

    // ── Helpers ────────────────────────────────────────────────────────
    function escapeHtml(s) {
        return String(s ?? '').replace(/[&<>"']/g,
            m => ({ '&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;' }[m]));
    }

    // Fill $params in so the query runs as pasted in Neo4j Browser.
    function inlineParams(cypher, params) {
        const lit = v => Array.isArray(v)
            ? '[' + v.map(lit).join(', ') + ']'
            : typeof v === 'string' ? "'" + v.replace(/\\/g, '\\\\').replace(/'/g, "\\'") + "'" : String(v);
        return cypher.replace(/\$(\w+)/g, (m, name) =>
            Object.prototype.hasOwnProperty.call(params, name) ? lit(params[name]) : m);
    }

    async function copyCypher(id) {
        const c = (state.result?.checks || []).find(x => x.id === id);
        if (!c || !c.cypher) return;
        const text = inlineParams(c.cypher, state.result.params || {});
        try {
            await navigator.clipboard.writeText(text);
            Shell.toast('Cypher copied', 'info', 1800);
        } catch (e) {
            Shell.toast('Could not copy: ' + e.message, 'warning');
        }
    }

    // ── Mount / unmount ────────────────────────────────────────────────
    async function mount(root) {
        const html = await fetch('/modules/doctor/view.html').then(r => r.text());
        root.innerHTML = html;

        document.getElementById('doctor-run-btn')
            ?.addEventListener('click', () => run());

        document.getElementById('doctor-plan-btn')
            ?.addEventListener('click', () => loadPlan());

        const hide = document.getElementById('doctor-hide-pass');
        if (hide) {
            hide.checked = state.hidePass;
            hide.addEventListener('change', () => {
                state.hidePass = hide.checked;
                if (state.view === 'checks') render();
            });
        }

        // Coming back to the tab shows the last run; a scan only starts on click.
        if (state.view === 'plan' && state.plan) renderPlan();
        else if (state.result) render();
    }

    function unmount() {
        // Nothing to clean up — the last result stays in memory for the next mount.
    }

    return { mount, unmount, _inlineParams: inlineParams };
})();
