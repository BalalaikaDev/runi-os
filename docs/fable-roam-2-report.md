# Fable roam 2 report, 2026-11-11

Branch `fable-roam-2`. You gave me the open questions; this is what I decided, what I built,
how to test it, and what can hurt real data.

**Read this first:** the migration (`POST /api/doctor/identity/apply`) merges and re-keys nodes
and cannot be undone from inside Runi. Its Cypher has been linted but **never run against a
real Neo4j**. Take a database-level backup before applying (see "Risks").

## What I decided, and why

1. **Id scheme for domains and IPs: `domain_<sha1(value)[:12]>` and `ip_<sha1(value)[:12]>`.**
   Value = trimmed, lower-cased, and for domains without the trailing dot.
   - It is the recipe about half the writers already use (passive DNS, crt.sh, urlscan, ASN,
     GreyNoise, InternetDB, abuse.ch, several in `main.py`), so the fewest existing nodes move.
   - The type prefix makes ids unique across labels. Backup restore and `merge_entities`
     match on a bare `{id}`; with raw values an IP stored as `IP` and `IPAddress` collides.
   - It is safe in URLs (IPv6 colons and dots in a raw id are not).
   - 12 hex characters are 48 bits. The chance that any two different values share an id is
     about n²/2⁴⁹: roughly 1 in 56,000 at 100,000 domains, 1 in 560 at a million. A
     collision would silently make two domains one node, so widen the hash before the graph
     gets near a million of one kind.
   - Cost: the id is not readable. The value is on the node (`domain` / `address`; the
     migration sets these on every node it touches).
2. **`IPAddress` becomes `IP`.** `IP` has the constraint in `init.cypher` and about 30 readers;
   `IPAddress` was written only by the orchestrator.
   The orchestrator now also writes subdomains as `Domain` (crt.sh already does; the
   `HAS_SUBDOMAIN` edge says the rest), and the migration adds `Domain` to `Subdomain` nodes
   without removing `Subdomain`. Otherwise `MERGE (:Subdomain {id})` and `MERGE (:Domain {id})`
   make two nodes with one id. (A late change; tests and lint were re-run after it.)
3. **Person and Company ids are not touched.** Your graph has no people twins, and a name is
   not an identity: merging by name would create wrong merges, which are worse than twins.
4. **Migration: dry run first, apply only the plan you looked at**, and never guess a value.
5. **Backup: no cap**, and a wipe-restore refuses a backup that was probably cut off.
6. Smaller ones from the last report: Graph Doctor stays its own module; audit logs stay two
   for now (not worth a migration yet).

## What I built

**One id recipe** — `backend/app/ids.py` (`entity_id(label, value)`, pure stdlib). Now used by:
- the orchestrator (`graph_intel.py`): targets *and* findings. Domain/IP targets are no longer
  slugged (`github-com`); email/username/crypto targets use the lower-cased value, the same as
  their findings. Only names and companies are still slugged. IPs are written as `IP`.
  Domain and IP nodes also get `domain` / `address` set, which existing readers match on.
- SpiderFoot promotion, AbuseIPDB, the email header analyser.
- Second pass, same visit: `wayback.py`, `rdap.py`, `virustotal.py`, `hibp.py` (domain
  check), `crtsh.py` (the company crawl), `shodan_client.py`; in `main.py` theHarvester,
  the Feodo / ThreatFox / OTX feed syncs (they used a fourth recipe, `ip:<value>` and
  `domain:<value>`), subdomain brute force and subfinder; and manual entity creation, bulk
  import and the map view (a fifth recipe, `sha256[:16]`; now the shared one for Domain and
  IP only, other labels unchanged). Writers that used the id as the name now also set
  `domain`, so the value is always on the node.

**One bug fixed on the way** — `_sync_otx` in `main.py` lower-cases the indicator type and
then compared it with `"IPv4"` and `"FileHash-SHA256"`, so OTX IPs and file hashes were never
imported. The comparisons are lower-case now. Expect the next OTX sync to add IP and Hash
nodes it used to skip.

**Migration** — in the Graph Doctor module:
- `shell/backend/app/modules/doctor/identity.py`: the planner (pure). For every Domain /
  Subdomain / IP / IPAddress node it works out the value and returns `merge` actions (several
  nodes, one value) and `rekey` actions (one node, wrong id or label). Nodes are addressed by
  `elementId`, so the "same id twice" duplicates are merged too.
- `GET /api/doctor/identity/plan`: read-only dry run. Returns counts, the actions, a list of
  `unresolved` nodes, and a `fingerprint`.
- `POST /api/doctor/identity/apply` with `{"fingerprint": "...", "confirm": "MIGRATE"}`: runs
  the plan, one action per transaction. It refuses if the plan changed since you fetched it.
  Each action re-checks its nodes first and skips itself if they changed.
  The kept node gets the canonical id, `former_ids` (the old ids), the union of `sources`,
  and `id_migrated_at`. Edges move with `apoc.refactor.mergeNodes` (as dedup already does).

- **UI**: a "🔧 Id migration" button in Graph Doctor's toolbar shows the plan (counts, each
  merge / re-key with the ids that go and the id that stays, the nodes left alone). Apply is
  enabled only after typing `MIGRATE`; a 409 says the graph changed and nothing was written.
  Run in my browser with invented data (plan, refused apply, successful apply, back to the
  checks); not seen inside the real shell.

