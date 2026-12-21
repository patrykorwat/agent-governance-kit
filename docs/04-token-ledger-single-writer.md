# 04 — Token ledger and single-writer

Three things: (a) the single-writer-per-ledger rule with the exceptions we recorded, (b) the actual
state of our token inventory (i.e. where the token ledger lives today — spoiler: nowhere central),
(c) a proposed minimal `TOKEN-LEDGER` schema that holds no secrets.

## 1. Single-writer — the practice

| Ledger | Sole writer | Why it matters |
|---|---|---|
| Task queue (`TASKS.md`) | executor lane | one queue, first open item is the mandate |
| Strategy scorecard (`ALPHA-1PCT.md`) | audit lane | metrics are written by the lane that measures |
| Decisions (`DECISIONS.md`) | owner cron | recommendations and decisions in one place |
| Cron registry (`CRON-REGISTRY.md`) | audit (domain/repairs) + staff/executor (campaign, with LOG) + owner (decisions) | every change has an actor |
| Oversight (`OVERSIGHT.md`) | audit (append) | daily findings, append-only |
| Pipeline ledger (`PIPELINE.md`) | domain team | canonical team log |
| Priorities / research | staff / research lanes | "you do not edit the other lane's files" |

Rule as a cron guardrail: "SINGLE-WRITER — job management must not break the single-writer rule
(each job/ledger has one writer)".

**Explicit exceptions (recorded, not hidden):**

1. **The gate only reads** the task queue — stated in the executor prompt; the gate code has no
   writes.
2. **One allowed edit of someone else's file** = moving a directive from `## DIRECTIVES` to the
   task queue (and moving an inbox line) — the gate message enforces the wording "MOVE, not copy".
3. **Emergency seed by the audit lane** — when a directive was written in a format the gate does
   not parse, the audit lane moved it into the queue as the single allowed write, and recorded the
   lesson.

## 2. Token ledger — actual state

### 2a. API keys — the ledger lives in the database (hash, not plaintext)

- Only `sha256(key)` is stored in `key_hash`.
- Table `api_keys`: `id, user_id, organization_id, name, key_hash, active, created_at, last_used_at,
  permissions (jsonb), rate_limit`.
- CHECK `api_keys_has_owner`: `user_id IS NOT NULL OR organization_id IS NOT NULL`.
- Issuance: hash → `INSERT … (user_id, name, key_hash) … RETURNING id` (hash via stdin over SSH).
- Revocation: `UPDATE api_keys SET active=false WHERE id=<id>` / DELETE.
- Rotation: new key + update the consumer's file + revoke the old one.
- Plaintext cannot be recovered (only the hash).
- One key per automation; do not reuse a service key in jobs.

### 2b. GitHub PATs — no ledger file; inventory spread across three places

In our fleet the data existed in: an incident log (401 of 2026-12-15: four 93-char fine-grained
PATs, locations, hash prefixes), a token-hunting reference ("known working credentials" with scopes
and statuses), and a decisions ledger (an example of a per-repo 401).

**Inventory shape (hash prefixes only — safe to cite, no token values):**

| prefix | role | location | status per artifact |
|---|---|---|---|
| `<8 hex>` | VPS service PAT | service host `.env` | login ok, issues:write on one org; in the 12-15 incident alive 21:48–21:50, dead from 22:05 → probe before use |
| `<8 hex>` | host `GITHUB_TOKEN` | host `~/.env` | flaps: 401 in Nov, authenticating again in late Dec; scope on personal repos |
| `<8 hex>` | runner PAT | runner secrets `.env` | different credential than the service PAT; 403 on the other org |
| `<8 hex>` | local `GITHUB_TOKEN` | workstation `.env` | 401 — revoked; dead in the incident |
| — | old gh-token | host | 401 (expired) |

Rules that already worked: the same `*_NAME` on different machines may be a **different**
credential (compare hash prefix); 401 = dead → "retire it everywhere"; 403 = missing scope; a
stored "dead/alive" note can be stale → "always probe `GET /user` first"; record "machine + file +
variable name"; never print the token — hash prefix only.

## 3. Proposal: minimal `TOKEN-LEDGER`

Goal: close gap 2b without storing secrets. File: `TOKEN-LEDGER.md`, single writer: owner (entries
added by owner or audit after a confirmed probe).

Columns: `id (sha256 prefix 8) | service/repo | scope (least privilege) | location (host:file:var) |
owner | issued_at | expires_at | last_verified (UTC) | status | rotation`.

Rules (all derived from the artifacts above):

1. **Hash prefix only** — never the value.
2. `last_verified` = date of `GET /user` 200; probe first before every use.
3. `expires_at` is mandatory — the mass-expiry hypothesis (tokens ~1 year old) must be checked
   proactively.
4. 401 → `status: dead` + retire everywhere; 403 → `status: scope-missing`.
5. Rotation = new entry + old entry `retired` (same as API keys).
6. For API keys the database table remains the source of truth; the ledger records only `id` and
   `name`, never duplicates `key_hash`.

## 4. Known gaps

1. **0 ledger files for GitHub tokens** — inventory lives ad hoc in three places.
2. **No `expires_at` / `issued_at`** — expiry is not verified proactively.
3. **No automatic 401 monitoring** — detection happened in a worker run; no cron probes `GET /user`
   for the inventory.
4. **Single-writer is a convention** (headers + prompt rules), not a file lock; the only recorded
   exceptions are the read-only gate, the directive move, and the emergency seed.
5. **Jobs in non-default profiles are outside the CLI** — edited via `jobs.json` with a backup; the
   registry records who wrote, but there is no formal writer registry per profile.
6. **Asymmetry:** API keys have a hash ledger in the database, PATs do not — close with §3.
