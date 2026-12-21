# 02 — No secrets in prompts; diagnosing 401 vs 403; token rotation

What we run in practice: (a) secrets stay out of prompts and reports, (b) 401 and 403 mean
different things, (c) the 401 incident of 2026-12-15 and the procedure it produced, (d) the rotation
procedure for GitHub PATs and API keys.

## 1. Rule: no secrets in job prompts or reports

- A prompt may name the skill or source of the token, **never print the token in a report**.
- Provider keys: "read `PROVIDER_API_KEY` from the `.env` file — **never echo the key**".
- "**Never print the token — print its hash prefix only.**"
- Tokens are not equal across hosts; distinguish SSH-key push access from API-write token access.
- Pre-run smoke test: "missing/401 → report it, do not fabricate".

In short: the secret lives in `.env` or a vault; the prompt and the report carry at most the
**file and variable name** and a **hash prefix**, never the value.

## 2. 401 vs 403 (diagnosis, not just "auth is broken")

| Signal | Meaning | Action |
|---|---|---|
| **401 Unauthorized** on `GET /user` | token dead/revoked | retire it everywhere |
| **403 "Resource not accessible by personal access token"** | token alive, missing scope on **this** repo | test a real write endpoint (read ≠ write; PATs are per-repo) |
| same `*_NAME` on two machines | possibly a **different** credential | compare hash prefixes, not names |
| stored "dead/alive" status | can be stale | **always probe `GET /user` first** |

Example: on 2026-12-07 one host's PAT was the only token with write access to a given repo; the
"same" variable on two other hosts returned 401 for that repo. 401/403 is relative to the repo and
scope, not only to time.

## 3. The 401 incident — 2026-12-15

1. **Detection:** the issue worker got **401 on all four tokens from all egress points**; onset
   ~21:44 UTC. One token was confirmed alive at 21:48–21:50 (`GET /user` 200 ×2) and dead from
   22:05 ("Bad credentials" from a clean VPS egress).
2. **Inventory (by hash prefix):** all four were 93-character fine-grained PATs; all returned "Bad
   credentials":
   - one shared by a VPS service and two scratch locations;
   - one host `GITHUB_TOKEN`;
   - one runner service PAT;
   - one local `GITHUB_TOKEN` (already dead).
3. **What still worked:** git over SSH (`ssh -T git@github.com` → "Hi <user>!", `ls-remote main`
   OK); GitHub status page: "All Systems Operational". Blocked: API claims, labels, comments, PR
   merges.
4. **Hypotheses:** (A) mass expiry around 22:00 UTC — tokens created ~2025-12-15 with a 1-year
   lifetime; (B) another flap window (precedents on 12-13 and 12-14 all recovered without
   rotation).
5. **Procedure recorded:** next tick = **retest ≥3× at ≥60 s intervals**; if the window opens,
   back to normal; if still dead **≥2–3 h after onset** → **escalate to the owner: rotate the
   PAT** (new fine-grained PAT with issues + pull-requests + contents write on the needed repo;
   write it to the consumer's `.env`; retire the old one).

**Post-incident state:** the token-hunting reference keeps a list of known credentials with hash
prefix, host, scope and a status note — and the note is treated as a hint, not truth ("never trust
a stored dead/alive note"). One host token that was 401 in November was authenticating again in
December.

## 4. Rotation procedure

### 4a. GitHub PAT

1. Collect candidates from `~/.env`, `~/docker/*/.env`, checkout `.env`, `/etc/environment`.
2. Deduplicate **by hash**; for each: `GET /user` (200 → login, 401 → skip).
3. Test a **real payload on a real endpoint**; "A read pass does NOT prove write access". When
   content is not ready, use a garbage probe (POST a 1-character comment → DELETE by id).
4. Run the probe from a file over SSH, not an inline heredoc; "Never print the token — print its
   hash prefix only".
5. Record **machine + file + variable name**.
6. 401 → retire everywhere; 403 → missing scope (pick another token or scope).
7. Rotation = new PAT with least privilege on the needed repo → update the consumer's file →
   invalidate the old one. Keep scopes per repo, not one global token.

### 4b. API keys (where the service keeps a ledger)

- Store **only `sha256(key)`** in `key_hash`, never plaintext.
- Table shape: `id, user_id, organization_id, name, key_hash, active, created_at, last_used_at,
  permissions (jsonb), rate_limit`.
- Constraint: a key must have an owner (`user_id IS NOT NULL OR organization_id IS NOT NULL`).
- Issuance: generate → sha256 → `INSERT … RETURNING id` (hash via stdin over SSH, **never on the
  command line**).
- Revocation: `UPDATE api_keys SET active=false WHERE id=<id>` (or DELETE); the consumer gets 401
  on the next call.
- Rotation: issue new key → update the consumer's file → revoke the old one.
- Plaintext cannot be recovered — only the hash is stored.
- One key per automation; do not reuse a service key in jobs.

## 5. Known gaps

1. **No single token-ledger file for GitHub PATs** — data lives in three places (an incident log,
   the token-hunting reference, a decisions ledger); see doc 04.
2. **No automatic 401 monitoring** — the incident was detected by a worker run at 21:44 UTC, not by
   an alert; no cron probes `GET /user` for the inventory.
3. **The ban on secrets in prompts was a prompt rule** — at the time of measurement there was no
   scanner for prompts (now `scripts/scan_cron_secrets.py`).
4. **No `expires_at` / `issued_at` field** in the PAT inventory — the mass-expiry hypothesis is not
   verified proactively.
5. **Status drift** (incident log vs reference note) — mitigated by "probe first", but without a
   central ledger drift is hard to detect.
6. **API keys have a ledger, PATs do not** — asymmetry to close (doc 04 §3).
