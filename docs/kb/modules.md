# Shell modules

_Last verified: 2026-10-30._ Backend: `shell/backend/app/modules/<id>/`;
frontend: `shell/frontend/modules/<id>/`. All routes mount under `/api/<id>/`.

## fieldwork (iframe)

Wrapper around the legacy app; the shell injects `RUNI_FRONT` as the iframe URL.
Cross-frame messaging via `postMessage` (`shell:event` / `module:event`). No backend routes.

## news — "News & Brief"

Largest native module. RSS ingest from ~11 sources (BBC, Reuters, Guardian, Al Jazeera,
DW, HN, Ars, Krebs, BleepingComputer, The Record… — `sources.py`) → geocoded choropleth
world map + article list + LLM morning brief + Q&A assistant with TTS.

Backend files: `service.py` (ingest, storage, heat scoring
`source_weight × topic_weight × exp(-age_h/12)`, embedding-based topic classification),
`geo.py` (country extraction/mapping), `bias.py` (media lean/ownership + coverage balance
+ neutral AI lean estimation, cached in `bias_ai_cache.json`), `intel.py`
(watchlist/investigation hooks + embedding topic anchors), `llm.py` + `prompts.py`
(brief/ask generation), `watchlist.json` (persisted watchlist). Bias/watchlist/AI-cache
JSON files are gitignored.

Endpoints: `GET /sources`, `POST /poll`, `GET /heatmap`, `GET /articles`,
`GET /llm-status`, `GET /brief`, `POST /ask`, `GET|POST /watchlist`,
`DELETE /watchlist/{id}`, `GET /watchlist/hits`, `GET /stories`, `POST /investigate`
(pivot a story into Fieldwork), `POST /retro`.

Stores `NewsArticle` / `NewsCountry` nodes in Neo4j.

