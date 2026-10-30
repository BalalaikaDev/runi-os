---
name: go
description: >-
  /go — finish a runi-os change in one pass: verify it actually runs, convene the council,
  apply the agreed fixes, then commit. Only when the user explicitly types /go.
disable-model-invocation: true
---

# /go — verify → council → commit

Goal: when the user comes back, the change is proven working, reviewed, and committed.
Stop and report at the first step that fails; never commit a red or unreviewed change.

1. **Scope.** `git status` + `git diff HEAD`. Commit only files that belong to this
   change — the tree often holds unrelated in-progress work; list anything you're leaving
   out. If unsure which files belong, ask once.
2. **Verify.** Follow `verify-fieldwork`: get the stack up (`fieldwork-stack-ops` for
   rebuild vs restart), run `pytest`, then exercise the exact path that changed. Add a
   `tests/` assertion if a new endpoint/module has none. Show the evidence.
3. **Council.** Run `runi-council` on the scoped diff. On **SHIP**, continue. On
   **FIX FIRST**, apply the blockers, re-run step 2, continue. On **RETHINK**, stop and
   report — that's the user's call.
4. **Docs.** If a module, endpoint, service, port or env var changed, update `docs/kb/`
   per the CLAUDE.md maintenance protocol.
5. **Commit** the scoped files, message style `Module: short description`. Don't push.
6. **Report** in 3–5 lines: what was verified (with the evidence), the council verdict and
   what was fixed, the commit hash, and anything left out.

## Gotchas
<!-- One line per non-obvious trap hit while working in this area (date it). -->
- `/go` only shows up as a command in chats started after this skill existed; in an older chat, read this file and follow the steps by hand. (2026-10-30)
- Step 2 often starts with Docker down: the logon launcher `DockerCleanStart.vbs` points at a missing `startup.ps1` — start Docker Desktop directly (see `fieldwork-stack-ops`). (2026-10-30)
