---
name: runi-council
description: >-
  Convene the Runi Council — a panel of four specialist reviewers that look at a runi-os
  change in parallel (architect, security/OPSEC, ponytail/bloat, ops/test), then a chair
  merges their findings into one verdict (SHIP / FIX FIRST / RETHINK) and a ranked fix list.
  Use this skill before committing or merging a non-trivial runi-os change, after finishing a
  feature or module, or whenever the user says "council", "convene the council", "run the
  council", "review this", "is this ready", "should I ship this", or "second opinion" while
  working in dev/runi-os. Reviews only — it never edits code unless the user asks after
  seeing the verdict. Pair with verify-fieldwork (does it run?) — the council judges whether
  it is *right*.
---

# Runi Council

Four reviewers, one chair. Each reviewer gets a fresh context, so it judges the change on
its own merits instead of inheriting the author's assumptions.

## 1. Decide what is under review

- Default: the uncommitted diff (`git diff HEAD` plus untracked files from `git status`).
- If the tree is clean: the last commit (`git show HEAD`), or a branch/commit range the
  user names.
- Write a 2–4 line **brief** for the reviewers: what the change is for, which module /
  service it touches, and the exact diff command to run. If the intent is unclear, ask the
  user one question before convening — a council reviewing the wrong goal is wasted tokens.
- Tiny changes (typo, one-line config, docs only) don't need the council; say so and offer
  a single quick review instead.
- **Size the panel** (each seat costs ~90k tokens): diff under ~50 changed lines →
  **Architect + Security** only; otherwise all four.
- Put anything you already found (e.g. during `verify-fieldwork`) in the brief as
  "Already known — don't re-report".

## 2. Convene — the chosen seats in ONE message, in parallel (Agent tool)

Every reviewer prompt starts with the brief, then: *"Read `CLAUDE.md` and the relevant
`docs/kb/` file first. Read the connected code, not only the diff. Do not edit anything.
Return at most 6 findings, each: severity (blocker / should-fix / nit), file:line, the
problem in one sentence, the concrete fix. If you find nothing, say so — don't invent
issues. Stay in your lane — if something belongs to another seat (see 'Not yours'), skip
it."* Then the seat-specific mandate and its **Not yours** line:

- Architect — not yours: input size limits, test coverage, line-count/bloat.
- Security — not yours: dead code, docs accuracy, UI regressions without a security angle.
- Ponytail — not yours: security, missing validation, tests.
- Ops/Test — not yours: architecture fit, prompt/LLM safety, bloat.

| Seat | `subagent_type` | Mandate |
|---|---|---|
| **Architect** | `agent-skills:code-reviewer` | Does it follow the shell-module recipe (`ModuleManifest`, `main.py` registration, frontend `manifest.js` + script tag)? Neo4j stays the single datastore — no side stores, labels/relationships match `neo4j/init.cypher` and carry provenance. Legacy Fieldwork vs. shell boundary respected. LLM calls go through the engine chain in `docs/kb/llm-engines.md`. Correctness bugs, broken callers. |
| **Security / OPSEC** | `agent-skills:security-auditor` | Every port still binds `127.0.0.1`; nothing new reachable from LAN/internet. No secrets in code, logs, or commits (`.env` only). Command injection / SSRF / path traversal in crawlers and tool wrappers (Kali MCP, maigret, theHarvester, spiderfoot). XSS in rendered OSINT results. OSINT scope: no auth-bypass, no credential use, respects ToS/robots where relevant; investigation targets aren't leaked to third parties unnecessarily. |
| **Ponytail** | `general-purpose` | Invoke the `ponytail:ponytail-review` skill on the change. Is every line needed? Duplicated helpers that already exist elsewhere in the repo, abstractions nobody asked for, dead code, new dependencies that a few lines would replace. |
| **Ops / Test** | `agent-skills:test-engineer` | Does `tests/` get an assertion for any new endpoint/module (CLAUDE.md rule)? Graceful degradation: missing API key / empty / bad input returns a clean reason, not a 500. Docker: does the change need a rebuild vs restart (see `fieldwork-stack-ops`), new env vars in `.env.example`, UTF-8 / LF gotchas. Is `docs/kb/` updated per the maintenance protocol? |

## 3. Chair — you merge the verdicts

Don't paste four reports. Deduplicate (two seats flagging the same line = one finding,
note both seats), drop anything you can disprove by reading the code, then output:

```
## Council verdict: SHIP | FIX FIRST | RETHINK
<one sentence why>

### Blockers
1. [Seat] file:line — problem → fix
### Should fix
...
### Nits (optional)
...
### Dissent
<only if seats genuinely disagree, e.g. Ponytail says delete X, Security says keep it — state both and your call>
```

- **SHIP**: no blockers. **FIX FIRST**: blockers with clear fixes. **RETHINK**: the
  approach itself is wrong (wrong layer, wrong datastore, unsafe by design).
- Then ask the user which findings to apply. Don't fix anything unasked.

## Gotchas
<!-- One line per non-obvious trap hit while working in this area (date it). Body-level gotchas above still apply. -->
- First run (2026-10-30, Identity Forge): 4 seats ≈ 380k tokens; Security caught the bridge on 0.0.0.0 (live netstat) — keep that seat checking the running host, not just the diff. 3 seats duplicated "Random option removed" and "no size limits" → added the Not-yours lines.
