# Agent-governance kit

Operational guardrails for a fleet of autonomous agents: what we believe, what is **enforced in
code**, and what is still a rule in a prompt. This is not a framework and not a compliance
certificate — it is a working set of practices, validators and tests distilled from a
multi-profile production fleet (scheduled jobs, ledgers, publication gates, token rotation).

**Prompt states intent. Governance states the boundary. Code enforces the boundary.**

## What is in the kit

| # | File | Contents |
|---|------|----------|
| 1 | [`docs/01-cron-guardrails.md`](docs/01-cron-guardrails.md) | Change log, cap, no recursion, protected jobs, backups |
| 2 | [`docs/02-secrets-and-token-rotation.md`](docs/02-secrets-and-token-rotation.md) | No secrets in prompts; 401 vs 403 diagnosis; token rotation |
| 3 | [`docs/03-approval-gate.md`](docs/03-approval-gate.md) | Fail-closed task gate pattern; draft-only external channels |
| 4 | [`docs/04-token-ledger-single-writer.md`](docs/04-token-ledger-single-writer.md) | Single-writer ledgers; token inventory schema |
| 5 | [`docs/05-atomic-claim-and-leases.md`](docs/05-atomic-claim-and-leases.md) | Gate v2: flock, move-not-copy by the gate, lease, heartbeat, crash recovery |
| 6 | [`docs/06-agent-capability-contracts.md`](docs/06-agent-capability-contracts.md) | Who may write what / manage which job; validator-enforced capability manifest |
| 7 | [`docs/07-prompt-contract-testing.md`](docs/07-prompt-contract-testing.md) | Schedule/strategy/section/hash contracts for prompt files |
| 8 | [`docs/08-runtime-observability.md`](docs/08-runtime-observability.md) | Outcomes, overlap detection, NOOP share from `executions.db` |
| 9 | [`docs/09-cron-change-registry.md`](docs/09-cron-change-registry.md) | Locked JSONL change registry + snapshots + unlogged-change verification |
| 10 | [`scripts/scan_cron_secrets.py`](scripts/scan_cron_secrets.py) | Secret scanner: all job fields + referenced scripts, redacted report, exit 1 on hits |
| 11 | [`scripts/validate_cron_governance.py`](scripts/validate_cron_governance.py) | Validator: profiles, cap, protected, strict inventory, authority, schedule drift, gate copies |
| 12 | [`scripts/validate_prompt_contracts.py`](scripts/validate_prompt_contracts.py) | Prompt vs manifest: schedule text, forbidden phrases, sections, anchors, sha256 |
| 13 | [`scripts/cron_registry.py`](scripts/cron_registry.py) | Locked registry: `snapshot` / `log` / `verify` |
| 14 | [`scripts/cron_run_metrics.py`](scripts/cron_run_metrics.py) | Read-only run outcomes, durations, overlaps |
| 15 | [`scripts/test_ops_task_gate.py`](scripts/test_ops_task_gate.py) + [`…concurrency.py`](scripts/test_ops_task_gate_concurrency.py) | Gate v2 tests: 12 selection/lease cases + 4 concurrency/crash cases |
| 16 | [`scripts/test_governance_validation.py`](scripts/test_governance_validation.py) | 17 tests: validator, prompt contracts, registry, scanner, run metrics, ledger_write (incl. crash failpoints) |
| 17 | [`examples/`](examples/) | Gate v2, jobs/governance/capabilities/prompt-contract examples |
| 18 | [`results/`](results/) | Sample outputs from running the scripts on the examples |
| 19 | [`docs/10-atomic-ledger-writes.md`](docs/10-atomic-ledger-writes.md) | Atomic, versioned ledger writes: lock, validate, temp+replace, backup, revision registry, restore |
| 20 | [`scripts/ledger_write.py`](scripts/ledger_write.py) | `write` / `verify` / `history` / `restore` for single-writer ledgers (stdlib only, tested) |

## Quick start

Requires Python 3.9+ (stdlib only). The test suites need `pytest`.

```bash
# 1. Scan prompts, all job fields and referenced scripts (never prints values, only sha256 prefixes)
python3 scripts/scan_cron_secrets.py --jobs examples/jobs.example.json

# 2. Validate profiles / cap / protected jobs / strict inventory / authority / schedules / gate copies
python3 scripts/validate_cron_governance.py --config examples/governance.example.json

# 3. Check prompt contracts (schedule text, required sections, strategy anchor, hash pin)
python3 scripts/validate_prompt_contracts.py --config examples/prompt-contracts.example.json

# 4. Gate + governance tests
python3 -m pytest scripts/test_ops_task_gate.py scripts/test_ops_task_gate_concurrency.py \
    scripts/test_governance_validation.py -v -p no:cacheprovider

# 5. Atomic versioned ledger write (lock → validate → temp+replace → backup → revision event)
python3 scripts/ledger_write.py write --path notes/PLAN.md --content-file new.md \
    --registry state/ledger-registry.jsonl --backup-dir state/backups \
    --actor curator --reason "weekly revision" --revision v1.4
python3 scripts/ledger_write.py verify  --path notes/PLAN.md --registry state/ledger-registry.jsonl
python3 scripts/ledger_write.py restore --path notes/PLAN.md --to v1.3 \
    --registry state/ledger-registry.jsonl --backup-dir state/backups --actor owner --reason rollback
```

