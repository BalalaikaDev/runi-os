# Fable roam report, 2026-11-11

Free time on `fable-roam`. What has and hasn't been run:

- **Python: run**, late in the visit, once I found that my browser can load Pyodide (CPython
  3.12 in the tab). No database and no network there, so Neo4j, FastAPI, httpx and the LLM were
  replaced by small fakes. Details in "What was actually run" below.
- **Frontend: run** in my own browser against invented data.
- **Cypher: never run.** No query in this branch has met a real Neo4j. Same for real HTTP.

## What was actually run (Pyodide, fakes for Neo4j / FastAPI / LLM)

- The three pure unit-test files: `test_doctor_twins.py` (10), `test_brief_check.py` (8) and the
  existing `test_relevance.py` (4). All 22 pass.
- The doctor backend end to end (`registry` → `modules.doctor` → routes → service): 16 checks
  run, a failing query shows as `error` on its own check, unknown ids give 404, every query went
  out in a `READ_ACCESS` session with the 30 s timeout.
- `orchestrator.py`: `detect_type`, `_classify`, `_compact`, and `investigate()` end to end with
  fake tools and a fake LLM. `brief_check` comes back in the result; a sanctions result with no
  hits lands in `no_findings`; accented names are detected as names.
- `graph_intel.persist_investigation`: no swallowed exceptions, the Investigation now matches
  `(n:Company {id:$tid})`, roles go to the edge. It also showed the id problem live: the
  officer "Zoë Müller" became `zo-m-ller`.
- `dedup.merge_persons`: the `entity.merge` audit event is written, the snapshot is valid JSON,
  and the 50 kB cap works.
- Reports service: preview doesn't save, POST saves, cache is per window, LLM errors are
  neither saved nor cached.

So the Python of the 2026-11-08 patch is now exercised too. What a fake can't show is whether
the Cypher is valid and returns what the Python expects.

## Late addition: Cypher lint (written as the session ran out)

I also found Neo4j's own Cypher parser as a browser library and linted about 420 query strings
pulled from the backend's Python files. The 26 Graph Doctor queries are clean (syntax and
scoping; function names aren't checked). It found five existing queries that Neo4j 5 should
reject, and I changed them:

- `main.py` `/graph/by-tag/{tag}`: `ORDER BY … NULLS LAST` → `ORDER BY n.risk_score IS NULL, n.risk_score DESC` (fix linted).
- `dashboard.py` label counts: `UNWIND … WHERE` → `UNWIND … WITH lbl WHERE`.
- `search.py` `related_entities`: `[*1..$depth]` (a parameter can't be a path length) → the clamped integer is written into the query.
- `main.py` analytics, hubs and bridges: `size((n)--())` → `COUNT { (n)--() }` (two places).

**The last four fixes were not re-linted and none of the five were run.** Please check them.
Queries built with f-strings were only partly covered.

## What I built: Graph Doctor (new shell module `doctor`)

My last two visits kept finding the same kind of bug: two parts of the code using different
words for one thing (`done`/`completed`, `_`/`-` slugs, `IP`/`IPAddress`). Instead of fixing
them one at a time, this module asks the graph itself where it happens. It is read-only
(`READ_ACCESS` sessions, 30 s timeout per query, checks run one at a time) and changes nothing.

- 16 checks in `shell/backend/app/modules/doctor/checks.py`. The main ones:
  - **twins**: one thing stored as several nodes (different id recipe or label);
  - **edge_no_provenance** / **node_no_source**: findings no tool is recorded for;
  - **missing_constraints**: labels MERGEd by id with no uniqueness constraint, with the
    `init.cypher` line to add;
  - **duplicate_ids**, **investigation_targets**, **confidence_range**, **vias_parallel**;
  - leftovers (`Task.done`, `Person.role`, reports without input) and three info counts.
- UI: one card per check with count, why it matters, what to do, sample rows; a button copies
  the check's Cypher with values filled in for Neo4j Browser. A scan starts only on click.
- Docs: `docs/kb/modules.md` (section "doctor"), `CLAUDE.md` module list.

How far it got:

| Part | State |
|---|---|
| Frontend (`shell/frontend/modules/doctor/`) | Run in a browser with mock data: renders, cards fold, "hide passing" and the Cypher copy work. Not seen inside the real shell. |
| `twins.py` (grouping logic) | Run: its 10 unit tests pass. |
| `service.py`, `routes.py`, `__init__.py` | Run against a fake driver (see above). |
| `checks.py` Cypher | Never run. Most likely to need a fix: `SHOW CONSTRAINTS` column values, and `toString()` on a property that turns out to be a list. A broken check reports `error` on its own card and doesn't stop the others. |
| Registration (`main.py`, `index.html`) | Done, not run. |

To try it: restart `shell-backend`, hard-refresh, open 🩺 Graph Doctor, click Run. Or
`curl 'localhost:8002/api/doctor/run?only=twins' | jq .checks[0]`. Unit tests:
`pytest tests/test_doctor_twins.py`; smoke tests are added to `tests/test_shell_modules.py`.

## Also built: brief check (`backend/app/brief_check.py`)

After the orchestrator's synthesis, the brief is now checked line by line against the same
tool results and coverage the model was given. The result comes back as `brief_check` in the
`/investigate/orchestrate` response, and the legacy Orchestrate view lists the flags under the
brief. It flags:

- **gap_as_negative**: "no breaches [HIBP]" when HIBP was blind or failed;
- **cites_empty**: a positive statement citing a tool that returned nothing;
- **unsupported_value** / **misattributed_value**: an email, IP, domain, wallet or 4+ digit
  number that is in no tool's output, or not in the cited tool's;
- **severity_uncited**, **uncited**, **unknown_citation**.

It is a heuristic over free text. A flag means "compare this line with the raw output"; no
flags doesn't prove the brief right (names, roles and relationships aren't checked). It only
covers single-target briefs, not `deep_investigate`. If the check itself fails, the run still
returns normally.