**Map selection + targeted poll (2026-10-14):** clicking a country toggles it in a
multi-select (✕ clears all); `GET /articles?country=` takes comma-separated ISOs.
`POST /poll?countries=MN:Mongolia,…` (max 5; the frontend sends the map's name since
`geo.py`'s list is partial) runs the normal poll plus `poll_countries()`: Google News
search + Bing News RSS for each name, results force-linked to that country and stored
under per-outlet `ext:<slug>` NewsSource nodes (weight 0.6). GDELT was tried and dropped
(rate-limits this IP).

**Runi avatar (2026-10-13):** `window.RuniAvatar` (`mount/setState/unmount`, states
idle·listening·thinking·speaking) is the 3D VRM character in `avatar-vrm.js`. It wraps the
canvas orb `avatar.js`, which renders while the model loads and stays as the fallback if
WebGL or the load fails. Libraries are vendored ES modules: three.js r0.186.1 +
@pixiv/three-vrm 3.5.5 (MIT) under `modules/vendor/three/`, resolved through an importmap
in `shell/frontend/index.html`. The model is `modules/vendor/models/runi.vrm`, VRoid sample
"Sendagaya Shino" (pixiv, **CC0**, see `LICENSE.txt` beside it). Mouth = `Shell.voiceAnalyser`
amplitude, blink/breath/sway procedural, hair via spring bones. To swap the character,
replace `runi.vrm` with any VRM (e.g. one edited in VRoid Studio).

## markets — "Trading Desk"

**Front-of-house for two backend modules.** As of the 2026-08-22 merge (`f16d39a`) the
frontend `markets` module is relabelled **"Trading Desk"** (🖥) and absorbs the old
standalone Quant tab. One module, one **left sidebar** (Fieldwork-style grouped nav) with
four groups:

- **Markets** — Watchlist / Portfolio / Screener
- **Research** — AI Analysis / Deep Research
- **Strategy Lab** — Compose / Backtest / Library (the folded-in quant UI; calls
  `/api/quant/*`, see the `quant` section below)
- **Broker** — Account, now **read-only** (manual Portfolio tracking kept; order form removed)

The sidebar reuses a generic `switchTab` (buttons `.mkt-tab`/`data-tab`, panes
`.mkt-pane`/`#markets-<tab>-pane`). The three line charts (equity curve, AI-analysis,
portfolio) render through a shared **`TDChart`** canvas helper at the top of `view.js`
(axes + gridlines + tick labels, legend, hover crosshair/tooltip, DPR-aware).

Backend module id is still `markets` (backend label "Markets", 📈); it serves the market
data. Equities proxied server-side through Yahoo Finance (CORS); crypto fetched
client-side from CoinGecko. Includes risk/return ratios, composite score, crypto screener,
and LLM analysis of cards. Alpaca integration is **paper-only and read-only** (`ALPACA_*`
env, defaults to paper-api.alpaca.markets).

`GET /indicators` returns a `ratios` block (1m/3m/6m/1y returns, 30d volatility, Sharpe,
max drawdown, 52w distance, 0-100 `tech_score` + BUY/HOLD/SELL verdict). `GET /screener`
takes `?asset=stocks|crypto` and sorts by tech_score. Watchlist cards are click-to-analyse
(crypto auto-maps `BTC`→`BTC-USD`).

Endpoints: `GET /quote`, `GET /search`, `GET /sparklines`, `GET /indicators`,
`POST /analyze` (LLM), `GET /screener`, `GET /overview`, `GET /alpaca/account`,
`GET /alpaca/positions`, `GET /research/contracts`, `GET /macro`,
`POST /research/analyze`. `POST /alpaca/order` is kept as an explicit **403 stub** —
order placement is disabled (broker view is read-only), not removed, so the route is
discoverable.

Frontend `view.js` is ~108 KB — the heaviest UI in the repo.

## quant

**Headless backend** (no nav tab of its own — its UI is the Trading Desk's Strategy Lab
group above). "Describe a trading strategy in plain English; Claude writes it as a
NautilusTrader strategy and backtests it on historical data. **Research only — no live
trading.**"

`routes.py` is a thin proxy to the **`quant-engine`** sibling container (`QUANT_ENGINE_URL`,
:7005 — NautilusTrader 1.231 + FastAPI wrapper; pandas pinned <3 for Nautilus's Cython bar
wrangler) plus a small saved-strategy JSON store at `/tmp/quant_strategies.json`.

Endpoints: `GET /engine` (engine health passthrough), `GET /builtins` (built-in templates),
`POST /generate` (NL → Claude fills a fixed Nautilus template; `QUANT_MODEL` env, default
`claude-haiku-4-5-20251001`), `POST /validate` (compile + `build_strategy` contract check),
`POST /backtest` (symbol/interval/bars → metrics + equity curve on live ccxt OHLCV;
needs ≥2 closed trades for a curve to render), and the saved-strategy CRUD
`GET|POST /strategies`, `DELETE /strategies/{sid}`.

The safety wall: the engine wires only `BacktestEngine` — no live venue/adapter/key. See
`project_tools_backlog` (Track 4) for the build history and the VibeTrading→NautilusTrader
re-scope.

## agent

Autonomous multi-step task runner (plan → execute → monitor) with live SSE streaming
and human-in-the-loop interception. Owns `agent_config.json` (in the module dir), which
stores settings shared platform-wide, including `ANTHROPIC_API_KEY` — this file is how
the Agent settings UI configures Claude for every module (see `llm-engines.md`).

Endpoints: `POST /tasks`, `GET /tasks`, `GET /tasks/{id}`, `GET /tasks/{id}/stream` (SSE),
`POST /tasks/{id}/stop`, `POST /tasks/{id}/intercept/respond`, `GET|POST /settings`,
`DELETE /settings/{key}`, `GET /capabilities`, `GET /status`.

## gigs — "Gig Hunter"

Monitors freelance platforms for OSINT/research gigs; LLM-drafted proposals.
Endpoints: `GET /list`, `POST /refresh`, `GET /stats`, `GET /{gig_id}`,
`POST /{gig_id}/draft`, `POST /{gig_id}/status`.

## presence

Content generation for the user's OSINT freelance business: social posts, platform
listings, outreach messages, plus a posting calendar.
Endpoints: `POST /generate/post`, `POST /generate/listing`, `POST /generate/outreach`,
`GET|POST /calendar`, `POST /calendar/{id}/posted`, `DELETE /calendar/{id}`,
`GET /platforms`, `POST /platforms/{platform}`.

## reports

Cross-source intelligence briefings: pulls News nodes + Fieldwork Case/Entity nodes from
the shared Neo4j, generates structured Markdown via the LLM chain, stores `ReportDoc`
nodes. Endpoints: `GET /list`, `POST /generate` (generate + save), `GET /generate`
(preview, saves only with `save=true`), `GET /{report_id}`, `DELETE /{report_id}`.
Generation is cached 5 min per `window`. Each `ReportDoc` stores `window_hours`, `model`,
`input_prompt` (the exact prompt) + `input_sha1`, and `(:ReportDoc)-[:BASED_ON]->(:Case)`
edges; LLM errors are returned but never saved or cached. Closed/archived cases are
excluded; task progress reads `Task.completed` (as written by `crm.py`). (2026-11-08)

## identity — "Identity Forge"

Synthetic OSINT **cover-persona / sock-puppet** generator for authorized research. Produces
entirely fictional personas: name/age/gender/nationality/city (locale pools US/GB/DE/FR/ES/BR),
username + email-handle suggestions, occupation, interests, an AI-written backstory (shared
`llm_bridge` → Claude, templated fallback), and a locally-generated abstract SVG avatar
(never a real face). Save/manage personas as `Persona` nodes in Neo4j.

Guardrails: synthetic only (backstory prompt forbids resembling real people); **no**
government IDs / SSN / financial numbers are generated; avatars are abstract, not photos.

Endpoints: `GET /locales`,
`POST /generate` (`{locale?,gender?,age?,seed?,details?}`; `age` is a single
specific age, omit → random; `age_min/age_max` still accepted as a fallback range),
`GET /personas`, `POST /personas` (`{persona,label?}`), `DELETE /personas/{id}`.
Stores `Persona` nodes.

`details` is a list of user-pinned personal details (`{field,value}`, field ∈
`name|age|city|occupation|trait|other`) added via the frontend's **"Add personal
detail"** control. Structured fields (name/age/city/occupation) override the random
generator — a single-token name → mononym, name drives usernames/emails/avatar.
`age` accepts "41" or a year ("born 1990"); ages clamp to 18–90. Free-form
`trait`/`other` (and unknown fields, as `"field: value"`) become `constraints`: sent to
the backstory LLM inside `<details>` as data (never overriding the fictional-only rule)
and persisted on the persona. Limits: ≤12 rows, field ≤32 chars, value ≤500 (else 422).
`POST /personas` rebuilds `avatar_svg` server-side (client SVG is never stored).
Generate/save/delete write `AuditLog` nodes.

## doctor — "Graph Doctor"

**Read-only** health checks on the shared Neo4j graph (added 2026-11-11 on `fable-roam`,
written without a running stack: see `docs/fable-roam-report.md`). Every query runs in a
`READ_ACCESS` session with a 30 s timeout; checks run one at a time.

Backend files: `checks.py` (the catalogue: id, severity high|medium|low|info, why, fix,
Cypher), `twins.py` (pure-stdlib grouping of nodes that look like one thing; unit tests in
`tests/test_doctor_twins.py`), `service.py` (runner + the two computed checks), `routes.py`.

Checks: `twins` (one thing under several ids/labels: `_` vs `-` slugs, IP/IPAddress,
Company/Organization…), `duplicate_ids`, `missing_constraints` (labels MERGEd by id with
no uniqueness constraint; suggests the `init.cypher` lines), `investigation_targets`,
`edge_no_provenance`, `node_no_source`, `confidence_range`, `vias_parallel`, `edge_no_time`,
`report_no_provenance`, `orphan_entities`, `task_done_legacy`, `person_role_stale`, and
three info-only counts (`dedup_backlog`, `provenance_vocabulary`, `audit_two_logs`).

Endpoints: `GET /checks` (catalogue, no DB), `GET /run?only=<ids>&limit=<1-200>`
(→ `{ran_at, summary, checks[], params}`; each check has `status` pass|found|info|error,
`n`, sample `rows`, `ms`).

**Identity migration** (added 2026-11-11 on `fable-roam-2`, see `docs/fable-roam-2-report.md`;
the one part of the module that writes). Scheme: Domain / IP ids are
`domain_<sha1(value)[:12]>` / `ip_<sha1(value)[:12]>` (`backend/app/ids.py`; the shell's copy
is `identity.py`, kept in step by `tests/test_identity.py`); `IPAddress` → `IP`.
`GET /identity/plan?limit=` is a read-only dry run (→ `{fingerprint, summary, actions[],
unresolved[]}`; an action is `merge` or `rekey`, nodes addressed by `elementId`).
`POST /identity/apply` with `{fingerprint, confirm: "MIGRATE"}` runs it, one action per
transaction (`apoc.refactor.mergeNodes`), and answers 409 if the plan changed. The kept node
gets `former_ids`, merged `sources`, `id_migrated_at`. `GET /identity/resolve?id=` returns the
node that has, or absorbed, an id (read-only). UI: the "🔧 Id migration" toolbar button
shows the plan; apply needs `MIGRATE` typed in. Take a database dump first.

Frontend: one card per check (count, why, what to do, sample rows; twin groups as node
chips), "hide passing", and a ⧉ button that copies a check's Cypher with parameters filled
in for Neo4j Browser. A scan only starts on click. To add a check, append a `Check` to
`checks.py`; the UI renders any row shape.

## Adding a module (checklist)

1. `shell/backend/app/modules/<id>/__init__.py` with `ModuleManifest` + `init()`.
2. Register manifest in `shell/backend/app/main.py`.
3. `shell/frontend/modules/<id>/manifest.js` calling `Shell.register({...})` + view files.
4. `<script>` tag in `shell/frontend/index.html`.
5. `docker compose up -d --build shell-backend shell-frontend` **only if deps/image
   changed** — `shell/backend/app` and `shell/frontend` are volume-mounted, so ordinary
   code edits are live (uvicorn reload / hard refresh).
6. **Update this file.**

No nginx change is needed: `shell/frontend/nginx.conf` proxies **all** `/api/` to the
backend with one catch-all `location /api/`, so any `/api/<id>/` route is reachable the
moment it's registered. (This step used to require a per-module proxy rule; it no longer
does.)
