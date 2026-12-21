# Agent-governance kit

Operational guardrails for a fleet of autonomous agents: what we actually run, what is still a rule
in a prompt (not enforced in code), and three small scripts that measure it.

This is not a framework and not a compliance certificate. It is a working set of practices and
checks distilled from running a multi-profile agent fleet in production (scheduled jobs, ledgers,
publication gates, token rotation). Every document separates **what is enforced** from **known
gaps** — if a guardrail exists only as a prompt rule, it says so.

## What is in the kit

| # | File | Contents |
|---|------|----------|
| 1 | [`docs/01-cron-guardrails.md`](docs/01-cron-guardrails.md) | Change log, cap on active jobs, no recursion, protected jobs, backups |
| 2 | [`docs/02-secrets-and-token-rotation.md`](docs/02-secrets-and-token-rotation.md) | No secrets in prompts; 401 vs 403 diagnosis; token rotation procedure |
| 3 | [`docs/03-approval-gate.md`](docs/03-approval-gate.md) | A read-only, fail-closed task gate; draft-only external channels |
| 4 | [`docs/04-token-ledger-single-writer.md`](docs/04-token-ledger-single-writer.md) | Single-writer ledgers; token inventory schema |
| 5 | [`scripts/scan_cron_secrets.py`](scripts/scan_cron_secrets.py) | Secret-pattern scanner for scheduled-job prompts (redacted report, exit 1 on hits) |
| 6 | [`scripts/validate_cron_governance.py`](scripts/validate_cron_governance.py) | Validator: active-job cap, protected jobs present, gate copies identical (sha256) |
| 7 | [`scripts/test_ops_task_gate.py`](scripts/test_ops_task_gate.py) | pytest suite for the reference gate (`examples/ops_task_gate.py`), 5 cases |
| 8 | [`examples/`](examples/) | Reference gate, example jobs file, example governance config |
| 9 | [`results/`](results/) | Sample outputs from running the scripts on the examples |

## Quick start

Requires Python 3.9+ (stdlib only). The test suite needs `pytest`.

```bash
# 1. Scan job prompts for secret-like strings (never prints values, only sha256 prefixes)
python3 scripts/scan_cron_secrets.py --jobs examples/jobs.example.json

# 2. Validate cap / protected jobs / gate copies against your config
python3 scripts/validate_cron_governance.py --config examples/governance.example.json

# 3. Run the gate test suite
python3 -m pytest scripts/test_ops_task_gate.py -v -p no:cacheprovider
```

`scan_cron_secrets.py` with no `--jobs` looks for `~/.hermes/cron/jobs.json` and
`~/.hermes/profiles/*/cron/jobs.json` (override the root with `HERMES_HOME`). Point
`--jobs` at any file with the same shape:

```json
{ "jobs": [ { "id": "…", "name": "…", "enabled": true, "prompt": "…" } ] }
```

## Practices at a glance

| Practice | What it means | Enforced by |
|---|---|---|
| **LOG** | Every create/edit/remove/pause of a scheduled job has a ledger entry (date, actor, action, job, why). No entry = violation. | Human/agent discipline; no automatic diff check (gap) |
| **CAP** | At most 12 active campaign jobs. Above cap = owner decision. | `validate_cron_governance.py` |
| **No recursion** | New jobs cannot create jobs; chains only with explicit owner approval. | Prompt rule only (gap) |
| **Protected jobs** | Deleting/pausing core jobs requires owner approval. | Validator checks presence + active; no `protected` flag in job data (gap) |
| **Backup** | Back up the jobs file before editing it outside the CLI. | Manual (gap) |
| **No secrets in prompts** | Secrets live in `.env`/vault; prompts and reports carry at most the variable name and a hash prefix. | `scan_cron_secrets.py` |
| **Approval gate** | A read-only, fail-closed gate wakes a worker only when there is a mandate in the queue; external publishing is draft-only until the owner approves. | Reference gate + pytest |
| **Single-writer ledgers** | Each ledger has exactly one writer; gates are read-only exceptions. | Convention (no file lock) |
| **Token ledger** | Hash prefixes and metadata only; never plaintext. Probe `GET /user` before use. | Convention + API-key table where available |

## Measured on our fleet (2026-12-21)

- Secret scan: **0 hits** across 3 job files, 29 jobs, 26 prompts, **122,543 characters** of prompts.
- Governance validation: **PASS** — cap 6/12 active campaign jobs, 3/3 protected jobs present and
  enabled, 3/3 gate copies with identical sha256.
- Gate tests: **5 passed**.
- Known gaps found by the audit (kept in the docs, not hidden): 1 of 8 config changes had no ledger
  entry; 3 of 29 jobs are script-only and outside the prompt scanner; there is no `protected` flag
  in the job data; nothing runs these checks on a schedule yet.

## Scope and non-goals

- The scripts are **read-only** against your fleet; the test suite works on temporary copies.
- No secrets, no customer data, no internal paths.
- Not legal advice and not a mapping to the EU AI Act or GDPR. It covers operational guardrails:
  change log, cap, recursion, secrets, approval gate, ownership of ledgers.

## License

MIT — see [LICENSE](LICENSE).