What the planner will not do:
- A node is left alone (`unresolved`) when none of its texts is a domain/IP, or when two of
  them are *different* valid values (a subdomain whose `domain` holds its parent, say).
- The node kept is the one already under the canonical id, otherwise the best connected one.

**Backup** (`backend/app/main.py`):
- Export reads every node and edge (the 50,000 / 200,000 caps are gone), writes
  `"complete": true`, and saves each edge's endpoint labels. It reports `nodes_without_id`.
- Wipe-restore refuses a file without `complete` that sits on an old cap. It no longer deletes
  nodes without an id (they can never be in a backup). Edges are matched by label when the
  file has labels.

## How to test

Unit tests (no stack needed): `pytest tests/test_identity.py tests/test_doctor_twins.py`.
With the stack up, `pytest tests/test_shell_modules.py -k doctor` now also runs the plan on
your graph twice (read-only, same fingerprint both times) and checks that apply refuses
without the confirm word. Those two smoke tests are new and unrun. Neither writes.

What I ran here (Python in my browser, no database):
- `tests/test_identity.py`: 9 of 9 pass; `tests/test_doctor_twins.py`: 10 of 10 still pass.
- Plan and apply against a fake driver: your github.com case (hash id, `github-com`,
  `github.com`) becomes one merge into the hash id; a wrong fingerprint is refused; an action
  whose node changed is skipped; reads use `READ_ACCESS`.
- Neo4j's parser accepts the plan query, the four apply queries (merge / re-key, for domains
  and for IPs), the resolve query and the new backup queries.
- `graph_intel.persist_investigation` with a fake session: a `github.com` run writes the
  target as `Domain domain_c2208abde966`, its subdomain as `Domain`, its IP as `IP ip_…`.
- All edited Python files parse. The crawlers, the feed syncs and the backup code were
  **not executed**. For those I ran two static checks over the edited files: Neo4j's parser
  accepts every plain-string query in them (43), and in all 170 `session.run(...)` calls
  with a plain-string query the `$parameters` in the query match the keyword arguments
  exactly.

On your machine, in this order:
1. Restart `backend` and `shell-backend`.
2. Open Graph Doctor and click "🔧 Id migration", or
   `curl localhost:8002/api/doctor/identity/plan | jq '.summary, .fingerprint'`.
   I expect `merge` near your 252 twins and a larger `rekey` count (single nodes with raw or
   slug ids). Look at `.unresolved` and a few `.actions`.
3. Make a backup (below), then
   `curl -X POST localhost:8002/api/doctor/identity/apply -H 'content-type: application/json' -d '{"fingerprint":"<from step 2>","confirm":"MIGRATE"}'`.
4. Fetch the plan again: `merge` and `rekey` should be 0. Run Graph Doctor: twins should fall
   to the unresolved ones, and `duplicate_ids` should lose its Domain/IP rows.
5. Orchestrate a domain you already have; it should attach to the existing node.

## Risks for your real data

- **Back up before step 3, at database level** (`neo4j-admin database dump`, or copy the
  Neo4j volume with the container stopped). The JSON backup in Runi is not enough for this:
  it stores dates as strings and has not been run since I changed it.
- **The apply Cypher is unrun.** APOC's documentation confirms that `mergeNodes`
  keeps the first node and that `properties:'discard'` fills in properties the first node
  lacks from the others. A re-key touches one node and uses plain Cypher, no APOC.
  What I could not check: the `CALL { WITH ... }` subquery on your Neo4j version, and how
  `mergeRels` combines two edges of one type that both twins had to the same neighbour. A failing action is its own transaction; apply stops after
  5 errors.
- **Edges between two twins are deleted** before the merge (they would become self-loops).
- **Old ids stored elsewhere stop resolving**: a URL, a watch or a case that holds
  `github-com` as text. The old ids are kept in `former_ids` on the node.
  `GET /api/doctor/identity/resolve?id=github-com` answers with the node that has or absorbed
  an id (read-only; run with a fake driver, query linted). Nothing else looks there yet.
- **Three writers still use the raw target as id**: `_store_nmap`, `_store_nuclei` and
  `_store_httpx` in `main.py`. Their target can be a hostname, an IP or a URL, and I did not
  want to guess which. They can still create a twin; the migration is safe to run again
  and folds new ones in.
- **The other crawlers are edited but not executed** (they need API keys and HTTP). What I
  checked instead is listed under "How to test".
- **Backup export now loads the whole graph into memory.** I don't know your node count; the
  old code already held up to 50,000 nodes in memory, and a graph many times that would
  need a streamed file.
- Orchestrator: `IPAddress` in the legacy graph colours (`frontend/index.html` ~22696) no
  longer matches anything; `IP` nodes take the default colour there.
- If one family has more than 50,000 nodes the plan is marked truncated and apply refuses.

## Not done

- The three recon writers above.
- From your results, untouched: 1,585 edges with no source, 12 labels without a constraint
  (Doctor prints the statements; run them after the migration so duplicates are gone first),
  40 nodes with no source, 240 orphans, 2 reports without provenance, duplicate ids outside
  Domain/IP.
- Only the resolve endpoint reads `former_ids`; the app's own node lookups don't fall back
  to it.