Gate v2 (`examples/ops_task_gate.py`) is the atomic claimer: it takes a flock, moves the selected
INBOX/directive row to `TASKS.md`, writes `.gate_lease.json` (TTL `OPS_LEASE_TTL_MIN`, default 90
min) and answers `{"wakeAgent": false, "reason": "NOOP_ACTIVE_LEASE"}` while a lease is active.
`--dry-run` previews, `--heartbeat` extends, `--release` drops the lease. Root directory: `$OPS_DIR`.

Cron change registry (one locked writer, snapshot verification):

```bash
python3 scripts/cron_registry.py snapshot --registry reg.jsonl --snapshots snap.json \
    --profiles "default=/path/cron/jobs.json"
python3 scripts/cron_registry.py log --registry reg.jsonl --snapshots snap.json \
    --profiles "default=/path/cron/jobs.json" --profile default --job-id <id> \
    --actor staff --action schedule_update --reason "owner approved" --approval-ref D-1
python3 scripts/cron_registry.py verify --registry reg.jsonl --snapshots snap.json \
    --profiles "default=/path/cron/jobs.json"
```

## Layout

```
docs/       01–04 practices, 05–09 v2 mechanisms (leases, capabilities, contracts, metrics, registry)
scripts/    scanners, validators, registry, metrics + three pytest suites
examples/   gate v2, jobs/governance/capabilities/prompt-contract examples, sample prompt
results/    sample outputs from running every script on the examples
```

## Practices at a glance

| Practice | What it means | Enforced by |
|---|---|---|
| **LOG** | Every create/edit/pause/remove has a registry entry | `cron_registry.py log` (flock) + `verify` fails on unlogged changes |
| **CAP** | Active campaign jobs ≤ cap (owner parameter, example 12) | `validate_cron_governance.py` |
| **No recursion** | New jobs cannot create jobs | Prompt rule only (gap) |
| **Protected jobs** | Core jobs require owner approval to change | Validator: present + active + capability `managed_jobs` must not include them |
| **Backup** | Backup jobs.json before editing outside the CLI | Manual (gap) |
| **No secrets in prompts** | Secrets live in `.env`/vault; prompts/fields/scripts carry none | `scan_cron_secrets.py` (all fields + scripts, redacted) |
| **Approval gate** | Worker wakes only with a mandate; one instance at a time | Gate v2 (flock + lease) + 16 tests |
| **Single-writer ledgers** | One owner per ledger; shared append requires a reason | Capability manifest + validator `AUTHORITY` check |
| **Prompt contracts** | Prompt schedule/sections/anchors/hash match the manifest | `validate_prompt_contracts.py` |
| **Runtime observability** | Outcomes, NOOP share, overlap detection | `cron_run_metrics.py` |
| **Token ledger** | Hash prefixes and metadata only; probe `GET /user` before use | Convention + API-key table where available |
| **Atomic ledger writes** | Single-writer policy plus lock/validate/temp-replace/backup/revision registry and rollback | `ledger_write.py` + tests |
| **No recursion (static policy, fail-closed)** | Only jobs whitelisted **with a reason** may contain cron-mutating commands; missing config = FAIL (`cron_creators_policy=disabled` is the only skip) | `cron_creators_allowed` check in `validate_cron_governance.py` (static — runtime needs permission control on the cron interface) |

## Measured on our fleet (2026-12-21, kit v2)

- **Secret scan:** 0 hits across 3 profiles, 31 jobs, 28 prompts, 322,305 prompt characters and 5
  referenced job scripts (0 missing).
- **Governance validation:** PASS — 3/3 profiles loaded, 31 jobs, cap 6/12 active campaign jobs,
  0 unclassified (strict), 4/4 protected jobs present and active, 15 pinned schedules with 0 drift,
  capability manifest: 12 agents / 9 owned ledgers / 7 declared shared-append paths, 4/4 gate copies
  with identical sha256.
- **Prompt contracts:** 8/8 PASS with pinned sha256 (schedule text, STRATEGY section, strategy
  anchor, forbidden legacy phrases).
- **Cron registry:** 31/31 jobs covered by the snapshot; 0 unlogged changes.
- **Tests:** gate 16 passed (12 selection/lease + 4 concurrency/crash); governance 17 passed
  (validator incl. fail-closed NO-RECURSION whitelist with reasons, prompt contracts, registry,
  scanner, run metrics, ledger_write atomic write/restore/failpoints/recover/concurrency).
- **Runtime metrics (7 days):** 252 runs; one empirical overlap of the 30-minute executor job
  (136 runs, 51 success, 83 silent no-op, 1 stale-result-discarded) — the reason the gate now
  carries a lease instead of a prompt rule.

## Scope and non-goals

- Fleet scripts are **read-only** except the gate and the registry writer; tests run on temporary
  fixtures.
- No secrets, no customer data, no internal paths.
- Not legal advice and not a mapping to the EU AI Act or GDPR. It covers operational guardrails:
  change log, cap, recursion, secrets, approval gate, ownership, prompt contracts, run metrics.
- Honest gaps are listed in each document (no OS-level sandbox; recursion is prompt-only; backups
  are manual; verification is post-hoc).

## License

MIT — see [LICENSE](LICENSE).
