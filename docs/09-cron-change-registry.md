# 09 — Cron change registry (locked JSONL + snapshot verification)

Writing a markdown change log by hand is discipline, not a check. Three agents appending to the
same `.md` file is a shared-writer race with a nice formatting convention. v2 replaces the machine
record with a single locked JSONL registry plus snapshot verification.

## Flow

1. **Baseline** — snapshot once:

   ```
   python3 scripts/cron_registry.py snapshot --registry reg.jsonl --snapshots snap.json \
       --profiles "default=/path/default/cron/jobs.json" \
       --profiles "team=/path/profiles/team/cron/jobs.json" --actor owner
   ```

2. **Every change** goes through `log` (one process at a time, flock on `reg.jsonl.lock`):

   ```
   python3 scripts/cron_registry.py log --registry reg.jsonl --snapshots snap.json \
       --profiles "default=/path/default/cron/jobs.json" \
       --profile default --job-id aaa111222333 --actor staff \
       --action schedule_update --reason "owner approved (decision D-12)" --approval-ref D-12
   ```

   `before_hash` / `after_hash` are computed for you (sha256 of the canonical job JSON). The
   snapshot for that profile is refreshed in the same locked section.

3. **Verify** (audit / CI):

   ```
   python3 scripts/cron_registry.py verify --registry reg.jsonl --snapshots snap.json \
       --profiles "default=…" --profiles "team=…" --json report.json
   ```

   FAIL when a current job hash differs from the snapshot and no registry event with the current
   `after_hash` exists, a new job has no `create` event, a removed job has no `remove` event, an
   event lacks a required field, or a line is not valid JSON.

## Event shape

```json
{
  "timestamp": "2026-12-21T20:00:00Z",
  "profile": "default",
  "job_id": "example-job",
  "actor": "staff",
  "action": "schedule_update",
  "reason": "owner-approved change",
  "approval_ref": "D-12",
  "before_hash": "sha256:…",
  "after_hash": "sha256:…"
}
```

Hashes cover the **stable config fields** of a job (id, name, prompt, script, schedule, enabled,
paused_at, model/provider, workdir, …). Scheduler-updated runtime fields (`next_run_at`,
`last_run_at`, `last_status`, `failure_streak`, `last_dispatch`, `fire_claim`, `repeat.completed`)
are excluded — otherwise every tick would look like an unlogged change.

Actions: `create`, `edit`, `prompt_update`, `schedule_update`, `pause`, `resume`, `remove`,
`other` (plus the `snapshot` baseline event).

## Enforced vs gaps

**Enforced:** single serialized writer (flock); required fields and known actions validated on
`verify`; unlogged changes fail verification; snapshots are updated only by the registry tool.

**Gaps:**
- Verification is post-hoc: it catches an unlogged change at the next audit/CI run, not at write
  time. To make it preventive, grant agents write access to `jobs.json` only through a wrapper
  that calls `log`, or run `verify` in a pre-commit hook / cron.
- The registry records the job hash, not a diff; pair it with a git-tracked copy of `jobs.json`
  if you want a human-readable diff.
- Humans still keep the prose change log if they like — but the JSONL is the truth the validator
  reads, and three agents never edit it by hand.