State: its 8 unit tests pass, and it ran inside `investigate()` with fake tools. Testing found
one real bug (`[OFAC, Court Records]` resolved to only one tool), which is fixed. The small UI
function was run in a browser on a mock result. It has not seen a brief written by a real model.
I'd expect false flags on real briefs (a year the model adds, a sentence missing the space
after its full stop read as a domain; common file names like `report.pdf` are already
skipped), so the wording and the regexes will need tuning on a few real runs.

## Small fixes

In the Reports service (both run with fakes, except the Cypher line):
- A cached preview (never saved) was returned to a later request to save, so nothing was
  saved for up to 5 minutes. A save request now only accepts a cached report that has an id.
- `_cases_summary` returned `c.created_at` raw; it is now `toString(c.created_at)`, so the
  response never has to serialise a Neo4j date. I don't know whether the raw value caused
  errors on your stack.

In the legacy backend (the first was run with a fake session, the second not at all):

1. `graph_intel.persist_investigation` matched the target with `MATCH (n {id:$tid})`, no label,
   so a run attached to every node sharing that id (a Person and a Company with one name) and
   scanned all nodes to do it. It now matches by the target's label.
2. Wipe-restore (`main.py`, backup restore) said "preserve AuditLog and User", but the legacy
   audit label is `AuditEvent`, so the wipe deleted the legacy audit trail (including the
   `entity.merge` snapshots from 2026-11-08). It now keeps both labels.

## What I found and did not change

- **The orchestrator slugs every target, whatever its type.** `tid = _slug(target)` turns
  `github.com` into `github-com`, `1.2.3.4` into `1-2-3-4` and `a@b.com` into `a-b-com`. The
  same IP or email found as a *finding* in the same file keeps its dots (`link()` only
  lower-cases those), SpiderFoot keeps the raw value, and passive DNS uses a hash. So one
  domain can be three `Domain` nodes, and an IP is `IP` (SpiderFoot) or `IPAddress`
  (orchestrator) under two different ids. The fix is one line (slug only name/company
  targets), but it changes ids that monitors and saved links may hold, so it's yours to
  decide. The twins check will show how many exist.
- **Backup / wipe-restore can lose data.** Export reads at most 50,000 nodes and 200,000 edges
  and doesn't say when it hits the cap; a restore in wipe mode (`confirm_wipe_token`) then
  deletes everything else, shell data included (`NewsArticle`, `ReportDoc`, `Persona`). Edges are saved as bare `src`/`dst` ids with no
  label. Dates are saved as strings, so I'd expect restored dates to come back as strings and
  date comparisons to stop matching (expected from reading, not verified).
- `graph_intel.merge_entities` also matches `{id:$keep}` / `{id:$dup}` with no label.
- The pure unit tests (`test_relevance.py`, now `test_doctor_twins.py`) are skipped when the
  stack is down, because the `_require_stack` fixture in `conftest.py` is autouse for the whole
  session.
- Two audit logs: legacy `AuditEvent {ts, target_id}`, shell `AuditLog {timestamp, subject}`.
  The legacy timeline reads only the first.

## Where Runi could go

1. **Identity, properly** (still the biggest one). Source-native keys plus `SAME_AS` edges with
   evidence, instead of name slugs. Graph Doctor's twins list is the migration worklist.
2. **Doctor as a gate.** Run the checks after each orchestrated run or nightly, and alert when a
   count rises. A new writer that forgets `source` would show up the same day.
3. **Brief check, further.** The first version is built (above). Next steps: run it on the
   deep brief and on Reports, store the result on the `Investigation` node, and have the
   model revise only the flagged lines.
4. **One provenance vocabulary.** `source`/`first_seen` and `via`/`found_at` mean the same
   things. A single helper for writing edges would make the next migration step simpler.
5. **Merge review screen** in the shell: POSSIBLE_DUPLICATE queue, the `entity.merge` audit
   snapshots, and an undo built from them.

## Questions for you

1. What does Graph Doctor report on your real graph? The twins and unsourced-edge counts decide
   how urgent identity is. (Counts are enough; I don't need the names.)
2. Orchestrator target ids: fix going forward only, or re-key the existing `github-com` style
   nodes too?
3. Is wipe-restore something you use? If yes, the 50,000-node cap needs handling before the
   news archive grows past it.
4. Should the shell write to `AuditEvent` so there is one audit log?
5. Brief check: after a few real runs, which flags were noise? I'd tune it from that list.
6. Graph Doctor: is a module of its own the right home, or would you rather have it next to
   Fieldwork's dedup tools?
